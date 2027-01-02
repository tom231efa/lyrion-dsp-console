"""Strict display-only sanitization, track identity, and schema helpers for /api/live."""

import hashlib
import math
import re

from hifi_lufs.method import MIXED
from hifi_pipeline.effect_rules import is_name

_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_MAC12_RE = re.compile(r"\A[0-9a-f]{12}\Z")
_SAFE_STR_RE = re.compile(r"\A[A-Za-z0-9._:@\-]{0,64}\Z")
_SAFE_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_SAFE_FMT_RE = re.compile(r"\A[a-z0-9_]{1,16}\Z")
_RE_PCM_AR_TAG = re.compile(r"\Apcm_v2_ar([1-9][0-9]{3,5})\Z", re.ASCII)
_RE_DSD_PLUS_TAG = re.compile(r"\Adsd_plus_v2_(dsd-30k|dsd-50k)_([1-9][0-9]{4,5})\Z", re.ASCII)
_RE_DSD_DEC_TAG = re.compile(r"\Adsd_(?:sox|ffmpeg)_v2_([1-9][0-9]{3,5})\Z", re.ASCII)
_VALID_MISS_REASONS = {
    "cue_slice",
    "stat_error",
    "db_missing",
    "budget_exceeded",
    "track_miss",
    "track_unavailable",
    "album_incomplete",
    "album_rate_strategy_mixed",
    "album_mixed_family_capped",
    "album_schema_upgrade_needed",
    "declip_unmeasured",
    "db_error",
    "db_locked",
}
_VALID_DB_ERROR_SUBTYPES = {
    "Error",
    "DatabaseError",
    "OperationalError",
    "IntegrityError",
    "InterfaceError",
    "InternalError",
    "DataError",
    "ProgrammingError",
    "NotSupportedError",
}
_ALBUM_ONLY_MISS_REASONS = {
    "album_incomplete",
    "album_rate_strategy_mixed",
    "album_mixed_family_capped",
    "album_schema_upgrade_needed",
}

_VALID_OUT_FMTS = {"flc", "wav", "pcm", "dsf", "dff", "mp3"}
_VALID_HYPER_OUT_FMTS = {"flc", "wav", "pcm", "dsf", "mp3"}
_CUSTOM_BRIR_DSF_SWITCH_RATES = {44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000}
_VALID_IN_FMTS = {
    "flc", "wav", "aif", "alc", "alcx", "wvp", "dsf", "dff",
    "pcm", "mp3", "m4a", "aac", "ogg", "opus",
}
# Effects that only the pipeline tells of, as in hifi_pipeline/route_plan.py.
_VALID_UNREPORTED_EFFECTS = {"dsd_plus", "external", "camilladsp", "deemphasis", "quartet_eq", "mojo2_uhd_dsp", "headphone_target", "phase_invert"}

_VALID_SIDECAR_KINDS = {
    "hyper",
    "pipe_copy_dsf",
    "pipe_copy_flac",
    "slice_dsf",
    "transcode_external",
    "starting",
    "error",
}
_VALID_NATIVE_KINDS = {
    "native_dsf",
    "native_dff",
    "native_flac",
    "native_wav",
    "native_aif",
    "native_alc",
    "native_wvp",
    "native_other",
}

