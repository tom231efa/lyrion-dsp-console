"""Default signature DSP presets and initial v15 configuration builder."""


def make_preset(
    name: str,
    headroom_db: float = -4.5,
    up_on: bool = True,
    mode: str = "pcm192",
    taps: int = 4194304,
    voicing_on: bool = False,
    voicing: str = "wta-warm-iir",
    mojo2_on: bool = False,
    xfeed_on: bool = False,
    window: str = "wta",
) -> dict:
    return {
        "name": name,
        "headroom_db": headroom_db,
        "effects": {
            "wta_upsampler": {
                "enabled": up_on,
                "mode": mode,
                "taps": taps,
                "window": window,
                "shaper": "auto",
            },
            "chord_voicing": {
                "enabled": voicing_on,
                "voicing": voicing,
            },
            "dsd_plus": {
                "enabled": up_on,
                "mode": "dsd-30k",
            },
            "rme_loudness": {
                "enabled": False,
                "bass_db": 7.0,
                "treble_db": 7.0,
                "ref_db": -30.0,
                "source": "auto",
                "manual_vol_db": -25.0,
            },
            "linkwitz_transform": {
                "enabled": False,
                "f0": 80.0,
                "q0": 0.707,
                "fp": 40.0,
                "qp": 0.707,
            },
            "analog_tape": {
                "enabled": False,
                "drive": 0.5,
                "sat": 0.8,
                "width": 0.17,
                "mix": 1.0,
                "asym": 0.0,
                "speed": 15,
            },
            "tube_300b": {
                "enabled": False,
                "drive": 0.35,
                "mix": 1.0,
            },
            "pass_h2": {
                "enabled": False,
                "level_pct": 0.5,
                "polarity": "neg",
            },
            "pultec_eqp1a": {
                "enabled": False,
                "lf_freq": 60,
                "lf_boost": 0.0,
                "lf_atten": 0.0,
                "hf_freq": 10000,
                "hf_boost": 0.0,
                "hf_bw": 5.0,
                "hf_atten_freq": 10000,
                "hf_atten": 0.0,
            },
            "neve_1073": {
                "enabled": False,
                "drive": 0.45,
                "mix": 1.0,
            },
            "otl_hd820": {
                "enabled": False,
                "r_out": 43.0,
            },
            "r2r_dac": {
                "enabled": False,
                "model": "tda1541a",
                "mode": "nos",
                "mix": 1.0,
                "tolerance": 0.5,
                "output_stage": 0.5,
            },
            "turntable_vinyl": {
                "enabled": False,
                "model": "lp12_mc",
                "mix": 1.0,
                "groove": 0.35,
                "crosstalk": 1.0,
                "subsonic": 0,
                "defects": 0.0,
                "wow": 0.0,
            },
            "quartet_eq": {
                "enabled": False,
                "gains": [0.0] * 10,
                "strict": False,
                "hf": "off",
                "lf": "off",
            },
            "mojo2_uhd_dsp": {
                "enabled": mojo2_on,
                "g20": 0,
                "g125": 0,
                "g3k": 0,
                "g20k": 0,
                "fit": 2,
            },
            "crossfeed": {
                "enabled": xfeed_on,
                "level": "low",
            },
            "brir": {
                "enabled": False,
                "room": "reference_room",
                "head": "ku100",
                "wav_file": "",
                "mix": 1.0,
                "ambience": 1.0,
                "angle_deg": 30.0,
            },
            "loudness_match": {
                "enabled": False,
                "dsp_auto_gain": True,
                "track_mode": "off",
                "target_lufs": -18.0,
                "prevent_clipping": True,
            },
            "deemphasis": {
                "enabled": up_on,
                "mode": "auto_min",
            },
            "phase_invert": {
                "enabled": False,
            },
        },
    }


CHORD_SIGNATURE_PRESETS = {
    "dave_ref": make_preset("DAVE · 164k reference", -4.5, True, "pcm192", 164000, True, "wta-hf", False, False),
}

BRAND_SIGNATURE_PRESETS = {
    "meridian_apodizing": make_preset("Meridian · Apodizing (no pre-ringing)", -4.5, True, "pcm192", 4194304, False, "wta-ref", False, False, "apodizing"),
}


def _build_analog_signature_presets() -> dict[str, dict]:
    p_300b = make_preset("HD 820 · flagship 300B warm", -4.5, True, "pcm768", 16777216, False, "wta-ref", False, True, "wta")
    p_300b["effects"]["tube_300b"] = {"enabled": True, "drive": 0.35, "mix": 1.0}
    p_300b["effects"]["otl_hd820"] = {"enabled": True, "r_out": 43.0}
    p_300b["effects"]["headphone_target"] = {"enabled": True, "model": "hd820", "target": "chamber", "strength": 0.5, "bass_db": 0.0}
    p_300b["effects"]["crossfeed"] = {"enabled": True, "level": "meier-gentle"}

    p_master = make_preset("HD 820 · Pultec + Neve mastering", -4.5, True, "pcm768", 16777216, False, "wta-ref", False, True, "wta")
    p_master["effects"]["neve_1073"] = {"enabled": True, "drive": 0.45, "mix": 1.0}
    p_master["effects"]["pultec_eqp1a"] = {
        "enabled": True,
        "lf_freq": 20, "lf_boost": 2.5, "lf_atten": 2.5,
        "hf_freq": 12000, "hf_boost": 2.0, "hf_bw": 5.0,
        "hf_atten_freq": 20000, "hf_atten": 0.0,
    }
    p_master["effects"]["headphone_target"] = {"enabled": True, "model": "hd820", "target": "chamber", "strength": 0.75, "bass_db": 0.0}
    p_master["effects"]["crossfeed"] = {"enabled": True, "level": "meier-gentle"}

    return {
        "hd820_300b": p_300b,
        "hd820_mastering": p_master,
    }


