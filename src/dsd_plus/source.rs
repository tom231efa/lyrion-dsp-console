//! Reading DSF and uncompressed DSDIFF. dsd_file.py of the pipeline goes by the same rules.
//!
//! Many files were cut short, tagged or written without putting the sizes in their header right. A size counts only as far as
//! the file bears it out, so that all the audio that is there gets played.

use std::ffi::OsStr;
use std::fs::File;
use std::io::{Seek, SeekFrom};
use std::iter::zip;
use std::ops::Range;
use std::os::unix::fs::FileExt;

use crate::channels::{self, Layout, Name, Sum, Wanted};
use crate::{Result, check, divided_up, say};

/// A byte of each of two channels, which are decoded together.
pub type Pair = [u8; 2];

#[derive(Clone, Copy, PartialEq)]
pub enum Side {
    Before,
    After,
}

/// Bytes of the neighbouring tracks that are kept: more than any filter reaches.
const EDGE: i64 = 16384;

pub struct Source {
    file: File,
    size: i64,
    /// Where the audio begins, and for how many bytes DSF stays with a channel. 0 in DSDIFF, where every byte is of another one.
    audio: i64,
    block: i64,
    channels: i64,
    layout: Layout,
    /// The channels that are read, and what the output is made of in floating point. Without sums it is the front as whole numbers.
    pub pairs: Vec<[i64; 2]>,
    pub sums: Option<Vec<Sum>>,
    pub rate: u32,
    /// Bits of a channel.
    pub bits: i64,
    pub low_bit_first: bool,
    /// Bytes of the neighbouring tracks right before and after this one, for each of the pairs. They keep a continuous recording
    /// continuous where it was cut; without them the cut itself is audible as a faint tick.
    before: Vec<Vec<Pair>>,
    after: Vec<Vec<Pair>>,
}

impl Source {
    pub fn open(name: &OsStr, wanted: &Wanted) -> Result<Source> {
        let (file, size) =
            File::open(name).and_then(|mut file| file.seek(SeekFrom::End(0)).map(|size| (file, size))).map_err(|_| "open or size")?;
        let size = i64::try_from(size).unwrap_or(-1);
        check((28..i64::MAX / 16).contains(&size), "open or size")?;
        let mut source = Source {
            file,
            size,
            audio: 0,
            block: 0,
            channels: 0,
            layout: channels::of_dsf(2, 2),
            pairs: vec![],
            sums: None,
            rate: 0,
            bits: 0,
            low_bit_first: false,
            before: vec![],
            after: vec![],
        };
        if source.tag(0)? == *b"DSD " {
            source.read_dsf()?;
        } else {
            check(source.tag(0)? == *b"FRM8", "expected DSF/DFF")?;
            source.read_dsdiff()?;
        }
        (source.pairs, source.sums) = channels::choose(wanted, &source.layout)?;
        Ok(source)
    }

    /// The bytes of a channel. The last one may be filled only in part.
    pub fn bytes(&self) -> i64 {
        divided_up(self.bits, 8)
    }

    fn names(&self) -> impl Iterator<Item = Name> {
        self.layout.iter().map(|(name, _)| *name)
    }

    /// How many bytes of a neighbour there are.
    pub fn beside(&self, side: Side) -> i64 {
        let edge = if side == Side::Before { &self.before } else { &self.after };
        edge.first().map_or(0, |pair| pair.len() as i64)
    }

    fn get(&self, at: i64, to: &mut [u8]) -> Result<()> {
        check((0..=self.size).contains(&at) && to.len() as i64 <= self.size - at, "file bounds")?;
        self.file.read_exact_at(to, at as u64).map_err(|_| "short read")
    }

    fn tag(&self, at: i64) -> Result<[u8; 4]> {
        let mut tag = [0; 4];
        self.get(at, &mut tag)?;
        Ok(tag)
    }

    fn big<const N: usize>(&self, at: i64) -> Result<u64> {
        let mut number = [0; 8];
        self.get(at, &mut number[8 - N..])?;
        Ok(u64::from_be_bytes(number))
    }

