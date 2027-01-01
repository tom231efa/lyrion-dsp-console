"""Strict parameter validation, time normalization, and RFC 9639 FLAC frame validation."""

from decimal import ROUND_DOWN, Decimal, InvalidOperation
import math

from . import constants
from .filter_styles import is_style
from .route_context import is_safe_brir_basename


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


def strict_float(st: dict, key: str, default: float, lo: float, hi: float, label: str) -> float:
    if key not in st:
        return default
    val = st[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{label}.{key} must be a finite number, got {val!r}")
    try:
        x = float(val)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label}.{key} numeric overflow or invalid: {val!r}") from exc
    if not math.isfinite(x) or x < lo or x > hi:
        raise ValueError(f"{label}.{key} out of range [{lo}, {hi}]: {val!r}")
    return x


def strict_int_choice(st: dict, key: str, default: int, allowed: tuple[int, ...], label: str) -> int:
    if key not in st:
        return default
    val = st[key]
    if isinstance(val, bool) or not isinstance(val, int) or val not in allowed:
        raise ValueError(f"{label}.{key} must be one of {allowed}, got {val!r}")
    return val


def strict_int_range(st: dict, key: str, default: int, lo: int, hi: int, label: str) -> int:
    if key not in st:
        return default
    val = st[key]
    if isinstance(val, bool) or not isinstance(val, int) or val < lo or val > hi:
        raise ValueError(f"{label}.{key} must be an integer in [{lo}, {hi}], got {val!r}")
    return val


def strict_bool(st: dict, key: str, default: bool, label: str) -> bool:
    if key not in st:
        return default
    val = st[key]
    if not isinstance(val, bool):
        raise ValueError(f"{label}.{key} must be a boolean, got {val!r}")
    return val


def strict_enum(st: dict, key: str, default: str, allowed: tuple[str, ...], label: str) -> str:
    if key not in st:
        return default
    val = st[key]
    if not isinstance(val, str) or val not in allowed:
        raise ValueError(f"{label}.{key} must be one of {allowed}, got {val!r}")
    return val


def upsampler_window(st: dict) -> str:
    """One of the built-in filter styles, or the name of one that is a file, there or not."""
    window = st.get("window")
    return window if is_style(window) else strict_enum(st, "window", "wta", constants.VALID_WINDOWS, "wta_upsampler")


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


def check_allowed_keys(st_obj: dict, allowed: set[str], label: str) -> None:
    extra = [k for k in st_obj.keys() if k not in allowed]
    if extra:
        raise ValueError(f"{label} contains unknown fields: {', '.join(extra)}")

