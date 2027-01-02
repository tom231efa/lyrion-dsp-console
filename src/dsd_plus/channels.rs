//! Which channel of a file is which, and what `--channels` and `--levels` make of them.

use std::f64::consts::FRAC_1_SQRT_2;
use std::iter::zip;

use crate::Result;

/// What FLAC and FFmpeg call a channel.
pub type Name = &'static str;

/// The channels in the order of FLAC, each with its number in the file.
pub type Layout = Vec<(Name, i64)>;

/// What a channel of the output is made of: which of the channels that are read, and how much of each. Without any it is silent.
pub type Sum = Vec<(usize, f64)>;

/// What the command line asks for.
pub struct Wanted<'a> {
    pub channels: &'a [u8],
    /// What the front, the centre, the surrounds and the LFE are multiplied by.
    pub levels: [f64; 4],
}

const ORDER: [Name; 6] = ["FL", "FR", "FC", "LFE", "BL", "BR"];

/// Left and right of the mix. Two loudspeakers play low notes in step, so that two halves of the LFE are as loud as all of it.
const MIX: [[(Name, f64); 4]; 2] = [
    [("FL", 1.0), ("FC", FRAC_1_SQRT_2), ("BL", FRAC_1_SQRT_2), ("LFE", 0.5)],
    [("FR", 1.0), ("FC", FRAC_1_SQRT_2), ("BR", FRAC_1_SQRT_2), ("LFE", 0.5)],
];

/// By the channel type of DSF. It only matters for four channels: the other types say no more than how many there are, or are wrong.
pub fn of_dsf(kind: u64, count: i64) -> Layout {
    lay_out(if (kind, count) == (5, 4) { &["FL", "FR", "FC", "LFE"] } else { usual(count) }, count, None)
}

/// By the names in DSDIFF, if they name every channel, each another one, and both of the front. If not, by how many there are.
pub fn of_dsdiff(names: &[[u8; 4]]) -> Layout {
    let find = |name| {
        let own: &[&[u8; 4]] = match name {
            "FL" => &[b"SLFT", b"MLFT"],
            "FR" => &[b"SRGT", b"MRGT"],
            "FC" => &[b"C   "],
            "LFE" => &[b"LFE "],
            "BL" => &[b"LS  "],
            "BR" => &[b"RS  "],
            _ => &[],
        };
        names.iter().rposition(|name| own.contains(&name)).map(|nth| nth as i64)
    };
    let front = find("FL").zip(find("FR"));
    let named: Layout = ORDER.iter().filter_map(|name| Some((*name, find(name)?))).collect();
    if front.is_some() && named.len() == names.len() { named } else { lay_out(usual(names.len() as i64), names.len() as i64, front) }
}

/// Nothing is made of more channels than those of 5.1.
fn usual(count: i64) -> &'static [Name] {
    match count {
        ..3 => &["FL", "FR"],
        3 => &["FL", "FR", "FC"],
        4 => &["FL", "FR", "BL", "BR"],
        5 => &["FL", "FR", "FC", "BL", "BR"],
        _ => &ORDER,
    }
}

/// The front, which is the first two channels if it is not known, and then the others as they come. A single channel is left and right.
fn lay_out(names: &[Name], count: i64, front: Option<(i64, i64)>) -> Layout {
    let (left, right) = front.unwrap_or((0, 1.min(count - 1)));
    let others = (0..count).filter(|nth| ![left, right].contains(nth));
    zip(names.iter().copied(), [left, right].into_iter().chain(others)).collect()
}

/// The channels to read, two at a time, and one sum for each channel of the output. The front as it is needs no sums, and has no level.
pub fn choose(wanted: &Wanted, layout: &Layout) -> Result<(Vec<[i64; 2]>, Option<Vec<Sum>>)> {
    if wanted.channels == b"front" {
        return Ok((vec![[layout[0].1, layout[1].1]], None));
    }
    let [front, centre, surround, lfe] = wanted.levels;
    let find = |sought: Name| layout.iter().find(|(name, _)| *name == sought).copied();
    let alone = |name: Name| vec![(name, 1.0)];
    let sums = match wanted.channels {
        b"mix" => MIX.map(Vec::from).to_vec(),
        b"all" => layout.iter().map(|(name, _)| alone(name)).collect(),
        names => {
            let name = |told: &[u8]| match told {
                b"SL" => Some("BL"), // the only surrounds go by either name
                b"SR" => Some("BR"),
                _ => ORDER.into_iter().find(|name| name.as_bytes() == told),
            };
            let two: Option<Vec<Name>> = names.split(|c| *c == b',').map(name).collect();
            two.filter(|two| two.len() == 2).ok_or("channels")?.into_iter().map(alone).collect()
        }
    };

    let (mut read, mut of_read) = (Layout::new(), Vec::new());
    for sum in sums {
        let mut parts = Sum::new();
        for (name, share) in sum {
            let level = match name {
                "FC" => centre,
                "BL" | "BR" => surround,
                "LFE" => lfe,
                _ => front,
            };
            let Some(channel) = find(name).filter(|_| level > 0.0) else { continue };
            let nth = read.iter().position(|known| *known == channel).unwrap_or(read.len());
            if nth == read.len() {
                read.push(channel);
            }
            parts.push((nth, share * level));
        }
        of_read.push(parts);
    }
    let pairs = read.chunks(2).map(|two| [two[0].1, two[two.len() - 1].1]).collect();
    Ok((pairs, Some(of_read)))
}
