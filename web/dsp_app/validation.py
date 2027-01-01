"""Strict schema validation, switch mutual-exclusion rules, and effective DSP signatures."""

import math

from . import constants
from .effect_defaults import drop_unused_load, drop_usual_style
from .field_effects import FIELD_RANGES, SPEAKER_FIELD_FX, clean_field_params, is_noop_field
from .filter_styles import is_style, title
from .i18n import shipped, tr
from .effective_rules import (  # noqa: F401
    _canonicalize_active_effect_for_sig,
    _is_noop_effect,
    _is_safe_brir_wav,
    _noop_int_in,
    _noop_num,
    _noop_str_in,
    _quantize_quartet_gain,
    effective_dsp_signature,
    preset_output_container,
)


def _require_bool(val, field: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(tr("{field} must be a boolean", field=field))
    return val


def _require_float(val, field: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(tr("{field} must be a number", field=field))
    try:
        x = float(val)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(tr("{field} is invalid or out of numeric range", field=field))
    if not math.isfinite(x) or x < lo or x > hi:
        raise ValueError(tr("{field} is out of the valid range [{low}, {high}]", field=field, low=lo, high=hi))
    return x


def _require_enum(val, valid: set[str], field: str) -> str:
    if not isinstance(val, str):
        raise ValueError(tr("{field} must be a string", field=field))
    if val not in valid:
        raise ValueError(tr("{field} is invalid: {value}", field=field, value=repr(val)))
    return val


def _require_int(val, field: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(tr("{field} must be an integer", field=field))
    if val < lo or val > hi:
        raise ValueError(tr("{field} is out of the valid range [{low}, {high}]", field=field, low=lo, high=hi))
    return val


def _require_safe_text(val, field: str, max_len: int = 80) -> str:
    if not isinstance(val, str):
        raise ValueError(tr("{field} must be a string", field=field))
    s = val.strip()
    if not s or len(s) > max_len:
        raise ValueError(tr("{field} has an invalid length (1–{limit})", field=field, limit=max_len))
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise ValueError(tr("{field} contains invalid control characters", field=field))
    if any(0xD800 <= ord(c) <= 0xDFFF for c in s):
        raise ValueError(tr("{field} contains invalid Unicode surrogate characters", field=field))
    return s


class DeviceConflictError(ValueError):
    """Raised when device_bindings or device_max_rates contains conflicting duplicate MAC keys."""


SWITCH_MUTEX_GROUPS: list[tuple[str, ...]] = [
    ("turntable_vinyl", "analog_tape", "shellac_78"),
    ("tube_300b", "pass_h2"),
    ("pultec_eqp1a", "quartet_eq", "mojo2_uhd_dsp"),
    ("speaker_xtc", "stereo_field"),
    ("room_fir", "camilladsp"),
]
HEADPHONE_ONLY_FX = ("crossfeed", "otl_hd820", "headphone_target")
SPEAKER_ONLY_FX = ("linkwitz_transform", "room_fir", *SPEAKER_FIELD_FX)


def _validate_preset_switch_rules(
    pid: str,
    preset_name: str,
    eff: dict[str, dict],
    catalog: list[dict] | None = None,
) -> None:
    where = {"name": shipped(preset_name, "preset"), "preset": pid}
    names = {item["id"]: item.get("name") or item["id"] for item in constants.DEFAULT_EFFECTS_CATALOG["effects"] + (catalog or [])}

    def is_on(fid: str) -> bool:
        st = eff.get(fid)
        return isinstance(st, dict) and st.get("enabled") is True

    def _names(ids: list[str]) -> str:
        return tr(", ").join(tr("“{name}”", name=shipped(names.get(fid, fid))) for fid in ids)

    # Rule A: chord_voicing depends on wta_upsampler enabled with a Chord-compatible kernel
    if is_on("chord_voicing"):
        up = eff.get("wta_upsampler") or {}
        if not is_on("wta_upsampler"):
            raise ValueError(tr("Preset “{name}” ({preset}): WTA filter voicing requires Long-tap upsampling to be enabled", **where))
        if up.get("window") in constants.NON_CHORD_WINDOWS or is_style(up.get("window")):
            raise ValueError(tr("Preset “{name}” ({preset}): WTA filter voicing cannot be used with the {window} filter style", **where, window=title(up["window"])))

    # Rules B/C/D/F: mutual-exclusion slots
    for group in SWITCH_MUTEX_GROUPS:
        active = [fid for fid in group if is_on(fid)]
        if len(active) > 1:
            raise ValueError(tr("Preset “{name}” ({preset}): {effects} cannot be enabled together", **where, effects=_names(active)))

    # Rule E: headphone-only vs speaker/room-only acoustic domain
    hp_on = [fid for fid in HEADPHONE_ONLY_FX if is_on(fid)]
    sp_on = [fid for fid in SPEAKER_ONLY_FX if is_on(fid)]
    if hp_on and sp_on:
        raise ValueError(tr(
            "Preset “{name}” ({preset}): headphone effects {headphone} and speaker effects {speaker} cannot be enabled together",
            **where, headphone=_names(hp_on), speaker=_names(sp_on),
        ))

    # Rule H: Discrete R-2R Ladder DAC effective-predicate mutual exclusion
    r2r_st = eff.get("r2r_dac")
    r2r_eff = isinstance(r2r_st, dict) and r2r_st.get("enabled") is True and float(r2r_st.get("mix", 1.0)) > 0.0
    if r2r_eff:
        tt_st = eff.get("turntable_vinyl") or {}
        tt_eff = (
            is_on("turntable_vinyl")
            and (
                float(tt_st.get("mix", 0.70)) > 1e-9
                or float(tt_st.get("crosstalk", 0.75)) > 1e-9
                or int(tt_st.get("subsonic", 0)) == 1
                or float(tt_st.get("defects", 0.0)) > 1e-9
                or float(tt_st.get("wow", 0.0)) > 1e-9
            )
        )
        tape_st = eff.get("analog_tape") or {}
        tape_eff = is_on("analog_tape") and float(tape_st.get("mix", 0.25)) > 1e-9
        if tt_eff or tape_eff or is_on("shellac_78"):
            conflict_src = [n for n, flag in (("turntable_vinyl", tt_eff), ("analog_tape", tape_eff), ("shellac_78", is_on("shellac_78"))) if flag]
            raise ValueError(tr("Preset “{name}” ({preset}): Discrete R-2R DAC cannot be active with {effects}", **where, effects=_names(conflict_src)))
        cv_st = eff.get("chord_voicing") or {}
        if is_on("chord_voicing") and cv_st.get("voicing", "wta-warm-iir") != "wta-ref":
            raise ValueError(tr("Preset “{name}” ({preset}): Discrete R-2R DAC cannot be active with WTA filter voicing", **where))
        r2r_mode = r2r_st.get("mode", "nos")
        up_st = eff.get("wta_upsampler") or {}
        if r2r_mode == "os" and is_on("wta_upsampler") and up_st.get("window") == "nos":
            raise ValueError(tr("Preset “{name}” ({preset}): R-2R OS mode cannot be used with the NOS filter in “Long-tap upsampling”", **where))
        m2_st = eff.get("mojo2_uhd_dsp") or {}
        m2_eff = is_on("mojo2_uhd_dsp") and any(
            int(m2_st.get(bk, 0)) != 0 for bk in ("g20", "g125", "g3k", "g20k")
        )
        if r2r_mode == "nos" and m2_eff:
            raise ValueError(tr("Preset “{name}” ({preset}): R-2R NOS mode cannot be active with Mojo 2 4-band EQ", **where))

    # Rule I: True 2x2 BRIR effective-predicate mutual exclusion (crossfeed + speaker/room effects)
    brir_st = eff.get("brir")
    brir_eff = isinstance(brir_st, dict) and brir_st.get("enabled") is True and float(brir_st.get("mix", 1.0)) > 0.0
    if brir_eff:
        cf_st = eff.get("crossfeed") or {}
        if is_on("crossfeed") and cf_st.get("level", "low") != "off":
            raise ValueError(tr("Preset “{name}” ({preset}): Binaural room (BRIR) cannot be active with Headphone crossfeed", **where))
        lt_st = eff.get("linkwitz_transform") or {}
        lt_eff = is_on("linkwitz_transform") and (
            abs(float(lt_st.get("f0", 80.0)) - float(lt_st.get("fp", 40.0))) > 1e-6
            or abs(float(lt_st.get("q0", 0.707)) - float(lt_st.get("qp", 0.707))) > 1e-6
        )
        sp_bad = [n for n, flag in (("linkwitz_transform", lt_eff), ("room_fir", is_on("room_fir")), ("camilladsp", is_on("camilladsp"))) if flag]
        sp_bad += [fid for fid in SPEAKER_FIELD_FX if is_on(fid) and not is_noop_field(fid, eff[fid])]
        if sp_bad:
            raise ValueError(tr("Preset “{name}” ({preset}): Binaural room (BRIR) cannot be active with {effects}", **where, effects=_names(sp_bad)))

    # Rule J: De-clipper requires float32 pipe to hyper-sinc and cannot combine with S32 external pre-stages
    if is_on("declip_restore"):
        ext_pre_ids = {"sox_chain"}
        for item in (catalog or []):
            if isinstance(item, dict) and item.get("engine") in ("sox", "cmd"):
                fid_ext = item.get("id")
                if isinstance(fid_ext, str) and fid_ext:
                    ext_pre_ids.add(fid_ext)
        ext_bad = sorted(fid for fid in ext_pre_ids if is_on(fid))
        if ext_bad:
            raise ValueError(tr("Preset “{name}” ({preset}): Clipping repair cannot be enabled with {effects}", **where, effects=_names(ext_bad)))


def validate_and_sanitize_config(
    raw_cfg: object,
    catalog: list[dict],
    preserve_existing: bool = False,
    enforce_mutex: bool = False,
    check_files: bool = False,
    normalize_quartet_gains: bool = False,
) -> dict:
    """Strict schema validation & sanitization for /api/save payloads and disk configs."""
    if not isinstance(raw_cfg, dict):
        raise ValueError(tr("config must be a JSON object"))

    if preserve_existing:
        allowed_top = {"version", "default_preset", "device_bindings", "device_max_rates", "custom_devices", "presets"}
        extra_top = [k for k in raw_cfg.keys() if k not in allowed_top]
        if extra_top:
            raise ValueError(tr("Top level of configuration file contains fields that this version cannot preserve: {fields} (original file kept unchanged)", fields=", ".join(extra_top)))

    if "version" in raw_cfg:
        ver = raw_cfg["version"]
        if isinstance(ver, bool) or not isinstance(ver, int) or ver not in constants.SUPPORTED_PROFILE_VERSIONS:
            raise ValueError(tr("Unsupported configuration version: {version}", version=repr(ver)))

    raw_presets = raw_cfg.get("presets")
    if not isinstance(raw_presets, dict) or not raw_presets or len(raw_presets) > 64:
        raise ValueError(tr("presets must be a non-empty object (maximum 64 presets)"))

    catalog_by_id: dict[str, dict] = {}
    for item in catalog:
        if not isinstance(item, dict):
            raise ValueError(tr("Effects catalog entries must be objects"))
        cid = item.get("id")
        ceng = item.get("engine")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(tr("Effects catalog contains an invalid entry ID: {effect}", effect=repr(cid)))
        if not isinstance(ceng, str) or ceng not in constants.VALID_EFFECT_ENGINES:
            raise ValueError(tr("Effects catalog entry {effect} has an invalid engine: {engine}", effect=repr(cid), engine=repr(ceng)))
        if cid in catalog_by_id:
            raise ValueError(tr("Effects catalog contains a duplicate ID: {effect}", effect=repr(cid)))
        if ceng.startswith("builtin_") and constants.BUILTIN_EFFECT_ENGINES.get(cid) != ceng:
            raise ValueError(tr("Effects catalog contains an invalid built-in engine alias: {effect} -> {engine}", effect=repr(cid), engine=repr(ceng)))
        if cid in constants.BUILTIN_EFFECT_ENGINES and ceng != constants.BUILTIN_EFFECT_ENGINES[cid]:
            raise ValueError(tr(
                "Built-in effect {effect} must use engine {engine}",
                effect=repr(cid), engine=repr(constants.BUILTIN_EFFECT_ENGINES[cid]),
            ))
        catalog_by_id[cid] = item
    clean_presets: dict[str, dict] = {}

    for pid, pr in raw_presets.items():
        if not isinstance(pid, str) or not constants.PRESET_ID_RE.match(pid):
            raise ValueError(tr("Invalid preset ID: {preset}", preset=repr(pid)))
        if not isinstance(pr, dict):
            raise ValueError(tr("Preset {preset} must be an object", preset=pid))
        if preserve_existing:
            extra_pr = [k for k in pr.keys() if k not in {"name", "headroom_db", "headroom_auto", "effects"}]
            if extra_pr:
                raise ValueError(tr(
                    "{field} contains fields that this version cannot preserve: {fields} (original file kept unchanged)",
                    field=f"presets.{pid}", fields=", ".join(extra_pr),
                ))

        name = _require_safe_text(pr.get("name"), f"presets.{pid}.name", 80)
        headroom_db = _require_float(pr.get("headroom_db"), f"presets.{pid}.headroom_db", -24.0, 0.0)
        headroom_auto = False
        if "headroom_auto" in pr:
            headroom_auto = _require_bool(pr["headroom_auto"], f"presets.{pid}.headroom_auto")
        raw_eff = pr.get("effects")
        if not isinstance(raw_eff, dict):
            raise ValueError(tr("{field} must be an object", field=f"presets.{pid}.effects"))
        unknown_eff = [fid for fid in raw_eff.keys() if fid not in catalog_by_id]
        if unknown_eff:
            raise ValueError(tr(
                "{field} contains entries not defined in the effects catalog: {effects}",
                field=f"presets.{pid}.effects", effects=", ".join(unknown_eff),
            ))

        clean_eff: dict[str, dict] = {}
        for fid, item in catalog_by_id.items():
            if fid in raw_eff:
                st = raw_eff[fid]
                if not isinstance(st, dict):
                    raise ValueError(tr("{field} must be an object", field=f"presets.{pid}.effects.{fid}"))
            else:
                st = {"enabled": False}

            enabled = _require_bool(st.get("enabled", False), f"presets.{pid}.effects.{fid}.enabled")
            eng = item.get("engine", "")
            out_st: dict = {"enabled": enabled}

            if fid in FIELD_RANGES:
                out_st.update(clean_field_params(fid, st, f"presets.{pid}.{fid}"))
            elif eng == "builtin_upsampler":
                mode = _require_enum(st.get("mode", "pcm192"), constants.VALID_UP_MODES, f"presets.{pid}.wta_upsampler.mode")
                taps = _require_int(st.get("taps", 4194304), f"presets.{pid}.wta_upsampler.taps", 26368, 33554432)
                window = st.get("window", "wta")
                if not is_style(window):  # whether there is such a file shows when it plays
                    window = _require_enum(window, constants.VALID_WINDOWS, f"presets.{pid}.wta_upsampler.window")
                shaper = _require_enum(st.get("shaper", "auto"), constants.VALID_SHAPERS, f"presets.{pid}.wta_upsampler.shaper")
                dsd_mod = _require_enum(
                    st.get("dsd_modulator", "clans-7"),
                    constants.VALID_DSD_MODULATORS,
                    f"presets.{pid}.wta_upsampler.dsd_modulator",
                )
                out_st.update({"mode": mode, "taps": taps, "window": window, "shaper": shaper, "dsd_modulator": dsd_mod})
                if "beta" in st:
                    out_st["beta"] = _require_float(st["beta"], f"presets.{pid}.wta_upsampler.beta", 0.0, 40.0)
            elif eng == "builtin_declip":
                pass
            elif eng == "builtin_voicing":
                voicing = _require_enum(st.get("voicing", "wta-warm-iir"), constants.VALID_VOICINGS, f"presets.{pid}.chord_voicing.voicing")
                out_st["voicing"] = voicing
            elif eng == "builtin_dsd_plus":
                mode = _require_enum(st.get("mode", "dsd-30k"), constants.VALID_DSD_MODES, f"presets.{pid}.dsd_plus.mode")
                out_st["mode"] = mode
            elif eng == "builtin_quartet_eq":
                raw_g = st.get("gains", [0.0] * 10)
                if not isinstance(raw_g, list) or len(raw_g) != 10:
                    raise ValueError(tr("{field} must contain 10 numbers", field=f"presets.{pid}.quartet_eq.gains"))
                clean_g = [
                    _require_float(raw_g[i], f"presets.{pid}.quartet_eq.gains[{i}]", -18.0, 18.0)
                    for i in range(10)
                ]
                if normalize_quartet_gains or not preserve_existing:
                    clean_g = [_quantize_quartet_gain(x) for x in clean_g]
                strict = _require_bool(st.get("strict", False), f"presets.{pid}.quartet_eq.strict")
                q_hf = _require_enum(st.get("hf", "off"), constants.VALID_QUARTET_HF, f"presets.{pid}.quartet_eq.hf")
                q_lf = _require_enum(st.get("lf", "off"), constants.VALID_QUARTET_LF, f"presets.{pid}.quartet_eq.lf")
                out_st.update({"gains": clean_g, "strict": strict, "hf": q_hf, "lf": q_lf})
            elif eng == "builtin_mojo2_eq":
                for bk in ("g20", "g125", "g3k", "g20k"):
                    out_st[bk] = _require_int(st.get(bk, 0), f"presets.{pid}.mojo2_uhd_dsp.{bk}", -9, 9)
                out_st["fit"] = _require_int(st.get("fit", 2), f"presets.{pid}.mojo2_uhd_dsp.fit", 0, 2)
            elif eng == "builtin_rme_loudness":
                out_st["style"] = _require_enum(st.get("style", "rme"), constants.VALID_RME_STYLES, f"presets.{pid}.rme_loudness.style")
                out_st["bass_db"] = _require_float(st.get("bass_db", 7.0), f"presets.{pid}.rme_loudness.bass_db", 0.0, 10.0)
                out_st["treble_db"] = _require_float(st.get("treble_db", 7.0), f"presets.{pid}.rme_loudness.treble_db", 0.0, 10.0)
                out_st["ref_db"] = _require_float(st.get("ref_db", -30.0), f"presets.{pid}.rme_loudness.ref_db", -90.0, -20.0)
                out_st["source"] = _require_enum(st.get("source", "auto"), constants.VALID_RME_SOURCES, f"presets.{pid}.rme_loudness.source")
                out_st["manual_vol_db"] = _require_float(st.get("manual_vol_db", -25.0), f"presets.{pid}.rme_loudness.manual_vol_db", -120.0, 0.0)
            elif eng == "builtin_linkwitz":
                out_st["f0"] = _require_float(st.get("f0", 80.0), f"presets.{pid}.linkwitz_transform.f0", 10.0, 500.0)
                out_st["q0"] = _require_float(st.get("q0", 0.707), f"presets.{pid}.linkwitz_transform.q0", 0.2, 5.0)
                out_st["fp"] = _require_float(st.get("fp", 40.0), f"presets.{pid}.linkwitz_transform.fp", 10.0, 500.0)
                out_st["qp"] = _require_float(st.get("qp", 0.707), f"presets.{pid}.linkwitz_transform.qp", 0.2, 5.0)
            elif eng == "builtin_tape":
                out_st["drive"] = _require_float(st.get("drive", 0.5), f"presets.{pid}.analog_tape.drive", 0.0, 1.0)
                out_st["sat"] = _require_float(st.get("sat", 0.8), f"presets.{pid}.analog_tape.sat", 0.0, 1.0)
                out_st["width"] = _require_float(st.get("width", 0.17), f"presets.{pid}.analog_tape.width", 0.0, 0.96)
                out_st["mix"] = _require_float(st.get("mix", 0.25), f"presets.{pid}.analog_tape.mix", 0.0, 1.0)
                out_st["asym"] = _require_float(st.get("asym", 0.03), f"presets.{pid}.analog_tape.asym", -0.15, 0.15)
                spd = _require_int(st.get("speed", 15), f"presets.{pid}.analog_tape.speed", 0, 30)
                if spd not in constants.VALID_TAPE_SPEEDS:
                    raise ValueError(tr("{field} must be 0, 15, or 30", field=f"presets.{pid}.analog_tape.speed"))
                out_st["speed"] = spd
            elif eng == "builtin_tube_300b":
                out_st["drive"] = _require_float(st.get("drive", 0.35), f"presets.{pid}.tube_300b.drive", 0.0, 1.0)
                out_st["mix"] = _require_float(st.get("mix", 0.50), f"presets.{pid}.tube_300b.mix", 0.0, 1.0)
            elif eng == "builtin_pass_h2":
                out_st["level_pct"] = _require_float(st.get("level_pct", 0.5), f"presets.{pid}.pass_h2.level_pct", 0.0, 5.0)
                out_st["polarity"] = _require_enum(st.get("polarity", "neg"), constants.VALID_H2_POLARITIES, f"presets.{pid}.pass_h2.polarity")
            elif eng == "builtin_pultec":
                lf_f = _require_int(st.get("lf_freq", 60), f"presets.{pid}.pultec_eqp1a.lf_freq", 20, 100)
                if lf_f not in constants.VALID_PULTEC_LF_FREQS:
                    raise ValueError(tr("{field} must be 20, 30, 60, or 100", field=f"presets.{pid}.pultec_eqp1a.lf_freq"))
                hf_f = _require_int(st.get("hf_freq", 10000), f"presets.{pid}.pultec_eqp1a.hf_freq", 3000, 16000)
                if hf_f not in constants.VALID_PULTEC_HF_FREQS:
                    raise ValueError(tr(
                        "{field} must be 3000, 4000, 5000, 8000, 10000, 12000, or 16000",
                        field=f"presets.{pid}.pultec_eqp1a.hf_freq",
                    ))
                hf_af = _require_int(st.get("hf_atten_freq", 10000), f"presets.{pid}.pultec_eqp1a.hf_atten_freq", 5000, 20000)
                if hf_af not in constants.VALID_PULTEC_HF_ATTEN_FREQS:
                    raise ValueError(tr("{field} must be 5000, 10000, or 20000", field=f"presets.{pid}.pultec_eqp1a.hf_atten_freq"))
                out_st["lf_freq"] = lf_f
                out_st["lf_boost"] = _require_float(st.get("lf_boost", 0.0), f"presets.{pid}.pultec_eqp1a.lf_boost", 0.0, 10.0)
                out_st["lf_atten"] = _require_float(st.get("lf_atten", 0.0), f"presets.{pid}.pultec_eqp1a.lf_atten", 0.0, 10.0)
                out_st["hf_freq"] = hf_f
                out_st["hf_boost"] = _require_float(st.get("hf_boost", 0.0), f"presets.{pid}.pultec_eqp1a.hf_boost", 0.0, 10.0)
                out_st["hf_bw"] = _require_float(st.get("hf_bw", 5.0), f"presets.{pid}.pultec_eqp1a.hf_bw", 0.0, 10.0)
                out_st["hf_atten_freq"] = hf_af
                out_st["hf_atten"] = _require_float(st.get("hf_atten", 0.0), f"presets.{pid}.pultec_eqp1a.hf_atten", 0.0, 10.0)
            elif eng == "builtin_neve_1073":
                out_st["drive"] = _require_float(st.get("drive", 0.45), f"presets.{pid}.neve_1073.drive", 0.0, 1.0)
                out_st["mix"] = _require_float(st.get("mix", 0.65), f"presets.{pid}.neve_1073.mix", 0.0, 1.0)
            elif eng == "builtin_otl_hd820":
                out_st["r_out"] = _require_float(st.get("r_out", 43.0), f"presets.{pid}.otl_hd820.r_out", 0.0, 120.0)
                out_st["load"] = _require_enum(st.get("load", "hd820"), constants.VALID_OTL_LOADS, f"presets.{pid}.otl_hd820.load")
                out_st["load_ohms"] = _require_float(st.get("load_ohms", 300.0), f"presets.{pid}.otl_hd820.load_ohms", 16.0, 1000.0)
                out_st["peak_ohms"] = _require_float(st.get("peak_ohms", 480.0), f"presets.{pid}.otl_hd820.peak_ohms", 16.0, 2000.0)
                out_st["peak_hz"] = _require_float(st.get("peak_hz", 100.0), f"presets.{pid}.otl_hd820.peak_hz", 20.0, 300.0)
            elif eng == "builtin_r2r_dac":
                out_st["model"] = _require_enum(st.get("model", "tda1541a"), constants.VALID_R2R_MODELS, f"presets.{pid}.r2r_dac.model")
                out_st["mode"] = _require_enum(st.get("mode", "nos"), constants.VALID_R2R_MODES, f"presets.{pid}.r2r_dac.mode")
                out_st["mix"] = _require_float(st.get("mix", 1.0), f"presets.{pid}.r2r_dac.mix", 0.0, 1.0)
                out_st["tolerance"] = _require_float(st.get("tolerance", 0.5), f"presets.{pid}.r2r_dac.tolerance", 0.0, 1.0)
                out_st["output_stage"] = _require_float(st.get("output_stage", 0.5), f"presets.{pid}.r2r_dac.output_stage", 0.0, 1.0)
            elif eng == "builtin_shellac_78":
                out_st["model"] = _require_enum(st.get("model", "orthophonic_1926"), constants.VALID_SHELLAC_MODELS, f"presets.{pid}.shellac_78.model")
                out_st["needle"] = _require_enum(st.get("needle", "medium"), constants.VALID_SHELLAC_NEEDLES, f"presets.{pid}.shellac_78.needle")
                out_st["level_db"] = _require_float(st.get("level_db", 0.0), f"presets.{pid}.shellac_78.level_db", -6.0, 6.0)
                for key in ("noise", "crackle", "wow"):
                    out_st[key] = _require_float(st.get(key, 1.0), f"presets.{pid}.shellac_78.{key}", 0.0, 2.0)
            elif eng == "builtin_turntable_vinyl":
                out_st["model"] = _require_enum(st.get("model", "lp12_mc"), constants.VALID_TURNTABLE_MODELS, f"presets.{pid}.turntable_vinyl.model")
                out_st["mix"] = _require_float(st.get("mix", 0.70), f"presets.{pid}.turntable_vinyl.mix", 0.0, 1.0)
                out_st["groove"] = _require_float(st.get("groove", 0.35), f"presets.{pid}.turntable_vinyl.groove", 0.0, 1.0)
                out_st["crosstalk"] = _require_float(st.get("crosstalk", 0.75), f"presets.{pid}.turntable_vinyl.crosstalk", 0.0, 1.0)
                out_st["subsonic"] = _require_int(st.get("subsonic", 0), f"presets.{pid}.turntable_vinyl.subsonic", 0, 1)
                out_st["defects"] = _require_float(st.get("defects", 0.0), f"presets.{pid}.turntable_vinyl.defects", 0.0, 1.0)
                out_st["wow"] = _require_float(st.get("wow", 0.0), f"presets.{pid}.turntable_vinyl.wow", 0.0, 1.0)
            elif eng == "builtin_crossfeed":
                lvl = _require_enum(st.get("level", "low"), constants.VALID_CROSSFEED, f"presets.{pid}.crossfeed.level")
                out_st["level"] = lvl
            elif eng == "builtin_brir":
                room = _require_enum(st.get("room", "reference_room"), constants.VALID_BRIR_ROOMS, f"presets.{pid}.brir.room")
                head = _require_enum(st.get("head", "ku100"), constants.VALID_BRIR_HEADS, f"presets.{pid}.brir.head")
                wav = st.get("wav_file", "")
                if not isinstance(wav, str):
                    raise ValueError(tr("{field} must be a string", field=f"presets.{pid}.brir.wav_file"))
                if wav != "" and not _is_safe_brir_wav(wav):
                    raise ValueError(tr("{field} must be a valid .wav filename", field=f"presets.{pid}.brir.wav_file"))
                mix = _require_float(st.get("mix", 1.0), f"presets.{pid}.brir.mix", 0.0, 1.0)
                amb = _require_float(st.get("ambience", 1.0), f"presets.{pid}.brir.ambience", 0.0, 1.0)
                ang = _require_float(st.get("angle_deg", 30.0), f"presets.{pid}.brir.angle_deg", 15.0, 45.0)
                if enabled and mix > 0.0 and room == "custom":
                    if not wav:
                        raise ValueError(tr("{field} requires a valid .wav file when Custom room is selected", field=f"presets.{pid}.brir"))
                    if check_files:
                        wp = constants.BRIR_DIR / wav
                        if wp.is_symlink() or not wp.is_file():
                            raise ValueError(tr(
                                "Custom WAV file specified in {field} does not exist or is unreadable: {file}",
                                field=f"presets.{pid}.brir", file=wav,
                            ))
                out_st.update({"room": room, "head": head, "wav_file": wav, "mix": mix, "ambience": amb, "angle_deg": ang})
            elif eng == "builtin_loudness_match":
                out_st["dsp_auto_gain"] = _require_bool(
                    st.get("dsp_auto_gain", True), f"presets.{pid}.loudness_match.dsp_auto_gain"
                )
                out_st["track_mode"] = _require_enum(
                    st.get("track_mode", "off"), constants.VALID_LOUDNESS_MODES, f"presets.{pid}.loudness_match.track_mode"
                )
                out_st["target_lufs"] = _require_float(
                    st.get("target_lufs", -18.0), f"presets.{pid}.loudness_match.target_lufs", -23.0, -14.0
                )
                out_st["prevent_clipping"] = _require_bool(
                    st.get("prevent_clipping", True), f"presets.{pid}.loudness_match.prevent_clipping"
                )
            elif eng == "builtin_deemph":
                mode = _require_enum(st.get("mode", "auto_min"), constants.VALID_DEEMPH, f"presets.{pid}.deemphasis.mode")
                out_st["mode"] = mode
            elif eng == "builtin_peq":
                mode = _require_enum(st.get("mode", "minimum"), constants.VALID_PEQ_MODES, f"presets.{pid}.peq.mode")
                out_st["mode"] = mode
            else:
                opt = item.get("options")
                if isinstance(opt, dict) and opt.get("key"):
                    okey = str(opt["key"])
                    choices = {str(c["value"]) for c in (opt.get("choices") or []) if isinstance(c, dict) and "value" in c}
                    val = st.get(okey, opt.get("default", ""))
                    if choices:
                        val = _require_enum(val, choices, f"presets.{pid}.{fid}.{okey}")
                    elif not isinstance(val, str):
                        raise ValueError(tr("{field} must be a string", field=f"presets.{pid}.{fid}.{okey}"))
                    elif any(0xD800 <= ord(c) <= 0xDFFF for c in val):
                        raise ValueError(tr("{field} contains invalid Unicode surrogate characters", field=f"presets.{pid}.{fid}.{okey}"))
                    out_st[okey] = val

            if preserve_existing and fid in raw_eff:
                dropped_keys = [k for k in st.keys() if k not in out_st]
                if dropped_keys:
                    raise ValueError(tr(
                        "{field} contains parameters that the current effects catalog cannot preserve: {fields} (original file kept unchanged)",
                        field=f"presets.{pid}.effects.{fid}", fields=", ".join(dropped_keys),
                    ))

            if eng == "builtin_otl_hd820":
                drop_unused_load(out_st)
            elif eng == "builtin_rme_loudness":
                drop_usual_style(out_st)
            clean_eff[fid] = out_st

        if enforce_mutex:
            _validate_preset_switch_rules(pid, name, clean_eff, catalog)

        clean_pr: dict = {
            "name": name,
            "headroom_db": headroom_db,
            "effects": clean_eff,
        }
        if headroom_auto and abs(headroom_db - (-4.5)) <= 1e-9:
            clean_pr["headroom_auto"] = True
        clean_presets[pid] = clean_pr

    default_preset = raw_cfg.get("default_preset")
    if not isinstance(default_preset, str) or default_preset not in clean_presets:
        raise ValueError(tr("default_preset must refer to an existing preset"))

    if "device_bindings" in raw_cfg:
        raw_bindings = raw_cfg["device_bindings"]
        if not isinstance(raw_bindings, dict) or len(raw_bindings) > 256:
            raise ValueError(tr("device_bindings must be an object (maximum 256 entries)"))
    else:
        raw_bindings = {}
    clean_bindings: dict[str, str] = {}
    for mac, pid in raw_bindings.items():
        if not isinstance(mac, str) or not constants.MAC_RE.match(mac.strip()):
            raise ValueError(tr("Invalid player MAC address: {mac}", mac=repr(mac)))
        if not isinstance(pid, str) or pid not in clean_presets:
            raise ValueError(tr("Player {mac} is bound to a nonexistent preset: {preset}", mac=mac, preset=repr(pid)))
        norm_mac = mac.strip().lower()
        if norm_mac in clean_bindings and clean_bindings[norm_mac] != pid:
            raise DeviceConflictError(tr(
                "device_bindings contains conflicting duplicate bindings for player {mac} ({first} and {preset}) (original file kept unchanged)",
                mac=norm_mac, first=repr(clean_bindings[norm_mac]), preset=repr(pid),
            ))
        clean_bindings[norm_mac] = pid

    if "device_max_rates" in raw_cfg:
        raw_rates = raw_cfg["device_max_rates"]
        if not isinstance(raw_rates, dict) or len(raw_rates) > 256:
            raise ValueError(tr("device_max_rates must be an object (maximum 256 entries)"))
    else:
        raw_rates = {}
    clean_rates: dict[str, int] = {}
    for mac, rval in raw_rates.items():
        if not isinstance(mac, str) or not constants.MAC_RE.match(mac.strip()):
            raise ValueError(tr("Invalid player MAC address: {mac}", mac=repr(mac)))
        r = _require_int(rval, f"device_max_rates.{mac}", 44100, 768000)
        norm_mac = mac.strip().lower()
        if norm_mac in clean_rates and clean_rates[norm_mac] != r:
            raise DeviceConflictError(tr(
                "device_max_rates contains conflicting duplicate rate limits for player {mac} ({first} and {second}) (original file kept unchanged)",
                mac=norm_mac, first=clean_rates[norm_mac], second=r,
            ))
        clean_rates[norm_mac] = r

    if "custom_devices" in raw_cfg:
        raw_custom = raw_cfg["custom_devices"]
        if not isinstance(raw_custom, list) or len(raw_custom) > 128:
            raise ValueError(tr("custom_devices must be an array (maximum 128 entries)"))
    else:
        raw_custom = []
    clean_custom: list[dict] = []
    for idx, d in enumerate(raw_custom):
        if not isinstance(d, dict):
            raise ValueError(tr("{field} must be an object", field=f"custom_devices[{idx}]"))
        if preserve_existing:
            extra_dev = [k for k in d.keys() if k not in {"mac", "name"}]
            if extra_dev:
                raise ValueError(tr(
                    "{field} contains fields that this version cannot preserve: {fields} (original file kept unchanged)",
                    field=f"custom_devices[{idx}]", fields=", ".join(extra_dev),
                ))
        mac = d.get("mac", "")
        if not isinstance(mac, str) or not constants.MAC_RE.match(mac.strip()):
            raise ValueError(tr("{field} has an invalid MAC address: {mac}", field=f"custom_devices[{idx}].mac", mac=repr(mac)))
        dname = _require_safe_text(d.get("name", mac), f"custom_devices[{idx}].name", 80)
        clean_custom.append({"mac": mac.strip().lower(), "name": dname})

    return {
        "version": constants.CURRENT_PROFILE_VERSION,
        "default_preset": default_preset,
        "device_bindings": clean_bindings,
        "device_max_rates": clean_rates,
        "custom_devices": clean_custom,
        "presets": clean_presets,
    }
