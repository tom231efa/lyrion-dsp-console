#!/usr/bin/env python3
"""Target curves of headphones on the page and in the settings: which are offered, what the log says, and which changes are heard.
Needs aiohttp.

    python3 -m unittest tests.test_console_headphones
"""

import contextlib
import io
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from tests import test_panel
from tests.test_console_rules import read
from tests.test_effect_schema import ON, effective_rules, validation, web_constants
from tests.test_headphones import AUTOEQ
from dsp_app import i18n
from hifi_pipeline import headphones

if test_panel.api:
    from dsp_app import filter_styles_api, headphones as page_headphones


@unittest.skipUnless(test_panel.api, "needs aiohttp")
class CurvesTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.addCleanup(i18n.use, "en")
        self.own = Path(box.name) / "headphones"
        self.own.mkdir()
        for patch in (mock.patch.object(headphones, "OWN_DIR", str(self.own)), mock.patch.object(filter_styles_api, "_LOGGED", set())):
            patch.start()
            self.addCleanup(patch.stop)
        page_headphones._read.cache_clear()

    def put(self, name, text=AUTOEQ):
        (self.own / name).write_text(text, encoding="utf-8")

    def offered(self):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            return page_headphones.offered(), log.getvalue().splitlines()

    def test_shipped_ones(self):
        got, log = self.offered()
        self.assertEqual([[h[k] for k in ("id", "name", "short", "group", "own")] for h in got],
                         [["hd820", "Sennheiser HD 820", "HD 820", "", False], ["hd800s", "Sennheiser HD 800 S", "HD 800 S", "", False], ["ie900", "Sennheiser IE 900", "IE 900", "", False]])
        self.assertEqual([list(h["curves"]) for h in got], [["harman", "diffuse"]] * 3)
        self.assertEqual([len(got[0]["curves"]["harman"]), got[0]["curves"]["harman"][0], log], [10, ["L", 105.0, -2.9, 0.7], []])

    def test_files_of_the_user(self):
        self.put("Sennheiser HD 650 ParametricEQ.txt")
        self.put("AKG_K371_harman.txt")
        self.put("b.txt", "order 5\nname Zebra\nname.zh 斑马\nshort Z\ngroup Mine\ngroup.zh 自用\n" + AUTOEQ)
        self.put("b_diffuse.txt", "name Another\n" + AUTOEQ)
        for lang, name, group in (("en", "Zebra", "Mine"), ("zh_CN", "斑马", "自用")):
            i18n.use(lang)
            got, log = self.offered()
            self.assertEqual([(h["id"], h["name"], h["short"], h["group"], list(h["curves"])) for h in got if h["own"]], [
                ("b", name, "Z", group, ["diffuse", ""]), ("akg_k371", "AKG_K371", "AKG_K371", "", ["harman"]), ("sennheiser-hd-650", "Sennheiser HD 650", "Sennheiser HD 650", "", [""])])
            self.assertEqual([[h["own"] for h in got], log], [[False] * 3 + [True] * 3, []])

    def test_a_curve_of_the_user_for_a_shipped_model(self):
        self.put("hd820_harman.txt")
        got = self.offered()[0][0]
        self.assertEqual([got["name"], got["own"], len(got["curves"]["harman"]), len(got["curves"]["diffuse"])], ["Sennheiser HD 820", False, 3, 10])

    def test_a_change_shows_at_once_and_a_reason_is_told_once(self):
        self.put("a.txt")
        self.put("bad.txt", "GraphicEQ: 20 -1\n")
        ids = lambda got: [h["id"] for h in got[0] if h["own"]]
        why = f"[dsp_panel] headphone file {self.own / 'bad.txt'}: line 1 is not a filter"
        for change, there, log in ((lambda: None, ["a"], [why]), (lambda: None, ["a"], []), (lambda: self.put("c.txt"), ["a", "c"], []), (lambda: self.put("bad.txt"), ["a", "bad", "c"], []),
                                   (lambda: self.put("bad.txt", ""), ["a", "c"], [why.replace("line 1 is not a filter", "it needs 1 to 32 filters")]), (lambda: (self.own / "a.txt").unlink(), ["c"], [])):
            change()
            got = self.offered()
            self.assertEqual([ids(got), got[1]], [there, log])
        before = (self.own / "c.txt").stat()
        time.sleep(0.01)  # time stamps move in steps of 4 ms
        self.put("c.txt", AUTOEQ.replace("105 Hz", "115 Hz"))  # as long as it was, and with its old date
        os.utime(self.own / "c.txt", ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(self.offered()[0][-1]["curves"][""][0], ["L", 115.0, 5.5, 0.7])
        with contextlib.redirect_stderr(mock.Mock(write=mock.Mock(side_effect=OSError("no space left")))):
            self.put("bad.txt", "x")
            self.assertEqual(ids((page_headphones.offered(), None)), ["c"])

    def test_many_files(self):
        for i in range(300):
            self.put(f"Maker Model {i:03d} ParametricEQ.txt")
        self.offered()
        took = []
        for _ in range(5):
            start = time.perf_counter()
            self.assertEqual(len(self.offered()[0]), 303)
            took.append(time.perf_counter() - start)
        self.assertLess(min(took), 0.05)

    def test_a_preset_outlives_the_file(self):
        """It is read and stored with its model all the same."""
        for model, kept in (("sennheiser-hd-650", True), ("x" * 64, True), ("x" * 65, False), ("../a", False), ("", False), (5, False)):
            st = {**ON, "model": model, "target": "diffuse", "strength": 0.5, "bass_db": 1.0}
            if kept:
                now = read({"headphone_target": st})
                self.assertEqual(now["effects"]["headphone_target"], st)
                cfg = {"default_preset": "p", "presets": {"p": now}}
                self.assertEqual(validation.validate_and_sanitize_config(cfg, web_constants.DEFAULT_EFFECTS_CATALOG["effects"], True, True, True), {
                    "version": web_constants.CURRENT_PROFILE_VERSION, "device_bindings": {}, "device_max_rates": {}, "custom_devices": [], **cfg})
            else:
                self.assertRaises(ValueError, read, {"headphone_target": st})
        self.assertRaises(ValueError, read, {"headphone_target": {**ON, "model": "sennheiser-hd-650", "target": "chamber"}})

    def test_what_is_heard_of_it(self):
        """Of a shipped one the curve, whichever setting chose it. Of the user's own every choice: the files may have been others when the track began."""
        self.put("same.txt", (Path(headphones.SHIPPED_DIR) / "ie900_harman.txt").read_text())
        self.put("hd800s_diffuse.txt")

        def sound(room=None, brir=False, **st):
            effects = {**({"brir": {**ON, "room": "custom", "wav_file": "me.wav"}} if brir else {}), **({"headphone_target": {**ON, **st}} if st else {})}
            return effective_rules.effective_dsp_signature({"default_preset": "p", "presets": {"p": {"effects": effects}}}, "", measured_room=room)

        nothing = sound()
        for a, b, same in ((dict(model="ie900"), dict(model="ie900", target="harman"), True), (dict(model="ie900"), dict(model="hd820"), False), (dict(target="chamber"), dict(target="harman"), False),
                           (dict(strength=0.5), dict(strength=0.6), False), (dict(model="same", strength=0.0, bass_db=2.0), dict(model="hd820", strength=0.0, bass_db=2.0), True),
                           (dict(model="same"), dict(model="ie900"), False), (dict(model="same"), dict(model="same", target="harman"), False), (dict(model="hd800s"), dict(model="hd800s", target="harman"), False),
                           (dict(model="gone"), dict(model="same"), False), (dict(model="gone"), dict(model="gone", target="harman"), False)):
            with self.subTest(a, other=b):
                self.assertEqual(sound(**a) == sound(**b), same)
        for room, target, same in ((None, "harman", False), (None, "diffuse", False), (True, "diffuse", True), (False, "harman", True)):
            self.assertEqual(sound(room, True, target="auto") == sound(room, True, target=target), same)
        self.assertEqual(sound(model="same", strength=0.0), nothing)
        for content in (AUTOEQ, AUTOEQ.replace(": ON", ": OFF"), "nothing"):  # switching it off and on brings in what has changed
            self.put("same.txt", content)
            self.assertNotEqual(sound(model="same"), nothing)


@unittest.skipUnless(test_panel.api, "needs aiohttp")
class StateTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp, client = test_panel.PanelTest.asyncSetUp, test_panel.PanelTest.client

    async def test_the_page_gets_them_in_its_language(self):
        (self.box / "profiles.json").unlink()
        (self.box / "a.txt").write_text("name Mine\nname.zh 我的\n" + AUTOEQ, encoding="utf-8")
        with mock.patch.object(headphones, "OWN_DIR", str(self.box)):
            state = await (await (await self.client()).get("/api/state")).json()
        self.assertEqual([h["short"] for h in state["headphones"]], ["HD 820", "HD 800 S", "IE 900", "我的"])
        self.assertEqual(state["headphones"][3], {"id": "a", "name": "我的", "short": "我的", "group": "", "own": True, "curves": {
            "": [["L", 105.0, 5.5, 0.7], ["P", 119.0, -2.4, 0.48], ["H", 10000.0, -4.1, 0.7]]}})


if __name__ == "__main__":
    unittest.main()
