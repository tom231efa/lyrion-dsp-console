#!/usr/bin/env python3
"""The target curve of a headphone on its way from a file to the engine, and what plays when no file can be used.

    python3 -m unittest tests.test_headphone_option
"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests import test_join_plan
from tests.test_effect_schema import ON, accepted, effect_resolver, pipe_constants, resolve
from hifi_pipeline import headphones, settings

IE900 = "L:105.0:-2.3:0.7,P:4081.0:5.0:2.86,P:204.0:-2.6:1.13,P:1472.0:-2.7:2.33,P:2956.0:5.2:2.42," \
        "H:10000.0:-4.4:0.7,P:67.0:0.6:1.76,P:26.0:-0.9:3.19,P:729.0:0.4:2.54,P:376.0:-0.4:2.69"


class HeadphoneOptionTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.own = Path(box.name)
        no_room = mock.Mock(side_effect=lambda folder, name: "" if name == "here.wav" else "is not there")
        self.said = mock.Mock()
        for where, what, stand_in in ((headphones, "OWN_DIR", box.name), (pipe_constants, "tell", self.said), (effect_resolver, "why_no_room", no_room)):
            patch = mock.patch.object(where, what, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, name, gain):
        (self.own / name).write_text(f"Filter 1: ON PK Fc 1000 Hz Gain {gain} dB Q 1\n")

    def told(self, *, rate=44100, out_fmt="flc", brir=None, **st):
        """What the engine is told of the headphone, and the headroom."""
        effects = {"headphone_target": {**ON, **st}, **({"brir": {**ON, **brir}} if brir is not None else {})}
        profiles = {"default_preset": "p", "presets": {"p": {"headroom_db": -4.5, "headroom_auto": True, "effects": effects}}}
        with mock.patch.object(settings, "load_profiles_data", return_value=profiles), mock.patch.object(settings, "load_effects_catalog", return_value=pipe_constants.FALLBACK_EFFECTS):
            fx, plan = settings.Settings.read(settings.Order("", "", "", out_fmt, 24, 0)).route(rate, "flc", False, False, 2)
        cmd = effect_resolver.build_hyper_sinc_cmd(fx, "p", plan.dec_rate, plan.out_rate, plan.ratio, plan.out_bits, out_fmt, plan.effective_headroom_db)
        self.assertEqual(plan.has_effective_pcm_fx, plan.effective_headroom_db < 0)
        return cmd[cmd.index("--headphone") + 1] if "--headphone" in cmd else "", plan.effective_headroom_db

    def test_the_sections_of_the_file(self):
        self.assertEqual(self.told(model="ie900", strength=0.3, bass_db=1.5), (f"0.3,1.5,{IE900}", -4.5))
        self.assertEqual(self.told(model="ie900", strength=0.0, bass_db=1.5), ("0.0,1.5", -4.5))
        self.assertEqual(self.told(model="ie900", strength=0.0), ("", 0.0))

    def test_what_automatic_aims_at(self):
        """At diffuse field behind a measured room, but only while that room plays."""
        self.put("mine_harman.txt", 1)
        self.put("mine_diffuse.txt", 2)
        self.put("one.txt", 3)
        here, gone = ({"room": "custom", "wav_file": name} for name in ("here.wav", "gone.wav"))
        for more, gain in (({}, 1), ({"brir": {}}, 1), ({"brir": here}, 2), ({"brir": {**here, "mix": 0.0}}, 1), ({"brir": gone}, 1),
                           ({"brir": here, "rate": 32000, "out_fmt": "pcm"}, 1), ({"brir": here, "rate": 48000, "out_fmt": "pcm"}, 2),
                           ({"brir": here, "target": "harman"}, 1), ({"target": "diffuse"}, 2)):
            with self.subTest(more):
                self.assertEqual(self.told(model="mine", **more), (f"1.0,0.0,P:1000.0:{gain}.0:1.0", -4.5))
                self.assertEqual(self.told(model="one", **more), ("1.0,0.0,P:1000.0:3.0:1.0", -4.5))

    def test_without_a_file_only_the_bass_is_left(self):
        self.put("half_harman.txt", 1)
        self.put("bad.txt", 30)
        for st, lines in (({"model": "gone"}, ["gone"]), ({"model": "half", "target": "diffuse"}, ["half"]), ({"model": "bad"}, ["bad.txt: line 1", "bad"])):
            for bass, told in ((0.0, ("", 0.0)), (2.5, ("0.0,2.5", -4.5))):
                with self.subTest(st, bass=bass):
                    self.said.reset_mock()
                    self.assertEqual(self.told(**st, bass_db=bass), told)
                    said = [call.args[0] for call in self.said.call_args_list]
                    self.assertEqual(len(said), len(lines), said)
                    self.assertTrue(all(part in line for part, line in zip(lines, said)), said)

    def test_what_does_not_go_together_is_judged_without_the_files(self):
        self.assertFalse(accepted(resolve, {"headphone_target": {**ON, "model": "gone"}, "speaker_xtc": ON}))
        self.assertTrue(accepted(resolve, {"headphone_target": {**ON, "model": "gone"}, "crossfeed": ON}))

    def test_another_curve_is_another_sound_and_another_comment_is_not(self):
        with test_join_plan.JoinPlanTest.installed() as box:
            def sound(text):
                (self.own / "mine.txt").write_text(text)
                profile = test_join_plan.JoinPlanTest.profile(headphone_target={**ON, "model": "mine"})
                with mock.patch.object(settings, "load_profiles_data", return_value={"default_preset": "p", "presets": {"p": profile}}):
                    now = settings.Settings.read(settings.Order("", "", "", "flc", 16, 0))
                return settings.sound_of(now, str(box / "track.flac"), (44100, "flc", False, False, 2))

            first, louder, told, nothing = map(sound, (f"{more}Filter 1: ON PK Fc 100 Hz Gain {gain} dB Q 1\n" for more, gain in (("", 1), ("", 2), ("# mine\n", 1), ("", 99))))
            self.assertEqual(first, told)
            self.assertEqual(len({first, louder, nothing}), 3)

    def test_a_curve_that_rings_for_long_is_heard_out(self):
        """The next track has to play more of the one before for it, as with an equaliser. No shipped curve needs that."""
        joins, track = test_join_plan.JoinPlanTest(), test_join_plan.JoinPlanTest.GOOD
        for name, band in (("long", "26 Hz Gain 12 dB Q 6"), ("short", "26 Hz Gain 12 dB Q 2"), ("off", "1000 Hz Gain 1 dB Q 1")):
            (self.own / f"{name}.txt").write_text(f"Filter 1: ON PK Fc 1000 Hz Gain 1 dB Q 1\nFilter 2: {'OFF' if name == 'off' else 'ON'} PK Fc {band}\n")
        shipped = [({"model": model, "target": target}, 9) for model in ("hd820", "hd800s", "ie900") for target in headphones.TARGETS]
        for st, begin in (({"model": "long"}, 7), ({"model": "long", "strength": 0.2}, 7), ({"model": "long", "strength": 0.0, "bass_db": 3.0}, 9), ({"model": "short"}, 9), ({"model": "off"}, 9), *shipped):
            with self.subTest(st), joins.joins({"headphone_target": {**ON, **st}}, {"/me": track, "/a": track}) as (join, *_):
                command = join(prev="/a").lead_in_cmd  # of a track of 10 seconds
                self.assertEqual(command[command.index("-ss") + 1], f"{begin}.000000")


if __name__ == "__main__":
    unittest.main()
