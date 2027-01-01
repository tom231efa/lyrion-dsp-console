"""Default parameters of every built-in effect: the single source for migration, validation and signatures."""

from .i18n import tr

EFFECT_DEFAULTS: dict[str, dict] = {
    "wta_upsampler": {"mode": "pcm192", "taps": 4194304, "window": "wta", "shaper": "auto", "dsd_modulator": "clans-7"},
    "chord_voicing": {"voicing": "wta-warm-iir"},
    "dsd_plus": {"mode": "dsd-30k"},
    "peq": {"mode": "minimum"},
    "crossfeed": {"level": "low"},
    "brir": {
        "room": "reference_room", "head": "ku100", "wav_file": "",
        "mix": 1.0, "ambience": 1.0, "angle_deg": 30.0,
    },
    "headphone_target": {"model": "hd820", "target": "auto", "strength": 1.0, "bass_db": 0.0},
    "speaker_xtc": {"mode": "regularized", "span_deg": 30.0, "strength": 0.6},
    "stereo_field": {"width_db": 4.0, "centre": 0.0},
    "speaker_phase": {
        "xo1_hz": 2500.0, "xo1_order": 4, "xo2_hz": 300.0, "xo2_order": 0,
        "box": "none", "box_hz": 45.0, "box_q": 0.707,
    },
    "loudness_match": {"dsp_auto_gain": True, "track_mode": "off", "target_lufs": -18.0, "prevent_clipping": True},
    "deemphasis": {"mode": "auto_min"},
    "mojo2_uhd_dsp": {"g20": 0, "g125": 0, "g3k": 0, "g20k": 0, "fit": 2},
    "quartet_eq": {"gains": [0.0] * 10, "strict": False, "hf": "off", "lf": "off"},
    "rme_loudness": {"style": "rme", "bass_db": 7.0, "treble_db": 7.0, "ref_db": -30.0, "source": "auto", "manual_vol_db": -25.0},
    "linkwitz_transform": {"f0": 80.0, "q0": 0.707, "fp": 40.0, "qp": 0.707},
    "analog_tape": {"drive": 0.5, "sat": 0.8, "width": 0.17, "mix": 0.25, "asym": 0.03, "speed": 15},
    "tube_300b": {"drive": 0.35, "mix": 0.50},
    "pass_h2": {"level_pct": 0.5, "polarity": "neg"},
    "pultec_eqp1a": {
        "lf_freq": 60, "lf_boost": 0.0, "lf_atten": 0.0,
        "hf_freq": 10000, "hf_boost": 0.0, "hf_bw": 5.0,
        "hf_atten_freq": 10000, "hf_atten": 0.0,
    },
    "neve_1073": {"drive": 0.45, "mix": 0.65},
    "otl_hd820": {"r_out": 43.0, "load": "hd820", "load_ohms": 300.0, "peak_ohms": 480.0, "peak_hz": 100.0},
    "r2r_dac": {"model": "tda1541a", "mode": "nos", "mix": 1.0, "tolerance": 0.5, "output_stage": 0.5},
    "turntable_vinyl": {
        "model": "lp12_mc", "mix": 0.70, "groove": 0.35,
        "crosstalk": 0.75, "subsonic": 0, "defects": 0.0, "wow": 0.0,
    },
    "shellac_78": {"model": "orthophonic_1926", "needle": "medium", "level_db": 0.0, "noise": 1.0, "crackle": 1.0, "wow": 1.0},
}

def drop_unused_load(st: dict) -> None:
    """The headphone on the OTL card: its own values count for "custom" only, and the HD 820 goes without saying.
    Presets that never chose another one stay as releases up to 1.3.2 wrote them and can be read by those."""
    if st.get("load") != "custom":
        for key in ("load_ohms", "peak_ohms", "peak_hz"):
            st.pop(key, None)
    if st.get("load") == "hd820":
        del st["load"]


def drop_usual_style(st: dict) -> None:
    """The curve on the dynamic loudness card: that of the RME goes without saying, as releases up to 1.3.3 know no other."""
    if st.get("style") == "rme":
        del st["style"]


# Wet mix and ambience written by profile versions up to 12. The rooms of those versions were mixed on another scale.
_BRIR_OLD_MIX = (0.70, 0.75)
_BRIR_OLD_AMBIENCE = 0.50


def fill_effect_defaults(fid: str, st: dict) -> None:
    """Add absent keys only; existing values stay as they are, even malformed ones (validation reports those)."""
    for key, val in EFFECT_DEFAULTS.get(fid, {}).items():
        st.setdefault(key, list(val) if isinstance(val, list) else val)


def upgrade_brir_v13(st: dict) -> None:
    """Profile v13: the synthetic rooms were rebuilt so that 1.0 / 1.0 is the natural room. Untouched old defaults
    move there; anything the user dialled in, and every imported WAV, keeps its values."""
    if st.get("room", "reference_room") == "custom":
        # Absent keys meant the old defaults; keep an imported room sounding as before.
        st.setdefault("mix", _BRIR_OLD_MIX[0])
        st.setdefault("ambience", _BRIR_OLD_AMBIENCE)
        return
    mix, amb = st.get("mix", _BRIR_OLD_MIX[0]), st.get("ambience", _BRIR_OLD_AMBIENCE)
    if mix in _BRIR_OLD_MIX and amb == _BRIR_OLD_AMBIENCE:
        st["mix"], st["ambience"] = 1.0, 1.0
    else:
        st.setdefault("mix", _BRIR_OLD_MIX[0])
        st.setdefault("ambience", _BRIR_OLD_AMBIENCE)


def upgrade_preset_v14(pid: str, preset: dict, peq_mode: str = "linear") -> None:
    """Profile v14: the equaliser starts in minimum phase, and one signature preset got a more accurate name. A preset
    that already uses the equaliser keeps the mode it was heard with; so does any name the user chose."""
    st = (preset.get("effects") or {}).get("peq")
    if isinstance(st, dict):
        if st.get("enabled") is True:
            st.setdefault("mode", peq_mode)
        elif st.get("mode", "linear") == "linear":
            st["mode"] = "minimum"
    if pid == "meridian_apodizing" and preset.get("name") == "Meridian · Apodizing 消振铃":
        preset["name"] = "Meridian · Apodizing 无前振铃"


def upgrade_chamber_v15(effects: dict) -> None:
    """Profile v15: the chamber correction of the HD 820 left the OTL card and is a choice of the headphone target now.
    A preset that used it sounds as before."""
    otl = effects.get("otl_hd820")
    if not isinstance(otl, dict):
        return
    pct = otl.pop("chamber_pct", 50.0)
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0.0 <= pct <= 100.0:
        raise ValueError(tr("otl_hd820.chamber_pct must be a number between 0 and 100"))
    if otl.get("enabled") is not True or pct <= 1e-9:
        return
    target = effects.setdefault("headphone_target", {})
    if not isinstance(target, dict) or not isinstance(target.get("enabled", False), bool):
        raise ValueError(tr("Headphone target curve configuration or enabled flag is invalid"))
    from .field_effects import clean_field_params
    old = clean_field_params("headphone_target", target, "headphone_target")
    if otl.get("r_out", 43.0) == 0:  # the card was on for the correction alone
        otl["enabled"] = False
    if target.get("enabled") and old["strength"] > 0:
        return  # the curve of another headphone
    bass = old["bass_db"] if target.get("enabled") else 0.0
    target.update(enabled=True, model="hd820", target="chamber", strength=pct / 100.0, bass_db=bass)
