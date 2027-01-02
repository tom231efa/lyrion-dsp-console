"""Lenient reading of numbers, time normalization, and RFC 9639 FLAC frame validation."""

from decimal import ROUND_DOWN, Decimal, InvalidOperation
import math

from . import constants


def safe_float(val, default: float, lo: float, hi: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        x = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(x):
        return default
    return max(lo, min(hi, x))


def safe_int(val, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        x = int(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, x))


def fmt_exact_float(x: float) -> str:
    """Shortest exact IEEE-754 double round-trip string so boundary thresholds survive CLI handoff."""
    return repr(float(x))


def normalize_time_seconds(raw: str) -> str:
    """
    Convert plain seconds, LMS cumulative MM:SS.fff (>60 min), or HH:MM:SS.fff into
    plain decimal seconds accepted universally by FFmpeg, sox-dsd, and dsd-plus.
    LMS gives up to 14 decimals after a pause or a seek and for CUE sheets; dsd-plus takes 12.
    """
    s = (raw or "").strip()
    if not s:
        return ""
    parts = s.split(":")
    if len(parts) > 3:
        return s
    try:
        total = Decimal(0)
        for p in parts[:-1]:
            if not p or not p.isdigit():
                return s
            total = total * 60 + Decimal(int(p))
        sec = Decimal(parts[-1])
        if not sec.is_finite() or sec < 0:
            return s
        total = total * 60 + sec if len(parts) > 1 else sec
        if total.as_tuple().exponent < -12:
            total = total.quantize(Decimal("1e-12"), rounding=ROUND_DOWN)
        out = format(total.normalize(), "f")
        if "." in out:
            out = out.rstrip("0").rstrip(".")
        return out or "0"
    except (InvalidOperation, ValueError, OverflowError):
        return s


def is_preemph_tag(key: str, val: str) -> bool:
    return key.strip().upper() in constants.PREEMPH_KEYS and val.strip().lower() in constants.PREEMPH_VALS


def _flac_crc8(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if (crc & 0x80) else ((crc << 1) & 0xFF)
    return crc


def _validate_flac_first_frame(f, file_size: int) -> bool:
    """
    Verify RFC 9639 first FLAC audio frame header + CRC-8 + minimum subframe/footer bytes.
    Rejects 44-byte truncated FLAC files and fake sync headers without forking flac.
    """
    pos = f.tell()
    rem = file_size - pos
    if rem < 10:
        return False
    buf = f.read(min(rem, 32))
    if len(buf) < 10:
        return False
    if buf[0] != 0xFF or (buf[1] & 0xFE) != 0xF8:
        return False
    bs_code = (buf[2] >> 4) & 0x0F
    sr_code = buf[2] & 0x0F
    ch_assign = (buf[3] >> 4) & 0x0F
    bps_code = (buf[3] >> 1) & 0x07
    reserved_zero = buf[3] & 0x01
    if bs_code == 0 or sr_code == 0x0F or ch_assign > 10 or bps_code == 3 or reserved_zero != 0:
        return False

    # Decode RFC 9639 canonical UTF-8-like coded frame/sample number starting at byte 4
    idx = 4
    b0 = buf[idx]
    if b0 < 0x80:
        n_utf8 = 1
        val = b0
    elif (b0 & 0xE0) == 0xC0:
        n_utf8 = 2
        val = b0 & 0x1F
    elif (b0 & 0xF0) == 0xE0:
        n_utf8 = 3
        val = b0 & 0x0F
    elif (b0 & 0xF8) == 0xF0:
        n_utf8 = 4
        val = b0 & 0x07
    elif (b0 & 0xFC) == 0xF8:
        n_utf8 = 5
        val = b0 & 0x03
    elif (b0 & 0xFE) == 0xFC:
        n_utf8 = 6
        val = b0 & 0x01
    elif b0 == 0xFE:
        n_utf8 = 7
        val = 0
    else:
        return False
    if idx + n_utf8 > len(buf):
        return False
    for k in range(1, n_utf8):
        bk = buf[idx + k]
        if (bk & 0xC0) != 0x80:
            return False
        val = (val << 6) | (bk & 0x3F)
    min_canon = (0, 0, 0x80, 0x800, 0x10000, 0x200000, 0x4000000, 0x80000000)
    if val < min_canon[n_utf8]:
        return False
    idx += n_utf8

    # Optional uncommon block size bytes
    if bs_code == 6:
        idx += 1
    elif bs_code == 7:
        idx += 2

    # Optional uncommon sample rate bytes
    if sr_code == 12:
        idx += 1
    elif sr_code in (13, 14):
        idx += 2

    # Header CRC-8 at buf[idx], valid first subframe header byte at buf[idx+1], plus >=2-byte CRC-16 footer
    if idx + 2 > len(buf) or (pos + idx + 1 + 3) > file_size:
        return False
    if _flac_crc8(buf[:idx]) != buf[idx]:
        return False
    sub_hdr = buf[idx + 1]
    if (sub_hdr & 0x80) != 0:
        return False
    sub_type = (sub_hdr >> 1) & 0x3F
    if (2 <= sub_type <= 7) or (13 <= sub_type <= 31):
        return False
    return True
