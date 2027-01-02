//! The two filters. What they compute is fixed to the last bit by the order of the sums and by where a product is added without
//! being rounded first (`mul_add`), whatever number of frames is done at once.
//!
//! Above DSD512 the first filter takes two steps. In one, it would look up so many bytes for every frame, in tables larger than
//! the cache, that DSD2048 takes twice the time. Short tables lead down to the rate of DSD64, and its filter does the rest. That
//! is the same to within one step of 32 bits. Most decoders work that way at every rate, among them that of foobar2000, SoX and MPD.

use std::array::from_fn;
use std::iter::zip;

use crate::coefficients::{FIRST, SECOND};
use crate::source::Pair;

/// Left and right.
pub type Frame = [f64; 2];

#[derive(Clone, Copy, PartialEq)]
pub enum Shape {
    To30k,
    To50k,
}

/// Frames that are looked up together: so many sums take 12 KiB and eight tables 16, and both stay in the fastest cache.
pub const GROUP: usize = 192;

/// Exact SACD 0 dB -> -6.000000 dBFS gain (2 * 10^(-6/20)), for 32 bits.
const SCALE: f64 = 4_294_967_296.0 * 0.501_187_233_627_272_285;

/// On a line of the cache of their own.
#[derive(Clone, Copy)]
#[repr(align(64))]
struct Sums([Frame; 4]);

pub struct Filter {
    /// Bytes of a channel from one frame of the first filter to the next.
    pub step: usize,
    /// Bytes that a frame of it looks at on either side.
    pub reach: usize,
    /// What each value of a byte adds, for every byte that is looked up for one frame.
    pub tables: Vec<[f64; 256]>,
    /// Bytes from one frame that is looked up to the next: a `step`, or an eighth of it where the filter of DSD64 follows.
    pub hop: usize,
    pub then: Option<Taps>,
    pub second: Taps,
}

/// A symmetric filter for frames.
pub struct Taps {
    /// How many frames it moves on by for each that it makes.
    pub every: usize,
    /// Up to its middle; the rest is the mirror image.
    rise: Vec<f64>,
    middle: f64,
}

impl Filter {
    pub fn new(dsd_rate: u32, clock: u32, shape: Shape, low_bit_first: bool, every: i64) -> Filter {
        let ratio = dsd_rate / clock;
        let first = |ratio| FIRST.iter().find(|(of, by, _)| (*of, *by) == (clock, ratio)).expect("a known rate").2;
        let second = SECOND.iter().find(|(of, wide, _)| (*of, *wide) == (clock, shape == Shape::To50k)).expect("a known rate").2;
        let (tables, step) = (byte_tables(first(ratio), low_bit_first), ratio as usize / 8);
        let then = (ratio > 64).then(|| Taps::new(first(8), 8));
        let hop = step / then.as_ref().map_or(1, |then| then.every);
        let reach = tables.len() / 2 + then.as_ref().map_or(0, Taps::side) * hop;
        Filter { step, reach, tables, hop, then, second: Taps::new(second, every as usize) }
    }

    /// A group of frames that have all their bytes.
    pub fn look_up(&self, bytes: &[Pair], out: &mut [Frame]) {
        let mut sums = [Sums([[0.0; 2]; 4]); GROUP];
        let sums = &mut sums[..out.len()];
        for (j, tables) in self.tables.as_chunks::<8>().0.iter().enumerate() {
            for (Sums(sums), bytes) in zip(&mut *sums, bytes[8 * j..].windows(8).step_by(self.hop)) {
                // Each of the four sums visits its tables in ascending order.
                for (tables, bytes) in zip(tables.as_chunks::<4>().0, bytes.as_chunks::<4>().0) {
                    // Taking the eight bytes from one word is faster than reading each.
                    let word = u64::from_le_bytes(bytes.as_flattened().try_into().unwrap_or_default());
                    let add: [Frame; 4] = from_fn(|k| from_fn(|c| tables[k][usize::from((word >> (16 * k + 8 * c)) as u8)]));
                    for k in 0..4 {
                        for c in 0..2 {
                            sums[k][c] += add[k][c];
                        }
                    }
                }
            }
        }
        for (out, Sums(sums)) in zip(out, sums) {
            *out = total(sums);
        }
    }