_TEL_BOOL_KEYS = (
    "brir_active",
    "field_active",
    "loudness_match_active",
    "loudness_dsp_auto_gain",
    "loudness_clip_capped",
    "loudness_dsp_limited",
    "r2r_active",
    "turntable_active",
    "shellac_active",
    "linkwitz_active",
    "rme_loudness_active",
    "tape_active",
    "neve_1073_active",
    "pultec_active",
    "tube_300b_active",
    "pass_h2_active",
    "otl_hd820_active",
    "analog_two_stage",
    "room_conv_active",
    "p0_bit_exact",
)
_TEL_INT_KEYS = (
    "in_rate",
    "out_rate",
    "ratio",
    "actual_taps",
    "requested_taps",
    "out_bits",
    "analog_rate",
    "peq_bands",
    "brir_channels",
    "brir_taps",
    "brir_delay_frames",
    "brir_tail_frames",
    "brir_partition",
    "brir_recoveries",
    "otl_hd820_os",
    "otl_hd820_delay_frames",
    "field_delay_input_frames",
    "field_recoveries",
    "proof_active_frames",
    "proof_delay_frames",
    "limiter_active_frames",
    "clipped_samples",
    "pcm_clipped_samples",
    "shaper_overloads",
    "dsd_rate",
    "dsd_damped",
    "nonfinite_recoveries",
    "tel_seq",
)
_TEL_NUM_KEYS = (
    "brir_mix",
    "brir_ambience",
    "brir_angle_deg",
    "brir_norm_db",
    "brir_ic_1khz",
    "field_peak_db",
    "otl_hd820_h2_pct_fs",
    "loudness_target_lufs",
    "loudness_basis_lufs",
    "loudness_basis_tp_dbtp",
    "loudness_track_lufs",
    "loudness_track_tp_dbtp",
    "loudness_track_gain_db",
    "loudness_dsp_gain_db",
    "loudness_total_gain_db",
    "loudness_residual_db",
    "proof_peak_reduction_db",
    "limiter_peak_reduction_db",
    "shellac_makeup_db",
    "base_headroom_db",
    "headroom_db",
    "peak_dbfs",
    "processed_seconds",
    "realtime_factor",
    "steady_realtime_factor",
    "dsp_realtime_factor",
    "first_output_ms",
    "filter_init_ms",
)
_TEL_NUM_BOUNDS: dict[str, tuple[float, float]] = {
    "brir_mix": (0.0, 1.0),
    "brir_ambience": (0.0, 1.0),
    "brir_angle_deg": (15.0, 45.0),
    "brir_norm_db": (-30.0, 30.0),
    "brir_ic_1khz": (-1.01, 1.01),
    "field_peak_db": (0.0, 60.0),
    "otl_hd820_h2_pct_fs": (0.0, 6.5),  # 6.02 with a load of 16 ohm at 120 ohm
    "loudness_target_lufs": (-23.0, -14.0),
    "loudness_basis_lufs": (-70.0, 12.0),
    "loudness_basis_tp_dbtp": (-160.0, 12.0),
    "loudness_track_lufs": (-70.0, 12.0),
    "loudness_track_tp_dbtp": (-160.0, 12.0),
    "loudness_album_lufs": (-70.0, 12.0),
    "loudness_album_tp_dbtp": (-160.0, 12.0),
    "loudness_track_gain_db": (-18.0, 12.0),
    "loudness_dsp_gain_db": (-12.0, 12.0),
    "loudness_total_gain_db": (-30.0, 24.0),
    "loudness_residual_db": (-120.0, 120.0),
    "proof_peak_reduction_db": (0.0, 60.0),
    "limiter_peak_reduction_db": (0.0, 60.0),
    "shellac_makeup_db": (0.0, 60.0),
    "base_headroom_db": (-24.0, 0.0),
    "headroom_db": (-120.0, 0.0),
    "peak_dbfs": (-240.0, 24.0),
    "processed_seconds": (0.0, 1e9),
    "realtime_factor": (0.0, 1e9),
    "steady_realtime_factor": (0.0, 1e9),
    "dsp_realtime_factor": (0.0, 1e9),
    "first_output_ms": (0.0, 1e9),
    "filter_init_ms": (0.0, 1e9),
}
_TEL_STR_KEYS = (
    "window",
    "voicing",
    "crossfeed",
    "shaper",
    "modulator",
    "brir_room",
    "brir_head",
    "brir_wav",
    "loudness_track_mode",
    "r2r_model",
    "r2r_mode",
    "turntable_model",
    "shellac_model",
    "preset_id",
    "client_mac",
    "tel_state",
)


