#!/usr/bin/env python3
"""The engine has limits, choices and combinations of its own. Whatever effect_rules.json allows, it has to take.
Needs numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_rules
"""

import itertools
import subprocess
import unittest
from unittest import mock

from tests import test_engine
from tests.test_effect_schema import ON, effect_resolver, effect_rules as rules, pipe_constants, resolve
from dsp_app import live_sanitize

OTHER_PROGRAMS = {"dsd_plus", "declip_restore", "room_fir", "camilladsp", "sox_chain"}  # or nothing but a file
# What else has to be set for a setting to be heard.
ALSO = {"rme_loudness": {"source": "manual", "manual_vol_db": -119.0}, "otl_hd820": {"load_ohms": 300.0}, "mojo2_uhd_dsp": {"g20": 3}, "quartet_eq": {"lf": "10"},
        "pultec_eqp1a": {"lf_boost": 4.0, "hf_boost": 4.0, "hf_atten": 4.0}, "speaker_phase": {"xo2_order": 2, "box": "sealed"}, "loudness_match": {"track_mode": "track"}}
ALSO_FOR = {"beta": {"window": "kaiser"}, "load_ohms": {"load": "custom"}, "peak_ohms": {"load": "custom", "load_ohms": 1000.0}, "peak_hz": {"load": "custom"}}


class EngineTakesTheRulesTest(test_engine.EngineTest):
    def setUp(self):
        file = self.tmp / "peq.txt"  # without one the equaliser is not heard
        file.write_text("Filter 1: ON PK Fc 1000 Hz Gain 3 dB Q 1\n")
        peq = mock.patch.dict(next(item["config"] for item in pipe_constants.FALLBACK_EFFECTS if item["id"] == "peq"), file=str(file))
        peq.start()
        self.addCleanup(peq.stop)

    def told(self, effects, *more):
        """What the engine says to the command that the pipeline makes of these effects."""
        fx, loudness = resolve(effects), None
        if p := fx.on.get("loudness_match"):  # as loudness_plan.py has it for a track that was not measured
            loudness = f"{int(p['dsp_auto_gain'])},0,na,{p['target_lufs']!r},na,{p['track_mode']}" + "-miss" * (p["track_mode"] != "off")
        with mock.patch.multiple(pipe_constants, HYPER_SINC=test_engine.ENGINE, CACHE_DIR=str(self.tmp / "cache")):
            cmd = effect_resolver.build_hyper_sinc_cmd(fx, "p", 44100, 44100, 1, 32, "flc", -4.5, loudness_cli=loudness, telemetry_path=str(self.tmp / "telemetry.json"))
        done = subprocess.run([*cmd, *more], input=b"", capture_output=True, timeout=60)
        return done.returncode, done.stderr.decode()

    def test_every_choice_and_both_ends_of_every_range(self):
        for fid, effect in rules.EFFECTS.items():
            for key, d in effect["settings"].items():
                if fid in OTHER_PROGRAMS or key in ("wav_file", "model") and "or_name" in d:
                    continue
                values = d.get("one_of") or d.get("range") or d.get("whole") or [True, False]
                for value in (v for v in values if v != "custom" or key == "load"):  # a room of the user's own needs its file
                    st = {**ON, **ALSO.get(fid, {}), **ALSO_FOR.get(key, {}), key: [value] * d["count"] if "count" in d else value}
                    fx = {fid: st} if fid != "chord_voicing" else {fid: st, "wta_upsampler": ON}
                    with self.subTest(f"{fid}.{key}", value=value):
                        self.assertEqual(self.told(fx), (0, ""))

    def test_effects_that_may_play_together(self):
        tried = 0
        pairs = [{fid: {**ON, **ALSO.get(fid, {})} for fid in pair} for pair in itertools.combinations([fid for fid in rules.EFFECTS if fid not in OTHER_PROGRAMS], 2)]
        for fx in [*pairs, {"r2r_dac": {**ON, "mode": "os"}, "wta_upsampler": {**ON, "window": "nos"}}]:  # which the usual settings do not meet
            if not any(rules.conflicts(fx, [], "play")):
                tried += 1
                with self.subTest(" and ".join(fx)):
                    self.assertEqual(self.told(fx, "--tail"), (0, ""))
        self.assertGreater(tried, 200)

    def test_live_data_is_taken_within_the_same_limits(self):
        for key, where in {"brir_mix": "mix", "brir_ambience": "ambience", "brir_angle_deg": "angle_deg", "loudness_target_lufs": "target_lufs"}.items():
            fid = "loudness_match" if where == "target_lufs" else "brir"
            self.assertEqual(list(live_sanitize._TEL_NUM_BOUNDS[key]), rules.EFFECTS[fid]["settings"][where]["range"], key)
        self.assertEqual(list(live_sanitize._TEL_NUM_BOUNDS["base_headroom_db"]), rules.RULES["preset"]["headroom_db"]["range"])


if __name__ == "__main__":
    unittest.main()
