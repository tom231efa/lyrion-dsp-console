#!/usr/bin/env python3
"""Target curves of headphones as files: what is read, what is left out, and which curve plays for a setting.

    python3 -m unittest tests.test_headphones
"""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import tests.test_effect_schema  # noqa: F401  (where the modules are)
from hifi_pipeline import effect_rules, headphones

AUTOEQ = """Preamp: -6.2 dB
Filter 1: ON LSC Fc 105 Hz Gain 5.5 dB Q 0.70
Filter 2: ON PK Fc 119 Hz Gain -2.4 dB Q 0.48
Filter 3: OFF PK Fc 1231 Hz Gain -2.0 dB Q 2.03
Filter 4: ON HSC Fc 10000 Hz Gain -4.1 dB
"""


def headphone_option(model, target, strength=1.0, bass_db=0.0, bands=None):
    """A shipped curve, or these sections, as the engine takes them."""
    return ",".join([repr(float(strength)), repr(float(bass_db)), *(":".join([kind, *map(repr, map(float, numbers))]) for kind, *numbers in bands or headphones.curves(model)[model][target].bands)])


class HeadphonesTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.own = Path(box.name)
        patch = mock.patch.object(headphones, "OWN_DIR", box.name)
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, name, text=AUTOEQ):
        (self.own / name).write_text(text, encoding="utf-8")

    def test_shipped_curves(self):
        left_out = []
        found = headphones.curves(left_out=left_out)
        self.assertEqual([left_out, {model: sorted(targets) for model, targets in found.items()}],
                         [[], {model: ["diffuse", "harman"] for model in ("hd800s", "hd820", "ie900")}])
        for targets in found.values():
            for curve in targets.values():
                self.assertEqual([len(curve.bands), curve.own], [10, False])
                self.assertLess(max(band.rings() for band in curve.bands), 0.5)  # so the engine keeps its shortest filter
        self.assertTrue(all(effect_rules.is_name("headphone", model) for model in found))

    def test_shipped_curves_keep_their_numbers(self):
        """Those that the engine held itself up to 1.4.2."""
        told = [headphone_option(model, target) for model in ("hd820", "hd800s", "ie900") for target in ("harman", "diffuse")]
        self.assertEqual(hashlib.sha256("\n".join(told).encode()).hexdigest(), "285c35162cfd5a82b2e3c60ea6ef580849a479f24bed358582685375e62d7d3a")

    def test_a_download_of_autoeq_can_be_used_as_it_is(self):
        self.put("Sennheiser HD 650 ParametricEQ.txt")
        (model, targets), = headphones.curves("sennheiser-hd-650").items()
        self.assertEqual([model, list(targets), targets[""].own], ["sennheiser-hd-650", [""], True])
        self.assertEqual([tuple(band) for band in targets[""].bands], [("L", 105, 5.5, 0.7), ("P", 119, -2.4, 0.48), ("H", 10000, -4.1, 0.7)])

    def test_a_decimal_comma(self):
        """As in the collections of presets for Equalizer APO that were written on a European system."""
        self.put("a.txt", "Filter 1: ON PK Fc 28,5 Hz Gain -5,0 dB Q 0,9\nFilter 2: ON HSC Fc 10000 Hz Gain +1,25 dB Q 0,71\n")
        self.assertEqual([tuple(band) for band in headphones.curves("a")["a"][""].bands], [("P", 28.5, -5, 0.9), ("H", 10000, 1.25, 0.71)])
        for hz in ("20,000", "1,250", "1.250,5", "10.000"):
            self.put("a.txt", f"Filter 1: ON PK Fc {hz} Hz Gain 1,0 dB Q 1\n")
            self.assertEqual(headphones.curves("a"), {}, hz)

    def test_curves_from_before_autoeq_kept_to_the_audible(self):
        """Up to August 2022 its filters went from 10 Hz to 22.05 kHz and were as wide as it liked. One that would ring for too long is still refused."""
        self.put("old.txt", "Filter 1: ON PK Fc 10 Hz Gain 4.1 dB Q 0.58\nFilter 2: ON PK Fc 22050 Hz Gain -14.8 dB Q 1.53\nFilter 3: ON PK Fc 5496 Hz Gain -3.9 dB Q 0.01\nFilter 4: ON PK Fc 30 Hz Gain 6 dB Q 0.044\n")
        self.assertEqual([tuple(band) for band in headphones.curves("old")["old"][""].bands], [("P", 10, 4.1, 0.58), ("P", 22050, -14.8, 1.53), ("P", 5496, -3.9, 0.01), ("P", 30, 6, 0.044)])
        for line in ("Fc 9.9 Hz Gain 1 dB Q 1", "Fc 22051 Hz Gain 1 dB Q 1", "Fc 5496 Hz Gain 1 dB Q 0.009", "Fc 30 Hz Gain 6 dB Q 0.043"):
            self.put("old.txt", f"Filter 1: ON PK {line}\n")
            self.assertEqual(headphones.curves("old"), {}, line)

    def test_a_filter_that_is_off_is_skipped_whatever_is_in_it(self):
        """The equalizers of the squig.link sites write those that are not in use with nothing but zeros."""
        self.put("squig.txt", "Preamp: -5.5 dB\nFilter 1: ON PK Fc 61 Hz Gain -2.4 dB Q 0.500\nFilter 2: ON PK Fc 2400 Hz Gain +2.5 dB Q 1.000\n"
                 "Filter 3: OFF PK Fc 0 Hz Gain 0.0 dB Q 0.000\nFilter 4: OFF None\nFilter  5: OFF\nFilter: OFF PK Fc 20 Hz Gain 6 dB Q 10\n")
        self.assertEqual([tuple(band) for band in headphones.curves("squig")["squig"][""].bands], [("P", 61, -2.4, 0.5), ("P", 2400, 2.5, 1)])
        for line in ("Filter 2: OFFLINE", "Filter 2: off", "Filter 2 OFF", "x Filter 2: OFF"):
            self.put("squig.txt", f"{AUTOEQ}{line}\n")
            self.assertEqual(headphones.curves("squig"), {}, line)

    def test_names_of_files(self):
        for file, wanted in {"hd820_harman.txt": ("hd820", "harman"), "HD820_Diffuse.TXT": ("hd820", "diffuse"), "harman.txt": ("harman", ""), "a_b.txt": ("a_b", ""),
                             "Beyerdynamic DT 1990 Pro MKII (analytical earpads) ParametricEQ.txt": ("beyerdynamic-dt-1990-pro-mkii-analytical-earpads", ""),
                             "耳机.txt": ("", ""), "x" * 90 + ".txt": ("x" * 64, ""), "x" * 90 + "_diffuse.txt": ("x" * 64, "diffuse")}.items():
            self.assertEqual(headphones.named(file), wanted)
            self.assertEqual(effect_rules.is_name("headphone", wanted[0]), bool(wanted[0]))

    def test_a_file_that_cannot_be_used_is_as_good_as_not_there(self):
        good = headphones.curves()
        for name, text in {"耳机.txt": AUTOEQ, "a.txt": "", "b.txt": AUTOEQ + "GraphicEQ: 20 -1\n", "c.txt": AUTOEQ.replace("105 Hz", "9 Hz"), "d.txt": AUTOEQ.replace("119 Hz Gain -2.4 dB Q 0.48", "50 Hz Gain 24 dB Q 10"),
                           "e.txt": AUTOEQ * 11, "f.txt": "Filter 1: OFF PK Fc 100 Hz Gain 1 dB Q 1\n", "g.txt": "#" * 20000, "hd820_harman.txt": "nothing"}.items():
            self.put(name, text)
        (self.own / "h.txt").mkdir()
        (self.own / "i.txt").symlink_to("/dev/null")  # another device could be read for ever
        left_out = []
        self.assertEqual(headphones.curves(left_out=left_out), good)
        self.assertEqual([len(left_out), sum(line.endswith("it is not a file") for line in left_out)], [11, 2], left_out)
        self.assertTrue(all(line.startswith(str(self.own)) for line in left_out))

    def test_what_goes_unused_besides_is_told(self):
        for name in ("Maker 1 ParametricEQ.txt", "Maker 1+ ParametricEQ.txt", "Maker 1_harman.txt", "hd820_harman.txt"):
            self.put(name)
        left_out = []
        found = headphones.curves(left_out=left_out)
        self.assertEqual({target: Path(curve.path).name for target, curve in found["maker-1"].items()}, {"": "Maker 1+ ParametricEQ.txt", "harman": "Maker 1_harman.txt"})
        self.assertEqual(left_out, [f"{self.own}/Maker 1 ParametricEQ.txt: Maker 1+ ParametricEQ.txt stands for the same headphone and is used instead"])
        for folder, told in ((self.own / "none", []), (self.own / "hd820_harman.txt", [f"{self.own}/hd820_harman.txt: Not a directory"])):
            with mock.patch.object(headphones, "OWN_DIR", str(folder)):
                left_out = []
                self.assertEqual([len(headphones.curves(left_out=left_out)), left_out], [3, told])

    def test_the_users_own_goes_first(self):
        self.put("hd820_harman.txt")
        targets = headphones.curves("hd820")["hd820"]
        self.assertEqual([len(targets[t].bands) for t in ("harman", "diffuse")] + [targets["harman"].own, targets["diffuse"].own], [3, 10, True, False])
        self.put("HD820 ParametricEQ.txt")  # for every target
        self.assertEqual({target: curve.own for target, curve in headphones.curves("hd820")["hd820"].items()}, {"": True, "harman": True})
        self.put("HD820 ParametricEQ.txt", "nothing")
        self.assertEqual({target: curve.own for target, curve in headphones.curves("hd820")["hd820"].items()}, {"harman": True, "diffuse": False})

    def test_which_curve_plays(self):
        for there, target, room, wanted in (
                ("harman diffuse", "auto", False, "harman"), ("harman diffuse", "auto", True, "diffuse"), ("harman diffuse", "diffuse", False, "diffuse"), ("harman", "diffuse", False, None),
                ("harman", "auto", True, "harman"), ("diffuse", "auto", False, "diffuse"), (" ", "harman", False, ""), (" ", "diffuse", True, ""), (" diffuse", "auto", False, ""), ("harman", "chamber", False, None)):
            targets = {name: name for name in there.split(" ")} if there != " " else {"": ""}
            self.assertEqual(headphones.chosen(targets, target, room), wanted, (there, target, room))


if __name__ == "__main__":
    unittest.main()