ANALOG_SIGNATURE_PRESETS = _build_analog_signature_presets()


def _build_turntable_signature_presets() -> dict[str, dict]:
    p_lp12 = make_preset("Linn LP12 · clean vinyl", -4.5, True, "pcm768", 16777216, False, "wta-ref", False, False, "wta")
    p_lp12["effects"]["turntable_vinyl"] = {
        "enabled": True,
        "model": "lp12_mc",
        "mix": 1.0,
        "groove": 0.35,
        "crosstalk": 1.0,
        "subsonic": 0,
        "defects": 0.0,
        "wow": 0.0,
    }

    p_spu = make_preset("Garrard 301 · SPU classic vinyl", -4.5, True, "pcm768", 16777216, False, "wta-ref", False, False, "wta")
    p_spu["effects"]["turntable_vinyl"] = {
        "enabled": True,
        "model": "garrard_spu",
        "mix": 1.0,
        "groove": 0.45,
        "crosstalk": 1.0,
        "subsonic": 0,
        "defects": 0.35,
        "wow": 0.50,
    }

    # An outside horn and a steel needle over loudspeakers. Cut 5 dB hot, as most music is mastered that much below the
    # level the surface noise was measured against. The record has seen a hundred plays (+2.5 dB of ticks) and its hole
    # is off centre by 0.3 mm. Nothing above 4 kHz is left of the music, so the short filter does.
    p_78 = make_preset("Shellac record · 1910 horn gramophone", -6.0, True, "pcm192", 1048576, False, "wta-ref", False, False, "wta")
    p_78["effects"]["shellac_78"] = {
        "enabled": True, "model": "acoustic_1910", "needle": "loud", "level_db": 5.0, "noise": 1.0, "crackle": 1.2, "wow": 1.5,
    }

    return {
        "vinyl_lp12": p_lp12,
        "vinyl_garrard_spu": p_spu,
        "shellac_78": p_78,
    }


TURNTABLE_SIGNATURE_PRESETS = _build_turntable_signature_presets()


def _build_r2r_signature_presets() -> dict[str, dict]:
    p_tda = make_preset("TDA1541A · NOS classic tone", -4.5, True, "pcm768", 4194304, False, "wta-ref", False, False, "wta")
    p_tda["effects"]["r2r_dac"] = {
        "enabled": True,
        "model": "tda1541a",
        "mode": "nos",
        "mix": 1.0,
        "tolerance": 0.5,
        "output_stage": 0.5,
    }

    return {
        "r2r_tda1541a_nos": p_tda,
    }


R2R_SIGNATURE_PRESETS = _build_r2r_signature_presets()


def _build_brir_signature_presets() -> dict[str, dict]:
    p_brir = make_preset("HD 820 · monitor soundstage BRIR", -4.5, True, "pcm768", 4194304, False, "wta-ref", False, False, "wta")
    p_brir["effects"]["brir"] = {
        "enabled": True,
        "room": "reference_room",
        "head": "ku100",
        "wav_file": "",
        "mix": 1.0,
        "ambience": 1.0,
        "angle_deg": 30.0,
    }
    # The built-in rooms are tonally neutral, so the headphone sets the balance: bring it to a known curve.
    p_brir["effects"]["headphone_target"] = {
        "enabled": True, "model": "hd820", "target": "auto", "strength": 1.0, "bass_db": 0.0,
    }
    p_brir["effects"]["loudness_match"] = {
        "enabled": True,
        "dsp_auto_gain": True,
        "track_mode": "off",
        "target_lufs": -18.0,
        "prevent_clipping": True,
    }
    return {"hd820_brir_studio": p_brir}


BRIR_SIGNATURE_PRESETS = _build_brir_signature_presets()

DEFAULT_CONFIG = {
    "version": 15,
    "default_preset": "pcm_768k",
    "device_bindings": {},
    "custom_devices": [],
    "presets": {
        # A player that takes less than 768 kHz gets the highest rate it can play, so one plain preset serves them all
        "pcm_768k": make_preset("Clean upsampling · 768k", -4.5, True, "pcm768", 16777216, False, "wta-ref", False, False),
        "bitperfect": make_preset("Bit-perfect", 0.0, False, "pcm192", 1048576, False, "wta-ref", False, False),
        **BRIR_SIGNATURE_PRESETS,
        "headphone_warm": make_preset("Warm headphones", -4.5, True, "pcm384", 4194304, True, "wta-warm", False, True),
        **ANALOG_SIGNATURE_PRESETS,
        **CHORD_SIGNATURE_PRESETS,
        **BRAND_SIGNATURE_PRESETS,
        **R2R_SIGNATURE_PRESETS,
        **TURNTABLE_SIGNATURE_PRESETS,
    },
}
