#!/usr/bin/env python3
"""The tape machine of the compiled engine against the machine and the tape it stands for. Needs numpy and the binary
(HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_tape

Machine: Sony APR-5000, serial 11005, factory test sheet of 19 Sep 1989. Tape: RTM SM911, data sheet of 2022, page 3, in dB
above its reference level of 320 nWb/m; its hiss is the bias noise, its modulation noise the DC noise less that. A sine at
0 dBFS is 13.12 dB above that, as 514 nWb/m is -9 dBFS. Spectrum of the hiss at 15 ips: J. McKnight, JAES, January 1959, figure 6.
"""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from tests import test_engine
from tests.test_engine import FULL

REFERENCE = -13.12
STATIC = Path(__file__).resolve().parents[1] / "web/dsp_app/static"


def machine(ips, mix=1, asym=0):
    return "--tape", f"0.5,0.8,0.17,{mix},{asym},{ips}"


def knobs_of(case):
    """The argument of --tape as the panel keeps it."""
    return dict(zip(("drive", "sat", "width", "mix", "asym", "speed"), map(float, case.split(","))), enabled=True)


def a_weight(hz):
    square = hz ** 2
    return 1.2589 * 12194**2 * square**2 / ((square + 20.6**2) * (square + 12194**2) * np.sqrt((square + 107.7**2) * (square + 737.9**2)))


def ccir_weight(hz):
    """CCIR 468."""
    down = -4.737338981378384e-24 * hz**6 + 2.043828333606125e-15 * hz**4 - 1.363894795463638e-7 * hz**2 + 1
    across = 1.306612257412824e-19 * hz**5 - 2.118150887518656e-11 * hz**3 + 5.559488023498642e-4 * hz
    return 10 ** 0.91 * 1.246332637532143e-4 * hz / np.hypot(down, across)


