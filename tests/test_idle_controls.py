#!/usr/bin/env python3
"""The panel and the pipeline take some controls for idle, such as the model of an effect whose mix is zero: turning them
does not start the track anew, and the engine is told a fixed value. Here the engine gets them as they are and has to agree.
Needs numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_idle_controls
"""

import json
import unittest
from unittest import mock
import wave

try:
    import numpy as np
except ImportError:
    np = None

from tests import test_engine, test_join_plan
from tests.test_effect_schema import effect_defaults, web_constants
from dsp_app import effective_rules
from hifi_pipeline import settings


def options(fid: str, p: dict) -> list[str]:
    """The engine's options for an effect, with nothing left out."""
    def listed(*keys):
        return ",".join(f"{p[k]:.9f}" if isinstance(p[k], float) else str(p[k]) for k in keys)

    if fid == "wta_upsampler":
        return ["--window", p["window"], "--taps", p["taps"], "--beta", p.get("beta", 22.0)]
    if fid == "brir":
        return ["--brir", listed("room", "mix", "ambience", "angle_deg"), *(["--brir-wav", p["wav_file"]] if p["room"] == "custom" else ["--brir-head", p["head"]])]
    if fid == "mojo2_uhd_dsp":
        return ["--mojo2-eq", listed("g20", "g125", "g3k", "g20k"), "--mojo2-fit", p["fit"]]
    if fid == "quartet_eq":
        return ["--quartet-eq", ",".join(map(str, p["gains"])), "--quartet-hf", p["hf"], "--quartet-lf", p["lf"], *(["--quartet-strict"] if p["strict"] else [])]
    if fid == "loudness_match":
        return ["--loudness-match", f"{int(p['dsp_auto_gain'])},0,na,{p['target_lufs']},na,{p['track_mode']}"]
    if fid == "headphone_target":
        return ["--headphone-eq", f"{p['model']}_{p['target'].replace('auto', 'harman')},{listed('strength', 'bass_db')}"]
    if fid == "speaker_phase":  # the engine has no crossover or box that is off
        xo = [f"{p[f'xo{n}_hz']}:{p[f'xo{n}_order']}" for n in (1, 2) if p[f"xo{n}_order"]]
        return [*(["--xo-phase", ",".join(xo)] if xo else []), *(["--box-phase", listed("box", "box_hz", "box_q")] if p["box"] != "none" else [])]
    if fid == "rme_loudness":  # which has no option for the boosts in its second style
        return ["--rme-loudness", ("iso226," if p["style"] == "iso226" else listed("bass_db", "treble_db") + ",") + listed("ref_db", "manual_vol_db")]
    option, *keys = {
        "chord_voicing": ("--voicing", "voicing"), "linkwitz_transform": ("--linkwitz", "f0", "q0", "fp", "qp"),
        "speaker_xtc": ("--xtc", "mode", "span_deg", "strength"),
        "analog_tape": ("--tape", "drive", "sat", "width", "mix", "asym", "speed"),
        "neve_1073": ("--neve-1073", "drive", "mix"), "tube_300b": ("--tube-300b", "drive", "mix"), "pass_h2": ("--pass-h2", "level_pct", "polarity"),
        "pultec_eqp1a": ("--pultec", "lf_freq", "lf_boost", "lf_atten", "hf_freq", "hf_boost", "hf_bw", "hf_atten_freq", "hf_atten"),
        "r2r_dac": ("--r2r-dac", "model", "mode", "mix", "tolerance", "output_stage"),
        "turntable_vinyl": ("--turntable", "model", "mix", "groove", "crosstalk", "subsonic", "defects", "wow"),
        "shellac_78": ("--shellac", "model", "needle", "level_db", "noise", "crackle", "wow"),
    }[fid]
    return [option, listed(*keys)]


