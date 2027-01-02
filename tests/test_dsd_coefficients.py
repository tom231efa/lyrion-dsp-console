#!/usr/bin/env python3
"""The coefficients of the DSD decoder in Git are what their formulas give. Needs nothing but Python.

    python3 -m unittest tests.test_dsd_coefficients
"""

import importlib.util
import math
from pathlib import Path
import re
import unittest

FOLDER = Path(__file__).resolve().parents[1] / "src/dsd_plus"


def generator():
    spec = importlib.util.spec_from_file_location("dsd_coefficients", FOLDER / "coefficients.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DsdCoefficientsTest(unittest.TestCase):
    def setUp(self):
        self.text = (FOLDER / "coefficients.rs").read_text(encoding="ascii")

    def test_the_file_is_what_the_formulas_give(self):
        self.assertTrue(generator().written() == self.text, "write it again with src/dsd_plus/coefficients.py")

    def test_the_formulas_are_those_of_a_mathematics_library(self):
        """With the ordinary functions in 53 bits, which are only a little less exact."""
        make = generator()

        def bessel(x):
            return sum(((x / 2) ** k / math.factorial(k)) ** 2 for k in range(100))

        for side, cut, rate in ((224, 176400, 2822400), (256, 40000, 352800), (144, 67500, 384000)):
            want = [2 * cut / rate] + [math.sin(2 * math.pi * cut * j / rate) / (math.pi * j) * bessel(38 * math.sqrt(1 - (j / side) ** 2)) / bessel(38) for j in range(1, side + 1)]
            total = want[0] + 2 * math.fsum(want[1:])
            for got, value in zip(make.low_pass(side, cut, rate), want, strict=True):
                self.assertAlmostEqual(got, value / total, delta=1e-15)
        for got, k in zip(make.bell(14), range(28), strict=True):
            self.assertAlmostEqual(got, math.sin(math.pi * (k + 0.5) / 28) ** 4, delta=1e-15)

    def first(self):
        return {(int(clock), int(ratio)): [float(v) for v in values.split(",")[:-1]]
                for clock, ratio, values in re.findall(r"\((\d+), (\d+), &\[([^]]+)\]", self.text)}

    def test_every_rate_has_the_same_first_filter(self):
        """A higher rate only takes more points of the same curve."""
        tables = self.first()
        for clock in (352800, 384000):
            finest = tables[clock, 64]
            for ratio in (8, 16, 32):
                for got, want in zip(tables[clock, ratio], finest[::64 // ratio], strict=True):
                    self.assertAlmostEqual(got, want * 64 / ratio, delta=1e-16)

    def test_the_step_to_the_rate_of_dsd64_changes_nothing(self):
        """What the filter of DSD64 lets through passes as it is, and nothing folds onto it."""
        for (clock, ratio), taps in self.first().items():
            if ratio < 128:
                continue

            def passes(hz):
                return taps[0] + 2 * math.fsum(tap * math.cos(2 * math.pi * hz * j / (clock * ratio)) for j, tap in enumerate(taps) if j)

            for hz in range(0, 180001, 20000):
                self.assertAlmostEqual(passes(hz), 1, delta=1e-11 if hz > 100000 else 1e-14)
                for images in range(8 * clock, clock * ratio // 2 + 1, 8 * clock):
                    for folds in {images - hz, min(images + hz, clock * ratio - images - hz)}:
                        self.assertLess(abs(passes(folds)), 10 ** (-280 / 20), (clock, ratio, folds))

    def test_sums_of_taps_are_exact_in_128_bits(self):
        """filter.rs adds them in steps of 2^-120."""
        taps = [tap for values in self.first().values() for tap in values]
        self.assertEqual(len(taps), 2 * (sum(28 * ratio + 1 for ratio in (8, 16, 32, 64)) + 193 + 385))
        self.assertTrue(all((tap * 2.0**120).is_integer() for tap in taps))
        self.assertLess(8 * max(map(abs, taps)), 2**7)


if __name__ == "__main__":
    unittest.main()
