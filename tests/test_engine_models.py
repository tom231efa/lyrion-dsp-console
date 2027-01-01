#!/usr/bin/env python3
"""Modelled devices and equaliser files of the compiled engine against what they stand for. Needs numpy and the binary
(HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_models
"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import wave

try:
    import numpy as np
except ImportError:
    np = None

from tests import test_engine
from tests.test_engine import FULL


class ModelTest(test_engine.EngineTest):
    def level(self, *chain, rate, at, side=None):
        """Response in dB to an impulse on both inputs or on one, as [frequency, output]."""
        x = np.zeros((2 * rate, 2))
        x[rate, slice(None) if side is None else side] = 0.05
        out = self.frames("--ratio", 1, "--headroom", 0, *chain, data=self.pcm(x), rate=rate) / FULL / 0.05
        return 20 * np.log10(np.abs(np.fft.rfft(out, axis=0))[2 * np.asarray(at)] + 1e-12)

    def test_equaliser_rules_for_one_channel_and_widths_in_octaves(self):
        rules = self.tmp / "stereo.txt"
        rules.write_text("Channel: L\nFilter: ON PK Fc 1000 Hz Gain -9 dB BW Oct 0.1\nChannel: R\n"
                         "Filter 2: ON PK Fc 1000 Hz Gain -6 dB Q 2\nChannel: C\nFilter 3: ON PK Fc 1000 Hz Gain 6 dB Q 1\n")
        for mode in ("minimum", "linear"):
            with self.subTest(mode=mode):
                got = self.level("--peq", rules, "--peq-mode", mode, rate=48000, at=(1000, 1100))
                np.testing.assert_allclose(got, [[-9, -6], [-1.173, -5.193]], atol=0.01)

    def test_which_lines_are_equaliser_rules(self):
        """Files that were in use before `Channel` and rules without a number were known have to sound as they did."""
        rule = "PK Fc 1000 Hz Gain -9 dB Q 2"
        for text, want in ((f"Filter 1:ON {rule}", 0), (f"Filter 1 : ON {rule}", 0), (f"Preamp: -3 dB # Filter 1: ON {rule}", -9), (f"Filter:ON {rule}", -9),
                           (f"Preamp: -3 dB # Filter: ON {rule}", 0), (f"\ufeff# Filter: ON {rule}", 0), (f"\ufeffFilter 1: ON {rule}", -9), (f"\ufeffFilter: ON {rule}", -9),
                           (f"\ufeffChannel: L\r\nFilter 1: ON {rule}", (-9, 0)), (f"\ufeff  Channel: L\r\nFilter 1: ON {rule}", (-9, 0)),
                           (f"\ufeff\tFilter: ON {rule}", -9), ("\ufeff  PK 1000 -9 2", 0), (f"\ufeff# Filter 1: ON {rule}", -9)):
            rules = self.tmp / "rules.txt"
            rules.write_text(text + "\n", encoding="utf-8")
            with self.subTest(text=text):
                np.testing.assert_allclose(self.level("--peq", rules, rate=48000, at=(1000,))[0], np.zeros(2) + want, atol=0.01)

    def test_bad_numbers_do_not_stop_other_equaliser_rules(self):
        rules = self.tmp / "rules.txt"
        rules.write_text("Filter: OFF PK Fc 1000 Hz Gain -9 dB Q .\n"
                         "Filter: ON PK Fc 1000 Hz Gain --9 dB Q 2\n"
                         "Filter 1: ON PK Fc . Hz Gain -9 dB Q 2\n"
                         "Filter 2: ON PK Fc 1000 Hz Gain -3 dB BW Oct .\n"
                         "Channel: R\nPK 1000 -6 2\n")
        for mode in ("minimum", "linear"):
            with self.subTest(mode=mode):
                got = self.level("--peq", rules, "--peq-mode", mode, rate=44100, at=(1000,))
                np.testing.assert_allclose(got[0], [-3, -9], atol=0.01)

    def test_impossible_equalisers_do_not_stop_the_track(self):
        rules = self.tmp / "impossible.txt"
        data = self.noise(0.25, level=0.1)
        alone = self.frames("--ratio", 1, data=data)
        too_much = "Channel: R\n" + "Filter: ON PK Fc 1000 Hz Gain 120 dB Q 2\n" * 53
        for mode, text in (("minimum", too_much), ("linear", too_much), ("minimum", "PK 1000 -9 2E9\n")):
            rules.write_text(text)
            with self.subTest(mode=mode, text=text[:20]):
                self.assertTrue(np.array_equal(alone, self.frames("--ratio", 1, "--peq", rules, "--peq-mode", mode, data=data)))

    def test_rules_for_one_channel_come_before_the_channels_are_mixed(self):
        rules, room = self.tmp / "right.txt", self.tmp / "room.wav"
        rules.write_text("Channel: R\nFilter: ON PK Fc 1000 Hz Gain -12 dB Q 2\n")
        with wave.open(str(room), "wb") as f:
            f.setparams((2, 2, 48000, 0, "NONE", ""))
            f.writeframes(np.array([[30000, 15000], [2000, 9000], [-900, 4000]], "<i2").tobytes())
        for field in (("--xtc", "regularized,30,0.6"), ("--stereo-field", "4,0.5"), ("--xtc", "race,30,0.6", "--conv", room)):
            for side in (0, 1):
                with self.subTest(field=field, side=side):
                    got = [self.level("--peq", rules, "--peq-mode", mode, *field, rate=48000, at=(1000,), side=side) for mode in ("minimum", "linear")]
                    np.testing.assert_allclose(got[0], got[1], atol=0.05)

    def test_the_first_step_of_a_knob_does_not_change_the_loudness(self):
        amplifier = "--headroom", -4.5, "--tube-300b", "1,1", "--turntable-seed", 1, "--otl-hd820", "120,100"
        for others in ((*amplifier, "--turntable", "lp12_mc,0.7,0.35,0.75,0"), amplifier):
            off, on = (self.level("--pultec", f"20,2.5,2.5,12000,{knob},5,20000,0", *others, rate=44100, at=(1000,)) for knob in (0, 0.25))
            with self.subTest(others=others):
                np.testing.assert_allclose(on, off, atol=0.1)

    def test_deemphasis_and_crossfeed_at_low_rates(self):
        for rate in (8000, 22050, 32000):
            f = np.arange(500, int(0.45 * rate), 500)
            w = (2 * np.pi * f) ** 2
            want = 10 * np.log10((1 + w * 15e-6**2) / (1 + w * 50e-6**2))
            with self.subTest(rate=rate):
                np.testing.assert_allclose(self.level("--deemph", "minimum", rate=rate, at=f)[:, 0], want, atol=0.04)
                other = [self.level("--crossfeed", "high", rate=r, at=(200, 700, 1500), side=0)[:, 1] for r in (rate, 96000)]
                np.testing.assert_allclose(*other, atol=0.75 if rate == 8000 else 0.1)

    def test_crossfeed_has_the_settings_of_the_device(self):
        """R. Watts on X-PHD, 2017: red 650 Hz 9.5 dB, green 700 Hz 6 dB, blue 700 Hz 4.5 dB; the bass comes up by about
        1, 1.5 and 1.9 dB (April), by 1 dB on red and 1.8 dB on blue (October). The devices filter at 705.6 or 768 kHz."""
        at = (20, 700, 1500, 5000)
        for level, corner, apart, lift in (("low", 650, 9.5, 1.0), ("mid", 700, 6.0, 1.5), ("high", 700, 4.5, 1.85)):
            device = self.level("--crossfeed", level, rate=768000, at=at, side=0)
            for rate in (22050, 44100, 192000):
                with self.subTest(level=level, rate=rate):
                    own, other = self.level("--crossfeed", level, rate=rate, at=(20, corner), side=0).T
                    self.assertAlmostEqual(own[0] - other[0], apart, delta=0.05)
                    self.assertAlmostEqual(other[0] - other[1], 3.0, delta=0.05)
                    bass, treble = self.level("--crossfeed", level, rate=rate, at=(20, min(19000, int(0.45 * rate))))[:, 0]
                    self.assertAlmostEqual(bass - treble, lift, delta=0.1)
                    self.assertAlmostEqual(bass, 0, delta=0.05)
                    got = self.level("--crossfeed", level, rate=rate, at=at, side=0)
                    np.testing.assert_allclose(got[:, 0], device[:, 0], atol=0.05)
                    np.testing.assert_allclose(got[:3, 1], device[:3, 1], atol=0.15)

    def test_treble_of_the_tube_equaliser_does_not_depend_on_the_rate(self):
        at = np.array((1000, 5000, 10000, 12000, 16000, 19000))
        for knobs in ("60,0,0,16000,10,0,10000,0", "60,0,0,10000,0,5,20000,10", "60,6,4,12000,7,3,20000,4"):
            want = self.level("--pultec", knobs, rate=192000, at=at)[:, 0]
            for rate in (44100, 48000, 96000):
                with self.subTest(knobs=knobs, rate=rate):
                    got = self.level("--pultec", knobs, rate=rate, at=at)[:, 0]
                    np.testing.assert_allclose(got - got[0], want - want[0], atol=0.1)

    def test_treble_of_an_output_impedance_does_not_depend_on_the_rate(self):
        at = np.array((1000, 60, 92, 300, 5000, 10000, 15000, 19000))
        for load in ("120,0", "43,50"):
            want = self.level("--otl-hd820", load, rate=384000, at=at)[:, 0]
            for rate in (44100, 48000, 96000):
                with self.subTest(load=load, rate=rate):
                    got = self.level("--otl-hd820", load, rate=rate, at=at)[:, 0]
                    np.testing.assert_allclose(got - got[0], want - want[0], atol=0.05)

    def test_output_impedance_acts_on_the_measured_headphone(self):
        """K. Howard, headphonetestlab.co.uk, HD 820 no. 05491, left: ohms read from the vector graph. He gives
        no angles; these are those of a passive network with that curve. Without them the values move by 0.09 dB at most."""
        at = np.array((1000, 20, 40, 69, 92, 150, 300, 500, 2000, 3450, 5000, 10000, 15000, 20000))
        ohms = np.array((380.6, 408.6, 462.6, 512.3, 485.5, 471.7, 433.5, 415.3, 340.5, 326.6, 338.2, 366.7, 407.4, 452.0))
        angle = np.radians((-8.7, 11.4, 8.4, 2.2, -1.5, -4.1, -6.8, -6.5, -3.6, 1.9, 6.1, 14.8, 19.6, 21.9))
        z = ohms * np.exp(1j * angle)
        for load in (30, 43, 120):
            want = 20 * np.log10(np.abs(z / (z + load)))
            for rate in (44100, 48000, 192000):
                with self.subTest(load=load, rate=rate):
                    got = self.level("--otl-hd820", f"{load},0", rate=rate, at=at)[:, 0]
                    np.testing.assert_allclose(got - got[0], want - want[0], atol=0.07)
        got = self.level("--otl-hd820", "30,0", rate=48000, at=(69, 3450))[:, 0]
        self.assertAlmostEqual(got[0] - got[1], 0.27, delta=0.03)  # printed beside his attenuation graph

    def test_measured_headphone_loads(self):
        # Impedance magnitude (ohms) and electrical phase (degrees), read on logarithmic frequency axes.
        # Headphone Test Lab, left capsule. Phase inferred from the passive fit. T1 second generation.
        at = np.array([20, 60, 90, 110, 150, 300, 500, 1000, 2000, 3500, 5000, 7400, 10000, 15000, 20000])
        curves = {
            "t1": (
                (653.0, 866.9, 906.1, 899.6, 860.6, 717.7, 635.2, 580.2, 576.5, 569.5, 612.0, 615.5, 572.0, 574.2, 575.2),
                (12.6, 8.1, 0.6, -3.4, -8.8, -13.7, -11.3, -6.2, -2.0, 0.7, 1.1, -1.8, -1.2, 0.6, 1.9)),
            "hd800s": (
                (394.7, 567.5, 596.1, 598.2, 593.7, 502.1, 420.1, 346.2, 322.3, 325.9, 331.2, 343.3, 361.0, 399.9, 441.5),
                (17.4, 11.5, 4.0, -0.1, -6.2, -16.4, -17.4, -11.4, -3.7, 2.1, 5.8, 9.8, 12.5, 14.7, 14.7)),
            "adx5000": (
                (433.7, 678.7, 812.5, 790.3, 683.7, 481.6, 422.1, 401.6, 398.0, 448.7, 414.7, 403.1, 408.5, 421.7, 434.8),
                (13.2, 18.8, 4.5, -6.0, -17.5, -18.2, -12.3, -5.8, -1.3, -0.6, -0.6, 0.9, 1.4, 1.5, 1.3)),
            "hd650": (
                (330.6, 414.2, 432.7, 428.1, 407.5, 352.3, 329.0, 312.4, 307.4, 313.6, 308.4, 313.7, 321.5, 336.8, 353.1),
                (7.9, 7.3, 0.9, -2.7, -7.2, -9.5, -7.0, -3.3, -0.6, 1.3, 2.6, 4.3, 5.7, 7.4, 8.2)),
            # Reference Audio Analyzer, mean magnitude and mean phase. Both 250 ohm models are Pro.
            "hd600": (
                (306.9, 405.4, 467.2, 477.5, 449.7, 360.5, 327.8, 305.7, 300.6, 311.2, 309.0, 315.4, 325.3, 344.6, 362.2),
                (9.2, 13.7, 6.6, 0.4, -7.5, -11.3, -9.1, -4.8, 0.0, 2.9, 3.6, 6.3, 8.1, 10.3, 11.7)),
            "hd660s": (
                (167.7, 278.0, 374.1, 382.9, 336.9, 222.6, 186.7, 166.4, 160.3, 162.0, 168.8, 167.0, 174.6, 190.6, 206.3),
                (16.4, 25.6, 11.3, -0.1, -15.1, -21.7, -16.6, -8.9, -1.8, 3.7, 5.3, 9.8, 13.7, 18.6, 21.5)),
            "dt880_250": (
                (265.5, 287.3, 285.4, 282.5, 275.6, 256.1, 244.3, 234.4, 232.0, 235.0, 240.7, 241.8, 245.9, 258.7, 272.9),
                (6.4, 0.7, -1.9, -3.0, -4.5, -5.6, -4.6, -2.1, 0.8, 3.7, 4.9, 6.4, 8.7, 12.1, 14.3)),
            "dt990_250": (
                (264.5, 365.9, 351.2, 329.1, 296.9, 254.3, 241.0, 235.1, 235.2, 236.9, 239.3, 242.6, 247.7, 260.5, 274.8),
                (11.9, 3.2, -7.5, -10.4, -12.5, -9.2, -6.3, -2.3, 0.8, 3.2, 4.3, 6.5, 8.5, 11.9, 13.8)),
            "dt990_600": (
                (638.3, 806.7, 822.3, 791.0, 729.3, 637.4, 614.5, 601.9, 599.8, 603.9, 612.4, 618.5, 624.8, 643.9, 667.6),
                (7.4, 5.1, -3.1, -6.5, -9.0, -7.1, -4.9, -2.3, -0.6, 0.6, 0.9, 1.0, 0.8, 0.7, -0.2)),
        }
        for load, (ohms, angle) in curves.items():
            z = ohms * np.exp(1j * np.radians(angle))
            for rate, r in ((44100, 120), (192000, 120), (48000, 43)):
                with self.subTest(load=load, rate=rate, r=r):
                    want = 20 * np.log10(np.abs(z / (z + r)))
                    got = self.level("--otl-hd820", f"{r},0,{load}", rate=rate, at=at)[:, 0]
                    np.testing.assert_allclose(got - got[7], want - want[7], atol=0.052)

    def test_plain_mojo_shelf_corners_below_cd_rate(self):
        for fit, corners in ((0, (46, 82, 3000, 8700)), (1, (55, 125, 3000, 8700))):
            for rate in (8000, 22050, 32000):
                for i, hz in enumerate(corners):
                    if hz >= rate / 2:
                        continue
                    with self.subTest(fit=fit, rate=rate, hz=hz):
                        eq = ",".join(str(8 if j == i else 0) for j in range(4))
                        got = self.level("--mojo2-eq", eq, "--mojo2-fit", fit, rate=rate, at=(hz,))[0, 0]
                        reserve = json.loads((self.tmp / "telemetry.json").read_text())["headroom_db"]
                        self.assertAlmostEqual(got - reserve, 4, delta=0.09)

    def test_pass_treble_does_not_return_in_band(self):
        rate = 44100
        for hz in (17000, 19000, 20000):
            with self.subTest(hz=hz):
                tone = 0.999 * np.sin(2 * np.pi * hz * np.arange(rate) / rate)
                data = self.pcm(np.column_stack([tone, -tone]))
                y = self.frames("--ratio", 1, "--pass-h2", "5,neg", data=data, rate=rate)[rate // 2:]
                a = np.abs(np.fft.rfft(y, axis=0))
                self.assertTrue(np.all(a[hz // 2] > FULL * rate / 10))
                residual = np.delete(a, (0, hz // 2), axis=0)
                self.assertLess(20 * np.log10((residual.max(axis=0) / a[hz // 2]).max()), -94)

    def test_second_harmonic_generator_follows_the_measured_circuit(self):
        """N. Pass, H2 Harmonic Generator DIY V1 (2019), read from the original figures. Full scale is 1 V."""
        t = np.arange(48000) / 48000

        def harmonics(volts, setting):
            x = np.column_stack([volts * np.cos(2 * np.pi * 1000 * t)] * 2)
            y = self.frames("--ratio", 1, "--headroom", -6, "--pass-h2", setting, data=self.pcm(x), rate=48000)[24000:, 0]
            h = np.fft.rfft(y / FULL)[500 * np.arange(1, 6)]
            return (h * np.exp(-1j * np.arange(1, 6) * np.angle(h[0]))).real[1:] / abs(h[0])

        for volts, percent in ((0.1, 0.155), (0.2, 0.295), (0.3, 0.456), (0.5, 0.806), (0.7, 1.218), (0.999, 2.02)):
            with self.subTest(volts=volts):
                got = 100 * np.linalg.norm(harmonics(volts, "2,neg"))
                self.assertAlmostEqual(20 * np.log10(got / percent), 0, delta=1)
        # Spectrum at 0.5 V: the second at -44.1 dB. The third lies 19.0 dB lower there and 14.1 dB in the scope picture.
        second, third = harmonics(0.5, "1.49,neg")[:2]
        self.assertAlmostEqual(20 * np.log10(-second), -44.1, delta=0.5)
        self.assertAlmostEqual(20 * np.log10(third / second), (-19.0 - 14.1) / 2, delta=0.5)
        # Negative phase dips at both peaks of the signal, positive phase rises; the third flattens the peaks either way.
        for level in (0.5, 1, 5):
            neg, pos = harmonics(0.999, f"{level},neg"), harmonics(0.999, f"{level},pos")
            with self.subTest(level=level):
                self.assertAlmostEqual(-100 * neg[0], level, delta=0.01 * level)
                np.testing.assert_allclose(pos[:3], neg[:3] * (-1, 1, -1), rtol=0.01)
                self.assertLess(neg[1], 0)

    def test_tape_starts_silent(self):
        for rate, tape in ((44100, "0.8,0.5,0.5,1,0.15,0"), (96000, "0.5,0.5,0.5,1,0.1,0")):  # without a speed it has no hiss
            with self.subTest(rate=rate):
                self.assertFalse(self.frames("--ratio", 1, "--tape", tape, data=bytes(8 * rate), rate=rate).any())

    def test_transients_do_not_clip_behind_a_bass_transform(self):
        lt = ("--ratio", 1, "--headroom", 0, "--linkwitz", "80,0.2,80,5")
        impulse = np.zeros((44100, 2))
        impulse[0] = 0.01
        worst = np.sign(self.frames(*lt, data=self.pcm(impulse))[:30000][::-1].astype(float))  # what drives it the most
        for level, held in ((0.99, True), (0.1, False)):
            self.engine(*lt, data=self.pcm(level * worst))
            told = json.loads((self.tmp / "telemetry.json").read_text())
            self.assertEqual((told["clipped_samples"], told["limiter_active_frames"] > 0), (0, held))

    def test_live_loudness_does_not_shift_the_level_of_a_track(self):
        """The gain stays for the whole track, so it must not depend on where the volume stood when it began."""
        volume, data = self.tmp / "volume", self.noise(1.0, 48000, 0.2)
        chain = ("--ratio", 4, "--taps", 26368, "--rme-loudness", "7,7,-30,-20", "--volume-file", volume, "--loudness-match", "1,0,na,-18,na,off")
        gains = []
        for v in (100, 50, 20):
            volume.write_text(str(v))
            self.engine(*chain, data=data, rate=48000)
            gains.append(json.loads((self.tmp / "telemetry.json").read_text())["loudness_dsp_gain_db"])
        self.assertEqual(len(set(gains)), 1, gains)

    MOJO_2 = (  # Hi-Fi News, Lab Report of Mojo 2 (2022), graph 2, referred to 1 kHz: band, setting, {Hz: dB}
        (0, 9, {25: 8.44, 30: 7.28, 40: 5.12, 50: 3.61, 60: 2.68, 80: 1.65, 100: 1.08, 150: 0.49}),
        (0, -9, {25: -8.39, 40: -5.02, 60: -2.67, 100: -1.08}),
        (0, 4, {30: 3.3, 40: 2.31, 60: 1.16, 100: 0.44}),
        (1, 9, {25: 8.99, 60: 8.82, 80: 8.5, 100: 7.89, 125: 6.76, 150: 5.47, 200: 3.17, 250: 1.7, 300: 0.94}),
        (1, 4, {60: 3.88, 100: 3.27, 125: 2.6, 150: 1.9, 200: 0.94, 250: 0.46}),
        (2, 9, {1500: 0.85, 2000: 2.48, 3000: 5.6, 4000: 7.36, 6000: 8.46, 10000: 8.79, 15000: 8.82}),
        (2, -9, {1500: -0.98, 2000: -2.72, 3000: -5.88, 4000: -7.49, 6000: -8.37, 10000: -8.55, 15000: -8.6}),
        (2, 4, {2000: 0.76, 3000: 2.15, 4000: 3.16, 6000: 3.76, 10000: 4.0}),
        (3, 9, {3000: 0.49, 5000: 1.36, 8000: 3.14, 10000: 4.47, 12000: 5.77, 15000: 7.51, 17000: 8.28}),
        (3, -9, {5000: -1.32, 8000: -3.01, 10000: -4.32, 12000: -5.56, 15000: -7.32, 18000: -8.48}),
    )

    def test_tone_controls_of_mojo_2(self):
        for rate in (44100, 192000):
            for band, db, seen in self.MOJO_2:
                knobs = ",".join(str(db if i == band else 0) for i in range(4))
                with self.subTest(rate=rate, knobs=knobs):
                    got = self.level("--mojo2-eq", knobs, rate=rate, at=(1000, *seen))
                    np.testing.assert_allclose(got[1:, 1] - got[0, 1], list(seen.values()), atol=0.15)
        noise = self.noise(0.5)
        for fit in range(3):
            self.assertEqual(self.engine("--mojo2-eq", "0,0,0,0", "--mojo2-fit", fit, data=noise).stdout, self.engine(data=noise).stdout)

    def test_treble_of_dave_hugo_2_and_mojo(self):
        """Hugo 2 is Hi-Fi News, August 2018, at 20 and 45 kHz, and between them Qutest with the same filters (Stereophile, January 2019)."""
        def treble(voicing, at, rate=192000):
            return self.level("--ratio", 2, "--taps", 8192, "--voicing", voicing, rate=rate, at=at)[:, 0]
        red = {10000: -0.23, 15000: -0.53, 20000: -0.85, 30000: -2.06, 45000: -4.8}
        for names, seen in (
            # GoldenSound, March 2022, and Stereophile, June 2017, at 60 kHz.
            (("wta-hf",), {5000: -0.06, 10000: -0.19, 15000: -0.43, 20000: -0.77, 30000: -1.75, 40000: -3.19, 45000: -4.05, 60000: -8.0}),
            (("hugo2-hf",), {20000: -0.85, 45000: -4.7}),
            (("wta-warm-iir", "lab-orange"), {10000: -0.02, 20000: -0.1, 45000: -1.35}),
            (("hugo2-warm-iir", "lab-red", "hugo2-warm-hf"), red),
            # Stereophile, January 2016, fig. 3.
            (("mojo1-classic",), {20: -0.05, 100: 0, 10000: 0.03, 15000: 0, 20000: -0.11, 25000: -0.39, 30000: -0.86, 40000: -2.33, 45000: -3.24, 60000: -6.13}),
        ):
            at = (1000, *seen)
            for name in names:
                with self.subTest(name):
                    got = treble(name, at) - treble("wta-ref", at)
                    np.testing.assert_allclose(got[1:] - got[0], list(seen.values()), atol=0.25 if 60000 in seen else 0.1)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_panel_draws_these_curves(self):
        at = [20, 60, 125, 400, 1000, 3000, 8000, 12000, 16000, 20000]
        source = Path(__file__).resolve().parents[1] / "web/dsp_app/static/dsp_preview_math.js"
        ask = "process.stdout.write(JSON.stringify(vm.runInNewContext(fs.readFileSync(0, 'utf8'))))"
        voicings = ["wta-hf", "wta-warm", "wta-warm-hf", "hugo2-hf", "hugo2-warm-hf", "wta-warm-iir", "hugo2-warm-iir", "lab-orange", "lab-red", "mojo1-classic"]
        knobs = [[9, 0, 0, 0], [0, -9, 0, 0], [0, 0, 9, 0], [0, 0, -5, 0], [0, 0, 0, -9], [3, -2, 4, 7]]
        for rate in (44100, 96000):
            script = (f"{source.read_text('utf-8')}\n(() => {{ const at = {at}, F = {2 * rate}; return [...{json.dumps(voicings)}.map(v => at.map(f => voicingDb(f, v, F))), "
                      f"...[0, 1, 2].flatMap(fit => {knobs}.map(k => at.map(f => mojo2MagDb(f, ...k, F, fit))))]; }})()")
            drawn = json.loads(subprocess.run(["node", "-e", ask], input=script, capture_output=True, check=True, text=True).stdout)
            chains = [("--voicing", v) for v in voicings] + [("--mojo2-fit", fit, "--mojo2-eq", ",".join(map(str, k))) for fit in range(3) for k in knobs]
            flat = self.level("--ratio", 2, "--taps", 8192, rate=rate, at=at)[:, 0]
            for chain, curve in zip(chains, drawn, strict=True):
                with self.subTest(rate=rate, chain=chain):
                    got = self.level("--ratio", 2, "--taps", 8192, *chain, rate=rate, at=at)[:, 0] - flat
                    np.testing.assert_allclose(got - got[4], np.array(curve) - curve[4], atol=0.03)


class ConverterTest(test_engine.EngineTest):
    """The R-2R converters against published measurements of the machines they stand for; see r2r_models.hpp."""

    def convert(self, model, x, *more, rate=44100, ratio=4, bits=16, dither=False):
        """What comes out for a file of that word length on the left and silence on the right, full scale being 1."""
        noise = np.random.default_rng(3).random((2, len(x))) if dither else np.zeros((2, 1))
        step = 2.0 ** (1 - bits)
        x = np.clip(np.round(x / step + noise[0] - noise[1]) * step, -1, 1 - step)
        out = self.frames("--ratio", ratio, "--taps", 26368, "--headroom", -4.5, "--r2r-dac", model + ",1,0.5,0.5", *more,
                          data=self.pcm(np.stack([x, 0 * x], 1)), rate=rate)
        return out / FULL * 10 ** (4.5 / 20)

    @staticmethod
    def tone(hz, level, seconds=1.4, rate=44100):
        return 10 ** (level / 20) * np.sin(2 * np.pi * hz * np.arange(int(seconds * rate)) / rate)

    @staticmethod
    def power(x, rate):
        """Power in dB below a full-scale sine of the whole seconds in the middle: [Hz below and above] -> dB."""
        seconds = int(len(x) / rate - 0.3)
        x = x[int(0.15 * rate):][:seconds * rate]
        n = np.arange(len(x)) * 2 * np.pi / len(x)
        window = 1 - 1.942604 * np.cos(n) + 1.340318 * np.cos(2 * n) - 0.440811 * np.cos(3 * n) + 0.043097 * np.cos(4 * n)
        spectrum = 4 * np.abs(np.fft.rfft(x * window)) ** 2 / len(x) / np.sum(window ** 2)
        return lambda a, b: 10 * np.log10(spectrum[int(a * seconds):int(b * seconds) + 1].sum() + 1e-30)

    def distortion(self, model, level, hz=1000, **how):
        power = self.power(self.convert(model, self.tone(hz, level, how.pop("seconds", 1.4)), **how)[:, 0], 176400)
        lines = [power(hz * k - 5, hz * k + 5) for k in range(1, 18)]
        return 10 * np.log10(sum(10 ** (v / 10) for v in lines[1:])) - lines[0], np.array(lines[1:]) - lines[0]

    def test_response_is_that_of_the_machine(self):
        at = np.array([1000, 5000, 10000, 15000, 20000])
        for model, rate, ratio, want in (
            ("tda1541a,os", 44100, 4, (0, 0, -0.03, -0.05, -0.17)),       # CD960; the curve is flat within 0.03 dB to 10 kHz
            ("pcm63k,os", 44100, 4, (0, 0, -0.02, -0.04, -0.08)),         # DS Pro Generation III
            ("holo_may,os", 44100, 4, (0, -0.04, -0.15, -0.35, -0.65)),   # May
            ("holo_may,nos", 44100, 4, (0, -0.21, -0.88, -2.03, -3.75)),
            ("holo_may,nos", 192000, 1, (0, -0.04, -0.18, -0.41, -0.74)),
            ("msb_select,os", 44100, 4, (0, 0, -0.02, -0.03, -0.06)),     # Premier
            ("msb_select,os", 48000, 4, (0, 0, -0.02, -0.03, -0.06)),
        ):
            with self.subTest(model=model, rate=rate):
                x = np.sin(2 * np.pi * at * np.arange(3 * rate // 2)[:, None] / rate + np.arange(5)).sum(1) * 0.12
                got = np.abs(np.fft.rfft(self.convert(model, x, rate=rate, ratio=ratio, bits=24)[rate * ratio // 4:][:rate * ratio, 0]))[at]
                np.testing.assert_allclose(20 * np.log10(got / got[0]), want, atol=0.05)

    def test_filter_of_the_machine_replaces_the_upsampler(self):
        """What a tone at 20 kHz leaves at 24.1 kHz, and at 22.5 kHz for one at 21.6 kHz."""
        for model, stop, near in (("tda1541a,os", -40.6, None), ("pcm63k,os", -112, None), ("holo_may,os", -115, -17.2), ("msb_select,os", -125, None)):
            with self.subTest(model=model):
                power = self.power(self.convert(model, self.tone(20000, -3), bits=24)[:, 0], 176400)
                got = power(24090, 24110) - power(19990, 20010)
                self.assertLess(got, stop + 1.5)
                if model == "tda1541a,os":
                    self.assertGreater(got, stop - 1.5)
                if near:
                    power = self.power(self.convert(model, self.tone(21600, -3), bits=24)[:, 0], 176400)
                    self.assertAlmostEqual(power(22490, 22510) - power(21590, 21610), near, delta=2.5)
                own = [self.engine("--ratio", 4, *up, "--r2r-dac", model + ",1,0.5,0.5", "--turntable-seed", 1, data=self.noise(0.3)).stdout
                       for up in (("--taps", 26368), ("--taps", 262144, "--window", "apodizing"))]
                self.assertEqual(*own)

    def test_distortion_follows_the_level_as_measured(self):
        # Hi-Fi News, 1 kHz: CD960 and MSB Premier, read off the graphs.
        for model, dither, readings in (
            ("tda1541a,os", True, {-10: -92.4, -20: -81.2, -30: -71, -40: -60.9, -50: -54.1, -60: -51.4}),
            ("msb_select,os", False, {0: -95.9, -10: -96.5, -20: -83.1, -30: -82.7, -40: -77.9}),
        ):
            for level, want in readings.items():
                with self.subTest(model=model, level=level):
                    seconds = 8.4 if level < -40 else 1.4
                    got, _ = self.distortion(model, level, seconds=seconds, bits=16 if dither else 24, dither=dither)
                    self.assertAlmostEqual(got, want, delta=3)
        # Data sheet of the PCM63P-K: THD+N of -100, -88 and -48 dB.
        for level, want in ((0, -100), (-20, -88), (-60, -48)):
            with self.subTest(model="pcm63k", level=level):
                power = self.power(self.convert("pcm63k,os", self.tone(1000, level), "--turntable-seed", 7, bits=24)[:, 0], 176400)
                rest = np.logaddexp(power(20, 980) * np.log(10) / 10, power(1020, 20000) * np.log(10) / 10) * 10 / np.log(10)
                self.assertAlmostEqual(rest - power(985, 1015), want, delta=3)
        # Stereophile, Holo May, 50 Hz at full scale: second and third harmonic at -120.5 to -122 dB, all others lower.
        _, lines = self.distortion("holo_may,nos", 0, hz=50, seconds=2.4, bits=24)
        np.testing.assert_allclose(lines[:2], -121, atol=1.5)
        self.assertLess(lines[2:].max(), -124)

    def test_low_levels_come_out_as_measured(self):
        # Error of a dithered tone at -90 and -100 dBFS: CD960 -2.0 and -2.1 dB, Generation III within 0.3, May none to -118.
        for model, bits, want, limit in (("tda1541a,os", 16, (-2.0, -2.1), 0.5), ("pcm63k,os", 24, (0, 0), 0.3), ("holo_may,nos", 24, (0, 0), 0.1), ("msb_select,os", 24, (0, 0), 0.2)):
            with self.subTest(model=model):
                gain = []
                for level in (-20, -90, -100):
                    x = self.convert(model, self.tone(1000, level, 8.4), bits=bits, dither=True)[:, 0]
                    x = x[len(x) // 2 - 4 * 176400:][:8 * 176400]
                    gain.append(20 * np.log10(np.abs(np.fft.rfft(x)[8000]) * 2 / len(x)) - level)
                np.testing.assert_allclose(np.array(gain[1:]) - gain[0], want, atol=limit)

    def high_harmonics(self, model, rate, level):
        # Hi-Fi News, 20 kHz. The table includes noise but gives no bandwidth.
        # Compare resolved H2-H4 (inferred from the 40-80 kHz lines within the output Nyquist limit).
        cd = rate == 44100
        x = self.tone(20000, level, 1.5, rate)
        y = self.convert(model, x, "--turntable-seed", 7, rate=rate, bits=16 if cd else 24, dither=cd and level < 0)
        h = np.abs(np.fft.rfft(y[rate:5 * rate, 0]))[20000:80001:20000]
        return h[1:] / h[0]

    def test_high_frequency_distortion(self):
        for model, rate, level, percent in (
            ("tda1541a,os", 44100, 0, 0.00065), ("tda1541a,os", 44100, -30, 0.030),
            ("msb_select,os", 48000, 0, 0.014), ("msb_select,os", 48000, -10, 0.006),
            ("msb_select,os", 48000, -30, 0.026),
        ):
            with self.subTest(model=model, level=level):
                lines = self.high_harmonics(model, rate, level)
                self.assertAlmostEqual(20 * np.log10(np.linalg.norm(lines)), 20 * np.log10(percent / 100), delta=3)
                if model == "msb_select,os":
                    self.assertEqual(np.argmax(lines), 1)  # Premier: predominantly third harmonic

    def test_converter_switching_vs_level(self):
        # Hi-Fi News graph 1, cyan/blue at 20 kHz, every 2 dB plus the last 1 dB.
        # Bandwidth inferred as in test_high_frequency_distortion. Graph reading uncertainty ~1.5 dB.
        for model, rate, graph in (
            ("tda1541a,os", 44100, [-100, -97.6, -94.3, -94.8, -94.3, -91.9, -90, -89.1, -86.7, -81.5,
                                    -80.1, -79.1, -75.4, -73, -70.1, -66.8, -64.9, -63.5, -60.2, -57.3,
                                    -55.9, -53.1, -50.7, -48.3, -46.4, -44.1, -41.2, -40.3, -40.8, -42.2,
                                    -46.9, -52.1, -52.6, -51.7]),
            ("msb_select,os", 48000, [-76.3, -76.8, -79.6, -81, -82.5, -82.9, -82.5, -79.6, -77.7, -76.3,
                                      -73.9, -68.7, -70.6, -73.9, -68.2, -70.6, -73.5, -67.8, -69.7, -72,
                                      -68.2, -67.8, -69.7, -68.2]),
        ):
            for i, target in enumerate(graph):
                level = -2 * i + int(i == len(graph) - 1)
                with self.subTest(model=model, level=level):
                    lines = self.high_harmonics(model, rate, level)
                    self.assertAlmostEqual(20 * np.log10(np.linalg.norm(lines)), target, delta=3)

    def test_theta_hum_is_continuous_outside_the_join(self):
        # A nonzero input below half a filtered LSB activates the hum. Subtract the
        # same conversion of silence to remove the noise at both counter changes.
        edge = self.tmp / "neighbour.pcm"
        for side in ("--lead-in", "--lead-out"):
            for ratio in (1, 4):
                with self.subTest(side=side, ratio=ratio):
                    def render(code):
                        data = np.full((2 * 44100, 2), code, dtype="<i4").tobytes()
                        edge.write_bytes(data[:44100 * 8])
                        return self.frames("--ratio", ratio, "--taps", 26368, "--headroom", -4.5,
                                           "--r2r-dac", "pcm63k,os,1,0.5,0.5", "--turntable-seed", 812,
                                           side, edge, data=data)[:, 0].astype(float) / FULL

                    hum = render(64) - render(0)
                    self.assertGreater(np.std(hum), 5e-7)
                    self.assertLess(np.max(np.abs(np.diff(hum))), 1e-7)

    def test_low_rate_crosstalk_slope(self):
        # May: -115 dB at 20 kHz. The capacitive slope at 1 kHz is inferred.
        for rate in (8000, 16000, 32000):
            with self.subTest(rate=rate):
                x = self.tone(1000, -1, 2, rate)
                a, b = (self.convert("holo_may,nos", t, "--turntable-seed", 7, rate=rate, ratio=1, bits=24)
                        for t in (x, x * 0))
                l, r = np.abs(np.fft.rfft((a - b)[rate // 2:3 * rate // 2], axis=0)[1000])
                self.assertAlmostEqual(20 * np.log10(r / l), -115 - 20 * np.log10(20), delta=1)

    def test_leakage_at_low_rates_adds_in_quadrature(self):
        for model, flat, capacitive in (("pcm63k,nos", 10 ** (-128 / 20), -118.5), ("holo_may,nos", 0, -115)):
            for rate in (8000, 16000, 32000):
                def play(tone):
                    return self.convert(model, tone, "--turntable-seed", 7, rate=rate, ratio=1, bits=24)
                silent = play(np.zeros(2 * rate))
                for hz in (rate // 8, int(0.35 * rate), int(0.44 * rate)):
                    with self.subTest(model=model, rate=rate, hz=hz):
                        y = play(self.tone(hz, -2, 2, rate)) - silent
                        l, r = np.abs(np.fft.rfft(y[rate // 2:3 * rate // 2], axis=0)[hz])
                        want = np.hypot(flat, 10 ** (capacitive / 20) * hz / 20000)
                        self.assertAlmostEqual(20 * np.log10(r / l / want), 0, delta=0.5)

    def test_theta_difference_tone_and_power_line(self):
        # Stereophile, Generation III figs. 4 and 9. Two tones at full combined level into 100k.
        x = (self.tone(19000, 0, 2) + self.tone(20000, 0, 2)) * 0.5
        y = self.convert("pcm63k,os", x, "--turntable-seed", 7)
        spectrum = 20 * np.log10(np.maximum(2 * np.abs(np.fft.rfft(y[44100:220500], axis=0)) / 176400, 1e-15))
        np.testing.assert_allclose(spectrum[[1000, 18000, 21000], 0] - spectrum[19000, 0], [-80, -82, -81], atol=3)
        np.testing.assert_allclose(spectrum[[60, 180], 0], [-114, -116.5], atol=3)
        self.assertLess(spectrum[[60, 180], 1].max(), -125)  # silent channel

    def test_clock_noise_modulates_a_held_tone(self):
        # Remove the idle noise of each seed. The random part of the 11.025 kHz tone's skirt
        # gives an equivalent time error after the output filter. Exclude the power-line region.
        tone = np.tile([0, 0.5, 0, -0.5], 22050)
        for model in ("pcm63k,os", "tda1541a,os", "holo_may,os", "msb_select,os"):
            with self.subTest(model=model):
                def signal(seed):
                    a, b = (self.convert(model, x, "--turntable-seed", seed)[44100:220500, 0] for x in (tone, 0 * tone))
                    return a - b

                diff = np.fft.rfft(signal(1) - signal(2)) * np.sqrt(2) / 176400
                ps = 1e12 * np.linalg.norm(diff[215:40000]) / (0.5 * 2 * np.pi * 11025)
                if model == "pcm63k,os":
                    self.assertAlmostEqual(ps, 172, delta=35)  # The Jitter Game, table 1, strong signal
                    self.assertGreater(np.linalg.norm(diff[15025:15525]), 1.5 * np.linalg.norm(diff[11025:11525]))
                elif model == "tda1541a,os":
                    self.assertGreater(ps, 10)
                    self.assertLess(ps, 80)  # Hi-Fi News: 160 ps span before filtering
                else:
                    self.assertLess(ps, 2)

    def test_premier_high_rate_filter(self):
        # Hi-Fi News: -1 dB at 27/30 kHz. Prime Time inset: -5 dB about 1 and 2 kHz later.
        for rate, edge, width in ((96000, 27000, 1000), (192000, 30000, 2000)):
            with self.subTest(rate=rate):
                at = [1000, 20000, edge, edge + width]
                x = sum(self.tone(f, -14, 2, rate) for f in at)
                y = self.convert("msb_select,os", x, rate=rate, ratio=1, bits=24)
                levels = np.abs(np.fft.rfft(y[rate // 2:3 * rate // 2, 0]))[at]
                gain = 20 * np.log10(levels / levels[0])
                np.testing.assert_allclose(gain[1:3], [-0.06, -1], atol=0.1)
                self.assertAlmostEqual(gain[3], -5, delta=2)

    def test_noise_and_crosstalk_are_those_of_the_machine(self):
        f = np.arange(1, 20001.0)
        weight = (12194**2 * f**4 / ((f**2 + 20.6**2) * np.sqrt((f**2 + 107.7**2) * (f**2 + 737.9**2)) * (f**2 + 12194**2)) * 1.2589) ** 2
        # A-weighted for the CD960 and the Premier, unweighted for the May, a third of an octave each for the Generation III.
        for model, want in (("tda1541a,os", -109.9), ("msb_select,os", -108.0), ("holo_may,nos", -131.3), ("pcm63k,os", None)):
            with self.subTest(model=model):
                x = self.convert(model, np.zeros(9 * 44100), "--turntable-seed", 7)
                power = 4 * np.abs(np.fft.rfft(x[-8 * 176400:, 0])) ** 2 / (8 * 176400) ** 2
                if want is None:
                    for centre, reading in ((100, -123.5), (1000, -124.5), (10000, -121), (20000, -117.5)):
                        third = power[int(8 * centre * 2 ** (-1 / 6)):int(8 * centre * 2 ** (1 / 6))].sum()
                        self.assertAlmostEqual(10 * np.log10(third), reading, delta=2)
                else:
                    each = power[8:8 * 20001].reshape(-1, 8).sum(1) * (weight if model != "holo_may,nos" else 1)
                    self.assertAlmostEqual(10 * np.log10(each.sum()), want, delta=1)
                self.assertLess(abs(np.corrcoef(x.T)[0, 1]), 0.02)
        for model, hz, want in (("tda1541a,os", 1000, -98), ("holo_may,nos", 20000, -115), ("pcm63k,os", 20000, -118)):
            with self.subTest(model=model, hz=hz):
                left, right = (self.power(x, 176400) for x in self.convert(model, self.tone(hz, 0, 4.4), bits=24).T)
                self.assertAlmostEqual(right(hz - 1, hz + 1) - left(hz - 1, hz + 1), want, delta=2)

    def test_every_track_has_noise_of_its_own(self):
        chain = ("--ratio", 4, "--taps", 26368, "--r2r-dac", "tda1541a,nos,1,0.5,0.5")
        a, b, c, d = (self.frames(*chain, *seed, data=bytes(8 * 44100)) for seed in ((), (), ("--turntable-seed", 7), ("--turntable-seed", 7)))
        self.assertTrue(np.array_equal(c, d))
        self.assertLess(abs(np.corrcoef(a[:, 0], b[:, 0])[0, 1]), 0.02)

    def test_every_rate_and_setting_is_steady(self):
        for model in ("tda1541a", "pcm63k", "holo_may", "msb_select"):
            for rate, ratio in ((32000, 2), (44100, 1), (48000, 16), (96000, 2), (192000, 1), (352800, 1), (384000, 2)):
                for mode, more in (("nos", "1,1,1"), ("os", "1,0,0"), ("os", "0.3,1,1")):
                    with self.subTest(model=model, rate=rate, ratio=ratio, mode=mode, more=more):
                        t = np.arange(rate // 5) / rate
                        x = np.stack([np.sin(2 * np.pi * 997 * t), 0.5 * np.sin(2 * np.pi * 997 * t)], 1)
                        out = self.frames("--ratio", ratio, "--taps", 26368, "--headroom", -4.5, "--r2r-dac", f"{model},{mode},{more}", data=self.pcm(x), rate=rate)
                        self.assertEqual(len(out), len(x) * ratio)
                        out, want = out[len(out) // 8:-len(out) // 8] / FULL, np.repeat(x, ratio, 0) * 10 ** (-4.5 / 20)
                        self.assertLess(np.abs(out - want[len(want) // 8:-len(want) // 8]).max(), 0.1)

    def test_every_code_is_where_the_telemetry_says(self):
        """The step from each code to the next, one for every bit it can carry into, by switching between the two 1002 times a second."""
        for model, bits, halves, delta in (("tda1541a", 16, 0, 0.01), ("pcm63k", 20, 1, 0.2), ("holo_may", 24, 0, 0.2), ("msb_select", 24, 1, 2)):
            with self.subTest(model=model):
                full, high = 2 ** (bits - 1), np.tile(np.repeat([0, 1], 22), 1000)
                carries = [2**b - (0 if halves else full) for b in range(bits - halves)]
                codes = np.concatenate([sign * (code - 1 + high) for sign in ((1, -1) if halves else (1,)) for code in carries])
                out = self.frames("--ratio", 1, "--headroom", -4.5, "--turntable-seed", 3, "--r2r-dac", model + ",nos,1,0.5,0.5",
                                  data=self.pcm(np.stack([codes, codes], 1) / full))
                told = json.loads((self.tmp / "telemetry.json").read_text())["r2r_dnl_max_lsb"]
                tone = np.exp(-2j * np.pi * np.arange(44000) / 44)
                heard = np.tensordot(tone[4400:-4400], out.reshape(-1, 44000, 2)[:, 4400:-4400], (0, 1)) / FULL * 10 ** (4.5 / 20) * full
                steps = (heard / (tone[4400:-4400] @ codes.reshape(-1, 44000)[:, 4400:-4400].T)[:, None]).real
                self.assertAlmostEqual(np.abs(steps - 1).max(), told, delta=delta)
                if model == "pcm63k":  # data sheet: more input is always more output
                    self.assertGreater(steps.min(), 0)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_cd960_chart_follows_the_converter_filter(self):
        rules = (Path(__file__).resolve().parents[1] / "web/dsp_app/static/models_rules.js").read_text()
        js = rules[rules.index("const R2R_DAC_TABLE"):rules.index("const TURNTABLE_MODELS")]
        js += """
        const st = {model: 'tda1541a', enabled: true, mode: 'os', mix: 1};
        console.log(JSON.stringify([44100, 96000].map(fs => r2rDacMagDb(20000, st, fs))));
        """
        data = json.loads(subprocess.check_output(["node", "-e", js]))
        for rate, gain in zip((44100, 96000), data):
            x = self.tone(20000, -12, rate=rate)
            y = self.convert("tda1541a,os", x, "--turntable-seed", 37, rate=rate, ratio=2)
            tone = np.fft.rfft(y[rate // 2:rate * 2 + rate // 2, 0])[20000] / rate
            self.assertAlmostEqual(gain, 20 * np.log10(abs(tone)) + 12, delta=0.03)

    def test_dry_sound_of_the_cd_player_keeps_all_bits(self):
        """What is random in the sound of a 24-bit file goes down with the share of the converter."""
        x = self.pcm(np.stack([self.tone(997, -30, 0.5)] * 2, 1))
        rest = []
        for mix in (1, 0.25, 0.01):
            a, b = (self.frames("--ratio", 4, "--turntable-seed", seed, "--r2r-dac", f"tda1541a,os,{mix},0.5,0.5", data=x) / FULL for seed in (1, 2))
            rest.append(20 * np.log10(np.std((a - b)[4410:-4410])))
        np.testing.assert_allclose(rest[1:], rest[0] + 20 * np.log10([0.25, 0.01]), atol=0.5)

    def test_kept_delay_keeps_the_whole_tail(self):
        x = np.zeros((4411 + 4096, 2))
        x[4410] = 0.5
        for model in ("tda1541a", "pcm63k", "holo_may", "msb_select"):
            for rate, ratio in ((44100, 1), (44100, 4), (48000, 16)):
                for mix in (1, 0.3):
                    with self.subTest(model=model, rate=rate, ratio=ratio, mix=mix):
                        chain = ("--ratio", ratio, "--no-trim-delay", "--turntable-seed", 1, "--r2r-dac", f"{model},os,{mix},0.5,0.5")
                        short, whole, silent = (self.frames(*chain, data=self.pcm(v), rate=rate) for v in (x[:4411], x, 0 * x))
                        self.assertTrue(np.array_equal(short, whole[:len(short)]))
                        self.assertTrue(np.array_equal(whole[len(short):], silent[len(short):]))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_panel_shows_the_converter_once_and_ahead_of_the_equaliser(self):
        static = Path(__file__).resolve().parents[1] / "web/dsp_app/static"
        effects = {"r2r_dac": {"enabled": True, "mode": "os", "model": "pcm63k"}, "mojo2_uhd_dsp": {"enabled": True, "g20": 3}}
        asked = [effects, effects | {"wta_upsampler": {"enabled": True, "mode": "pcm192"}}]
        catalog = [{"id": k, "engine": f"builtin_{e}"} for k, e in (("wta_upsampler", "upsampler"), ("mojo2_uhd_dsp", "mojo2_eq"), ("r2r_dac", "r2r_dac"))]
        script = ("globalThis.window = { location: { search: '', hostname: 'localhost', href: 'http://localhost/' } };\n"
                  + "globalThis.document = { getElementById: () => ({}) };\n"
                  + "".join((static / f"{name}.js").read_text("utf-8") for name in ("zh_CN", "i18n", "field_effects", "filter_styles", "models_rules", "dsp_preview_math", "curve_view"))
                  + f"\nSTATE = {{ effects_catalog: {json.dumps(catalog)}, config: {{ presets: {{}} }} }};\n"
                  + f"console.log(JSON.stringify({json.dumps(asked)}.map(effects => computeActiveChain({{ effects }}))));")
        shown = json.loads(subprocess.run(["node", "-"], input=script, capture_output=True, check=True, text=True).stdout)
        self.assertEqual(shown, [["PCM63P-K OS", "Mojo 2 EQ（+3/0/0/0）"], ["PCM63P-K OS", "176.4k", "Mojo 2 EQ（+3/0/0/0）"]])


class OddRateTest(test_engine.EngineTest):
    """Nothing is set at a frequency that a file of an unusual sample rate does not have."""

    RATES = (8000, 9999, 10000, 10001, 11025, 12000, 16000, 19999, 20000, 20001, 22050, 32000, 40000, 44100)
    DEVICES = {
        **{f"{model} {mode}": ("--r2r-dac", f"{model},{mode},1,0.5,0.5") for model in ("tda1541a", "pcm63k", "holo_may", "msb_select") for mode in ("nos", "os")},
        **{model: ("--turntable", f"{model},1,0.45,1,1") for model in ("lp12_mc", "sl1200_mm", "garrard_spu", "emt_927")},
        **{model: ("--shellac", f"{model},medium,0,1,1,0") for model in ("acoustic_1910", "orthophonic_1926", "radiogram_1938")},
        "tape": ("--tape", "0.5,0.8,0.17,1,0,15"), "300B": ("--tube-300b", "0.35,1"), "Pass": ("--pass-h2", "1,neg"), "Neve": ("--neve-1073", "0.45,1"),
        "Pultec": ("--pultec", "60,2.5,2.5,3000,2,5,5000,2"), "OTL": ("--otl-hd820", "43,50"), "X-PHD": ("--crossfeed", "low"),
    }

    def play(self, job):
        """Silence and then 997 Hz at -20 dBFS on the left: levels in dB of the silence, the tone and the other channel."""
        device, rate, ratio = job
        n, told = int(0.16 * rate), self.tmp / f"{device} {rate} {ratio}.json"
        x = np.zeros((2 * n, 2))
        x[n:, 0] = 0.1 * np.sin(2 * np.pi * 997 * np.arange(n) / rate)
        seed = ("--turntable-seed", 5) if self.DEVICES[device][0] in ("--r2r-dac", "--turntable", "--shellac", "--tape", "--tube-300b") else ()
        done = self.engine("--ratio", ratio, "--headroom", -4.5, "--threads", 1, "--telemetry", told, *self.DEVICES[device], *seed, data=self.pcm(x), rate=rate, ok=False)
        if done.returncode:
            return None
        out, told = np.frombuffer(done.stdout, "<i4").reshape(-1, 2) / FULL * 10 ** (4.5 / 20), json.loads(told.read_text())
        silence, tone = out[n * ratio // 4:n * ratio * 3 // 4], out[n * ratio * 5 // 4:n * ratio * 15 // 8]
        window = np.hanning(len(tone))
        level = abs(window @ (tone[:, 0] * np.exp(-2j * np.pi * 997 * np.arange(len(tone)) / rate / ratio))) * 2 / window.sum()
        faults = max(told["limiter_peak_reduction_db"], told["clipped_samples"], told["nonfinite_recoveries"])
        return 20 * np.log10(np.array([silence.std() + 1e-8, level / 0.1, tone[:, 1].std() * 2**0.5 / 0.1 + 1e-7])), faults

    def test_every_stage_behaves_as_at_44100(self):
        jobs = [(device, rate, ratio) for device in self.DEVICES for rate in self.RATES for ratio in ((1, 2, 4) if self.DEVICES[device][0] == "--r2r-dac" else (1,))]
        with ThreadPoolExecutor(4) as pool:
            played = dict(zip(jobs, pool.map(self.play, jobs)))
        for (device, rate, ratio), result in played.items():
            with self.subTest(device=device, rate=rate, ratio=ratio):
                if result is None:  # refused, rather than played wrongly
                    self.assertLess(rate, {"Neve": 44100, "Pultec": 10205}.get(device, 0))
                    continue
                (silence, tone, other), faults = result
                usual = played[device, 44100, 1][0] + np.array([1, 0, 1]) * 10 * np.log10(max(1, rate * ratio / 44100))  # white noise
                self.assertLess(silence, max(usual[0] + 3, -120))
                self.assertAlmostEqual(tone, usual[1], delta=0.5)
                self.assertLess(other, max(usual[2] + 3, -100))
                self.assertLess(faults, 0.1)

    def test_mojo2_treble_control_does_not_depend_on_the_rate(self):
        """At 34 to 38 kHz its poles used to lie on the unit circle."""
        at = np.array((500, 2000, 6000, 10000, 13000, 16500))
        for gain in (9, -9, 2):
            def response(rate):
                x = np.zeros((rate // 2, 2))
                x[100] = 0.25
                y = self.frames("--ratio", 1, "--headroom", -6, "--mojo2-eq", f"0,0,0,{gain}", data=self.pcm(x), rate=rate)[:, 0]
                self.assertLess(abs(y[1000:]).max(), 1e-5 * abs(y).max())
                return 20 * np.log10(abs(np.exp(-2j * np.pi * np.outer(at, np.arange(1000)) / rate) @ y[:1000]))
            want = response(44100)
            for rate in (32000, 33900, 34100, 34150, 34166, 34167, 34500, 35280, 36000, 36500, 37000, 37400, 37800, 40000):
                with self.subTest(gain=gain, rate=rate):
                    got = response(rate)
                    error = abs(got - got[0] - want + want[0])
                    self.assertLess(error[at <= 10000].max(), 0.2)
                    self.assertLess(error[at < 0.49 * rate].max(), 0.3)

    def test_crosstalk_of_the_converter_rises_with_frequency_at_any_rate(self):
        for rate in (10000, 20000, 32000, 44100):
            levels = []
            # The 500 Hz leak can be below -145 dBc. Remove the same idle noise
            # from each reading so the choice of seed cannot mask it.
            chain = ("--ratio", 1, "--r2r-dac", "holo_may,os,1,0.5,0.5", "--turntable-seed", 7)
            idle = self.frames(*chain, data=bytes(8 * rate), rate=rate).astype(float)
            for hz in (rate // 20, rate // 4):
                t = np.arange(rate) / rate
                out = self.frames(*chain, data=self.pcm(np.stack([np.sin(2 * np.pi * hz * t), 0 * t], 1)), rate=rate) - idle
                left, right = np.abs(np.fft.rfft(out * np.hanning(rate)[:, None], axis=0))[hz]
                levels.append(20 * np.log10(right / left * 20000 / hz))
            with self.subTest(rate=rate):  # Stereophile: -115 dB at 20 kHz, 6 dB less for every octave down
                self.assertTrue(-115.5 < min(levels) and max(levels) < -110.5, levels)


if __name__ == "__main__":
    unittest.main()
