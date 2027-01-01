"""Effective no-op predicates, output container resolution, and canonical runtime DSP signatures."""

import hashlib
import math
from pathlib import Path

from . import constants, storage
from .effect_defaults import drop_unused_load, drop_usual_style, fill_effect_defaults
from .field_effects import FIELD_RANGES, drop_inactive_params, is_noop_field
from .filter_styles import file_of, is_style


_PULTEC_KNOB_EPS = 5e-6  # as in hifi_pipeline/constants.py


def _file_sha256_short(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > 128 * 1024 * 1024:
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                blk = f.read(65536)
                if not blk:
                    break
                h.update(blk)
        return h.hexdigest()[:16]
    except OSError:
        return None


def preset_output_container(p: dict) -> str:
    up = (p.get("effects") or {}).get("wta_upsampler") or {}
    if not up.get("enabled"):
        return "flc"
    mode = up.get("mode", "pcm192")
    if mode == "pcm768":
        return "wav"
    if mode in ("dsd256", "dsd512"):
        return "dsf"
    return "flc"


def _noop_num(st: dict, key: str, default: float, lo: float, hi: float) -> tuple[bool, float]:
    if key not in st:
        return True, default
    val = st[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False, 0.0
    try:
        x = float(val)
    except (TypeError, ValueError, OverflowError):
        return False, 0.0
    if not math.isfinite(x) or x < lo or x > hi:
        return False, 0.0
    return True, x


def _noop_int_in(st: dict, key: str, default: int, allowed: set[int]) -> tuple[bool, int]:
    if key not in st:
        return True, default
    val = st[key]
    if isinstance(val, bool) or not isinstance(val, int) or val not in allowed:
        return False, 0
    return True, val


def _noop_str_in(st: dict, key: str, default: str, allowed: set[str]) -> tuple[bool, str]:
    if key not in st:
        return True, default
    val = st[key]
    if not isinstance(val, str) or val not in allowed:
        return False, ""
    return True, val


def _is_safe_brir_wav(name: object) -> bool:
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or ".." in name:
        return False
    return bool(constants.SAFE_BRIR_WAV_RE.fullmatch(name))


def _quantize_quartet_gain(x: float) -> float:
    """Half-away-from-zero 0.5 dB quantization matching C++ std::round(v * 2.0) * 0.5."""
    fx = float(x)
    ax = abs(fx) * 2.0
    fl = math.floor(ax)
    q = (fl + 1.0 if (ax - fl) >= 0.5 else fl) * 0.5
    if q == 0.0:
        return 0.0
    return -q if fx < 0.0 else q


def _is_noop_effect(fid: str, st: dict) -> bool:
    """Return True strictly when an effect is disabled OR has valid zero-op parameters.
    Defensive against unvalidated dicts: never raises and never treats malformed params as noop.
    """
    if not isinstance(st, dict):
        return False
    if fid in FIELD_RANGES:
        return is_noop_field(fid, st)
    if fid == "r2r_dac":
        if not set(st.keys()).issubset({"enabled", "model", "mode", "mix", "tolerance", "output_stage"}):
            return False
        if "enabled" in st and not isinstance(st["enabled"], bool):
            return False
        okm, _ = _noop_str_in(st, "model", "tda1541a", constants.VALID_R2R_MODELS)
        okd, _ = _noop_str_in(st, "mode", "nos", constants.VALID_R2R_MODES)
        okx, mix = _noop_num(st, "mix", 1.0, 0.0, 1.0)
        okt, _ = _noop_num(st, "tolerance", 0.5, 0.0, 1.0)
        oko, _ = _noop_num(st, "output_stage", 0.5, 0.0, 1.0)
        if not (okm and okd and okx and okt and oko):
            return False
        return (st.get("enabled") is not True) or (mix == 0.0)
    if fid == "brir":
        if not set(st.keys()).issubset({"enabled", "room", "head", "wav_file", "mix", "ambience", "angle_deg"}):
            return False
        if "enabled" in st and not isinstance(st["enabled"], bool):
            return False
        okr, room = _noop_str_in(st, "room", "reference_room", constants.VALID_BRIR_ROOMS)
        okh, _ = _noop_str_in(st, "head", "ku100", constants.VALID_BRIR_HEADS)
        wav = st.get("wav_file", "")
        if not isinstance(wav, str) or (wav != "" and not _is_safe_brir_wav(wav)):
            return False
        okx, mix = _noop_num(st, "mix", 1.0, 0.0, 1.0)
        oka, _ = _noop_num(st, "ambience", 1.0, 0.0, 1.0)
        okg, _ = _noop_num(st, "angle_deg", 30.0, 15.0, 45.0)
        if not (okr and okh and okx and oka and okg):
            return False
        if st.get("enabled") is True and mix > 0.0 and room == "custom" and not wav:
            return False
        return (st.get("enabled") is not True) or (mix == 0.0)
    if fid == "loudness_match":
        if not set(st.keys()).issubset({"enabled", "dsp_auto_gain", "track_mode", "target_lufs", "prevent_clipping"}):
            return False
        if "enabled" in st and not isinstance(st["enabled"], bool):
            return False
        if "dsp_auto_gain" in st and not isinstance(st["dsp_auto_gain"], bool):
            return False
        if "prevent_clipping" in st and not isinstance(st["prevent_clipping"], bool):
            return False
        okm, tm = _noop_str_in(st, "track_mode", "off", constants.VALID_LOUDNESS_MODES)
        oku, _ = _noop_num(st, "target_lufs", -18.0, -23.0, -14.0)
        if not (okm and oku):
            return False
        dsp_on = st.get("dsp_auto_gain", True)
        return (st.get("enabled") is not True) or ((not dsp_on) and tm == "off")
    if "enabled" in st:
        if not isinstance(st["enabled"], bool):
            return False
        if not st["enabled"]:
            return True
    else:
        return True

    if fid == "chord_voicing":
        ok, v = _noop_str_in(st, "voicing", "wta-warm-iir", constants.VALID_VOICINGS)
        return ok and v == "wta-ref"
    if fid == "crossfeed":
        ok, lv = _noop_str_in(st, "level", "low", constants.VALID_CROSSFEED)
        return ok and lv == "off"
    if fid == "mojo2_uhd_dsp":
        okf, _ = _noop_int_in(st, "fit", 2, {0, 1, 2})
        if not okf:
            return False
        for k in ("g20", "g125", "g3k", "g20k"):
            if k in st:
                v = st[k]
                if isinstance(v, bool) or not isinstance(v, int) or v < -9 or v > 9 or v != 0:
                    return False
        return True
    if fid == "quartet_eq":
        if not set(st.keys()).issubset({"enabled", "gains", "strict", "hf", "lf"}):
            return False
        if "strict" in st and not isinstance(st["strict"], bool):
            return False
        okhf, hf = _noop_str_in(st, "hf", "off", constants.VALID_QUARTET_HF)
        oklf, lf = _noop_str_in(st, "lf", "off", constants.VALID_QUARTET_LF)
        if not (okhf and oklf and hf == "off" and lf == "off"):
            return False
        if "gains" not in st:
            return True
        gs = st["gains"]
        if not isinstance(gs, list) or len(gs) != 10:
            return False
        for x in gs:
            if isinstance(x, bool) or not isinstance(x, (int, float)):
                return False
            try:
                fx = float(x)
            except (TypeError, ValueError, OverflowError):
                return False
            if not math.isfinite(fx) or fx < -18.0 or fx > 18.0 or abs(_quantize_quartet_gain(fx)) > 1e-9:
                return False
        return True
    if fid == "linkwitz_transform":
        ok1, f0 = _noop_num(st, "f0", 80.0, 10.0, 500.0)
        ok2, q0 = _noop_num(st, "q0", 0.707, 0.2, 5.0)
        ok3, fp = _noop_num(st, "fp", 40.0, 10.0, 500.0)
        ok4, qp = _noop_num(st, "qp", 0.707, 0.2, 5.0)
        return ok1 and ok2 and ok3 and ok4 and abs(f0 - fp) <= 1e-6 and abs(q0 - qp) <= 1e-6
    if fid == "analog_tape":
        okd, _ = _noop_num(st, "drive", 0.5, 0.0, 1.0)
        oks, _ = _noop_num(st, "sat", 0.8, 0.0, 1.0)
        okw, _ = _noop_num(st, "width", 0.17, 0.0, 0.96)
        okm, mix = _noop_num(st, "mix", 0.25, 0.0, 1.0)
        oka, _ = _noop_num(st, "asym", 0.03, -0.15, 0.15)
        okp, _ = _noop_int_in(st, "speed", 15, constants.VALID_TAPE_SPEEDS)
        return okd and oks and okw and okm and oka and okp and mix <= 1e-9
    if fid == "tube_300b":
        okd, _ = _noop_num(st, "drive", 0.35, 0.0, 1.0)
        okm, mix = _noop_num(st, "mix", 0.50, 0.0, 1.0)
        return okd and okm and mix <= 1e-9
    if fid == "pass_h2":
        okl, lvl = _noop_num(st, "level_pct", 0.5, 0.0, 5.0)
        okp, _ = _noop_str_in(st, "polarity", "neg", constants.VALID_H2_POLARITIES)
        return okl and okp and lvl <= 1e-9
    if fid == "pultec_eqp1a":
        oklf, _ = _noop_int_in(st, "lf_freq", 60, constants.VALID_PULTEC_LF_FREQS)
        okhf, _ = _noop_int_in(st, "hf_freq", 10000, constants.VALID_PULTEC_HF_FREQS)
        okaf, _ = _noop_int_in(st, "hf_atten_freq", 10000, constants.VALID_PULTEC_HF_ATTEN_FREQS)
        okbw, _ = _noop_num(st, "hf_bw", 5.0, 0.0, 10.0)
        oklb, lb = _noop_num(st, "lf_boost", 0.0, 0.0, 10.0)
        okla, la = _noop_num(st, "lf_atten", 0.0, 0.0, 10.0)
        okhb, hb = _noop_num(st, "hf_boost", 0.0, 0.0, 10.0)
        okha, ha = _noop_num(st, "hf_atten", 0.0, 0.0, 10.0)
        return (
            oklf and okhf and okaf and okbw and oklb and okla and okhb and okha
            and max(lb, la, hb, ha) <= _PULTEC_KNOB_EPS
        )
    if fid == "neve_1073":
        okd, _ = _noop_num(st, "drive", 0.45, 0.0, 1.0)
        okm, mix = _noop_num(st, "mix", 0.65, 0.0, 1.0)
        return okd and okm and mix <= 1e-9
    if fid == "otl_hd820":
        okr, ro = _noop_num(st, "r_out", 43.0, 0.0, 120.0)
        okl, _ = _noop_str_in(st, "load", "hd820", constants.VALID_OTL_LOADS)
        oko, _ = _noop_num(st, "load_ohms", 300.0, 16.0, 1000.0)
        okp, _ = _noop_num(st, "peak_ohms", 480.0, 16.0, 2000.0)
        okh, _ = _noop_num(st, "peak_hz", 100.0, 20.0, 300.0)
        return okr and okl and oko and okp and okh and ro <= 1e-9
    if fid == "turntable_vinyl":
        if not set(st.keys()).issubset({"enabled", "model", "mix", "groove", "crosstalk", "subsonic", "defects", "wow"}):
            return False
        okm, _ = _noop_str_in(st, "model", "lp12_mc", constants.VALID_TURNTABLE_MODELS)
        okx, mix = _noop_num(st, "mix", 0.70, 0.0, 1.0)
        okg, _ = _noop_num(st, "groove", 0.35, 0.0, 1.0)
        okc, ct = _noop_num(st, "crosstalk", 0.75, 0.0, 1.0)
        oks, sub = _noop_int_in(st, "subsonic", 0, {0, 1})
        okd, df = _noop_num(st, "defects", 0.0, 0.0, 1.0)
        okw, ww = _noop_num(st, "wow", 0.0, 0.0, 1.0)
        return okm and okx and okg and okc and oks and okd and okw and (
            mix <= 1e-9 and ct <= 1e-9 and sub == 0 and df <= 1e-9 and ww <= 1e-9
        )
    if fid == "rme_loudness":
        oky, style = _noop_str_in(st, "style", "rme", constants.VALID_RME_STYLES)
        oks, src = _noop_str_in(st, "source", "auto", constants.VALID_RME_SOURCES)
        okb, bass = _noop_num(st, "bass_db", 7.0, 0.0, 10.0)
        okt, treble = _noop_num(st, "treble_db", 7.0, 0.0, 10.0)
        okr, ref = _noop_num(st, "ref_db", -30.0, -90.0, -20.0)
        okm, mvol = _noop_num(st, "manual_vol_db", -25.0, -120.0, 0.0)
        if not (oky and oks and okb and okt and okr and okm):
            return False
        if style == "rme" and bass <= 1e-9 and treble <= 1e-9:
            return True
        if src == "manual" and mvol >= ref + 20.0 - 1e-9:
            return True
    return False


def _canonicalize_active_effect_for_sig(fid: str, st: dict) -> dict:
    """Fill defaults, omit inactive controls and match the rounding of room angles and Quartet gains."""
    out = dict(st)
    fill_effect_defaults(fid, out)
    # Strip inactive residual fields, hash custom WAV content bytes, and match C++ half-up rounding
    if fid == "wta_upsampler":
        if out.get("mode", "pcm192") not in ("dsd256", "dsd512"):
            out.pop("dsd_modulator", None)
    elif fid == "chord_voicing":
        out["voicing"] = {"lab-orange": "wta-warm-iir", "lab-red": "hugo2-warm-iir"}.get(out["voicing"], out["voicing"])
    elif fid in FIELD_RANGES:
        drop_inactive_params(fid, out)
    elif fid == "otl_hd820":
        drop_unused_load(out)
        if out.get("load") == "custom" and all(isinstance(out[key], (int, float)) for key in ("load_ohms", "peak_ohms")):
            out["peak_ohms"] = min(max(out["peak_ohms"], out["load_ohms"]), 10 * out["load_ohms"])  # as effect_resolver.py does
            if out["peak_ohms"] == out["load_ohms"]:
                out.pop("peak_hz")
    elif fid == "rme_loudness":
        drop_usual_style(out)
        if out.get("style") == "iso226":  # its boost is not adjustable
            out.pop("bass_db", None)
            out.pop("treble_db", None)
    elif fid == "brir":
        room = out.get("room", "reference_room")
        if room == "custom":
            out.pop("angle_deg", None)
            out.pop("head", None)
            wav = str(out.get("wav_file") or "")
            out["wav_sha"] = _file_sha256_short(constants.BRIR_DIR / wav) if (wav and _is_safe_brir_wav(wav)) else None
        else:
            out.pop("wav_file", None)
            ang = out.get("angle_deg", 30.0)
            if isinstance(ang, (int, float)) and not isinstance(ang, bool):
                try:
                    fang = float(ang)
                    if math.isfinite(fang):
                        out["angle_deg"] = math.floor(fang * 100.0 + 0.5) / 100.0
                except (TypeError, ValueError, OverflowError):
                    pass
    elif fid == "quartet_eq":
        gs = out.get("gains")
        if isinstance(gs, list) and len(gs) == 10:
            qgs: list[float] = []
            ok_g = True
            for x in gs:
                if isinstance(x, bool) or not isinstance(x, (int, float)):
                    ok_g = False
                    break
                try:
                    fx = float(x)
                except (TypeError, ValueError, OverflowError):
                    ok_g = False
                    break
                if not math.isfinite(fx):
                    ok_g = False
                    break
                qgs.append(_quantize_quartet_gain(fx))
            if ok_g:
                out["gains"] = qgs
        if out.get("hf") == "off" and not any(out.get("gains") or []):
            out.pop("strict", None)
    elif fid == "pultec_eqp1a":
        for key in ("lf_boost", "lf_atten", "hf_boost", "hf_atten"):
            if isinstance(out.get(key), (int, float)) and 0 <= out[key] <= _PULTEC_KNOB_EPS:
                out[key] = 0.0
        # Not lf_freq: the capacitor of the bass cut stays in the circuit with both bass knobs at zero.
        for key, knob in (("hf_freq", "hf_boost"), ("hf_bw", "hf_boost"), ("hf_atten_freq", "hf_atten")):
            if isinstance(out.get(knob), (int, float)) and out[knob] <= _PULTEC_KNOB_EPS:
                out.pop(key, None)
    elif fid == "loudness_match":
        if out.get("track_mode", "off") == "off":
            out.pop("target_lufs", None)
            out.pop("prevent_clipping", None)
    return out


def effective_dsp_signature(
    cfg: dict, mac: str, group_members: list[str] | None = None, *, measured_room: bool | None = None
) -> dict:
    """Return canonical active-only DSP settings & sync-group effective max_rate for a MAC."""
    presets = cfg.get("presets") or {}
    bindings = cfg.get("device_bindings") or {}
    rates = cfg.get("device_max_rates") or {}
    m = (mac or "").strip().lower()
    pid = None
    for bmac, bpid in bindings.items():
        if bmac.strip().lower() == m and bpid in presets:
            pid = bpid
            break
    if pid is None:
        pid = cfg.get("default_preset", "")
    pr = presets.get(pid) or {}
    active_effects = {}
    for fid, st in (pr.get("effects") or {}).items():
        if isinstance(st, dict) and st.get("enabled") is True and not _is_noop_effect(fid, st):
            active_effects[fid] = _canonicalize_active_effect_for_sig(fid, st)
    mojo = active_effects.get("mojo2_uhd_dsp")
    if mojo and mojo.get("fit") == 1 and not mojo.get("g20") and not mojo.get("g125"):
        mojo["fit"] = 0  # differs in the two low shelves only
    up = active_effects.get("wta_upsampler")
    if up:
        if "r2r_dac" in active_effects:  # it has its own filter, or none
            up["window"] = "nos"
        if is_style(up.get("window")) and not file_of(up["window"]):
            up["window"] = "wta"  # which plays without the file
        # Above 1M taps the automatic window is always P20.
        if up.get("window") == "wta" and isinstance(up.get("taps"), int) and up["taps"] > 1048576:
            up["window"] = "p20"
        if up.get("window") == "gauss":
            up["window"] = "gauss150"
        if up.get("window") in ("nos", "fluency", "apodizing", "gauss150", "gauss180") or is_style(up.get("window")):
            up.pop("taps", None)
        if up.get("window") != "kaiser":
            up.pop("beta", None)
        else:
            up.setdefault("beta", 22.0)
    target = active_effects.get("headphone_target")
    if target and target.get("target") == "auto":  # what the pipeline makes of it
        if active_effects.get("brir", {}).get("room") != "custom":
            target["target"] = "harman"
        elif measured_room is not None:  # some rates bypass even a configured room
            target["target"] = "diffuse" if measured_room else "harman"

    members = {m}
    if group_members:
        for gm in group_members:
            g = (gm or "").strip().lower()
            if g:
                members.add(g)

    live_caps = storage.load_player_caps()
    caps_by_mac = {
        cmac.strip().lower(): cinfo
        for cmac, cinfo in live_caps.items()
        if isinstance(cmac, str) and isinstance(cinfo, dict)
    }
    changed = True
    while changed:
        changed = False
        for cm, cinfo in caps_by_mac.items():
            sm = cinfo.get("sync_members")
            if not isinstance(sm, list):
                continue
            sm_low = {str(x).strip().lower() for x in sm if isinstance(x, str) and str(x).strip()}
            if not sm_low:
                continue
            if cm in members or (members & sm_low):
                before = len(members)
                members.add(cm)
                members.update(sm_low)
                if len(members) != before:
                    changed = True

    member_rates: list[int] = []
    for rmac, rval in rates.items():
        if rmac.strip().lower() in members and isinstance(rval, int) and not isinstance(rval, bool):
            member_rates.append(rval)
    for cm, cinfo in caps_by_mac.items():
        if cm in members:
            for rk in ("group_max_rate", "max_rate"):
                hw_r = cinfo.get(rk)
                if isinstance(hw_r, int) and not isinstance(hw_r, bool) and hw_r > 0:
                    member_rates.append(hw_r)
            model_key = str(cinfo.get("model") or "").strip().lower()
            if model_key in constants.LEGACY_MODEL_MAX_RATES:
                member_rates.append(constants.LEGACY_MODEL_MAX_RATES[model_key])
    group_max_rate = min(member_rates) if member_rates else None

    ok_hr, hr_val = _noop_num(pr, "headroom_db", 0.0, -24.0, 0.0)
    dsd_zero_headroom = bool(ok_hr and abs(hr_val) <= 1e-6)
    norm_hr = (0.0 if abs(hr_val) <= 1e-9 else hr_val) if ok_hr else pr.get("headroom_db")
    headroom_auto = bool(ok_hr and pr.get("headroom_auto") is True and abs(hr_val - (-4.5)) <= 1e-9)

    return {
        "headroom_db": norm_hr,
        "headroom_auto": headroom_auto,
        "dsd_zero_headroom": dsd_zero_headroom,
        "effects": active_effects,
        "group_max_rate": group_max_rate,
    }