def _mac12(raw: str) -> str:
    s = (raw or "").strip().lower()
    if re.fullmatch(r"([0-9a-f]{2}[:\-]){5}[0-9a-f]{2}", s):
        return s.replace(":", "").replace("-", "")
    if _MAC12_RE.fullmatch(s):
        return s
    return ""


def stream_owner(mac: str, live_route: dict) -> str:
    """The twelve digits in the names of the files of a stream: of the player that it was begun for, which may have left it since."""
    return _mac12(str(live_route.get("client") or "")) or _mac12(mac)


def _safe_num(val) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _safe_strict_int(val) -> int | None:
    """Parse strict JSON integer (rejects bools, strings, non-integers, and extreme-size values)."""
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if (-10**18 <= val <= 10**18) else None
    if isinstance(val, float) and math.isfinite(val) and val.is_integer():
        try:
            iv = int(val)
            return iv if (-10**18 <= iv <= 10**18) else None
        except (ValueError, OverflowError):
            return None
    return None


def _safe_int(val) -> int | None:
    iv = _safe_strict_int(val)
    if iv is not None:
        return iv
    if isinstance(val, str):
        s = val.strip()
        if len(s) <= 20 and s.lstrip("-").isdigit():
            try:
                v = int(s)
                return v if (-10**18 <= v <= 10**18) else None
            except ValueError:
                return None
    return None


def _safe_nonneg_int(val, default: int | None = 0) -> int | None:
    if val is None:
        return default
    iv = _safe_int(val)
    if iv is None or iv < 0:
        return None
    return iv


def _sanitize_str(val: object, max_len: int = 64) -> str | None:
    if val is None or not isinstance(val, str):
        return None
    if len(val) > max_len or "/" in val or "\\" in val or "\x00" in val:
        return None
    if not _SAFE_STR_RE.fullmatch(val):
        return None
    return val


def _sanitize_fmt(val: object, allowed: set[str] | None = None) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.lower()
    if not _SAFE_FMT_RE.fullmatch(s):
        return None
    if allowed is not None and s not in allowed:
        return None
    return s


def _surround_of(sidecar: dict) -> dict:
    """How many channels the file has and how they are played, for more than two."""
    channels, way, sent = (sidecar.get(key) for key in ("source_channels", "surround", "channels"))
    if type(channels) is not int or not 3 <= channels <= 64:
        return {}
    if way == "discrete" and type(sent) is int and sent in (6, 8):
        return {"source_channels": channels, "surround": way, "channels": sent}
    return {"source_channels": channels, "surround": way} if way in ("mix", "room") else {}


def _is_valid_lufs_method_tag(val: object) -> bool:
    """Exact parity with scripts/hifi_lufs/measure.py:is_valid_method_tag."""
    if not isinstance(val, str) or not val or len(val) > 64 or not val.isascii():
        return False
    val = val.removesuffix(MIXED)
    if val == "pcm_v2_native":
        return True
    m_ar = _RE_PCM_AR_TAG.fullmatch(val)
    if m_ar:
        r = int(m_ar.group(1))
        return 8000 <= r <= 768000
    m_dp = _RE_DSD_PLUS_TAG.fullmatch(val)
    if m_dp:
        return int(m_dp.group(2)) in (176400, 192000, 352800, 384000)
    m_dd = _RE_DSD_DEC_TAG.fullmatch(val)
    if m_dd:
        r = int(m_dd.group(1))
        return 8000 <= r <= 384000
    return False


def _method_tag_rate(val: str) -> int | None:
    """Extract embedded target sample rate from a validated LUFS method tag (None for pcm_v2_native)."""
    if val == "pcm_v2_native":
        return None
    m_ar = _RE_PCM_AR_TAG.fullmatch(val)
    if m_ar:
        return int(m_ar.group(1))
    m_dp = _RE_DSD_PLUS_TAG.fullmatch(val)
    if m_dp:
        return int(m_dp.group(2))
    m_dd = _RE_DSD_DEC_TAG.fullmatch(val)
    if m_dd:
        return int(m_dd.group(1))
    return None


