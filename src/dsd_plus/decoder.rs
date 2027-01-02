//! Takes a track through the filters, in batches that the threads share.

use std::array::from_fn;
use std::iter::zip;
use std::ops::Range;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, SyncSender, channel, sync_channel};
use std::thread;

use crate::channels::Sum;
use crate::filter::{Filter, Frame, GROUP, total};
use crate::output::{Output, Sample};
use crate::source::{Pair, Side, Source};
use crate::{Result, image};

/// Frames of the output that are made between two reads.
const BATCH: i64 = 32768;

/// What 1 in floating point is in whole numbers.
const RAIL: f64 = 2_147_483_648.0;

pub struct Plan<'a> {
    source: &'a Source,
    filter: &'a Filter,
    bytes: i64,
    /// The bits that count in the last byte, when not all of them do.
    last_bits: Option<u8>,
    /// Frames of the first filter that the second one needs beside those that it moves on by.
    more: usize,
    /// A cut may fall inside a frame, and the frames of the next track count from there. Those of the last 20 ms, from `moving`
    /// on, move over to that grid, `early` bytes before their own, or the sound would skip by a few microseconds. A neighbour is
    /// only adopted at a whole byte.
    early: i64,
    moving: i64,
    total: i64,
}

struct Batch {
    first: i64,
    frames: usize,
    /// How many threads share it.
    parts: usize,
    /// The bytes that it needs of each pair of channels, from the position `at` on.
    at: i64,
    bytes: Vec<Vec<Pair>>,
}

/// The bytes of one pair.
#[derive(Clone, Copy)]
struct Bytes<'a> {
    at: i64,
    pairs: &'a [Pair],
}

/// A thread needs the first frames of what the next one makes with the first filter. It gets them from there.
struct Links {
    before: Option<SyncSender<Vec<Frame>>>,
    after: Option<Receiver<Vec<Frame>>>,
}

