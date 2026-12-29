#!/usr/bin/env python3
"""Pultec EQP-1A and Neve 1073 of the compiled engine against measurements of the machines. Needs numpy and the binary
(HYPER_SINC, else the installed one); the panel's curve is compared where Node is installed.

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_console_models
"""

import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:
    np = None

from tests import test_engine
from tests.test_effect_schema import effect_resolver, pipe_constants, resolve
from tests.test_engine import FULL

PREVIEW = Path(__file__).resolve().parents[1] / "web/dsp_app/static/dsp_preview_math.js"

# Pulse Techniques EQP-1A, Audio Precision plots 4 to 7 in Sound On Sound, December 2018: Hz and dB read off the curves.
PULTEC_PLOTS = {
    "20,10,0,3000,0,0,5000,0": ((22, 11.61), (41, 7.58), (82, 3.59), (153, 1.25)),
    "30,10,0,3000,0,0,5000,0": ((22, 14.58), (41, 11.89), (82, 7.73), (153, 3.97), (307, 1.28)),
    "100,10,0,3000,0,0,5000,0": ((41, 15.69), (82, 14.22), (153, 11.29), (612, 3.06), (1012, 1.30)),
    "30,0,10,3000,0,0,5000,0": ((22, -19.01), (41, -17.10), (82, -13.22), (307, -4.18), (612, -1.35)),
    "100,0,10,3000,0,0,5000,0": ((41, -19.69), (153, -16.78), (307, -12.76), (1012, -4.85), (4042, -0.86)),
    "20,2.5,2.5,3000,0,0,5000,0": ((22, 2.72), (82, 1.05), (153, -0.93), (304, -1.70), (602, -0.61), (2930, 0.38), (9809, 0.18), (19425, -0.07)),
    "30,2.5,2.5,3000,0,0,5000,0": ((39, 2.77), (153, 1.28), (304, -0.92), (602, -1.85), (2031, -0.17), (4953, 0.15), (19425, -0.13)),
    "60,2.5,2.5,3000,0,0,5000,0": ((39, 2.87), (304, 1.26), (602, -1.00), (1025, -2.04), (2031, -1.30), (4953, -0.35), (19425, -0.26)),
    "100,2.5,2.5,3000,0,0,5000,0": ((304, 2.13), (602, 0.71), (2031, -2.25), (4022, -1.47), (9809, -0.69), (19425, -0.47)),
    "60,0,0,3000,10,0,5000,0": ((2014, 10.92), (2988, 18.62), (4042, 12.98), (9923, 2.49)),
    "60,0,0,5000,10,0,5000,0": ((2988, 8.31), (4944, 18.60), (12447, 3.80), (19421, 1.18)),
    "60,0,0,12000,10,0,5000,0": ((2988, 1.86), (4042, 3.59), (12036, 18.88), (16012, 13.59)),
    "60,0,0,16000,10,0,5000,0": ((6917, 1.47), (16283, 18.25)),
    "60,0,0,3000,10,10,5000,0": ((2988, 9.81), (4180, 8.82), (9923, 3.13), (16012, 1.00)),
    "60,0,0,12000,10,10,5000,0": ((2014, 0.90), (4042, 4.08), (6917, 7.56), (18313, 8.56)),
    "100,0,0,3000,0,0,5000,10": ((612, -2.60), (2020, -9.50), (4895, -15.71), (9792, -19.16), (19424, -20.51)),
    "100,0,0,3000,0,0,10000,10": ((1010, -2.39), (4040, -10.57), (9792, -16.65), (19424, -19.39)),
    "100,0,0,3000,0,0,20000,10": ((1010, -0.86), (4895, -7.03), (9792, -12.01), (19424, -16.32)),
}