def _is_valid_miss_reason(reason: str) -> bool:
    """Accept canonical miss reasons including store.py's db_error:{SqliteExcType}."""
    if reason in _VALID_MISS_REASONS:
        return True
    if reason.startswith("db_error:"):
        return reason[9:] in _VALID_DB_ERROR_SUBTYPES
    return False


def _validate_and_sanitize_telemetry(tel: dict, sidecar: dict) -> tuple[dict | None, str]:
    """Strictly validate & whitelist telemetry BEFORE seq commit: rejects malformed values cleanly."""
    out: dict = {}
    for k in _TEL_BOOL_KEYS:
        if k in tel:
            if not isinstance(tel[k], bool):
                return None, "telemetry_invalid_bool"
            out[k] = tel[k]
    for k in _TEL_INT_KEYS:
        if k in tel and tel[k] is not None:
            v = _safe_strict_int(tel[k])
            if v is None or v < 0:
                return None, "telemetry_invalid_int"
            out[k] = v
    for k in _TEL_NUM_KEYS:
        if k in tel:
            if tel[k] is None:
                out[k] = None
            else:
                fv = _safe_num(tel[k])
                if fv is None:
                    return None, "telemetry_invalid_number"
                bounds = _TEL_NUM_BOUNDS.get(k)
                if bounds is not None and (fv < bounds[0] or fv > bounds[1]):
                    return None, "telemetry_out_of_range"
                if k.endswith("_lufs") and k != "loudness_target_lufs" and not (fv > -70.0):
                    return None, "telemetry_out_of_range"
                out[k] = fv
    for k in _TEL_STR_KEYS:
        if k in tel:
            v = tel[k]
            if k == "brir_wav":
                if v is None or v == "":
                    out[k] = v
                elif is_name("room", v):
                    out[k] = v
                else:
                    return None, "telemetry_invalid_wav"
            else:
                if v is None:
                    out[k] = None
                else:
                    sv = _sanitize_str(v, 64)
                    if sv is None:
                        return None, "telemetry_invalid_str"
                    out[k] = sv

    # Require canonical loudness & headroom metadata fields on every hyper sidecar
    raw_lcache = sidecar.get("loudness_cache")
    if raw_lcache is None:
        return None, "sidecar_invalid_str"
    lcache = _sanitize_str(raw_lcache, 32)
    if lcache not in ("off", "hit", "miss", "unavailable"):
        return None, "sidecar_invalid_str"
    out["loudness_cache"] = lcache
    sc_in_fmt = _sanitize_fmt(sidecar.get("in_fmt"), _VALID_IN_FMTS)
    if "loudness_method" not in sidecar:
        return None, "sidecar_invalid_str"
    raw_lm = sidecar.get("loudness_method")
    sv_lm = _sanitize_str(raw_lm, 64) if isinstance(raw_lm, str) else None
    if sv_lm is None or not _is_valid_lufs_method_tag(sv_lm):
        return None, "sidecar_invalid_str"
    if sc_in_fmt:
        is_dsd_in = sc_in_fmt in ("dsf", "dff")
        if is_dsd_in != sv_lm.startswith("dsd_"):
            return None, "sidecar_invalid_str"
    out["loudness_method"] = sv_lm
    sv_lm = sv_lm.removesuffix(MIXED)  # the rates below are the same for a mix
    if "loudness_prevent_clipping" not in sidecar:
        return None, "sidecar_invalid_bool"
    pclip = sidecar.get("loudness_prevent_clipping")
    if not isinstance(pclip, bool):
        return None, "sidecar_invalid_bool"
    out["loudness_prevent_clipping"] = pclip
    if "loudness_miss_reason" not in sidecar:
        return None, "sidecar_invalid_str"
    raw_mr = sidecar.get("loudness_miss_reason")
    if not isinstance(raw_mr, str):
        return None, "sidecar_invalid_str"
    sv_mr = _sanitize_str(raw_mr, 64)
    if sv_mr is None:
        return None, "sidecar_invalid_str"
    out["loudness_miss_reason"] = sv_mr
    if "headroom_db" not in sidecar:
        return None, "sidecar_out_of_range"
    sc_hr = _safe_num(sidecar.get("headroom_db"))
    if sc_hr is None or sc_hr < -24.0 or sc_hr > 0.0:
        return None, "sidecar_out_of_range"
    if out.get("base_headroom_db") is not None and abs(sc_hr - out["base_headroom_db"]) > 1e-4:
        return None, "telemetry_gain_mismatch"

    # Capture telemetry's own track measurements BEFORE merging sidecar values!
    tel_tl = out.get("loudness_track_lufs")
    tel_tt = out.get("loudness_track_tp_dbtp")
    sc_meas: dict[str, float | None] = {
        "loudness_track_lufs": None,
        "loudness_track_tp_dbtp": None,
        "loudness_album_lufs": None,
        "loudness_album_tp_dbtp": None,
    }
    for sc_k, tel_k in (
        ("track_lufs", "loudness_track_lufs"),
        ("track_tp_dbtp", "loudness_track_tp_dbtp"),
        ("album_lufs", "loudness_album_lufs"),
        ("album_tp_dbtp", "loudness_album_tp_dbtp"),
    ):
        if sidecar.get(sc_k) is not None:
            fv = _safe_num(sidecar.get(sc_k))
            bounds = _TEL_NUM_BOUNDS.get(tel_k)
            if fv is None or (bounds is not None and (fv < bounds[0] or fv > bounds[1])):
                return None, "sidecar_out_of_range"
            if tel_k.endswith("_lufs") and not (fv > -70.0):
                return None, "sidecar_out_of_range"
            sc_meas[tel_k] = fv
            out[tel_k] = fv
    sc_tl = sc_meas["loudness_track_lufs"]
    sc_tt = sc_meas["loudness_track_tp_dbtp"]
    sc_al = sc_meas["loudness_album_lufs"]
    sc_at = sc_meas["loudness_album_tp_dbtp"]
    if (sc_tl is None) != (sc_tt is None) or (sc_al is None) != (sc_at is None):
        return None, "sidecar_out_of_range"
    if tel_tl is not None and sc_tl is not None and abs(tel_tl - sc_tl) > 1e-4:
        return None, "telemetry_gain_mismatch"
    if tel_tt is not None and sc_tt is not None and abs(tel_tt - sc_tt) > 1e-4:
        return None, "telemetry_gain_mismatch"

    # Full loudness state, reason, pair & gain-math verification
    tg = out.get("loudness_track_gain_db")
    dg = out.get("loudness_dsp_gain_db")
    tot = out.get("loudness_total_gain_db")
    if tg is None or dg is None or tot is None:
        return None, "telemetry_invalid_number"
    if abs(tot - (tg + dg)) > 1e-4:
        return None, "telemetry_gain_mismatch"
    loud_active = bool(out.get("loudness_match_active"))
    dsp_auto = bool(out.get("loudness_dsp_auto_gain"))
    tmode = str(out.get("loudness_track_mode") or "off")
    if tmode not in ("off", "track", "album"):
        return None, "telemetry_invalid_str"
    # Cross-check loudness_method rate against actual dec_rate & raw_rate
    sc_raw_rate = _safe_nonneg_int(sidecar.get("raw_rate"), 0) or 0
    sc_dec_rate = _safe_nonneg_int(sidecar.get("dec_rate"), 0) or 0
    sc_out_fmt_chk = _sanitize_fmt(sidecar.get("out_fmt"), _VALID_OUT_FMTS)
    sc_lm_rate = _safe_nonneg_int(sidecar.get("measured_rate"), sc_dec_rate)
    # A file whose own rate FLAC cannot hold is decoded at another one, but measured at its own.
    beyond_flac = sc_out_fmt_chk == "flc" and sc_raw_rate > 65535 and sc_raw_rate % 10 != 0
    if sc_lm_rate != sc_dec_rate and not (beyond_flac and sc_lm_rate == sc_raw_rate):
        return None, "sidecar_invalid_rate"
    if sc_in_fmt and sc_lm_rate > 0:
        if sc_in_fmt in ("dsf", "dff"):
            if _method_tag_rate(sv_lm) != sc_lm_rate:
                return None, "sidecar_invalid_str"
        else:
            if sc_raw_rate < 8000:
                return None, "sidecar_invalid_rate"
            if sc_lm_rate != sc_raw_rate:
                if sv_lm != f"pcm_v2_ar{sc_lm_rate}":
                    return None, "sidecar_invalid_str"
            else:
                mr_chk = out["loudness_miss_reason"]
                lc_chk = out["loudness_cache"]
                sc_brir_wav = sidecar.get("brir_wav_file")
                # Custom BRIR + DSF still aligns mixed PCM albums onto standard validated BRIR rates (runner.py:536)
                custom_brir_dsf = (
                    sc_out_fmt_chk == "dsf"
                    and sc_lm_rate in _CUSTOM_BRIR_DSF_SWITCH_RATES
                    and isinstance(sc_brir_wav, str)
                    and bool(sc_brir_wav)
                    and is_name("room", sc_brir_wav)
                    and bool(out.get("brir_active"))
                    and out.get("brir_room") == "custom"
                    and out.get("brir_wav") == sc_brir_wav
                )
                fmt_can_switch = (sc_out_fmt_chk not in ("pcm", "dsf")) or custom_brir_dsf
                can_album_switch = (
                    tmode == "album"
                    and fmt_can_switch
                    and (
                        lc_chk in ("hit", "unavailable")
                        or (lc_chk == "miss" and mr_chk == "album_incomplete")
                        or (lc_chk == "miss" and mr_chk == "budget_exceeded" and sc_tl is not None)
                    )
                )
                if can_album_switch:
                    if sv_lm not in ("pcm_v2_native", f"pcm_v2_ar{sc_lm_rate}"):
                        return None, "sidecar_invalid_str"
                elif sv_lm != "pcm_v2_native":
                    return None, "sidecar_invalid_str"
    clip_capped = bool(out.get("loudness_clip_capped"))
    dsp_limited = bool(out.get("loudness_dsp_limited"))
    resid = float(out.get("loudness_residual_db") or 0.0)
    target_lufs = out.get("loudness_target_lufs")
    bl = out.get("loudness_basis_lufs")
    bt = out.get("loudness_basis_tp_dbtp")

    if not loud_active:
        if (
            dsp_auto
            or tmode != "off"
            or out["loudness_cache"] != "off"
            or out["loudness_miss_reason"] != ""
            or target_lufs is not None
            or bl is not None
            or bt is not None
            or sc_tl is not None
            or sc_al is not None
            or abs(dg) > 1e-6
            or abs(tg) > 1e-6
            or clip_capped
            or dsp_limited
            or abs(resid) > 1e-6
        ):
            return None, "telemetry_gain_mismatch"
    else:
        if not dsp_auto and tmode == "off":
            return None, "telemetry_gain_mismatch"
        if not dsp_auto:
            if abs(dg) > 1e-6 or dsp_limited or abs(resid) > 1e-6:
                return None, "telemetry_gain_mismatch"
        else:
            if dsp_limited:
                if abs(abs(dg) - 12.0) > 1e-6 or (dg * resid) >= -1e-9:
                    return None, "telemetry_gain_mismatch"
            else:
                if abs(resid) > 1e-6:
                    return None, "telemetry_gain_mismatch"

    if tmode == "off":
        if (
            out["loudness_cache"] != "off"
            or out["loudness_miss_reason"] != ""
            or target_lufs is not None
            or bl is not None
            or bt is not None
            or sc_tl is not None
            or sc_al is not None
            or abs(tg) > 1e-6
            or clip_capped
        ):
            return None, "telemetry_gain_mismatch"
    else:
        if not loud_active or out["loudness_cache"] == "off" or target_lufs is None:
            return None, "telemetry_gain_mismatch"

    if out["loudness_cache"] == "hit":
        if (
            not loud_active
            or tmode not in ("track", "album")
            or out["loudness_miss_reason"] != ""
            or bl is None
            or bt is None
            or target_lufs is None
        ):
            return None, "telemetry_gain_mismatch"
        if tmode == "track":
            if (
                tel_tl is None or tel_tt is None or sc_tl is None or sc_tt is None
                or sc_al is not None or sc_at is not None
                or abs(bl - tel_tl) > 1e-4 or abs(bt - tel_tt) > 1e-4
                or abs(bl - sc_tl) > 1e-4 or abs(bt - sc_tt) > 1e-4
            ):
                return None, "telemetry_gain_mismatch"
        if tmode == "album":
            if (
                sc_al is None or sc_at is None or sc_tl is None or sc_tt is None
                or tel_tl is not None or tel_tt is not None
                or abs(bl - sc_al) > 1e-4 or abs(bt - sc_at) > 1e-4
            ):
                return None, "telemetry_gain_mismatch"
        pclip_eff = True if pclip is None else bool(pclip)
        t_raw = max(-18.0, min(12.0, target_lufs - bl))
        exp_tg, exp_capped = t_raw, False
        if pclip_eff:
            t_max = -0.5 - bt - sc_hr
            if t_max < -18.0:
                return None, "telemetry_gain_mismatch"
            if t_max < t_raw - 1e-12:
                exp_tg, exp_capped = t_max, True
        if abs(tg - exp_tg) > 1e-3 or clip_capped != exp_capped:
            return None, "telemetry_gain_mismatch"
    else:
        if abs(tg) > 1e-6 or clip_capped or bl is not None or bt is not None or tel_tl is not None or tel_tt is not None:
            return None, "telemetry_gain_mismatch"
        if out["loudness_cache"] == "miss":
            mr = out["loudness_miss_reason"]
            if not _is_valid_miss_reason(mr):
                return None, "sidecar_invalid_str"
            if mr == "declip_unmeasured" and sidecar.get("declip_active") is not True:
                return None, "telemetry_gain_mismatch"
            if sc_al is not None:
                return None, "telemetry_gain_mismatch"
            if tmode == "track":
                if mr in _ALBUM_ONLY_MISS_REASONS:
                    return None, "telemetry_gain_mismatch"
                if sc_tl is not None and mr != "budget_exceeded":
                    return None, "telemetry_gain_mismatch"
            elif tmode == "album":
                if mr in _ALBUM_ONLY_MISS_REASONS:
                    if sc_tl is None:
                        return None, "telemetry_gain_mismatch"
                elif sc_tl is not None and mr != "budget_exceeded":
                    return None, "telemetry_gain_mismatch"
        elif out["loudness_cache"] == "unavailable":
            if out["loudness_miss_reason"] != "invalid_measurement":
                return None, "sidecar_invalid_str"
            if tmode == "track":
                if sc_tl is None or sc_tt is None or sc_al is not None or sc_at is not None:
                    return None, "telemetry_gain_mismatch"
            elif tmode == "album":
                if sc_tl is None or sc_tt is None or sc_al is None or sc_at is None:
                    return None, "telemetry_gain_mismatch"
            else:
                return None, "telemetry_gain_mismatch"
    return out, ""


