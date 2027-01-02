//! What is heard beyond the ends of a file.
//!
//! Most files are cut out of a longer recording. With nothing beside the cut, all that the modulator still owed there
//! would be heard as a tick. So the file goes on as its own image, turned about the point where it begins or ends:
//! that follows the signal, and both debts cancel out. The point is read off a line through two averages. Where strong
//! treble bends the sound too much for a line, the image would do more harm than the tick, and is left out. The limits were
//! chosen on music, bass and treble cut at random places, for no kind to come out worse than without an image.

use crate::coefficients::BELL;
use crate::filter::{Filter, Frame};
use crate::source::{Pair, Side};

/// Averages that are taken, each half a length after the one before.
const MEANS: usize = 10;

/// Adds the image to frames that were looked up as if there was nothing beyond the end. The first of them looks at the bytes from
/// `first` on. `byte` tells the bytes of the file, which has `bytes` of them.
pub fn add(filter: &Filter, dsd_rate: u32, byte: impl Fn(i64) -> Pair, bytes: i64, side: Side, first: i64, wide: &mut [Frame]) {
    let (half, bell) = BELL.iter().find(|(half, _)| *half == dsd_rate as usize / 200_000).expect("a known rate"); // 40 microseconds
    let inwards = |at: i64| byte(if side == Side::After { bytes - 1 - at } else { at });
    let (mut means, mut sum) = ([[0.0; 2]; MEANS], 0.0);
    for (k, weight) in bell.iter().enumerate() {
        for (nth, mean) in means.iter_mut().enumerate() {
            let pair = inwards((nth * half + k) as i64);
            for c in 0..2 {
                mean[c] += weight * (f64::from(pair[c].count_ones()) - 4.0) / 4.0;
            }
        }
        sum += weight;
    }
    let (mut level, mut share) = ([0.0; 2], [0.0; 2]);
    for c in 0..2 {
        let bend = root_mean_square(means.array_windows().map(|[a, b, d]| (a[c] - 2.0 * b[c] + d[c]) / sum));
        let power = root_mean_square(means.iter().map(|mean| mean[c] / sum));
        // Of soft sounds the share that bends counts, down to the noise that is left in averages this short. Above
        // DSD512 there is so little of it that the first limit does not fall any further.
        let half = *half as f64;
        let limit = (0.08 / half.min(122.0).sqrt()).min((0.24 / half).max(0.3 * power));
        level[c] = (2.0 * means[0][c] - means[1][c]) / sum;
        share[c] = (2.0 - bend / limit).clamp(0.0, 1.0);
    }
    for (frame, first) in wide.iter_mut().zip((first..).step_by(filter.hop)) {
        let all = filter.tables.len() as i64;
        let beyond = match side {
            Side::Before => 0..all.min(-first),
            Side::After => (bytes - first).max(0)..all,
        };
        for j in beyond {
            let table = &filter.tables[j as usize];
            let pair = inwards(match side {
                Side::Before => -1 - (first + j),
                Side::After => first + j - bytes,
            });
            for c in 0..2 {
                let image = (2.0 * level[c]).mul_add(table[255], -table[usize::from(pair[c].reverse_bits())]);
                frame[c] = share[c].mul_add(image, frame[c]);
            }
        }
    }
}

/// The squares of all but the last two are rounded before they are added. That is how the C++ compiler translated the first version
/// of this program, and it keeps the output the same to the last bit.
fn root_mean_square(values: impl ExactSizeIterator<Item = f64>) -> f64 {
    let count = values.len();
    let add = |sum: f64, (nth, value): (usize, f64)| if nth + 2 < count { sum + value * value } else { value.mul_add(value, sum) };
    (values.enumerate().fold(0.0, add) / count as f64).sqrt()
}
