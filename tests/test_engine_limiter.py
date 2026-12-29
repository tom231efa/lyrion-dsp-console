#!/usr/bin/env python3
"""The peak limiter of the compiled engine, which very loud masters reach once a room has been added to them. Needs numpy and
the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_limiter
"""

import json
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from tests import test_engine
from tests.test_engine import FULL

RATE = 48000


def db(x):
    return 20 * np.log10(x + 1e-20)


class LimiterTest(test_engine.EngineTest):
    CEILING_DB = -0.6

    def raised(self, x, gain_db=8, *more, ratio=1):
        """`x` played `gain_db` louder, and what the engine tells of it. Its headroom is off, so 1.0 is full scale."""
        level = "--loudness-match", f"0,{gain_db},{-18 - gain_db},-18,-20,track"
        out = self.frames("--ratio", ratio, "--headroom", 0, *level, *more, data=self.pcm(np.stack([x, x], 1)), rate=RATE) / FULL
        return out[:, 0], json.loads((self.tmp / "telemetry.json").read_text())

    def level(self, over_db, gain_db=8):
        return 10 ** ((self.CEILING_DB + over_db - gain_db) / 20)

    def test_loud_bass_and_what_plays_along_stay_clean(self):
        """Held down steadily, a tone only gets softer. When the gain recovered between the half-waves, 40 Hz had 0.7 %
        harmonics and modulated everything above it."""
        t, whole = np.arange(3 * RATE) / RATE, slice(2 * RATE, 3 * RATE)
        for tones, own in (({31: 1}, {31}), ({40: 1}, {40}), ({100: 1}, {100}), ({50: 0.8, 7000: 0.2}, {50, 7000})):
            with self.subTest(tones=tones):
                out, told = self.raised(self.level(1.5) * sum(a * np.sin(2 * np.pi * f * t) for f, a in tones.items()))
                spectrum = np.abs(np.fft.rfft(out[whole]))
                rest = np.delete(spectrum, list(own))
                self.assertGreater(told["limiter_peak_reduction_db"], 1.4)
                self.assertLess(db(np.sqrt((rest**2).sum()) / spectrum[max(own)]), -90)

    def test_a_single_peak_makes_no_tick(self):
        """One soft swell of 200 Hz above the ceiling. All that appears in the treble comes from bends in the gain."""
        t = np.arange(RATE) / RATE - 0.5
        out, told = self.raised(self.level(3) * np.cos(2 * np.pi * 200 * t) * np.exp(-0.5 * (t / 0.01) ** 2))
        self.assertGreater(told["limiter_peak_reduction_db"], 2.9)
        spectrum = np.fft.rfft(out)
        spectrum[:3000] = 0
        self.assertLess(db(np.abs(np.fft.irfft(spectrum)).max()), -110)

    def test_the_gain_is_back_at_unity_soon_after(self):
        x = 0.1 * np.random.default_rng(3).standard_normal(5 * RATE).clip(-3, 3)
        loud = x.copy()
        loud[RATE:RATE + 4800] *= 8
        (want, quiet), (got, told) = self.raised(x, 0), self.raised(loud, 0)
        self.assertEqual(quiet["limiter_active_frames"], 0)
        self.assertGreater(told["limiter_peak_reduction_db"], 3)
        first = RATE - RATE // 100  # the gain may begin to go down a little earlier than the passage begins
        self.assertTrue(np.array_equal(got[:first], want[:first]))
        later = RATE + 4800 + RATE // 2
        self.assertLess(db(np.abs(got[later:] - want[later:]).max()), -50)
        self.assertLessEqual(np.abs(got[4 * RATE:] - want[4 * RATE:]).max() * FULL, 1)

    def test_peak_reduction_counts_both_gains_on_the_same_frame(self):
        # The right channel is a constant probe of the stereo-linked gain. Two separate maxima need not coincide.
        t = np.arange(RATE) / RATE
        for block, hz in ((64, 18000), (4096, 12345)):
            with self.subTest(block=block):
                x = np.column_stack([0.8 * np.sin(2 * np.pi * hz * t), np.full(RATE, 0.1)])
                y = self.frames("--ratio", 1, "--block", block, "--headroom", 0, "--loudness-match", "0,8,-26,-18,-20,track",
                                data=self.pcm(x), rate=RATE) / FULL
                told = json.loads((self.tmp / "telemetry.json").read_text())
                self.assertGreater(told["proof_peak_reduction_db"], 0.1)
                self.assertAlmostEqual(told["limiter_peak_reduction_db"], 8 - db(y[:, 1].min() / 0.1), delta=1e-6)
                self.assertLessEqual(told["proof_active_frames"], told["limiter_active_frames"])
                self.assertLessEqual(told["limiter_active_frames"], RATE)

    def test_no_peak_passes_the_ceiling(self):
        """The last stage, which can only turn the gain down abruptly, must have next to nothing to do."""
        x = np.random.default_rng(4).standard_normal(3 * RATE)
        spectrum = np.fft.rfft(x)
        spectrum[3 * 16000:] = 0
        x = np.fft.irfft(spectrum)
        x *= self.level(4) / np.abs(x).max()
        for ratio in (1, 4):
            with self.subTest(ratio=ratio):
                out, told = self.raised(x, ratio=ratio)
                n = len(out)
                fine = np.fft.irfft(np.fft.rfft(out), 8 * n) * 8  # between the samples as well
                self.assertLess(db(np.abs(fine[8 * 2400:-8 * 2400]).max()), -0.5)
                if ratio > 1:  # without upsampling, the two disagree about the peaks between the samples of high treble
                    self.assertLess(told["proof_peak_reduction_db"], 0.02)


if __name__ == "__main__":
    unittest.main()