def _sanitize_telemetry(tel: dict, sidecar: dict) -> dict:
    """Permissive display-only whitelist for direct unit callers."""
    out: dict = {}
    for k in _TEL_BOOL_KEYS:
        if k in tel and isinstance(tel[k], bool):
            out[k] = tel[k]
    for k in _TEL_INT_KEYS:
        if k in tel:
            v = _safe_strict_int(tel[k])
            if v is not None and v >= 0:
                out[k] = v
    for k in _TEL_NUM_KEYS:
        if k in tel:
            out[k] = _safe_num(tel[k])
    for k in _TEL_STR_KEYS:
        if k in tel:
            if k == "brir_wav":
                v = tel[k]
                if v is None or v == "":
                    out[k] = v
                elif is_name("room", v):
                    out[k] = v
            else:
                sv = _sanitize_str(tel[k], 64)
                if sv is not None or tel[k] is None:
                    out[k] = sv
    return out


def _extract_track_info(res: dict) -> dict:
    loop = res.get("playlist_loop")
    item = loop[0] if isinstance(loop, list) and loop and isinstance(loop[0], dict) else {}
    url_raw = str(item.get("url") or "")
    url_sha = hashlib.sha256(url_raw.encode("utf-8", errors="ignore")).hexdigest()[:16] if url_raw else ""
    is_dst: bool | None = None
    if isinstance(item.get("is_dst"), bool):
        is_dst = item["is_dst"]
    elif isinstance(item.get("dst"), bool):
        is_dst = item["dst"]
    else:
        meta = " ".join(str(item.get(k) or "") for k in ("compression", "codec", "content_type", "type"))
        if re.search(r"\bdst\b", meta, re.I):
            is_dst = True
    # LMS says 0 for no cover while it repeats one song.
    covers = [str(x) for x in (item.get("artwork_url"), item.get("coverid")) if type(x) in (str, int) and x not in (0, "0", "")]
    return {
        "id": str(item.get("id") or ""),
        "index": _safe_int(res.get("playlist_cur_index")),
        "title": str(item.get("title") or ""),
        "artist": str(item.get("artist") or ""),
        "album": str(item.get("album") or ""),
        "cover": covers[0].encode("utf-8", "ignore").decode() if covers else "",
        "type": _sanitize_fmt(item.get("type")) or "",
        "samplerate": _safe_nonneg_int(item.get("samplerate"), 0) or 0,
        "samplesize": _safe_nonneg_int(item.get("samplesize"), 0) or 0,
        "channels": _safe_nonneg_int(item.get("channels"), 0) or 0,
        "is_dst": is_dst,
        "url_sha": url_sha,
    }