MUTE_RECORD = {"mix": 0.0, "crosstalk": 0.0}
# (effect, its settings, another value for controls that are idle there, settings of the upsampler)
IDLE = [
    ("pultec_eqp1a", {"lf_freq": 30, "lf_boost": 4.0, "hf_atten": 3.0}, {"hf_freq": 3000, "hf_bw": 0.0}, {}),
    ("pultec_eqp1a", {"lf_freq": 30, "hf_boost": 4.0}, {"hf_atten_freq": 5000}, {}),
    ("pultec_eqp1a", {}, {"lf_freq": 20, "hf_freq": 3000, "hf_bw": 0.0, "hf_atten_freq": 20000}, {}),
    ("pultec_eqp1a", {"hf_boost": 4.0}, {"lf_boost": 4e-6, "lf_atten": 4e-6, "hf_atten": 4e-6}, {}),
    ("neve_1073", {"mix": 0.0}, {"drive": 1.0}, {}),
    ("tube_300b", {"mix": 0.0}, {"drive": 1.0}, {}),
    ("pass_h2", {"level_pct": 0.0}, {"polarity": "pos"}, {}),
    ("analog_tape", {"mix": 0.0}, {"drive": 1.0, "sat": 0.0, "width": 0.9, "asym": -0.15, "speed": 30}, {}),
    ("turntable_vinyl", MUTE_RECORD, {"model": "emt_927", "groove": 1.0}, {}),
    ("r2r_dac", {"mix": 0.0}, {"model": "msb_select", "mode": "os", "tolerance": 1.0, "output_stage": 1.0}, {}),
    ("brir", {"mix": 0.0}, {"room": "concert_hall", "head": "fabian", "ambience": 0.0, "angle_deg": 45.0}, {}),
    ("brir", {"room": "studio_nearfield"}, {"angle_deg": 30.004}, {}),
    ("brir", {"room": "custom", "wav_file": "room.wav"}, {"angle_deg": 45.0, "head": "fabian"}, {}),
    ("mojo2_uhd_dsp", {"g3k": -5, "g20k": 9, "fit": 0}, {"fit": 1}, {}),
    ("mojo2_uhd_dsp", {}, {"fit": 0}, {}),
    ("quartet_eq", {"lf": "10"}, {"strict": True, "gains": [0.2, -0.24] + [0.0] * 8}, {}),
    ("quartet_eq", {"gains": [0.5, -3.5] + [0.0] * 8}, {"gains": [0.25, -3.25] + [0.0] * 8}, {}),
    ("linkwitz_transform", {"f0": 40.0}, {"f0": 60.0, "fp": 60.0}, {}),
    ("rme_loudness", {"source": "manual", "bass_db": 0.0, "treble_db": 0.0}, {"ref_db": -20.0, "manual_vol_db": -60.0}, {}),
    ("rme_loudness", {"source": "manual", "manual_vol_db": -10.0}, {"bass_db": 10.0, "treble_db": 1.0}, {}),
    ("rme_loudness", {"style": "iso226", "source": "manual"}, {"bass_db": 0.0, "treble_db": 1.0}, {}),
    ("rme_loudness", {"style": "iso226", "source": "manual", "manual_vol_db": -10.0}, {"style": "rme", "bass_db": 3.0}, {}),
    ("speaker_xtc", {"strength": 0.0}, {"mode": "race", "span_deg": 60.0}, {}),
    ("speaker_phase", {"xo2_order": 0}, {"xo2_hz": 900.0, "box_hz": 80.0, "box_q": 1.5}, {}),
    ("speaker_phase", {"xo1_order": 0, "box": "vented"}, {"xo1_hz": 900.0, "box_q": 1.5}, {}),
    ("headphone_target", {"strength": 0.0, "bass_db": 3.0}, {"model": "hd800s", "target": "diffuse"}, {}),
    ("headphone_target", {}, {"target": "harman"}, {}),
    ("loudness_match", {}, {"target_lufs": -14.0, "prevent_clipping": False}, {}),
    ("chord_voicing", {"voicing": "lab-orange"}, {"voicing": "wta-warm-iir"}, {}),
    ("chord_voicing", {"voicing": "lab-red"}, {"voicing": "hugo2-warm-iir"}, {}),
    ("wta_upsampler", {}, {"beta": 5.0}, {}),
    ("wta_upsampler", {"taps": 2097152}, {"window": "p20"}, {}),
    ("wta_upsampler", {"window": "gauss"}, {"window": "gauss150", "taps": 65536, "beta": 5.0}, {}),
    ("wta_upsampler", {"window": "nos"}, {"taps": 65536, "beta": 5.0}, {}),
    ("wta_upsampler", {"window": "fluency"}, {"taps": 65536, "beta": 5.0}, {}),
    ("wta_upsampler", {"window": "apodizing"}, {"taps": 65536, "beta": 5.0}, {}),
    ("wta_upsampler", {"window": "gauss180"}, {"taps": 65536, "beta": 5.0}, {}),
    ("r2r_dac", {}, {}, {"window": "apodizing", "taps": 65536, "beta": 5.0}),
    ("r2r_dac", {"model": "holo_may", "mode": "os", "mix": 0.5}, {}, {"window": "kaiser", "taps": 65536, "beta": 5.0}),
]
HEARD = [("pultec_eqp1a", {**treble, "lf_freq": 60}, {"lf_freq": lf_freq}, {})
         for treble in ({"hf_atten": 4.0}, {"hf_boost": 4.0}) for lf_freq in (20, 30, 100)]
