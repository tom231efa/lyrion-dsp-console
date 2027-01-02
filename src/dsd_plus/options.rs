//! Numbers and times of the command line.

use crate::{Result, check};

/// Digits and nothing else.
pub fn whole(text: &[u8]) -> Result<i64> {
    check(!text.is_empty(), "number")?;
    text.iter().try_fold(0_i64, |n, c| n.checked_mul(10)?.checked_add(i64::from(char::from(*c).to_digit(10)?))).ok_or("number")
}

/// Four factors, such as "1,0.5,0.7079,0".
pub fn levels(text: &[u8]) -> Result<[f64; 4]> {
    let factor = |part: &[u8]| std::str::from_utf8(part).ok()?.parse().ok().filter(|v: &f64| v.is_finite() && *v >= 0.0);
    let all: Option<Vec<f64>> = text.split(|c| *c == b',').map(factor).collect();
    all.and_then(|all| all.try_into().ok()).ok_or("levels")
}

/// The frame at a time in seconds ("83.45") or as LMS writes it ("1:23.45", "1:02:03.5"), rounded up, and at most `limit`.
pub fn frames(time: &[u8], rate: i64, limit: i64) -> Result<i64> {
    let parts: Vec<&[u8]> = time.split(|c| *c == b':').collect();
    check(parts.len() <= 3, "time format")?;
    let (last, larger) = parts.split_last().ok_or("time format")?;
    // Three numbers of 64 bits and the rate stay far below 128 bits.
    let mut seconds = 0;
    for part in larger {
        seconds = (seconds + i128::from(whole(part)?)) * 60;
    }
    let point = last.iter().position(|c| *c == b'.');
    if point != Some(0) {
        seconds += i128::from(whole(&last[..point.unwrap_or(last.len())])?);
    }
    let (mut part, mut unit) = (0, 1);
    if let Some(point) = point {
        let digits = &last[point + 1..];
        check(digits.len() <= 12 && last.len() > 1, "seconds")?;
        if !digits.is_empty() {
            part = i128::from(whole(digits)?);
        }
        unit = 10_i128.pow(digits.len() as u32);
    }
    let rate = i128::from(rate);
    Ok((seconds * rate + (part * rate + unit - 1) / unit).min(i128::from(limit)) as i64)
}