def validate_builtin_params(eng_name: str, st_obj: dict, cat_item: dict) -> None:
    if eng_name == "builtin_upsampler":
        check_allowed_keys(
            st_obj,
            {"enabled", "mode", "taps", "window", "shaper", "beta", "dsd_modulator"},
            "wta_upsampler",
        )
        strict_enum(st_obj, "mode", "pcm192", constants.VALID_UP_MODES, "wta_upsampler")
        strict_int_range(st_obj, "taps", 4194304, 26368, 33554432, "wta_upsampler")
        upsampler_window(st_obj)
        strict_enum(st_obj, "shaper", "auto", constants.VALID_SHAPERS, "wta_upsampler")
        strict_float(st_obj, "beta", 22.0, 0.0, 40.0, "wta_upsampler")
        strict_enum(st_obj, "dsd_modulator", "clans-7", constants.VALID_DSD_MODULATORS, "wta_upsampler")
    elif eng_name == "builtin_voicing":
        check_allowed_keys(st_obj, {"enabled", "voicing"}, "chord_voicing")
        strict_enum(st_obj, "voicing", "wta-warm-iir", constants.VALID_VOICINGS, "chord_voicing")
    elif eng_name == "builtin_dsd_plus":
        check_allowed_keys(st_obj, {"enabled", "mode"}, "dsd_plus")
        strict_enum(st_obj, "mode", "dsd-30k", constants.VALID_DSD_MODES, "dsd_plus")
    elif eng_name == "builtin_peq":
        check_allowed_keys(st_obj, {"enabled", "mode"}, "peq")
        pm_def = str((cat_item.get("options") or {}).get("default", "minimum") or "minimum")
        strict_enum(st_obj, "mode", pm_def, constants.VALID_PEQ_MODES, "peq")
    elif eng_name in ("builtin_fir", "builtin_phase", "builtin_declip"):
        check_allowed_keys(st_obj, {"enabled"}, str(cat_item.get("id") or eng_name))
    elif eng_name == "builtin_crossfeed":
        check_allowed_keys(st_obj, {"enabled", "level"}, "crossfeed")
        cf_def = str((cat_item.get("options") or {}).get("default", "low") or "low")
        strict_enum(st_obj, "level", cf_def, constants.VALID_CROSSFEED, "crossfeed")
    elif eng_name == "builtin_mojo2_eq":
        check_allowed_keys(st_obj, {"enabled", "g20", "g125", "g3k", "g20k", "fit"}, "mojo2_uhd_dsp")
        for bk in ("g20", "g125", "g3k", "g20k"):
            strict_int_range(st_obj, bk, 0, -9, 9, "mojo2_uhd_dsp")
        strict_int_choice(st_obj, "fit", 2, (0, 1, 2), "mojo2_uhd_dsp")
    elif eng_name == "builtin_quartet_eq":
        check_allowed_keys(st_obj, {"enabled", "gains", "strict", "hf", "lf"}, "quartet_eq")
        strict_bool(st_obj, "strict", False, "quartet_eq")
        strict_enum(st_obj, "hf", "off", constants.VALID_QUARTET_HF, "quartet_eq")
        strict_enum(st_obj, "lf", "off", constants.VALID_QUARTET_LF, "quartet_eq")
        if "gains" in st_obj:
            raw_g = st_obj["gains"]
            if not isinstance(raw_g, list) or len(raw_g) != 10:
                raise ValueError(f"quartet_eq.gains must be an array of 10 numbers, got {raw_g!r}")
            for idx, gv in enumerate(raw_g):
                if isinstance(gv, bool) or not isinstance(gv, (int, float)):
                    raise ValueError(f"quartet_eq.gains[{idx}] must be a finite number, got {gv!r}")
                try:
                    fx_g = float(gv)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"quartet_eq.gains[{idx}] overflow/invalid: {gv!r}") from exc
                if not math.isfinite(fx_g) or fx_g < -18.0 or fx_g > 18.0:
                    raise ValueError(f"quartet_eq.gains[{idx}] out of range [-18, 18]: {gv!r}")
    elif eng_name == "builtin_rme_loudness":
        check_allowed_keys(st_obj, {"enabled", "style", "source", "bass_db", "treble_db", "ref_db", "manual_vol_db"}, "rme_loudness")
        strict_enum(st_obj, "style", "rme", constants.VALID_RME_STYLES, "rme_loudness")
        strict_float(st_obj, "bass_db", 7.0, 0.0, 10.0, "rme_loudness")
        strict_float(st_obj, "treble_db", 7.0, 0.0, 10.0, "rme_loudness")
        strict_float(st_obj, "ref_db", -30.0, -90.0, -20.0, "rme_loudness")
        strict_float(st_obj, "manual_vol_db", -25.0, -120.0, 0.0, "rme_loudness")
        strict_enum(st_obj, "source", "auto", ("auto", "manual"), "rme_loudness")
    elif eng_name == "builtin_linkwitz":
        check_allowed_keys(st_obj, {"enabled", "f0", "q0", "fp", "qp"}, "linkwitz_transform")
        strict_float(st_obj, "f0", 80.0, 10.0, 500.0, "linkwitz_transform")
        strict_float(st_obj, "q0", 0.707, 0.2, 5.0, "linkwitz_transform")
        strict_float(st_obj, "fp", 40.0, 10.0, 500.0, "linkwitz_transform")
        strict_float(st_obj, "qp", 0.707, 0.2, 5.0, "linkwitz_transform")
    elif eng_name == "builtin_tape":
        check_allowed_keys(st_obj, {"enabled", "drive", "sat", "width", "mix", "asym", "speed"}, "analog_tape")
        strict_float(st_obj, "drive", 0.5, 0.0, 1.0, "analog_tape")
        strict_float(st_obj, "sat", 0.8, 0.0, 1.0, "analog_tape")
        strict_float(st_obj, "width", 0.17, 0.0, 0.96, "analog_tape")
        strict_float(st_obj, "mix", 0.25, 0.0, 1.0, "analog_tape")
        strict_float(st_obj, "asym", 0.03, -0.15, 0.15, "analog_tape")
        strict_int_choice(st_obj, "speed", 15, (0, 15, 30), "analog_tape")
    elif eng_name == "builtin_tube_300b":
        check_allowed_keys(st_obj, {"enabled", "drive", "mix"}, "tube_300b")
        strict_float(st_obj, "drive", 0.35, 0.0, 1.0, "tube_300b")
        strict_float(st_obj, "mix", 0.50, 0.0, 1.0, "tube_300b")
    elif eng_name == "builtin_pass_h2":
        check_allowed_keys(st_obj, {"enabled", "level_pct", "polarity"}, "pass_h2")
        strict_float(st_obj, "level_pct", 0.5, 0.0, 5.0, "pass_h2")
        strict_enum(st_obj, "polarity", "neg", ("pos", "neg"), "pass_h2")
    elif eng_name == "builtin_pultec":
        check_allowed_keys(
            st_obj,
            {"enabled", "lf_freq", "lf_boost", "lf_atten", "hf_freq", "hf_boost", "hf_bw", "hf_atten_freq", "hf_atten"},
            "pultec_eqp1a",
        )
        strict_int_choice(st_obj, "lf_freq", 60, (20, 30, 60, 100), "pultec_eqp1a")
        strict_float(st_obj, "lf_boost", 0.0, 0.0, 10.0, "pultec_eqp1a")
        strict_float(st_obj, "lf_atten", 0.0, 0.0, 10.0, "pultec_eqp1a")
        strict_int_choice(st_obj, "hf_freq", 10000, (3000, 4000, 5000, 8000, 10000, 12000, 16000), "pultec_eqp1a")
        strict_float(st_obj, "hf_boost", 0.0, 0.0, 10.0, "pultec_eqp1a")
        strict_float(st_obj, "hf_bw", 5.0, 0.0, 10.0, "pultec_eqp1a")
        strict_int_choice(st_obj, "hf_atten_freq", 10000, (5000, 10000, 20000), "pultec_eqp1a")
        strict_float(st_obj, "hf_atten", 0.0, 0.0, 10.0, "pultec_eqp1a")
    elif eng_name == "builtin_neve_1073":
        check_allowed_keys(st_obj, {"enabled", "drive", "mix"}, "neve_1073")
        strict_float(st_obj, "drive", 0.45, 0.0, 1.0, "neve_1073")
        strict_float(st_obj, "mix", 0.65, 0.0, 1.0, "neve_1073")
    elif eng_name == "builtin_otl_hd820":
        check_allowed_keys(st_obj, {"enabled", "r_out", "load", "load_ohms", "peak_ohms", "peak_hz"}, "otl_hd820")
        strict_float(st_obj, "r_out", 43.0, 0.0, 120.0, "otl_hd820")
        strict_enum(st_obj, "load", "hd820", constants.VALID_OTL_LOADS, "otl_hd820")
        strict_float(st_obj, "load_ohms", 300.0, 16.0, 1000.0, "otl_hd820")
        strict_float(st_obj, "peak_ohms", 480.0, 16.0, 2000.0, "otl_hd820")
        strict_float(st_obj, "peak_hz", 100.0, 20.0, 300.0, "otl_hd820")
    elif eng_name == "builtin_r2r_dac":
        check_allowed_keys(
            st_obj,
            {"enabled", "model", "mode", "mix", "tolerance", "output_stage"},
            "r2r_dac",
        )
        strict_enum(st_obj, "model", "tda1541a", constants.VALID_R2R_MODELS, "r2r_dac")
        strict_enum(st_obj, "mode", "nos", constants.VALID_R2R_MODES, "r2r_dac")
        strict_float(st_obj, "mix", 1.0, 0.0, 1.0, "r2r_dac")
        strict_float(st_obj, "tolerance", 0.5, 0.0, 1.0, "r2r_dac")
        strict_float(st_obj, "output_stage", 0.5, 0.0, 1.0, "r2r_dac")
    elif eng_name == "builtin_turntable_vinyl":
        check_allowed_keys(
            st_obj,
            {"enabled", "model", "mix", "groove", "crosstalk", "subsonic", "defects", "wow"},
            "turntable_vinyl",
        )
        strict_enum(st_obj, "model", "lp12_mc", constants.VALID_TURNTABLE_MODELS, "turntable_vinyl")
        strict_float(st_obj, "mix", 0.70, 0.0, 1.0, "turntable_vinyl")
        strict_float(st_obj, "groove", 0.35, 0.0, 1.0, "turntable_vinyl")
        strict_float(st_obj, "crosstalk", 0.75, 0.0, 1.0, "turntable_vinyl")
        strict_int_choice(st_obj, "subsonic", 0, (0, 1), "turntable_vinyl")
        strict_float(st_obj, "defects", 0.0, 0.0, 1.0, "turntable_vinyl")
        strict_float(st_obj, "wow", 0.0, 0.0, 1.0, "turntable_vinyl")
    elif eng_name == "builtin_shellac_78":
        check_allowed_keys(st_obj, {"enabled", "model", "needle", "level_db", "noise", "crackle", "wow"}, "shellac_78")
        strict_enum(st_obj, "model", "orthophonic_1926", constants.VALID_SHELLAC_MODELS, "shellac_78")
        strict_enum(st_obj, "needle", "medium", constants.VALID_SHELLAC_NEEDLES, "shellac_78")
        strict_float(st_obj, "level_db", 0.0, -6.0, 6.0, "shellac_78")
        for key in ("noise", "crackle", "wow"):
            strict_float(st_obj, key, 1.0, 0.0, 2.0, "shellac_78")
    elif eng_name == "builtin_deemph":
        check_allowed_keys(st_obj, {"enabled", "mode"}, "deemphasis")
        strict_enum(st_obj, "mode", "auto_min", constants.VALID_DEEMPH, "deemphasis")
    elif eng_name == "builtin_brir":
        check_allowed_keys(st_obj, {"enabled", "room", "head", "wav_file", "mix", "ambience", "angle_deg"}, "brir")
        room = strict_enum(st_obj, "room", "reference_room", constants.VALID_BRIR_ROOMS, "brir")
        strict_enum(st_obj, "head", "ku100", constants.VALID_BRIR_HEADS, "brir")
        wav_val = st_obj.get("wav_file", "")
        if not isinstance(wav_val, str):
            raise ValueError(f"brir.wav_file must be a string, got {wav_val!r}")
        if wav_val and not is_safe_brir_basename(wav_val):
            raise ValueError(f"brir.wav_file must be a safe .wav basename, got {wav_val!r}")
        mix = strict_float(st_obj, "mix", 1.0, 0.0, 1.0, "brir")
        strict_float(st_obj, "ambience", 1.0, 0.0, 1.0, "brir")
        strict_float(st_obj, "angle_deg", 30.0, 15.0, 45.0, "brir")
        if st_obj.get("enabled") is True and mix > 0.0 and room == "custom" and not wav_val:
            raise ValueError("brir custom room requires non-empty wav_file when active")
    elif eng_name == "builtin_loudness_match":
        check_allowed_keys(
            st_obj,
            {"enabled", "dsp_auto_gain", "track_mode", "target_lufs", "prevent_clipping"},
            "loudness_match",
        )
        strict_bool(st_obj, "dsp_auto_gain", True, "loudness_match")
        strict_enum(st_obj, "track_mode", "off", constants.VALID_LOUDNESS_MODES, "loudness_match")
        strict_float(st_obj, "target_lufs", -18.0, -23.0, -14.0, "loudness_match")
        strict_bool(st_obj, "prevent_clipping", True, "loudness_match")