impl<'a> Plan<'a> {
    pub fn new(source: &'a Source, filter: &'a Filter, rate: i64, total: i64) -> Plan<'a> {
        let tail = source.bits % 8;
        let early =
            if source.beside(Side::After) == 0 { 0 } else { total * filter.step as i64 * filter.second.every as i64 - source.bits / 8 };
        Plan {
            source,
            filter,
            bytes: source.bytes(),
            last_bits: (tail > 0).then(|| if source.low_bit_first { (1 << tail) - 1 } else { !(0xff >> tail) }),
            more: 2 * filter.second.side() + 1 - filter.second.every,
            early,
            moving: if early > 0 { total - total.min(rate / 50) } else { total },
            total,
        }
    }

    /// Writes the frames from `first` to `last`, and returns how many samples were clipped.
    pub fn decode(&self, first: i64, last: i64) -> Result<u64> {
        thread::scope(|scope| {
            let most = threads().min(self.parts((last - first).min(BATCH) as usize));
            let (heads, ends): (Vec<_>, Vec<_>) = (1..most).map(|_| sync_channel(1)).unzip();
            let mut ends = ends.into_iter();
            let own = Links { before: None, after: ends.next() };
            let mut others = Vec::new();
            for (nth, before) in (1..).zip(heads) {
                let links = Links { before: Some(before), after: ends.next() };
                let (batch, batches) = channel::<Arc<Batch>>();
                let (made, all_made) = channel();
                let work = move || {
                    let mut wide = Vec::new();
                    for batch in batches {
                        let mut samples = Vec::new();
                        let clipped = self.part(&batch, nth, &links, &mut wide, &mut samples);
                        drop(batch);
                        let _ = made.send((samples, clipped));
                    }
                };
                if thread::Builder::new().spawn_scoped(scope, work).is_err() {
                    break; // the system gives no more; it only takes longer
                }
                others.push((batch, all_made));
            }

            let (mut output, mut clipped) = (Output::new(), 0);
            let (mut first, mut at, mut bytes, mut wide) = (first, 0, Vec::new(), Vec::new());
            while first < last {
                let end = last.min(first + BATCH).min(if first < self.moving { self.moving } else { last });
                let frames = (end - first) as usize;
                at = match self.read(first, frames, at, &mut bytes) {
                    Ok(at) => at,
                    Err(why) => {
                        let _ = output.finish(); // what is ready is good
                        return Err(why);
                    }
                };
                let parts = self.parts(frames).min(others.len() + 1);
                let batch = Arc::new(Batch { first, frames, parts, at, bytes });
                for (to, _) in &others[..parts - 1] {
                    to.send(batch.clone()).map_err(|_| "threads")?;
                }
                clipped += self.part(&batch, 0, &own, &mut wide, &mut output.waiting);
                for (_, from) in &others[..parts - 1] {
                    let (samples, more) = from.recv().map_err(|_| "threads")?;
                    output.waiting.extend(samples);
                    clipped += more;
                }
                output.write()?;
                bytes = Arc::into_inner(batch).map_or_default(|batch| batch.bytes);
                first = end;
            }
            output.finish()?;
            Ok(clipped)
        })
    }

    /// Into how many parts it is worth to divide so many frames.
    fn parts(&self, frames: usize) -> usize {
        1 + frames * self.filter.second.every / (2 * self.more)
    }

    /// The first byte that the frame `first` of the output looks at.
    fn start(&self, first: i64) -> i64 {
        (first * self.filter.second.every as i64 - self.filter.second.side() as i64) * self.filter.step as i64 - self.filter.reach as i64
    }

    /// Brings `bytes`, which began at `at`, to what these frames need, and tells where they begin now.
    fn read(&self, first: i64, frames: usize, at: i64, bytes: &mut Vec<Vec<Pair>>) -> Result<i64> {
        bytes.resize(self.source.pairs.len(), Vec::new());
        let start = self.start(first);
        let wide = ((frames - 1) * self.filter.second.every + 2 * self.filter.second.side()) * self.filter.step + 2 * self.filter.reach;
        let lowest = if first < self.moving { start } else { start - self.early };
        let low = lowest.max(-self.source.beside(Side::Before));
        // Where the file goes on as its image, the first frames look as far into it as they reach out of it.
        let reach = (start + wide as i64).max(if self.source.beside(Side::Before) == 0 { -lowest } else { 0 });
        let high = reach.min(self.bytes + self.source.beside(Side::After));
        let known = at + bytes.first().map_or(0, Vec::len) as i64;
        if (at..known).contains(&low) {
            bytes.iter_mut().for_each(|pairs| drop(pairs.drain(..(low - at) as usize)));
            self.source.read(known..high.max(known), bytes)?;
        } else {
            bytes.iter_mut().for_each(Vec::clear);
            self.source.read(low..high, bytes)?;
        }
        Ok(low)
    }

    /// Adds one thread's part of a batch to `samples`, and returns how many of them were clipped. They get frames in a row, the last
    /// one fewer, as it also makes the `more` at the end.
    fn part(&self, batch: &Batch, nth: usize, links: &Links, wide: &mut Vec<Vec<Frame>>, samples: &mut Vec<Sample>) -> u64 {
        let cut = |nth: usize| ((batch.frames + self.more / self.filter.second.every) * nth / batch.parts).min(batch.frames);
        let mine = cut(nth)..cut(nth + 1);
        let sums = self.source.sums.as_deref();
        // For two channels of the output each.
        let mut made = vec![vec![[0.0; 2]; mine.len()]; sums.map_or(1, |sums| sums.len().div_ceil(2))];
        wide.resize(batch.bytes.len(), Vec::new());
        let mut filter = |early: i64, out: &mut [Vec<Frame>]| {
            for (wide, pairs) in zip(&mut *wide, &batch.bytes) {
                self.widen(batch, Bytes { at: batch.at, pairs }, mine.clone(), nth, links, early, wide);
            }
            let Some(sums) = sums else { return self.filter.second(&wide[0], &mut out[0], true) };
            for (out, sums) in zip(out, sums.chunks(2)) {
                let mut mixed = vec![[0.0; 2]; mine.len() * self.filter.second.every + self.more];
                mix(wide, sums, &mut mixed);
                self.filter.second(&mixed, out, false);
            }
        };
        filter(0, &mut made);
        if batch.first >= self.moving {
            // Only the mix reaches the output. Either grid on its own may exceed the rail.
            let mut moved = made.clone();
            filter(self.early, &mut moved);
            for (made, moved) in zip(&mut made, moved) {
                for ((made, moved), nth) in made.iter_mut().zip(moved).zip(batch.first + mine.start as i64 + 1..) {
                    let u = (nth - self.moving) as f64 / (self.total - self.moving) as f64;
                    let w = u * u * (3.0 - 2.0 * u);
                    let moving = from_fn(|c| (1.0 - w).mul_add(made[c], w * moved[c]));
                    *made = if sums.is_none() { moving.map(f64::round) } else { moving };
                }
            }
        }
        let mut clipped = 0;
        if let Some(sums) = sums {
            samples.reserve(mine.len() * sums.len());
            for frame in 0..mine.len() {
                samples.extend((0..sums.len()).map(|c| ((made[c / 2][frame][c % 2] / RAIL) as f32).to_le_bytes()));
            }
        } else {
            samples.extend(made[0].as_flattened().iter().map(|sample| {
                let kept = *sample as i32; // at most the rail
                clipped += u64::from(f64::from(kept) != *sample);
                kept.to_le_bytes()
            }));
        }
        clipped
    }

    /// The first filter for a part of a batch, with what the second one needs beside.
    fn widen(&self, batch: &Batch, bytes: Bytes, mine: Range<usize>, nth: usize, links: &Links, early: i64, wide: &mut Vec<Frame>) {
        let (own, last) = (mine.len() * self.filter.second.every, nth + 1 == batch.parts);
        wide.resize(own + self.more, [0.0; 2]);
        let start = self.start(batch.first + mine.start as i64) - early;
        let (head, rest) = wide[..if last { own + self.more } else { own }].split_at_mut(if nth > 0 { self.more } else { 0 });
        self.fill(bytes, start, head);
        if let Some(before) = &links.before {
            let _ = before.send(head.to_vec());
        }
        self.fill(bytes, start + (head.len() * self.filter.step) as i64, rest);
        if !last && let Some(Ok(more)) = links.after.as_ref().map(Receiver::recv) {
            wide[own..].copy_from_slice(&more);
        }
    }

    /// The first filter, whose first frame looks at the bytes from `start` on.
    fn fill(&self, bytes: Bytes, start: i64, wide: &mut [Frame]) {
        let Some(then) = &self.filter.then else { return self.look_up(bytes, start, wide) };
        let mut close = Vec::new();
        for (frames, first) in wide.chunks_mut(8 * GROUP).zip((start..).step_by(8 * GROUP * self.filter.step)) {
            close.resize((frames.len() - 1) * then.every + 2 * then.side() + 1, [0.0; 2]);
            self.look_up(bytes, first, &mut close);
            then.run(&close, frames, |sample| sample);
        }
    }

    /// Each frame looks at as many bytes as there are tables, the first from `start` on.
    fn look_up(&self, bytes: Bytes, start: i64, wide: &mut [Frame]) {
        let (step, span) = (self.filter.hop, self.filter.tables.len());
        let high = bytes.at + bytes.pairs.len() as i64;
        let whole = if self.last_bits.is_some() && high == self.bytes { high - 1 } else { high };
        for (frames, first) in wide.chunks_mut(GROUP).zip((start..).step_by(GROUP * step)) {
            let end = first + ((frames.len() - 1) * step + span) as i64;
            if first >= bytes.at && end <= whole {
                self.filter.look_up(&bytes.pairs[(first - bytes.at) as usize..(end - bytes.at) as usize], frames);
            } else {
                for (frame, first) in frames.iter_mut().zip((first..).step_by(step)) {
                    *frame = self.at_an_end(bytes, first);
                }
            }
        }

        let Some(far) = wide.len().checked_sub(1).map(|last| start + (last * step + span) as i64) else { return };
        if self.bytes >= (2 * (self.filter.second.side() * self.filter.step + self.filter.reach)) as i64 {
            let byte = |at: i64| bytes.pairs[(at - bytes.at) as usize];
            if self.source.beside(Side::Before) == 0 && start < 0 {
                image::add(self.filter, self.source.rate, byte, self.bytes, Side::Before, start, wide);
            }
            if self.source.beside(Side::After) == 0 && self.last_bits.is_none() && far > self.bytes {
                image::add(self.filter, self.source.rate, byte, self.bytes, Side::After, start, wide);
            }
        }
    }

    /// A frame that lacks some of its bytes, or has the last one filled only in part.
    fn at_an_end(&self, bytes: Bytes, first: i64) -> Frame {
        let high = bytes.at + bytes.pairs.len() as i64;
        let (from, to) = ((bytes.at - first).max(0), (high - first).min(self.filter.tables.len() as i64));
        if to <= from {
            return [0.0; 2];
        }
        let pairs = &bytes.pairs[(first + from - bytes.at) as usize..(first + to - bytes.at) as usize];
        let (pairs, part) = match (self.last_bits, pairs) {
            (Some(bits), [pairs @ .., last]) if first + to == self.bytes => (pairs, Some((bits, last))),
            _ => (pairs, None),
        };
        let mut sums = [[0.0; 2]; 4];
        for (j, pair) in (from as usize..).zip(pairs) {
            for c in 0..2 {
                sums[j % 4][c] += self.filter.tables[j][usize::from(pair[c])];
            }
        }
        let mut sum = total(&sums);
        if let Some((bits, last)) = part {
            let table = &self.filter.tables[to as usize - 1];
            for c in 0..2 {
                sum[c] += 0.5 * (table[usize::from(last[c] & bits)] + table[usize::from(last[c] | !bits)]);
            }
        }
        sum
    }
}

/// Two channels of the output, or the last one. They are mixed between the filters, so that the second one only runs for what is heard.
fn mix(wide: &[Vec<Frame>], sums: &[Sum], out: &mut [Frame]) {
    for (c, sum) in sums.iter().enumerate() {
        for (from, share) in sum {
            for (out, frame) in zip(&mut *out, &wide[from / 2]) {
                out[c] += share * frame[from % 2];
            }
        }
    }
}

fn threads() -> usize {
    // As OpenMP reads it: a list has a number for each level of threads within threads.
    let wanted = std::env::var("OMP_NUM_THREADS").ok().and_then(|list| list.split(',').next()?.trim().parse().ok()).filter(|n| *n > 0);
    wanted.unwrap_or_else(|| thread::available_parallelism().map_or(1, usize::from))
}
