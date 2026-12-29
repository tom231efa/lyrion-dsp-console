"""The OTL output stage at the level of the headphones, after the room and loudness matching."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

from tests import test_engine
from tests.test_engine import FULL, np


class OtlTest(test_engine.EngineTest):
    def telemetry(self):
        return json.loads((self.tmp / "telemetry.json").read_text())

    def measured(self, r, volts, hz=(1000,)):
        """inferred mapping: 0 dBFS = 0.5 Vrms. The right channel holds the linked limiter at constant gain
        so even a 1 V test (+6 dBFS at the amp) reaches the FFT without envelope modulation."""
        rate = 48000
        chain = ("--ratio", 1, "--headroom", 0, "--otl-hd820", f"{r},0")
        self.frames(*chain, rate=rate, data=bytes(8 * 64))
        restore = 10 ** (self.telemetry()["coloration_peak_db"] / 20)  # 1 kHz is the divider's reference
        t = np.arange(rate * 5 // 4) / rate
        left = 2 * volts * restore * np.cos(2 * np.pi * np.outer(t, hz)).mean(axis=1)
        data = np.column_stack([left, np.full_like(t, 3)]).astype("<f4").tobytes()
        y = self.frames(*chain, "--in-f32", rate=rate, data=data)[rate // 2:rate] / FULL
        self.assertLess(np.ptp(y[:, 1]), 1e-7)
        self.assertLess(abs(y[:, 0].mean()), 1e-8)
        self.assertEqual(self.telemetry()["clipped_samples"], 0)
        return np.fft.rfft(y[:, 0])

    def test_second_harmonic_at_the_load(self):
        """Schiit Valhalla 3 APx pp. 8, 21: 300 ohm high and 32 ohm low with multiplier.
        The 120 ohm endpoint is inferred from Crack tube and load sweeps into the HD 820, +/-3 dB.
        Negative sign inferred throughout to avoid a spurious null between amps."""
        for r, at_one_volt in ((25, -66.3), (43, -56.2), (120, -45.0)):
            for volts in (1, 0.5, 0.25):
                with self.subTest(r=r, volts=volts):
                    h = self.measured(r, volts)
                    self.assertLess((h[1000] / h[500] ** 2).real, 0)
                    self.assertAlmostEqual(20 * np.log10(abs(h[1000] / h[500])), at_one_volt + 20 * np.log10(volts), delta=0.15)

    def test_intermodulation(self):
        # Valhalla 3 APx p. 11, CCIF 80 Hz relative to one tone, 1 V sine-equivalent peak to peak.
        h = self.measured(43, 1, (960, 1040))
        self.assertAlmostEqual(20 * np.log10(abs(h[40] / h[480])), -56.2, delta=0.3)
        # Subsonic difference tones should not follow the same curve.
        h = self.measured(43, 1, (998, 1000))
        self.assertLess(abs(h[1] / h[499]), 4e-5)

    def test_oversampling_and_silence(self):
        for rate, delay in ((44100, 80), (48000, 80), (96000, 24), (176400, 0), (384000, 0)):
            with self.subTest(rate=rate):
                chain = ("--ratio", 1, "--headroom", 0, "--otl-hd820", "120,0")
                t = np.arange(rate * 5 // 4) / rate
                x = np.zeros((len(t), 2))
                x[:rate, 0] = 0.85 * np.cos(2 * np.pi * 15000 * t[:rate])
                y = self.frames(*chain, data=self.pcm(x), rate=rate)
                self.assertFalse(y[:, 1].any())
                self.assertFalse(self.frames(*chain, data=bytes(8 * 3000), rate=rate).any())
                self.assertEqual(len(y), len(x))
                h = np.fft.rfft(y[rate // 2:rate, 0] / FULL)
                if rate < 60000:
                    self.assertLess(abs(h[(rate - 30000) // 2] / h[7500]), 1e-6)
                else:
                    self.assertAlmostEqual(abs(h[15000] / h[7500]), 10 ** (-45 / 20) * abs(h[7500]) / (rate // 2), delta=1e-6)
                tel = self.telemetry()
                self.assertEqual(tel.get("otl_hd820_os"), 2 if delay else 1)
                self.assertEqual(tel["otl_hd820_delay_frames"], delay)
                self.assertAlmostEqual(tel["otl_hd820_h2_pct_fs"], 0.281, delta=0.001)

    def test_zero_ohms_and_real_track_edges(self):
        rate = 48000
        data = self.noise(0.5, rate)
        common = ("--ratio", 1, "--headroom", -6)
        self.assertEqual(self.engine(*common, rate=rate, data=data).stdout,
                         self.engine(*common, "--otl-hd820", "0,0", rate=rate, data=data).stdout)
        for r in (0, 43, 120):
            chain = (*common, "--otl-hd820", f"{r},75")
            pair = np.frombuffer(data, "<i4").reshape(-1, 2)
            # Adding a track and its inverse isolates even harmonics. No extra step at a hard cut.
            residual = sum(self.frames(*chain, rate=rate, data=(s * pair).tobytes()) / FULL for s in (1, -1))
            if r == 0:
                self.assertFalse(residual.any())
            else:
                self.assertGreater(abs(residual).max(), 1e-5)
                self.assertFalse(residual[[0, -1]].any())

    def test_hard_cut_at_a_block_boundary(self):
        # A cut can be learned one block too late when EOF lands on or just past a read boundary.
        for rate in (96000, 192000):
            for n in (8192, 8208):
                x = 0.9 * np.cos(2 * np.pi * 997 * np.arange(n) / rate)
                data = self.pcm(np.column_stack([x, -x]))
                chain = ("--ratio", 1, "--headroom", 0, "--otl-hd820", "120,0")
                whole, split = (self.frames(*chain, "--block", size, rate=rate, data=data) for size in (16384, 4096))
                self.assertTrue(np.array_equal(split, whole))
                self.assertEqual(int(split[-1].sum()), 0)

    def test_level_after_the_room_and_gain(self):
        for rate, ratio, extra in ((44100, 16, ("--brir", "reference_room,1,0.75,30")), (48000, 1, ())):
            t = np.arange(rate) / rate
            chain = ("--ratio", ratio, "--taps", 26368, "--otl-hd820", "43,50", *extra)
            for gain in (-6, 6):
                with self.subTest(rate=rate, gain=gain):
                    x = np.cos(2 * np.pi * 1000 * t) * (0.35 * 10 ** (-gain / 20))
                    data = self.pcm(np.column_stack([x, x * 0.6]))
                    options = (*chain, "--loudness-match", f"1,{gain},{-18-gain},-18,-20,track")
                    y = self.frames(*options, "--threads", 2, rate=rate, data=data)
                    self.assertTrue(np.array_equal(y, self.frames(*options, "--threads", 4, rate=rate, data=data)))
                    n = rate * ratio // 4
                    h = np.fft.rfft(y[2 * n:3 * n] / FULL, axis=0) * 2 / n
                    at_one_volt = 20 * np.log10(2 * np.abs(h[500] / h[250] ** 2))
                    np.testing.assert_allclose(at_one_volt, -56.2, atol=0.1)
                    self.assertEqual(self.telemetry()["limiter_active_frames"], 0)

    def test_neighbour_levels_and_overlap(self):
        rate, cut = 44100, 36027
        t = np.arange(rate * 5 // 4) / rate
        x = np.cos(2 * np.pi * np.outer(t, [480, 617])) * 0.2
        left, right = self.pcm(x[:cut]), self.pcm(x[cut:])
        prev, after = self.tmp / "prev", self.tmp / "after"
        prev.write_bytes(left)
        after.write_bytes(right)
        for ratio, room in ((1, ()), (16, ("--brir", "reference_room,1,0.75,30"))):
            chain = ("--taps", 26368, "--ratio", ratio, "--otl-hd820", "43,50", *room, "--loudness-match")
            level = np.repeat([10 ** (-6 / 20), 10 ** (6 / 20)], [cut, len(t) - cut])
            continuous = self.frames(*chain, "1,0,na,-18,na,off", data=self.pcm(x * level[:, None]))
            edge = 300 * ratio
            a = self.frames(*chain, "1,-6,-12,-18,-20,track", "--lead-out", after, "--lead-out-gain", 12, "--edge-frames", edge, data=left)
            b = self.frames(*chain, "1,6,-24,-18,-20,track", "--lead-in", prev, "--lead-in-gain", -12, "--edge-frames", edge, data=right)
            self.assertEqual(len(a) + len(b), len(continuous) + 2 * edge)
            np.testing.assert_allclose(a / FULL, continuous[:len(a)] / FULL, atol=1e-7, rtol=0)
            np.testing.assert_allclose(b / FULL, continuous[-len(b):] / FULL, atol=1e-7, rtol=0)

    def test_previous_rate_uses_its_own_amp_once(self):
        rate = 48000
        previous = self.tmp / "other"
        previous.write_bytes(self.noise(0.6, rate, 0.7))
        chain = ("--taps", 26368, "--otl-hd820", "120,50", "--headroom", -3, "--loudness-match")
        its = (*chain, "0,0,-18,-18,-10,track", "--in-rate", rate, "--ratio", 2, "--out-bits", 32)
        ref = self.frames(*chain, "0,-6,-12,-18,-10,track", "--ratio", 2, data=previous.read_bytes() + bytes(8 * rate), rate=rate)
        got = self.frames(*chain, "0,0,-18,-18,-10,track", "--ratio", 1, "--lead-in", previous, "--lead-in-gain", -6,
                          "--lead-in-as", "\x1f".join(map(str, its)), data=bytes(8 * 48000), rate=96000)
        start = (previous.stat().st_size // 8) * 2 - 96000 // 50
        np.testing.assert_allclose(got / FULL, ref[start:start + len(got)] / FULL, rtol=0, atol=1e-7)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_panel_still_shows_the_fundamental(self):
        js = Path(__file__).resolve().parents[1] / "web/dsp_app/static/dsp_preview_math.js"
        script = """const fs = require('fs'), vm = require('vm'); vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
            const [rate, at] = JSON.parse(process.argv[2]);
            const amp = otlHd820PreviewParams({enabled:true,r_out:43},50,rate);
            console.log(JSON.stringify(at.map(f => otlHd820MagDb(f,rate,amp))));"""
        at = [20, 68, 280, 1000, 3450, 6000, 15000, 20000]
        for rate in (44100, 192000):
            p = subprocess.run(["node", "-e", script, js, json.dumps([rate, at])], capture_output=True, check=True)
            curve = json.loads(p.stdout)
            x = np.zeros((rate, 2))
            x[rate // 4] = [0.25, -0.25]
            y = self.frames("--ratio", 1, "--headroom", 0, "--otl-hd820", "43,50", rate=rate, data=self.pcm(x)) / FULL
            h = np.fft.rfft(y[:, 0] - y[:, 1])[at] / 0.5
            np.testing.assert_allclose(20 * np.log10(abs(h)) + self.telemetry()["coloration_peak_db"], curve, atol=0.05)