HEARD += [("rme_loudness", {"source": "manual"}, {"style": "iso226"}, {})]
HEARD += [("shellac_78", {}, {key: value}, {}) for key, value in (
    ("model", "acoustic_1910"), ("needle", "soft"), ("level_db", 3.0), ("noise", 0.0), ("crackle", 0.0), ("wow", 0.0),
)]


class IdleControlTest(test_engine.EngineTest):
    def signatures(self, box, fid, params, up):
        """What the panel and the pipeline make of these settings."""
        profile = test_join_plan.JoinPlanTest.profile(**{"wta_upsampler": {"enabled": True, **up}, fid: {**params, "enabled": True}})
        data = {"version": 15, "default_preset": "p", "presets": {"p": profile}}
        (box / "profiles.json").write_text(json.dumps(data))
        now = settings.Settings.read(settings.Order("", "", "", "flc", 16, 2, 0))
        return effective_rules.effective_dsp_signature(data, ""), settings.sound_of(now, str(box / "track.flac"), (44100, "flc", False, False, 2))

    def test_the_engine_agrees(self):
        room = np.random.default_rng(3).standard_normal((2048, 4)) * np.exp(-np.arange(2048) / 200)[:, None] * 0.05
        with wave.open(str(self.tmp / "room.wav"), "wb") as out:
            out.setparams((4, 4, 44100, 0, "NONE", ""))
            out.writeframes(self.pcm(room))
        noise = self.noise(0.3)
        with test_join_plan.JoinPlanTest.installed() as box, mock.patch.object(web_constants, "BRIR_DIR", box):
            for cases, heard in ((IDLE, False), (HEARD, True)):
                for fid, params, more, up in cases:
                    default = effect_defaults.EFFECT_DEFAULTS
                    base = {"window": "wta", "taps": 26368}
                    first = {**default[fid], **(base if fid == "wta_upsampler" else {}), **params}
                    second = {**first, **more}
                    with self.subTest(fid, params=params, more=more, up=up):
                        told = self.signatures(box, fid, first, base), self.signatures(box, fid, second, {**base, **up})
                        self.assertEqual([a != b for a, b in zip(*told)], [heard] * 2)
                        seed = ["--turntable-seed", 7] if fid in ("r2r_dac", "shellac_78") else []
                        for ratio in (1, 4, 16):  # of which the last runs the analogue models at a rate between
                            a, b = (self.frames("--ratio", ratio, *options("wta_upsampler", {**base, **more_up}), *options(fid, p), *seed, data=noise).astype(np.int64)
                                    for p, more_up in ((first, {}), (second, up)))
                            self.assertEqual(int(np.abs(a - b).max()) > 256, heard, f"at {ratio}x")  # 256 is the last of 24 bits


if __name__ == "__main__":
    unittest.main()