    fn little<const N: usize>(&self, at: i64) -> Result<u64> {
        let mut number = [0; 8];
        self.get(at, &mut number[..N])?;
        Ok(u64::from_le_bytes(number))
    }

    fn read_dsf(&mut self) -> Result<()> {
        let size = self.little::<8>(32)?;
        check(self.tag(28)? == *b"fmt " && (52..1 << 32).contains(&size) && self.little::<8>(40)? == 1, "DSF fmt")?;
        self.channels = self.little::<4>(52)? as i64;
        self.rate = self.little::<4>(56)? as u32;
        let order = self.little::<4>(60)?;
        let count = self.little::<8>(64)?;
        self.block = self.little::<4>(72)? as i64;
        check((1..=6).contains(&self.channels) && (order == 1 || order == 8) && self.block > 0, "DSF fields")?;
        self.low_bit_first = order == 1;
        self.layout = channels::of_dsf(self.little::<4>(48)?, self.channels);

        let at = 28 + size as i64;
        check(self.tag(at)? == *b"data", "DSF data")?;
        let told = (self.little::<8>(at + 4)? as i64).wrapping_sub(12);
        self.audio = at + 12;
        // A tag may follow, and the header says where.
        let tag = self.little::<8>(20)? as i64;
        let end = if (self.audio..self.size - 3).contains(&tag) && self.tag(tag)?.starts_with(b"ID3") { tag } else { self.size };
        let (group, there) = (self.block * self.channels, end - self.audio);
        let blocks = if told > 0 && told % group == 0 { told.min(there) } else { there } / group;
        check(blocks > 0, "no audio")?;
        self.bits = if (1..=(8 * blocks * self.block) as u64).contains(&count) { count as i64 } else { 8 * self.filled(blocks)? };
        Ok(())
    }

    /// The bytes of a channel in so many blocks without the zeros that fill up the last one: they are no audio, but as loud as can be.
    fn filled(&self, blocks: i64) -> Result<i64> {
        let (mut piece, mut most) = ([0; 65536], 0);
        for channel in 1..=self.channels {
            let block = self.audio + (blocks * self.channels - channel) * self.block;
            let mut end = self.block;
            // From the end on in pieces, as a file may call any size a block.
            while end > most {
                let from = most.max(end - piece.len() as i64);
                let piece = &mut piece[..(end - from) as usize];
                self.get(block + from, piece)?;
                most = piece.iter().rposition(|byte| *byte != 0).map_or(most, |at| from + at as i64 + 1);
                end = from;
            }
        }
        Ok((blocks - 1) * self.block + most)
    }

    fn read_dsdiff(&mut self) -> Result<()> {
        check(self.tag(12)? == *b"DSD ", "DFF form")?;
        self.channels = 2;
        let (mut at, mut length) = (16, 0);
        while (self.rate == 0 || length == 0) && at <= self.size - 12 {
            let (inner, size, next) = self.chunk(at, self.size)?;
            match &self.tag(at)? {
                b"PROP" => self.read_properties(inner, inner + size)?,
                // Without a size behind the properties the file was never finished.
                b"DSD " if length == 0 => (self.audio, length) = (inner, if size > 0 || self.rate == 0 { size } else { self.size - inner }),
                b"DST " => return Err("DST unsupported"),
                _ => (),
            }
            at = next;
        }
        self.bits = 8 * (length / self.channels);
        check(self.bits > 0, "no audio")
    }

    /// Where the content of a chunk begins, how long it is as far as `end`, and where the next chunk begins.
    fn chunk(&self, at: i64, end: i64) -> Result<(i64, i64, i64)> {
        let (inner, size) = (at + 12, i64::try_from(self.big::<8>(at + 4)?).unwrap_or(i64::MAX));
        Ok((inner, size.min(end - inner), inner.saturating_add(size).saturating_add(size % 2)))
    }