class ConsoleTest(test_engine.EngineTest):
    def level(self, *chain, rate, at):
        """Response in dB, with the room that the engine keeps for the boost of the effects taken out."""
        x = np.zeros((2 * rate, 2))
        x[rate // 2] = 0.05
        y = self.frames("--ratio", 1, "--headroom", 0, *chain, data=self.pcm(x), rate=rate)[:, 0] / FULL / 0.05
        room = json.loads((self.tmp / "telemetry.json").read_text())["coloration_peak_db"]
        return 20 * np.log10(np.abs(np.fft.rfft(y))[2 * np.asarray(at)] + 1e-12) + room

    def harmonics(self, *chain, hz, dbu, rate=96000):
        """Second and third harmonic and all up to the ninth, relative to the tone; 0 dBFS is +18 dBu."""
        t = np.arange(3 * rate) / rate
        x = 10 ** ((dbu - 18) / 20) * np.sin(2 * np.pi * hz * t)
        y = self.frames("--ratio", 1, "--headroom", 0, *chain, data=self.pcm(np.column_stack([x, x])), rate=rate)[-rate:, 0]
        a = np.abs(np.fft.rfft(y))[hz * np.arange(1, 10)]
        return a[1] / a[0], a[2] / a[0], np.sqrt(np.sum(a[1:] ** 2)) / a[0]

    def test_pultec_draws_the_measured_curves(self):
        for knobs, readings in PULTEC_PLOTS.items():
            hz, want = np.array(readings).T
            for rate in (48000, 384000):
                with self.subTest(knobs=knobs, rate=rate):
                    np.testing.assert_allclose(self.level("--pultec", knobs, rate=rate, at=hz.astype(int)), want, atol=0.2)

    def test_pultec_second_harmonic(self):
        """Figure 8 of the same article: percent at 1 kHz against the level of the generator, all else far below."""
        for dbu, percent, tolerance in ((6, 0.00856, 3.2), (10, 0.0177, 1.5), (14, 0.0298, 1.5), (18, 0.0485, 1.5)):
            with self.subTest(dbu=dbu):
                second, third, _ = self.harmonics("--pultec", "20,0.01,0,3000,0,0,5000,0", hz=1000, dbu=dbu)
                self.assertAlmostEqual(20 * np.log10(100 * second / percent), 0, delta=tolerance)
                self.assertLess(third, second / 10)

    def test_neve_draws_the_measured_curve(self):
        """AMS Neve 1073N, line input at 0 dB gain, Sound On Sound 2013; dB relative to 1 kHz, -3 dB at about 6 Hz and 85 kHz."""
        hz = np.array((8, 10, 14, 16, 20, 30, 50, 100, 1000, 5000, 10000, 16000, 19921))
        want = np.array((-1.34, -0.43, 0.35, 0.41, 0.30, 0.09, -0.02, -0.04, 0, -0.02, -0.07, -0.08, -0.07))
        for rate in (44100, 96000, 384000):
            with self.subTest(rate=rate):
                np.testing.assert_allclose(self.level("--neve-1073", "0.45,1", rate=rate, at=hz), want, atol=0.21)
        np.testing.assert_allclose(self.level("--neve-1073", "0.45,1", rate=768000, at=(38200, 74060, 79210)), (0.01, -1.35, -1.81), atol=0.3)

    def test_neve_distortion_rises_towards_the_bass_and_at_low_level(self):
        """1 kHz at +4 dBu is the 1073N. The bass is its kind of output transformer (Woods), measured with THD + N in percent
        and scaled by the 0.58 that takes its 1 kHz to that of the 1073N."""
        for hz, dbu, percent in ((1000, 4, 0.0027), (20, 4, 0.088 * 0.58), (50, 4, 0.048 * 0.58), (200, 4, 0.021 * 0.58), (20, -10, 0.19 * 0.58), (20, -20, 0.36 * 0.58)):
            with self.subTest(hz=hz, dbu=dbu):
                second, third, total = self.harmonics("--neve-1073", "0.45,1", hz=hz, dbu=dbu)
                self.assertAlmostEqual(20 * np.log10(100 * total / percent), 0, delta=2)
                self.assertGreater(third, 10 * second)
        for hz in (50, 1000, 5000):  # maker: below 0.07 % even at +20 dBu
            self.assertLess(self.harmonics("--neve-1073", "0.45,1", hz=hz, dbu=17)[2], 0.0007)

    def test_neve_amount_never_cancels_treble(self):
        for mix in (0.1, 0.35, 0.65, 0.9):
            for rate in (44100, 768000):
                with self.subTest(mix=mix, rate=rate):
                    got = self.level("--neve-1073", f"0.45,{mix}", rate=rate, at=(1000, 5000, 10000, 16000, 19990))
                    np.testing.assert_allclose(got, np.zeros(5), atol=0.06)

    def test_neve_controls_at_their_ends(self):
        data = self.noise(0.5, 48000)
        plain = self.frames("--ratio", 1, "--headroom", 0, data=data, rate=48000)
        self.assertTrue(np.array_equal(plain, self.frames("--ratio", 1, "--headroom", 0, "--neve-1073", "1,0", data=data, rate=48000)))
        self.assertLess(self.harmonics("--neve-1073", "0,1", hz=50, dbu=4)[2], 1e-7)
        amount = [self.harmonics("--neve-1073", f"{drive},1", hz=50, dbu=4)[2] for drive in (0.1, 0.45, 1)]
        self.assertTrue(2 * amount[0] < amount[1] and 2 * amount[1] < amount[2], amount)

    def test_the_machines_fall_silent(self):
        chain = ("--ratio", 1, "--neve-1073", "1,1", "--pultec", "20,10,10,3000,10,0,5000,10")
        self.assertFalse(self.frames(*chain, data=bytes(8 * 48000), rate=48000).any())
        x = np.zeros((20 * 48000, 2))
        x[:48000] = 0.9 * np.sign(np.sin(2 * np.pi * 30 * np.arange(48000) / 48000))[:, None]  # leaves the core magnetised
        tail = self.frames(*chain, data=self.pcm(x), rate=48000)[-48000:]
        self.assertLessEqual(int(np.abs(tail).max()), 1)

    @staticmethod
    def drawn(rate, at, neve, pultec):
        """The curves of the panel for these settings."""
        script = """const fs = require('fs'), vm = require('vm'); vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
            const [rate, at, neve, pultec] = JSON.parse(process.argv[2]);
            const n = neve1073PreviewParams({enabled: true, ...neve}, rate), p = pultecPreviewParams({enabled: true, ...pultec}, rate);
            console.log(JSON.stringify([at.map(f => neve1073MagDb(f, rate, n)), at.map(f => pultecMagDb(f, p))]));"""
        return json.loads(subprocess.run(["node", "-e", script, str(PREVIEW), json.dumps([rate, at, neve, pultec])], capture_output=True, check=True).stdout)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_panel_draws_what_the_engine_does(self):
        names = ("lf_freq", "lf_boost", "lf_atten", "hf_freq", "hf_boost", "hf_bw", "hf_atten_freq", "hf_atten")
        at = [20, 50, 200, 1000, 5000, 10000, 16000, 19990]
        for rate in (44100, 96000, 192000, 384000):
            for mix, knobs in ((1, (20, 2.5, 2.5, 12000, 2, 5, 20000, 0)), (0.65, (100, 7, 4, 16000, 10, 0, 5000, 3)), (0.2, (30, 0, 1, 3000, 0, 0, 10000, 10))):
                with self.subTest(rate=rate, knobs=knobs):
                    neve, pultec = self.drawn(rate, at, {"mix": mix}, dict(zip(names, knobs)))
                    np.testing.assert_allclose(self.level("--neve-1073", f"0,{mix}", rate=rate, at=at), neve, atol=0.01)
                    np.testing.assert_allclose(self.level("--pultec", ",".join(map(str, knobs)), rate=rate, at=at), pultec, atol=0.03)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_pultec_settings_reach_the_engine(self):
        """From the settings of a preset through the command of the pipeline to the sound. With both bass knobs at zero the
        capacitor of the bass cut stays in the circuit, so its frequency still counts."""
        def command(rate, **knobs):
            fx = resolve({"pultec_eqp1a": {"enabled": True, **knobs}})
            with mock.patch.object(pipe_constants, "CACHE_DIR", str(self.tmp)):
                return effect_resolver.build_hyper_sinc_cmd(fx, "p", rate, rate, 1, 32, "pcm", 0.0, telemetry_path=str(self.tmp / "telemetry.json"))[1:]

        at = [1000, 5000, 8000, 10000, 16000, 19990]
        for rate in (44100, 192000):
            sounds = []
            for lf_freq in (20, 30, 60, 100):
                for knobs in ({"hf_atten": 10.0, "hf_atten_freq": 20000}, {"hf_boost": 5.0, "hf_freq": 8000}, {"lf_atten": 1.0}):
                    with self.subTest(rate=rate, lf_freq=lf_freq, knobs=knobs):
                        got = self.level(*command(rate, lf_freq=lf_freq, **knobs), rate=rate, at=at)
                        np.testing.assert_allclose(got, self.drawn(rate, at, {}, {"lf_freq": lf_freq, **knobs})[1], atol=0.03)
                        sounds.append(got[2])
            self.assertGreater(np.ptp(sounds[::3]), 0.6)  # at 8 kHz
            hz, want = np.array(PULTEC_PLOTS["100,0,0,3000,0,0,20000,10"]).T
            measured = command(rate, lf_freq=100, hf_atten=10.0, hf_atten_freq=20000)
            np.testing.assert_allclose(self.level(*measured, rate=rate, at=hz.astype(int)), want, atol=0.2)
        self.assertNotIn("--pultec", command(rate, lf_freq=20))


if __name__ == "__main__":
    unittest.main()
