#!/usr/bin/env python3
"""The single-ended 300B amplifier of the compiled engine against the bench report of an Air Tight ATM-300R (Stereophile,
February 2019, figs. 1-14; 8 ohm tap into 8 ohms). Needs numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_tube
"""

import json
import unittest
import wave

try:
    import numpy as np
except ImportError:
    np = None

from tests import test_engine
from tests.test_engine import FULL

FULL_W = 9.0  # of a full-scale sine at full drive


def db(x):
    return 20 * np.log10(np.maximum(np.abs(x), 1e-12))


class TubeAmplifierTest(test_engine.EngineTest):
    def play(self, x, knobs="1,1", rate=48000, chain=("--headroom", -3)):
        """Output at the scale of the input."""
        out = self.frames("--ratio", 1, "--tube-300b", knobs, *chain, data=self.pcm(x), rate=rate) / FULL
        self.told = json.loads((self.tmp / "telemetry.json").read_text())
        return out / 10 ** (self.told["headroom_db"] / 20)

    def tones(self, parts, *args, rate=48000, side=None, **kw):
        """Amplitude at every whole frequency, as [frequency, output], for cosines given as {frequency: amplitude}."""
        t = np.arange(4 * rate) / rate
        x = np.zeros((2, len(t)))
        x[slice(None) if side is None else side] = sum(v * np.cos(2 * np.pi * f * t) for f, v in parts.items())
        return 2 * np.fft.rfft(self.play(x.T, *args, rate=rate, **kw)[2 * rate:3 * rate], axis=0) / rate

    def test_distortion_against_power(self):
        """Fig. 6. The second harmonic is the largest and adds to the positive half-wave."""
        watts, percent = np.array([(0.1, 0.163), (0.2, 0.201), (0.5, 0.307), (1, 0.442), (2, 0.659), (3, 0.861), (5, 1.322), (7, 1.920), (8, 2.357), (9, 3.185), (9.5, 4.506)]).T
        full = abs(self.tones({1000: 1.0})[1000, 0])
        for level in (-19, -12, -9.4, -6, -4, -2, -1, 0):
            z = self.tones({1000: 10 ** (level / 20)})[1000:20000:1000, 0]
            power = FULL_W * (abs(z[0]) / full) ** 2
            noise = 10 ** (-71.3 / 20) / np.sqrt(power)
            got = 100 * np.hypot(np.sqrt((abs(z[1:]) ** 2).sum()) / abs(z[0]), noise)
            want = np.exp(np.interp(np.log(power), np.log(watts), np.log(percent)))
            with self.subTest(watts=round(power, 2)):
                self.assertAlmostEqual(db(got / want), 0, delta=1.5)
                self.assertLess(abs(np.angle(z[1] / z[0] ** 2)), 0.1)
                self.assertGreater(abs(z[1]), 1.3 * abs(z[2]))

    def test_harmonics_in_the_bass(self):
        """Fig. 12: 50 Hz at 1 W, second harmonic of the left and right channel and third of either."""
        z = self.tones({50: 10 ** (-9.4 / 20)})[50:200:50, 0]
        second, third = db(z[1:3] / z[0])
        self.assertTrue(-46.5 - 3 < second < -43.6 + 3, second)
        self.assertAlmostEqual(third, -67.3, delta=3)

    def test_distortion_against_frequency(self):
        """Fig. 9: 1 V into 8 ohms, between the two channels to 1.5 dB."""
        volt = np.sqrt(2 / (16 * FULL_W))
        for f, left, right in ((20, 0.380, 0.427), (30, 0.316, 0.312), (50, 0.223, 0.249), (100, 0.178, 0.205), (5000, 0.175, 0.195), (20000, 0.207, 0.237)):
            z = self.tones({f: volt}, rate=192000)[f:80000:f, 0]
            got = 100 * np.hypot(np.sqrt((abs(z[1:6]) ** 2).sum()) / abs(z[0]), 10 ** (-62.3 / 20))
            with self.subTest(f=f):
                self.assertTrue(-1.5 < db(got / min(left, right)) and db(got / max(left, right)) < 1.5, got)

    def test_intermodulation(self):
        """Fig. 14: 19 and 20 kHz at 1 W peak, in dB below that."""
        v = 0.5 * 10 ** (-9.4 / 20)
        for rate in (48000, 192000):
            z = db(self.tones({19000: v, 20000: v}, rate=rate)[:, 0] / (2 * v))
            for f, want in ((1000, -51.8), (18000, -74.7), (21000, -74.0)):
                with self.subTest(rate=rate, f=f):
                    self.assertAlmostEqual(z[f], want, delta=3)

    def test_response_at_every_rate(self):
        """Fig. 1, in dB relative to 1 kHz."""
        want = {10: -7.37, 15: -4.04, 20: -2.28, 25: -1.27, 40: -0.30, 50: -0.15, 100: -0.03, 1000: 0, 2000: -0.03, 5000: -0.05, 10000: -0.14, 15000: -0.24, 20000: -0.35, 30000: -0.64, 50000: -1.32}
        for rate in (44100, 48000, 88200, 96000, 192000, 384000):
            at = [f for f in want if f < 0.46 * rate]
            z = db(self.tones(dict.fromkeys(at, 0.02), rate=rate)[at] / 0.02)
            for f, got in zip(at, z):
                with self.subTest(rate=rate, f=f):
                    np.testing.assert_allclose(got - z[at.index(1000)], want[f], atol=0.2)

    def test_channel_separation(self):
        """Fig. 4, from the left to the right channel and back."""
        at = np.array([100, 200, 500, 1000, 1600, 2000, 2500, 5000, 10000, 20000])
        for side, want in ((0, (-53, -59.4, -67.7, -75.7, -83.6, -87, -84.5, -73.9, -66.5, -60)),
                           (1, (-52.6, -59, -67.2, -72.8, -76.3, -76.3, -77.6, -78.8, -74.3, -66.4))):
            for rate in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 192000):
                f = at[at < 0.45 * rate] + 7  # clear of the hum
                z = self.tones(dict.fromkeys(f, 0.09), rate=rate, side=side)[f]
                with self.subTest(side=side, rate=rate):
                    np.testing.assert_allclose(db(z[:, 1 - side] / z[:, side]), want[:len(f)], atol=2)

    def test_hum_and_noise(self):
        """Below 1 W: 71.3 dB from 22 Hz to 22 kHz and 87.5 dB A-weighted on the left; hum of the right from fig. 5."""
        rate = 48000
        z = self.play(np.zeros((6 * rate, 2)))[rate:5 * rate] * np.sqrt(2 * FULL_W)
        power = 2 * abs(np.fft.rfft(z, axis=0)) ** 2 / len(z) ** 2
        f = np.fft.rfftfreq(len(z), 1 / rate)
        band = (f >= 22) & (f <= 22000)
        f, power = f[band], power[band]
        a = 1.2589 * 12194**2 * f**4 / ((f**2 + 20.6**2) * np.sqrt((f**2 + 107.7**2) * (f**2 + 737.9**2)) * (f**2 + 12194**2))
        self.assertAlmostEqual(10 * np.log10(power[:, 0].sum()), -71.3, delta=1)
        self.assertAlmostEqual(10 * np.log10((power[:, 0] * a**2).sum()), -87.5, delta=1)
        for hz, left, right in ((60, -82.1, -82.9), (120, -71.4, -77.7), (240, -99.5, -94.3)):
            np.testing.assert_allclose(10 * np.log10(power[abs(f - hz) < 2].sum(axis=0)), (left, right), atol=1)

    def test_noise_is_drawn_anew_for_every_track(self):
        data, tube = bytes(8 * 24000), ("--ratio", 1, "--tube-300b", "1,1")
        for options, same in (((), False), (("--turntable-seed", 7), True)):
            first, second = (self.frames(*tube, *options, data=data, rate=48000) for _ in range(2))
            self.assertEqual(np.array_equal(first, second), same)

    def test_noise_meets_without_a_step_where_tracks_join(self):
        silence = self.tmp / "silence.pcm"
        silence.write_bytes(bytes(8 * 24000))
        for ratio, neighbours in ((1, ()), (1, ("--lead-in", silence, "--lead-out", silence)), (4, ("--lead-in", silence, "--lead-out", silence))):
            with self.subTest(ratio=ratio, neighbours=len(neighbours)):
                out = self.frames("--ratio", ratio, "--taps", 26368, "--tube-300b", "1,1", *neighbours, data=silence.read_bytes(), rate=48000) / FULL
                middle = abs(out[len(out) // 3:len(out) // 2]).mean(axis=0)
                self.assertTrue((middle > 1e-6).all())
                for edge in (out[:24 * ratio], out[-24 * ratio:]):
                    self.assertTrue((abs(edge).max(axis=0) < 0.02 * middle).all())

    def test_noise_ends_alike_however_the_input_is_cut(self):
        """Nothing tells a single track that its end is near. The noise fades out over the last 20 ms all the same."""
        chain = ("--ratio", 1, "--tube-300b", "1,1", "--turntable-seed", 3)
        for length in (4096, 16384 + 500, 30000):
            silence = bytes(8 * length)
            out = self.frames(*chain, data=silence, rate=48000) / FULL
            with self.subTest(length=length):
                self.assertEqual(len(out), length)
                self.assertLess(abs(out[-240:]).max(), 0.25 * abs(out[-2400:-960]).max())
                for block in (64, 1024):
                    self.assertTrue(np.array_equal(out, self.frames(*chain, "--block", block, data=silence, rate=48000) / FULL))

    def test_noise_does_not_outlast_a_track_in_a_room(self):
        """The next conversion knows nothing of the noise in the previous one, so no room may go on with it past the join."""
        rate = 48000
        t = np.arange(rate * 5 // 2) / rate
        long = np.random.default_rng(3).normal(0, 0.03, (len(t), 4)) * 10 ** (-t / 1.0)[:, None]
        long[:200] = 0
        long[200] = 0.9, 0.3, 0.3, 0.9
        with wave.open(str(self.tmp / "long.wav"), "wb") as f:
            f.setparams((4, 4, rate, 0, "NONE", ""))
            f.writeframes(self.pcm(long))
        silence, tone = np.zeros((3 * rate, 2)), 0.2 * np.cos(2 * np.pi * 440 * np.arange(3 * rate) / rate)[:, None].repeat(2, axis=1)
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        rooms = {"hall": ("--brir", "concert_hall,1,1,30"), "file": ("--brir", "custom,1,1,30", "--brir-wav", "long.wav")}
        for name, room in rooms.items():
            for ratio, edge, x in ((1, 0, silence), (4, 0, silence), (4, 8192, silence), (4, 8192, tone)):
                chain = ("--ratio", ratio, "--taps", 26368, "--headroom", -6, "--tube-300b", "0.35,1", *room, "--edge-frames", edge)
                before.write_bytes(self.pcm(x))
                after.write_bytes(self.pcm(x))
                a = self.frames(*chain, "--turntable-seed", 1, "--lead-out", after, data=self.pcm(x), rate=rate) / FULL
                b = self.frames(*chain, "--turntable-seed", 2, "--lead-in", before, data=self.pcm(x), rate=rate) / FULL
                with self.subTest(room=name, ratio=ratio, edge=edge, music=x is tone):
                    self.assertEqual(len(a), len(x) * ratio - rate * ratio // 50 + edge)
                    if edge:
                        np.testing.assert_allclose(a[-2 * edge:], b[:2 * edge], atol=2e-9)
                    if x is silence:
                        self.assertLess(abs(a[len(a) - edge - 1] - b[edge]).max(), 2e-9)
                        # Until 25 ms before that it is as loud as ever.
                        level = [np.sqrt((a[at - rate * ratio // 5:at] ** 2).mean()) for at in (len(a) // 2, len(a) - 2 * edge - rate * ratio // 40)]
                        self.assertAlmostEqual(db(level[1] / level[0]), 0, delta=2)

    def test_noise_of_a_short_track_in_a_room(self):
        silence = self.tmp / "silence.pcm"
        silence.write_bytes(bytes(8 * 96000))
        chain = ("--ratio", 1, "--tube-300b", "0.35,1", "--brir", "concert_hall,1,1,30")
        for length in (300, 2000, 9000, 48000):
            out = self.frames(*chain, "--lead-in", silence, "--lead-out", silence, data=bytes(8 * length), rate=48000) / FULL
            with self.subTest(length=length):
                self.assertGreater(abs(out).max(), 1e-5)
                self.assertLess(abs(out[[0, -1]]).max(), 2e-9)

    def test_what_the_knobs_do(self):
        x = np.round(np.random.default_rng(1).uniform(-0.3, 0.3, (24000, 2)) * FULL) / FULL
        plain = self.frames("--ratio", 1, data=self.pcm(x), rate=48000)
        self.assertTrue(np.array_equal(plain, self.frames("--ratio", 1, "--tube-300b", "0.5,0", data=self.pcm(x), rate=48000)))
        for drive, watts in ((0, 0.062), (0.35, 1.55), (0.5, 2.78), (1, FULL_W)):  # of a full-scale sine
            with self.subTest(drive=drive):
                whole = self.tones({1000: 1.0}, f"{drive},1")[[1000, 2000], 0]
                self.assertAlmostEqual(self.told["tube_300b_full_scale_w"] / watts, 1, delta=0.01)
                half = self.tones({1000: 1.0}, f"{drive},0.5")[[1000, 2000], 0]
                self.assertAlmostEqual(abs(half[1] / whole[1]), 0.5, delta=0.01)


if __name__ == "__main__":
    unittest.main()