    fn read_properties(&mut self, mut at: i64, end: i64) -> Result<()> {
        at += 4; // "SND ", the only kind there is
        while at <= end - 12 {
            let (inner, size, next) = self.chunk(at, end)?;
            match &self.tag(at)? {
                b"FS  " if size == 4 => self.rate = self.big::<4>(inner)? as u32,
                b"CMPR" => check(self.tag(inner)? == *b"DSD ", "compressed DFF")?,
                b"CHNL" => {
                    self.channels = self.big::<2>(inner)? as i64;
                    check((1..=64).contains(&self.channels) && size >= 2 + 4 * self.channels, "DFF channels")?;
                    let names = (0..self.channels).map(|nth| self.tag(inner + 2 + 4 * nth)).collect::<Result<Vec<_>>>()?;
                    self.layout = channels::of_dsdiff(&names);
                }
                _ => (),
            }
            at = next;
        }
        Ok(())
    }

    pub fn adopt(&mut self, name: &OsStr, wanted: &Wanted, side: Side) {
        match self.edge(name, wanted, side) {
            Ok(edge) => match side {
                Side::Before => self.before = edge,
                Side::After => self.after = edge,
            },
            Err(why) => say(format!("dsd-plus: neighbouring track ignored: {why}")),
        }
    }

    fn edge(&self, name: &OsStr, wanted: &Wanted, side: Side) -> Result<Vec<Vec<Pair>>> {
        let other = Source::open(name, wanted)?;
        check(other.rate == self.rate, "other rate")?;
        check(self.sums.is_none() || self.names().eq(other.names()), "other channels")?;
        let (cut, whole) = (if side == Side::Before { other.bits } else { self.bits }, other.bits / 8);
        check(cut % 8 == 0, "cut inside a byte")?;
        let length = whole.min(EDGE);
        let mut edge = vec![Vec::new(); other.pairs.len()];
        other.read(if side == Side::Before { whole - length..whole } else { 0..length }, &mut edge)?;
        if other.low_bit_first != self.low_bit_first {
            for byte in edge.iter_mut().flat_map(|pair| pair.as_flattened_mut()) {
                *byte = byte.reverse_bits();
            }
        }
        Ok(edge)
    }

    /// Adds these bytes of each pair to its own part of `to`. Those below 0 and above the end are of the neighbours.
    pub fn read(&self, range: Range<i64>, to: &mut [Vec<Pair>]) -> Result<()> {
        let bytes = self.bytes();
        let Range { start: mut at, end } = range;
        if at < 0 {
            let first = self.beside(Side::Before) + at;
            for (to, before) in zip(&mut *to, &self.before) {
                to.extend(&before[first as usize..(first - at + end.min(0)) as usize]);
            }
            at = end.min(0);
        }
        let mut read = Vec::new();
        while at < end.min(bytes) {
            let most = end.min(bytes) - at;
            if self.block > 0 {
                let (nth, inside) = (at / self.block, at % self.block);
                let length = most.min(self.block - inside);
                read.resize(length as usize, 0);
                for (to, pair) in zip(&mut *to, &self.pairs) {
                    let done = to.len();
                    to.resize(done + length as usize, [0; 2]);
                    for (side, channel) in pair.iter().enumerate() {
                        self.get(self.audio + (nth * self.channels + channel) * self.block + inside, &mut read)?;
                        for (pair, byte) in to[done..].iter_mut().zip(&read) {
                            pair[side] = *byte;
                        }
                    }
                }
                at += length;
            } else {
                read.resize((most * self.channels) as usize, 0);
                self.get(self.audio + at * self.channels, &mut read)?;
                for (to, pair) in zip(&mut *to, &self.pairs) {
                    let pair = pair.map(|channel| channel as usize);
                    to.extend(read.chunks_exact(self.channels as usize).map(|all| pair.map(|channel| all[channel])));
                }
                at += most;
            }
        }
        if at < end {
            for (to, after) in zip(to, &self.after) {
                to.extend(&after[(at - bytes) as usize..(end - bytes) as usize]);
            }
        }
        Ok(())
    }
}
