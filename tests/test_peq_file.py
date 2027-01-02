#!/usr/bin/env python3
"""Whether a file of equaliser rules does anything: the pipeline, the page and the engine have to agree. The page needs aiohttp and
Node, the engine numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_peq_file
"""

import json
import math
from pathlib import Path
import random
import shutil
import tempfile
import unittest
from unittest import mock

from tests import test_engine
from tests.test_effect_schema import ON, effect_resolver, pipe_constants
from tests.test_live_text import live_api, page
from hifi_pipeline import peq_file, settings

RULE = "Filter 1: ON PK Fc 1000 Hz Gain -3 dB Q 2"
CASES = [  # (content, whether anything in it is switched on)
    ("", False), ("# Filter 1: ON PK Fc 63.0 Hz Gain -4.0 dB Q 3.50\n", False), (RULE, True), (f"  \t{RULE}\r\n", True), (f"#{RULE}\n{RULE}", True),
    (RULE.replace("ON", "OFF"), False), (RULE.lower(), True), (RULE.replace(" 1:", ":"), True), (f"Left: {RULE}", True), ("Left: Filter: ON PK Fc 1000 Hz", False),
    ("Filter 1: ON PK Fc . Hz Gain -3 dB Q 2", False), ("Filter 1: ON PK Fc 1000 Hz Gain --3 dB Q 2", False), ("Filter 1: ON PK Fc 1000 Hz Gain -3 dB Q .", False),
    ("Filter 1: ON PK Fc 1000 Hz Gain -3 dB BW Oct .", True), ("Filter 1: ON XX Fc 1000 Hz Gain -3 dB", False), ("Filter 1: ON LP Fc 1000 Hz", True), ("Preamp: -6 dB", False),
    (f"Channel: L\n{RULE}", True), (f"channel : 2 # right\n{RULE}", True), (f"Channel: C LFE\n{RULE}", False), (f"Channel: C\n{RULE}\nChannel: all\n{RULE}", True), (f"Channel: # L\n{RULE}", False),
    ("PK 1000 -3 2", True), ("\ufeffPK 1000 -3 2", False), ("PK 1000 -3", False), ("PK 1000", False), ("pk 1e3 -3 2 and more", True), ("PK 1e -3 2", False), ("PK 1000 -3 1e999", False),
    ("PK 1000-3+2", True), ("PK 1.5.5.5", True), ("PK1000 -3 2", False), ("PKX 1000 -3 2", False), (f"\ufeff{RULE}", True), (f"\ufeff# {RULE}", True), (f"\n\ufeff# {RULE}", True), (f"\ufeffChannel: C\n{RULE}", False),
    ("Filter 1: ON PK Fc 63,5 Hz", True), ("Filter 1: ON PK Fc 1,000 Hz Gain -3 dB Q 2", False), ("Filter 1: ON PK Fc 1.000,5 Hz Gain -3 dB Q 2", False), ("PK 1000,5 -3,5 1,41", True),
    ("PK 1,000 -3 2", False), ("PK 1000,-3,2", False), ("PK 1000 -3,5,2 1", False), ("PK 1000,5.5 -3 2", False), ("filter 1: on pk fc 1,000 hz gain -3 db q 2", False), ("PK 1.015 4,0 1", False),
    ("Filter 1: ON  NO       Fc     50 Hz", True), ("NO 50 0 30", True), ("no 50 0", False), ("Filter 1: ON NOT Fc 50 Hz", False), ("No 2 or 3 filters 1", False),
]
# The same rules with a comma and with a point, and lines in which a comma is something else.
WITH_COMMA = "Filter 1: ON PK Fc 63,5 Hz Gain -4,25 dB Q 0,707\nFilter: ON HSC Fc 8000,5Hz Gain +3,5dB Q 1,41\nFilter 3: ON PK Fc 250 Hz Gain -3 dB BW Oct 0,5\r\nPK 1000,5 -3,5 1,4142 # 1,2\n"
WITH_POINT = "Filter 1: ON PK Fc 63.5 Hz Gain -4.25 dB Q 0.707\nFilter: ON HSC Fc 8000.5Hz Gain +3.5dB Q 1.41\nFilter 3: ON PK Fc 250 Hz Gain -3 dB BW Oct 0.5\r\nPK 1000.5 -3.5 1.4142 # 1.2\n"
# The notch of Equalizer APO and what it stands for.
APO_NOTCH = "Filter 1: ON NO Fc 50 Hz\nFilter: on no Fc 60 Hz Gain 3 dB Q 5\nFilter 3: ON NO Fc 400 Hz BW Oct 1\nNO 800 0 8\n"
OWN_NOTCH = "Filter 1: ON NOTCH Fc 50 Hz Q 30\nFilter: on notch Fc 60 Hz Gain 3 dB Q 5\nFilter 3: ON NOTCH Fc 400 Hz Q {}\nNOTCH 800 0 8\n"
_W = 2 * math.pi * 400 / 44100
ONE_OCTAVE = 0.5 / math.sinh(0.5 * math.log(2) * _W / math.sin(_W))
# A point for thousands, as European systems have it: 1.015 Hz would be wrong, so the line is one that does nothing, and the log says so.
THOUSANDS = "Filter 1: ON PK Fc 1.015 Hz Gain 4,0 dB Q 1,40\nFilter 2: ON HS Fc 8.000 Hz Gain -4,0 dB Q 0,71\n"
OTHER_COMMAS = ("Filter 1: ON PK Fc 1000 Hz Gain -3 dB Q 2, as measured", "Filter 1: ON PK Fc 1000 Hz Gain -3 dB Q 1.5,5", "PK 1000 -3 2,", "Left, 1: Filter 1: ON PK Fc 1000 Hz Gain -3 dB Q 2", "Channel: L,R\nPK 1000 -3 2")


class FileTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.path = Path(box.name) / "peq.txt"

    def judged(self, content) -> bool:
        self.path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return peq_file.has_rules(str(self.path))

    def test_what_counts_as_a_rule(self):
        for content, counts in CASES:
            with self.subTest(content):
                self.assertEqual(self.judged(content), counts)
        self.assertFalse(self.judged(bytes(range(256)) * 20))

    @unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
    def test_the_page_agrees(self):
        rnd = random.Random(5)
        parts = ["Filter 1:", "Filter:", "filter 22 :", "ON", "OFF", "PK", "HSC", "LP", "NO", "Fc", "1000 Hz", "1000", ".", "-3", "1.2.3", "2e", "1E2", "Gain -3 dB", "Gain 3dB", "Gain +-3 dB", "Q 2", "Q .", "BW Oct 1", "1,5", ",5", "1,000 Hz", "Gain -3,5 dB", "Q 0,7",
                 "#", "\ufeff", "Channel:", "L", "C", "all", "\t", "\r", "\v", "\n", "\n", "é"]
        usual = [RULE, "PK 1000 -3 2", "Filter: ON LSC Fc 105,5 Hz Gain 5,5 dB Q 0,707", "PK 63,5 -3,5 0,7", "Channel: C", "Channel: L", "# note"]
        texts = [content for content, _ in CASES] + ["".join(rnd.choice(parts) + rnd.choice(("", " ", " ", "  ")) for _ in range(rnd.randint(2, 14))) for _ in range(6000)]
        for _ in range(3000):  # lines with one mistake or none
            line = list("\n".join(rnd.choices(usual, k=rnd.randint(1, 3))))
            for _ in range(rnd.randint(0, 2)):
                line[rnd.randrange(len(line))] = rnd.choice(["", " ", ".", ",", "-", "1", "x", ":", "\n", "#"])
            texts.append("".join(line))
        drawn = page("(texts) => texts.map(text => parsePeqSpecs(text).length > 0)", texts)
        mine = [self.judged(text) for text in texts]
        self.assertEqual([text for text, a, b in zip(texts, mine, drawn) if a != b], [])
        self.assertGreater(min(sum(mine), len(mine) - sum(mine)), 1000)
        comma, point = page("(...texts) => texts.map(text => parsePeqSpecs(text))", WITH_COMMA, WITH_POINT)
        self.assertEqual([len(comma), comma], [4, point])
        self.assertEqual([rule["gain"] for rule in page("text => parsePeqSpecs(text)", THOUSANDS)], [0, 0])
        apo, own = page("(...texts) => texts.map(text => parsePeqSpecs(text).map(s => ({...s, q: s.q.toFixed(9)})))", APO_NOTCH, OWN_NOTCH.format(ONE_OCTAVE))
        self.assertEqual([len(apo), apo], [4, own])

    def test_without_a_rule_it_is_no_effect(self):
        """Or a track would be 4.5 dB quieter for nothing, and no longer be passed on as it is."""
        catalog = [{"id": "peq", "engine": "builtin_peq", "config": {"file": str(self.path)}}]
        profile = {"headroom_db": -4.5, "headroom_auto": True, "effects": {"peq": ON}}
        with mock.patch.object(settings, "load_effects_catalog", return_value=catalog), mock.patch.object(pipe_constants, "tell") as said:
            for content, heard in ((f"# {RULE}", False), (RULE, True), (None, False)):
                if content:
                    self.path.write_text(content)
                else:
                    self.path.unlink()
                said.reset_mock()
                with mock.patch.object(settings, "load_profiles_data", return_value={"default_preset": "p", "presets": {"p": profile}}):
                    fx, plan = settings.Settings.read(settings.Order("", "", "", "flc", 16, 0)).route(44100, "flc", False, False, 2)
                self.assertEqual((plan.has_effective_pcm_fx, plan.effective_headroom_db), (heard, -4.5 * heard))
                cmd = effect_resolver.build_hyper_sinc_cmd(fx, "p", 44100, 44100, 1, 32, "flc", plan.effective_headroom_db)
                self.assertEqual("--peq" in cmd, heard)
                self.assertEqual([str(self.path) in call.args[0] for call in said.call_args_list], [] if heard else [True])


