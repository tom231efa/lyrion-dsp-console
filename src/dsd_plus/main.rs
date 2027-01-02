//! dsd-plus: converts DSD to PCM in 64 bits with linear-phase filters that keep the noise above the audio band out (277 dB or more).
//! - Stage 1: Kaiser filter (beta 38, in two steps 33) from byte tables of 256 entries, DSD64 to DSD2048 of either clock to 352.8 / 384 kHz
//!   (DSD1024 and DSD2048 in two steps, with the rate of DSD64 between them)
//! - Stage 2: symmetric Kaiser filter (beta 38) in one of two shapes:
//!   - dsd-30k: flat to 30 kHz, stopband from 50 kHz to half the DSD rate
//!   - dsd-50k: flat to 50 kHz, stopband from 85 kHz to half the DSD rate
//! - Reads DSF (1 to 6 channels) and uncompressed DSDIFF. SACD 0 dB becomes -6 dBFS. Starts and ends are exact to the sample.
//! - Writes the two front channels as whole numbers of 32 bits, or with `--channels` any others as floating point of 32 bits:
//!   `mix` is all of them in two, `all` is each of them in the order of FLAC, and two names (`FC,LFE`) are these two.
//!   `--levels 1,0.5,0.7079,0` multiplies the front, the centre, the surrounds and the LFE by these first. With
//!   `--channels front`, which is the same as without, nothing is multiplied
//!
//! Built by packaging/build.sh, or with
//! `rustc --edition 2024 -C opt-level=3 -C target-cpu=native -C codegen-units=1 -C panic=abort src/dsd_plus/main.rs -o dsd-plus`
//!
//! SPDX-License-Identifier: AGPL-3.0-only

#![no_main]

mod channels;
#[rustfmt::skip]
mod coefficients;
mod decoder;
mod filter;
mod image;
mod options;
mod output;
mod source;

use std::ffi::OsString;
use std::io::{Write, stderr};
use std::os::unix::ffi::OsStrExt;

use channels::Wanted;
use coefficients::FIRST;
use decoder::Plan;
use filter::{Filter, Shape};
use source::{Side, Source};

/// Every error ends the program with a line of its own.
type Result<T> = std::result::Result<T, &'static str>;

fn check(ok: bool, why: &'static str) -> Result<()> {
    if ok { Ok(()) } else { Err(why) }
}

fn divided_up(n: i64, by: i64) -> i64 {
    (n + by - 1) / by
}

/// In one piece, and never mind if nobody takes it.
fn say(line: String) {
    let _ = stderr().write_all((line + "\n").as_bytes());
}

fn run(args: &[OsString]) -> Result<()> {
    let [name, options @ ..] = args else {
        return Err(
            "dsd-plus FILE [--mode dsd-30k|dsd-50k] [--rate Hz] [--channels front|mix|all|NAME,NAME] [--levels F,C,S,LFE] [--start time] [--end time] [--prev FILE] [--next FILE]",
        );
    };
    // Which channels to read has to be known before a neighbour is.
    let given = |name: &str| options.chunks_exact(2).rfind(|option| option[0] == *name).map(|option| option[1].as_bytes());
    let wanted =
        Wanted { channels: given("--channels").unwrap_or(b"front"), levels: given("--levels").map_or(Ok([1.0; 4]), options::levels)? };
    let mut source = Source::open(name, &wanted)?;
    let clock = FIRST.iter().find(|(clock, ratio, _)| clock * ratio == source.rate).ok_or("DSD rate")?.0;

    let (mut rate, mut mode, mut start, mut end) = (i64::from(clock), &b"dsd-30k"[..], &b"0"[..], None);
    for option in options.chunks(2) {
        let [key, value] = option else { return Err("missing value") };
        check(!value.is_empty(), "empty option")?;
        match key.as_bytes() {
            b"--start" => start = value.as_bytes(),
            b"--end" => end = Some(value.as_bytes()),
            b"--mode" => mode = value.as_bytes(),
            b"--rate" => rate = options::whole(value.as_bytes())?,
            b"--channels" | b"--levels" => (),
            b"--prev" => source.adopt(value, &wanted, Side::Before),
            b"--next" => source.adopt(value, &wanted, Side::After),
            _ => return Err("unknown option"),
        }
    }
    let every = [1, 2].into_iter().find(|every| rate == i64::from(clock) / every).ok_or("PCM rate/family")?;
    let shape = match mode {
        b"dsd-30k" => Shape::To30k,
        b"dsd-50k" => Shape::To50k,
        _ => return Err("mode"),
    };
    let total = divided_up(source.bits, i64::from(source.rate) / rate);
    let first = options::frames(start, rate, total)?;
    let last = end.map_or(Ok(total), |end| options::frames(end, rate, total))?;
    check(first <= last, "reversed range")?;

    let filter = Filter::new(source.rate, clock, shape, source.low_bit_first, every);
    let clipped = Plan::new(&source, &filter, rate, total).decode(first, last)?;
    if clipped > 0 {
        say(format!("Clipped samples: {clipped}"));
    }
    Ok(())
}

/// The entry of C instead of Rust's own, which would change two things that the pipeline goes by: it ignores SIGPIPE, which has to
/// end this program when the reader is gone, and it opens /dev/null in the place of an output that was closed. The standard library
/// gets the arguments from glibc in any case.
// SAFETY: there is no other function of this name, and it has the type that C asks for. This is the only unsafe code here.
#[unsafe(no_mangle)]
extern "C" fn main(_count: i32, _values: *const *const u8) -> i32 {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    match run(&args) {
        Ok(()) => 0,
        Err(why) => {
            say(why.into());
            1
        }
    }
}