class TapeTest(test_engine.EngineTest):
    HEADROOM = -20  # nothing limits then

    def play(self, x, *chain, rate=96000):
        x = np.repeat(np.asarray(x)[:, None], 2, 1) if np.ndim(x) == 1 else x
        over = ("--in-f32",) if np.abs(x).max(initial=0) > 1 else ()
        data = x.astype("<f4").tobytes() if over else self.pcm(x)
        return self.frames("--ratio", 1, "--headroom", self.HEADROOM, *over, *chain, data=data, rate=rate) / FULL / 10 ** (self.HEADROOM / 20)

    @staticmethod
    def tone(hz, db, rate=96000, seconds=1.5):
        return 10 ** (db / 20) * np.sin(2 * np.pi * hz * np.arange(int(seconds * rate)) / rate)

    @staticmethod
    def line(x, hz, rate=96000):
        """Of the last second, with what flutter makes of it at low frequencies."""
        spectrum = np.fft.rfft(x[-rate:] * np.hanning(rate)) * 4 / rate
        return 20 * np.log10(np.sqrt(np.sum(np.abs(spectrum[hz - 45:hz + 46]) ** 2) / 1.5) + 1e-12)

    def test_distortion_of_the_tape(self):
        for ips, want in ((15, {0: -60, 4.1: -52, 9: -40, 12.5: -30.5}), (30, {0: -67, 4.1: -55, 10: -40, 13: -30.5})):
            level, third = [], []
            for db in (REFERENCE, -11, -9, -7, -5, -4, -3, -2, -1, 0, 0.6, 1.2):
                x = self.play(self.tone(1000, db), *machine(ips))[:, 0]
                level.append(self.line(x, 1000))
                third.append(self.line(x, 3000) - level[-1])
            self.assertAlmostEqual(level[0], REFERENCE, delta=0.1)
            self.assertGreater(level[-1] - REFERENCE, max(want))  # np.interp would go on with the last point
            self.assertTrue(np.all(np.diff(level) > 0))
            np.testing.assert_allclose(np.interp(list(want), np.array(level) - REFERENCE, third), list(want.values()), atol=3)

    def test_treble_saturates_first_and_sooner_at_the_lower_speed(self):
        for ips, want in ((15, (10.5, 7.5)), (30, (11.5, 9))):
            got = [self.line(self.play(self.tone(hz, 0), *machine(ips))[:, 0], hz) - self.line(self.play(self.tone(hz, -40), *machine(ips))[:, 0], hz) - 40
                   for hz in (10000, 16000)]
            np.testing.assert_allclose(np.array(got) - REFERENCE, want, atol=1)

    def test_response_and_crosstalk_of_the_machine(self):
        at = np.array((31, 40, 65, 130, 250, 500, 1000, 2000, 4000, 8800, 10000, 13000, 16500, 20000, 25000, 27000))
        for ips, want, leak in ((15, (-.6, .45, -.55, -.15, 0, 0, 0, .05, .1, .05, .1, 0, -.1, -.45, -1.7, -2.15), -56.9),
                                (30, (-10.35, -6.2, -.45, -.45, -.05, .05, 0, -.1, -.15, 0, 0, .05, -.15, -.4, -1.3, -1.55), -55.2)):
            for rate in (44100, 96000):
                with self.subTest(ips=ips, rate=rate):
                    x = np.zeros((4 * rate, 2))
                    x[rate // 2, 0] = 0.05
                    sound, hiss = (self.play(played, *machine(ips), "--turntable-seed", 1, rate=rate) for played in (x, 0 * x))
                    left, right = 20 * np.log10(np.abs(np.fft.rfft(sound - hiss, axis=0))).T
                    got, there = left[4 * at[at < 0.46 * rate]], at[at < 0.46 * rate]
                    error = np.abs(got - left[4000] - np.array(want)[:len(got)])
                    self.assertLess(error[(there >= 100) & (there <= 10000)].max(), 0.2)
                    self.assertLess(error.max(), 0.5)
                    self.assertAlmostEqual(right[4000] - left[4000], leak, delta=0.5)

    def test_mixing_with_the_input_leaves_no_notch(self):
        """The response goes from that of the input to that of the machine without passing it."""
        rate, at, amounts = 48000, np.array((20, 25, 31, 36, 40, 50, 70, 100, 1000, 10000, 20000)), (0.001, 0.1, 0.3, 0.5, 0.7, 0.9, 1)
        x = np.zeros((3 * rate, 2))
        x[rate // 2, 0] = 0.05
        for ips in (15, 30):
            for asym in (0, 0.03):
                with self.subTest(ips=ips, asym=asym):
                    got = []
                    for mix in amounts:
                        sound, hiss = (self.play(played, *machine(ips, mix, asym), "--turntable-seed", 1, rate=rate) for played in (x, 0 * x))
                        got.append(20 * np.log10(np.abs(np.fft.rfft((sound - hiss)[:, 0])))[3 * at])
                    got = np.array(got) - np.array(got)[:, at == 1000]
                    self.assertGreater((np.diff(got, axis=0) * np.sign(got[-1])).min(), -0.03)
                    self.assertLess(np.abs(got[0]).max(), 0.02)
                    self.assertAlmostEqual(got[-1][0], {15: -6.07, 30: -18.35}[ips], delta=0.05)  # with the asymmetry as well

    def test_a_strong_bias_costs_level(self):
        """How steep the curve of the coating still is there, in what is played, in the loudness estimate and in the panel."""
        rate, cases = 48000, ("1,1,0.17,1,0.15,15", "1,1,0.17,1,-0.15,30", "0.85,1,0.17,1,0.15,0", "1,1,0.17,0.5,0.15,15", "0.5,0.8,0.17,1,0,30")
        want = []
        for case in cases:
            drive, sat, _, mix, asym, ips = map(float, case.split(","))
            share, soft, hard = (0.0973, 14.288, 15.243) if ips == 30 else (0.1104, 10.989, 15.176)
            b = asym * 4.527 * (0.01 + 6 * drive) / (2 - 1.5 * sat) / 3.7625
            slope = share / (1 + b**2 * 10 ** (-soft / 10)) ** 1.5 + (1 - share) / (1 + b**4 * 10 ** (-hard / 5)) ** 1.25
            want.append(20 * np.log10(1 - mix + mix * slope))
        self.assertLess(want[0], -0.5)
        x = np.zeros((3 * rate // 2, 2))
        x[:, 0] = self.tone(1000, -60, rate)
        for case, loss in zip(cases, want, strict=True):
            with self.subTest(case):
                sound, hiss = (self.play(played, "--tape", case, "--turntable-seed", 1, rate=rate)[:, 0] for played in (x, 0 * x))
                self.assertAlmostEqual(self.line(sound - hiss, 1000, rate) + 60, loss, delta=0.02)
                knobs = case.split(",")
                gains = []
                for asym in (knobs[4], "0"):
                    self.play(x[:4800], "--tape", ",".join((*knobs[:4], asym, knobs[5])), "--loudness-match", "1,0,na,-18,na,off", rate=rate)
                    gains.append(json.loads((self.tmp / "telemetry.json").read_text())["loudness_dsp_gain_db"])
                self.assertAlmostEqual(gains[1] - gains[0], loss, delta=0.002)
        if shutil.which("node"):
            source = (STATIC / "dsp_preview_math.js").read_text("utf-8")
            ask = f"{source}\nconsole.log(JSON.stringify({json.dumps([knobs_of(case) for case in cases])}.map(s => tapeMagDb(1000, tapePreviewParams(s, {rate})))))"
            np.testing.assert_allclose(json.loads(subprocess.run(["node", "-"], input=ask, capture_output=True, check=True, text=True, timeout=20).stdout), want, atol=0.001)

    def carrier(self, ips, *seed, rate=48000, hz=3150):
        """What becomes of a steady tone, as [sample, channel], without the ends."""
        x = self.play(self.tone(hz, -13, rate, 11), *machine(ips), *seed, rate=rate)[rate:]
        spectrum = np.fft.fft(x, axis=0)
        spectrum[len(x) * 6000 // rate:] = 0
        return np.fft.ifft(spectrum, axis=0)[rate // 2:-rate // 2] * np.exp(-2j * np.pi * hz / rate * np.arange(len(x)))[rate // 2:-rate // 2, None]

    def test_flutter_of_the_machine(self):
        rate = 48000

        def speed(ips, *seed):
            """How far off it is, weighted as in DIN 45507, for each channel."""
            turns = np.unwrap(np.angle(self.carrier(ips, *seed)), axis=0)
            off = np.fft.rfft(np.gradient(turns, axis=0) * rate / (2 * np.pi * 3150), axis=0)
            hz = np.fft.rfftfreq(len(turns), 1 / rate)
            weight = np.interp(np.log(np.maximum(hz, 0.01)), np.log((.1, .2, .315, .4, .63, .8, 1, 1.6, 2, 4, 6.3, 10, 20, 40, 63, 100, 200)),
                               (-48, -30.6, -19.7, -15, -8.4, -6, -4.2, -1.8, -.9, 0, -.9, -2.1, -5.9, -10.4, -14.2, -17.3, -23))
            return np.fft.irfft(off * (10 ** (weight / 20) * ((hz > 0.1) & (hz < 200)))[:, None], axis=0).T

        for ips, want in ((15, 0.016), (30, 0.017)):
            left, right = speed(ips)
            self.assertAlmostEqual(200 * left.std() / want, 1, delta=0.2)
            self.assertLess((left - right).std(), 0.02 * left.std())  # one tape runs past both heads
        one, same, other = (speed(15, "--turntable-seed", seed)[0] for seed in (1, 1, 2))
        self.assertTrue(np.array_equal(one, same))
        self.assertLess(abs(np.corrcoef(one, other)[0, 1]), 0.9)
        self.assertFalse(np.array_equal(left, speed(30)[0]))  # every track has its own

    def test_modulation_noise_of_the_tape(self):
        for ips, want in ((15, -57.9), (30, -54.5)):
            level = np.abs(self.carrier(ips))
            level = level / level.mean(0) - 1
            hz = np.fft.rfftfreq(len(level), 1 / 48000)
            weighted = np.fft.irfft(np.fft.rfft(level, axis=0) * (a_weight(hz) * (hz < 2500))[:, None], axis=0)
            np.testing.assert_allclose(20 * np.log10(weighted.std(0)), want, atol=2)
            self.assertLess(abs(np.corrcoef(level.T)[0, 1]), 0.1)  # each track of the tape has its own

    def silence(self, tape, *more, rate=48000, seconds=4):
        return self.play(np.zeros(int(seconds * rate)), *tape, *more, rate=rate)

    @staticmethod
    def level(x, weight, rate):
        """RMS of each channel against a sine at the reference level."""
        spectrum = np.abs(np.fft.rfft(x, axis=0)) * weight(np.fft.rfftfreq(len(x), 1 / rate))[:, None]
        return 10 * np.log10(4 * np.sum(spectrum**2, axis=0)) - 20 * np.log10(len(x)) - REFERENCE

    def test_hiss_of_the_tape(self):
        def band(hz):  # third-order filters at 20 Hz and 20 kHz
            return 1 / np.sqrt((1 + (20 / np.maximum(hz, 1e-3)) ** 6) * (1 + (hz / 20000) ** 6))

        for ips, weighted, ccir, above in ((15, -60.5, -47.5, 3.25), (30, -63.5, -51.0, 3.15)):
            for rate in (44100, 96000):
                with self.subTest(ips=ips, rate=rate):
                    x = self.silence(machine(ips), "--turntable-seed", 1, rate=rate, seconds=12)[rate:-rate]
                    level = self.level(x, a_weight, rate)
                    np.testing.assert_allclose(level, weighted, atol=0.5)
                    self.assertAlmostEqual(json.loads((self.tmp / "telemetry.json").read_text())["tape_hiss_dbfs_a"], weighted + REFERENCE, delta=0.01)
                    # The quasi-peak meter of the data sheet reads 4 dB more than the RMS value of such a noise.
                    np.testing.assert_allclose(self.level(x, ccir_weight, rate) + 4, ccir, atol=1)
                    np.testing.assert_allclose(self.level(x, band, rate) - level, above, atol=0.5)  # APR-5000
                    self.assertLess(abs(np.corrcoef(x.T)[0, 1]), 0.05)
                    if ips == 15:
                        power, hz = np.sum(np.abs(np.fft.rfft(x, axis=0)) ** 2, axis=1), np.arange(1, 10 * rate // 2 + 2) / 10 - 0.1
                        got = {f: 10 * np.log10(np.mean(power[(hz > f / 1.122) & (hz < f * 1.122)])) for f in (100, 200, 300, 500, 1000, 3000, 6000, 10000)}
                        np.testing.assert_allclose([got[f] - got[3000] for f in got], (14.5, 8.7, 6.2, 3.6, 1, 0, 0, 0.5), atol=1.7)

    def test_every_track_has_its_own_hiss(self):
        one, same, other = (self.silence(machine(15), "--turntable-seed", seed, "--threads", threads) for seed, threads in ((1, 1), (1, 3), (2, 4)))
        self.assertTrue(np.array_equal(one, same))
        valves = self.silence(("--tube-300b", "0.5,1"), "--turntable-seed", 1)
        for x, y in ((one, other), (one, valves), (self.silence(machine(15)), self.silence(machine(15)))):
            self.assertLess(abs(np.corrcoef(x[4800:-4800, 0], y[4800:-4800, 0])[0, 1]), 0.05)

    def test_hiss_keeps_its_place(self):
        """It is mixed like the tape, sinks below a hotter recording, never rises above that of the calibration, and needs a speed."""
        full = self.level(self.silence(machine(15), "--turntable-seed", 1), a_weight, 48000)
        for tape, want in ((machine(15, 0.25), -12.04), (("--tape", "1,1,0.17,1,0,15"), -10.09), (("--tape", "0,0,0.17,1,0,15"), 0)):
            with self.subTest(tape=tape):
                np.testing.assert_allclose(self.level(self.silence(tape, "--turntable-seed", 1), a_weight, 48000) - full, want, atol=0.05)
        self.assertFalse(self.silence(machine(0)).any())

    def test_hiss_fades_where_tracks_begin_end_and_meet(self):
        rate, ratio, edge = 44100, 4, 3528
        ms, quiet = rate * ratio // 1000, self.tmp / "quiet.pcm"
        quiet.write_bytes(bytes(8 * rate))
        chain = ("--ratio", ratio, "--taps", 26368, *machine(15))
        alone = self.silence(chain, rate=rate, seconds=2)
        before = self.silence(chain, "--edge-frames", edge, "--lead-out", quiet, rate=rate, seconds=2)
        after = self.silence(chain, "--edge-frames", edge, "--lead-in", quiet, rate=rate, seconds=2)
        # A DSD converter goes over from one track to the other in here.
        self.assertFalse(before[-2 * edge + ms:].any() or after[:2 * edge - ms].any())
        for name, x in (("start", alone), ("end", alone[::-1]), ("before", before[:-2 * edge][::-1]), ("after", after[2 * edge:])):
            with self.subTest(name):
                rms = [20 * np.log10(x[a * ms:b * ms].std()) for a, b in ((0, 1), (1, 5), (20, 60), (200, 1000))]
                self.assertLess(rms[0], rms[3] - 25)
                self.assertLess(rms[1], rms[3] - 12)
                self.assertAlmostEqual(rms[2], rms[3], delta=4)

    def test_no_room_goes_on_with_the_hiss_of_the_track_before(self):
        """The next conversion knows nothing of it, so up to the join it has gone, however long a room or a filter rings."""
        rate, ratio, edge = 44100, 4, 3528
        ms, quiet = rate * ratio // 1000, self.tmp / "quiet.pcm"
        quiet.write_bytes(bytes(8 * rate))
        near, hall = (("--brir", f"{room},1,1,30") for room in ("studio_nearfield", "concert_hall"))
        for name, seconds, more in (("near", 2, near), ("hall", 3, hall), ("short track", 0.3, hall),
                                    ("equaliser", 3, (*hall, "--pultec", "60,4,2,8000,3,5,10000,0", "--neve-1073", "0.3,0.5"))):
            for overlap in (0, edge):
                with self.subTest(name, overlap=overlap):
                    chain = ("--ratio", ratio, "--taps", 26368, *machine(15), *more, "--turntable-seed", 7,
                             *(("--edge-frames", overlap) if overlap else ()))
                    before = self.silence(chain, "--lead-out", quiet, rate=rate, seconds=seconds)
                    after = self.silence(chain, "--lead-in", quiet, rate=rate)
                    if overlap:
                        self.assertLess(np.abs(before[-2 * edge:]).max() + np.abs(after[:2 * edge]).max(), 2e-7)
                        before, after = before[:-2 * edge], after[2 * edge:]
                    self.assertLess(np.abs(before[-1]).max() + np.abs(after[0]).max(), 2e-7)
                    level = 20 * np.log10(before[len(before) // 4:-40 * ms].std())
                    self.assertAlmostEqual(20 * np.log10(before[-40 * ms:-20 * ms].std()), level, delta=4)  # until then it stays

    def test_distortion_does_not_fold_back(self):
        for rate, hz in ((44100, 19900), (48000, 19900), (96000, 18300)):
            with self.subTest(rate=rate):
                x = self.play(self.tone(hz, -1, rate), *machine(15), rate=rate)[-rate:, 0]
                spectrum = 20 * np.log10(np.abs(np.fft.rfft(x * np.hanning(rate))) * 4 / rate + 1e-12)
                self.assertLess(spectrum[20:hz - 2000].max(), -80)  # nearer to the tone there is flutter

    def test_any_setting_keeps_the_level(self):
        """Settings saved for the former model have to stay sensible."""
        quiet, loud = self.tone(1000, -50), self.tone(60, 0) * 0.7 + self.tone(7000, 0) * 0.3
        for knobs in ("0.5,0.8,0.17,0.25,0.03,15", "0,0,0,1,0,0", "1,1,0.96,1,0.15,30", "1,1,0.96,1,-0.15,0", "1,0,0.5,0.5,-0.15,15"):
            with self.subTest(knobs=knobs):
                self.assertAlmostEqual(self.line(self.play(quiet, "--tape", knobs)[:, 0], 1000), -50, delta=0.6)
                self.assertLess(np.abs(self.play(loud, "--tape", knobs)).max(), 1.3)

    def test_two_conversions_run_true_where_they_meet(self):
        rate, ratio, edge = 44100, 4, 3528
        cut = 3 * rate
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        tone = np.repeat(self.tone(15000, -8, rate, 6)[:, None], 2, 1)
        data = self.pcm(tone)
        before.write_bytes(data[:cut * 8])
        after.write_bytes(data[cut * 8:])
        chain = ("--ratio", ratio, "--taps", 26368, "--headroom", -6, *machine(15), "--edge-frames", edge)
        for room in ((), ("--brir", "studio_nearfield,1,1,30")):
            with self.subTest(room=room):
                a = self.frames(*chain, *room, "--lead-out", after, data=data[:cut * 8]) / FULL
                b = self.frames(*chain, *room, "--lead-in", before, data=data[cut * 8:]) / FULL
                x, y = a[-2 * edge:], b[:2 * edge]
                self.assertLess(np.abs(x - y).max(), 1e-3 * np.abs(x).max())


    def test_hiss_does_not_depend_on_the_size_of_the_blocks(self):
        before = self.tmp / "before.pcm"
        before.write_bytes(bytes(24000 * 8))
        chain = ("--ratio", 1, "--tape", "0.5,0.8,0.17,1,0,15", "--turntable-seed", 31, "--lead-in", before)
        plays = [self.engine(*chain, "--block", block, data=bytes(48000 * 8), rate=96000).stdout for block in (16384, 256, 64)]
        self.assertEqual(plays[0], plays[1])
        self.assertEqual(plays[0], plays[2])


if __name__ == "__main__":
    unittest.main()