class EngineTest(test_engine.EngineTest):
    def heard(self, text, sound):
        """The output, how many rules there are in it, and what was said."""
        rules = self.tmp / "peq.txt"
        rules.write_bytes(text.encode())
        done = self.engine("--ratio", 1, "--peq", rules, data=sound)
        return done.stdout, json.loads((self.tmp / "telemetry.json").read_text())["peq_bands"], done.stderr

    def test_the_engine_agrees(self):
        rules, sound = self.tmp / "peq.txt", self.noise(0.01)
        for content, counts in CASES:
            with self.subTest(content):
                rules.write_bytes(content.encode())
                self.engine("--ratio", 1, "--peq", rules, data=sound)
                self.assertEqual(json.loads((self.tmp / "telemetry.json").read_text())["peq_bands"] > 0, counts)

    def test_a_decimal_comma_is_a_point(self):
        sound = self.noise(0.05)
        self.assertEqual(self.heard(WITH_COMMA, sound), self.heard(WITH_POINT, sound))
        self.assertEqual(self.heard(WITH_COMMA, sound)[1:], (4, b""))
        self.assertEqual([self.heard(text, sound)[1] for text in OTHER_COMMAS], [1, 1, 1, 1, 0])
        out, _, said = self.heard(THOUSANDS, sound)
        self.assertEqual([out, said.count(b"only partly understood")], [self.heard("", sound)[0], 2])

    def test_the_notch_of_equalizer_apo(self):
        sound = self.noise(0.05)
        apo = self.heard(APO_NOTCH, sound)
        self.assertEqual(apo, self.heard(OWN_NOTCH.format(ONE_OCTAVE), sound))
        self.assertEqual(apo[1:], (4, b""))


if __name__ == "__main__":
    unittest.main()