def _tracks_verified_same(t1: dict, t2: dict) -> tuple[bool, str]:
    """Require common matching track identity (id/url_sha), zero conflicts, and matching playlist index."""
    if t1["id"] and t2["id"] and t1["id"] != t2["id"]:
        return False, "sync_track_mismatch"
    if t1["url_sha"] and t2["url_sha"] and t1["url_sha"] != t2["url_sha"]:
        return False, "sync_track_mismatch"
    if t1["index"] is not None and t2["index"] is not None and t1["index"] != t2["index"]:
        return False, "sync_index_mismatch"
    has_common = bool(
        (t1["id"] and t2["id"] and t1["id"] == t2["id"])
        or (t1["url_sha"] and t2["url_sha"] and t1["url_sha"] == t2["url_sha"])
    )
    if not has_common:
        return False, "sync_track_unverified"
    return True, ""


def _resolve_preset_id(rt_cfg: dict | None, mac: str) -> tuple[str, str]:
    if not isinstance(rt_cfg, dict):
        return "", ""
    presets = rt_cfg.get("presets")
    bindings = rt_cfg.get("device_bindings")
    if not isinstance(presets, dict):
        return "", ""
    if not isinstance(bindings, dict):
        bindings = {}
    m = mac.strip().lower()
    pid = ""
    for bm, bp in bindings.items():
        if isinstance(bm, str) and bm.strip().lower() == m and isinstance(bp, str) and bp in presets:
            pid = bp
            break
    if not pid:
        dp = rt_cfg.get("default_preset")
        if isinstance(dp, str) and dp in presets:
            pid = dp
    pr = presets.get(pid) if isinstance(presets.get(pid), dict) else {}
    return pid, str(pr.get("name") or pid)


def _lookup_preset_name(rt_cfg: dict | None, pid: str) -> str:
    """Resolve preset display name strictly from actual running preset_id (empty string if unknown)."""
    if not pid or not isinstance(rt_cfg, dict):
        return ""
    presets = rt_cfg.get("presets")
    if not isinstance(presets, dict):
        return ""
    pr = presets.get(pid)
    if not isinstance(pr, dict):
        return ""
    return str(pr.get("name") or pid)