    /// The second filter, for 32 bits. What it makes may still lie beyond the rails.
    pub fn second(&self, wide: &[Frame], out: &mut [Frame], whole: bool) {
        if whole {
            self.second.run(wide, out, |sample| (sample * SCALE).round());
        } else {
            self.second.run(wide, out, |sample| sample * SCALE);
        }
    }
}

impl Taps {
    fn new(middle_and_side: &[f64], every: usize) -> Taps {
        Taps { every, rise: middle_and_side[1..].iter().rev().copied().collect(), middle: middle_and_side[0] }
    }

    /// Half the length. A multiple of four.
    pub fn side(&self) -> usize {
        self.rise.len()
    }

    /// Makes frames in a row, the first from the start of `wide`.
    pub fn run(&self, wide: &[Frame], out: &mut [Frame], last: impl Fn(f64) -> f64) {
        let mut wide = (0..).step_by(self.every).map(|first| &wide[first..]);
        let (threes, rest) = out.as_chunks_mut::<3>();
        for three in threes {
            *three = self.shape(from_fn(|_| wide.next().unwrap_or_default()), &last);
        }
        for frame in rest {
            [*frame] = self.shape([wide.next().unwrap_or_default()], &last);
        }
    }

    fn shape<const N: usize>(&self, wide: [&[Frame]; N], last: impl Fn(f64) -> f64) -> [Frame; N] {
        let side = self.side();
        let rise = self.rise.as_chunks::<4>().0;
        let sides = wide.map(|wide| (wide[..side].as_chunks::<4>().0, wide[side + 1..][..side].as_chunks::<4>().0));
        let mut sums = [[[0.0; 2]; 4]; N];
        for (j, taps) in rise.iter().enumerate() {
            for (sums, (before, after)) in zip(&mut sums, sides) {
                let (before, after) = (&before[j], &after[rise.len() - 1 - j]);
                for k in 0..4 {
                    for c in 0..2 {
                        sums[k][c] = taps[k].mul_add(before[k][c] + after[3 - k][c], sums[k][c]);
                    }
                }
            }
        }
        from_fn(|n| {
            let sum = total(&sums[n]);
            from_fn(|c| last(self.middle.mul_add(wide[n][side][c], sum[c])))
        })
    }
}

pub fn total(sums: &[Frame; 4]) -> Frame {
    from_fn(|c| (sums[0][c] + sums[1][c]) + (sums[2][c] + sums[3][c]))
}

/// For every eight taps, from first to last, the sum of them for all values of a byte. A bit that is set counts as 1, others as -1.
fn byte_tables(middle_and_side: &[f64], low_bit_first: bool) -> Vec<[f64; 256]> {
    // All taps are whole multiples of this, so the sums are exact and are rounded once.
    const PARTS: f64 = (1_u128 << 120) as f64;
    let side = middle_and_side.len() - 1;
    let taps: Vec<i128> = (0..2 * side).map(|tap| (middle_and_side[tap.abs_diff(side)] * PARTS) as i128).collect();
    let table = |taps: &[i128; 8]| {
        let mut sums = [0_i128; 256];
        for (k, tap) in taps.iter().enumerate() {
            for v in 0..1 << k {
                (sums[v], sums[v + (1 << k)]) = (sums[v] - tap, sums[v] + tap);
            }
        }
        from_fn(|v| sums[if low_bit_first { v } else { usize::from((v as u8).reverse_bits()) }] as f64 / PARTS)
    };
    taps.as_chunks::<8>().0.iter().map(table).collect()
}
