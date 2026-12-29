"""The OTL output stage at the level of the headphones, after the room and loudness matching."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

from tests import test_engine
from tests.test_engine import FULL, np


PRESETS = ("hd820", "hd800s", "hd650", "hd600", "hd660s", "t1", "dt880_250", "dt990_250", "dt990_600", "adx5000")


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
        for old in (chain, ("--taps", 26368, "--otl-hd820", "120,0,hd660s", "--headroom", -3, "--loudness-match")):
            its = (*old, "0,0,-18,-18,-10,track", "--in-rate", rate, "--ratio", 2, "--out-bits", 32)
            ref = self.frames(*old, "0,-6,-12,-18,-10,track", "--ratio", 2, data=previous.read_bytes() + bytes(8 * rate), rate=rate)
            got = self.frames(*chain, "0,0,-18,-18,-10,track", "--ratio", 1, "--lead-in", previous, "--lead-in-gain", -6,
                              "--lead-in-as", "\x1f".join(map(str, its)), data=bytes(8 * 48000), rate=96000)
            start = (previous.stat().st_size // 8) * 2 - 96000 // 50
            np.testing.assert_allclose(got / FULL, ref[start:start + len(got)] / FULL, rtol=0, atol=1e-7)

    def test_explicit_hd820_and_chamber_are_independent(self):
        for rate in (8000, 44100, 96000, 192000):
            data = self.noise(0.1, rate)
            for r, chamber in ((0, 75), (25, 0), (43, 37.5), (120, 100)):
                with self.subTest(rate=rate, r=r, chamber=chamber):
                    def render(suffix):
                        return self.engine("--ratio", 1, "--otl-hd820", f"{r},{chamber}{suffix}", rate=rate, data=data).stdout

                    self.assertEqual(render(""), render(",hd820"))
                    if not r:
                        self.assertEqual(render(""), render(",hd660s"))

    def test_invalid_loads(self):
        for params in ("", "43", "43,,hd820", ",0,hd820", "-1,0,hd600", "121,0,hd600", "43,-1", "43,101"):
            with self.subTest(params=params):
                result = self.engine("--tail", "--otl-hd820", params, ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"--otl-hd820", result.stderr)
        for load in ("", "hd800", "HD820", "t1,", "hd820,hd650", "custom", "custom:300:400",
                     "custom:300:400:100:", "custom:300::100", "custom:300:400:100:0",
                     "custom:15.99:400:100", "custom:1000.1:400:100", "custom:300:15:100", "custom:300:2001:100",
                     "custom:300:400:19", "custom:300:400:301", "custom:300:nan:100", "custom:inf:400:100",
                     "custom:300:400:100Hz", "custom:300:16:1e999"):
            with self.subTest(load=load):
                result = self.engine("--ratio", 1, "--otl-hd820", f"0,0,{load}", ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"--otl-hd820", result.stderr)

    def test_load_grid_and_silence(self):
        # Real double roots on both sides of the custom divider when peak+r = 2 Q (R+r).
        for r in range(121):
            z = 16 + (r * 89) % 985
            hz = 20 + (r * 37) % 281
            loads = (*PRESETS, f"custom:{z}:{1.2*z:.8f}:{hz}", f"custom:{z}:{1.2*z+0.2*r:.8f}:{hz}",
                     f"custom:16:{16+(97*r)%1985}:{hz}", f"custom:{z}:2000:{hz}")
            for load in loads:
                with self.subTest(load=load, r=r):
                    rate = (8000, 44100, 96000, 768000)[r % 4]
                    y = self.frames("--ratio", 1, "--block", 64, "--threads", 1, "--otl-hd820", f"{r},{r % 101},{load}",
                                    data=bytes(8 * 64), rate=rate)
                    self.assertEqual(len(y), 64)
                    self.assertFalse(y.any())

    def fundamental(self, load, rate, at, r=120, chamber=0, seconds=1):
        # Opposite impulses cancel the even harmonic, leaving just the divider and chamber.
        x = np.zeros((rate * seconds, 2))
        x[rate // 10] = [0.25, -0.25]
        suffix = f",{load}" if load else ""
        y = self.frames("--ratio", 1, "--headroom", 0, "--otl-hd820", f"{r},{chamber}{suffix}", rate=rate, data=self.pcm(x)) / FULL
        h = np.fft.rfft(y[:, 0] - y[:, 1])[np.asarray(at) * seconds] / 0.5
        return 20 * np.log10(abs(h)) + self.telemetry()["coloration_peak_db"]

    def test_custom_impedance(self):
        at = np.array([20, 40, 80, 100, 150, 300, 500, 1000, 2000, 5000, 10000, 15000, 20000])
        for ohms, peak, hz in ((300, 480, 100), (16, 2000, 20), (16, 2000, 300), (32.5, 39, 80), (1000, 1000, 20), (32, 16, 300)):
            z = ohms + max(0, peak - ohms) / (1 + 0.6j * (at / hz - hz / at))
            db = 20 * np.log10(abs(z / (z + 120)))
            for rate in (44100, 192000):
                load = f"custom:{ohms}:{peak}:{hz}"
                with self.subTest(load=load, rate=rate):
                    got = self.fundamental(load, rate, at, seconds=3 if hz == 20 else 1)
                    np.testing.assert_allclose(got, db - db[7], atol=0.024 if peak > ohms else 1e-6)
                    self.assertAlmostEqual(got[7], 0, delta=0.0001)
                    self.assertAlmostEqual(self.telemetry()["otl_hd820_peak_db"], db.max() - db[7], delta=0.001)

    def test_crack_tube_and_load_sweeps(self):
        # Bottlehead Crack AP, 5814 + 5998, 1 V. Infer the sign reversal at light load.
        def terms(r, z):
            g = 1 / 3000 + 1 / z
            return g**2 / (1 + r*g), -(1 + r*g)

        points = [terms(75, z) for z in (300, 600, 100000)]
        a, b = np.linalg.lstsq(points, [0.6, 0.09, -0.19], rcond=None)[0]
        np.testing.assert_allclose(np.dot(points, (a, b)), [0.6, 0.09, -0.19], atol=0.021)
        # 6080s span 0.86 to 1.05 % at 300 ohms. Inferred 0.92 % and the HD 820 reference level.
        c, d = np.linalg.solve([terms(120, z) for z in (300, 380.6)], [0.92, 100 * 10**(-45/20)])
        for r in (25, 43, 60, 75, 100, 120):
            self.frames("--ratio", 1, "--otl-hd820", f"{r},0", data=bytes(8 * 64))
            ref = self.telemetry()["otl_hd820_h2_pct_fs"]
            for z in (16, 32, 300, 380.6, 600, 1000):
                with self.subTest(r=r, z=z):
                    k = np.interp(r, (75, 120), (a/b, c/d))
                    mix = np.clip(np.log(r/43) / np.log(75/43), 0, 1)
                    ratio = np.dot(terms(r, z), (k, 1)) / np.dot(terms(r, 380.6), (k, 1))
                    want = ref * np.sqrt(z/380.6) * (1 + mix * (ratio - 1))
                    rate = 48000
                    x = 0.6 * np.cos(2*np.pi*1000*np.arange(rate) / rate)
                    chain = ("--ratio", 1, "--headroom", 0, "--otl-hd820", f"{r},0,custom:{z}:16:100")
                    y = self.frames(*chain, data=self.pcm(np.column_stack([x, -x])), rate=rate)[rate//2:3*rate//4] / FULL
                    h = np.fft.rfft(y[:, 0]) * 2 / len(y)
                    # The sign is relative to the inverted reference. The 15 Hz servo rotates H2 slightly.
                    got = -100 * (h[500] / h[250]**2).real
                    self.assertAlmostEqual(got, want, delta=0.0007)
                    self.assertAlmostEqual(self.telemetry()["otl_hd820_h2_pct_fs"], abs(want), delta=0.00005)

    def test_drive_uses_the_impedance_at_1khz(self):
        # At 43 ohms H2 per volt is fixed. With equal apparent power H2 squared follows |Z|.
        at_1k = dict(zip(PRESETS, (380.6, 346.2, 312.4, 305.7, 166.4, 580.2, 234.4, 235.1, 601.9, 401.6), strict=True))
        at_1k["custom:32:470:250"] = abs(32 + 438 / (1 + 0.6j * (4 - 0.25)))
        for load, ohms in at_1k.items():
            with self.subTest(load=load):
                self.engine("--ratio", 1, "--otl-hd820", f"43,100,{load}", data=bytes(8 * 64))
                h2 = self.telemetry()["otl_hd820_h2_pct_fs"]
                self.assertAlmostEqual(380.6 * (h2 / (50 * 10**(-56.2/20)))**2, ohms, delta=0.2)

    def test_null_keeps_the_delay_and_the_lowest_impedance_is_bounded(self):
        rate = 48000
        t = np.arange(rate) / rate
        null = 1 / (1 / (np.sqrt(624100) - 120) - 1/3000)
        for z in (null, 16):
            for peak in (1, 3, 12):
                x = peak * np.cos(2*np.pi*1000*t)
                data = np.column_stack([x, -x]).astype("<f4").tobytes()
                chain = ("--ratio", 1, "--headroom", 0, "--in-f32", "--otl-hd820", f"120,0,custom:{z}:16:20")
                y = self.frames(*chain, data=data, rate=rate) / FULL
                tel = self.telemetry()
                self.assertEqual(tel["clipped_samples"], 0)
                self.assertEqual(tel["otl_hd820_delay_frames"], 80)
                self.assertAlmostEqual(tel["otl_hd820_h2_pct_fs"], 6.019447 if z == 16 else 0, delta=1e-6)
                cycle = y[rate//2:rate//2+48, 0]
                self.assertTrue((np.diff(cycle[:25]) < 0).all())
                self.assertTrue((np.diff(cycle[24:]) > 0).all())
                if peak == 1:
                    h = np.fft.rfft(cycle)
                    self.assertAlmostEqual(abs(h[2] / h[1]) * 100, tel["otl_hd820_h2_pct_fs"], delta=0.0001)

    def test_slow_custom_pole_across_a_join(self):
        rate = 44100
        x = np.zeros((2 * rate, 2))
        x[:rate // 3] = 0.25
        prev = self.tmp / "previous"
        prev.write_bytes(self.pcm(x))
        tail = bytes(8 * rate)
        chain = ("--ratio", 1, "--otl-hd820", "8,0,custom:16:2000:20")
        whole = self.frames(*chain, data=prev.read_bytes() + tail)
        joined = self.frames(*chain, "--lead-in", prev, data=tail)
        np.testing.assert_allclose(joined / FULL, whole[-len(joined):] / FULL, rtol=0, atol=1e-7)

    def test_loudness_follows_the_load_even_with_chamber_at_high_rates(self):
        for load in ("hd660s", "custom:16:16:20", "custom:16:2000:20"):
            for chamber in (0, 100):
                gains = []
                for rate in (192000, 384000, 768000):
                    self.engine("--ratio", 1, "--loudness-match", "1,0,na,-18,na,off", "--otl-hd820",
                                f"120,{chamber},{load}", rate=rate, data=bytes(8 * 64))
                    tel = self.telemetry()
                    gains.append(tel["loudness_dsp_gain_db"] - tel["coloration_peak_db"])
                with self.subTest(load=load, chamber=chamber):
                    self.assertLess(np.ptp(gains), 0.002)
                    if chamber == 0:
                        self.assertAlmostEqual(gains[0], {"hd660s": -0.47, "custom:16:16:20": 0,
                                                          "custom:16:2000:20": -0.391}[load], delta=0.002)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_panel_still_shows_the_fundamental(self):
        js = Path(__file__).resolve().parents[1] / "web/dsp_app/static/dsp_preview_math.js"
        script = """const fs = require('fs'), vm = require('vm'); vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
            const [rate, at, states] = JSON.parse(process.argv[2]);
            console.log(JSON.stringify(states.map(st => {
                const amp = otlHd820PreviewParams({enabled:true,r_out:120,...st},50,rate);
                return at.map(f => otlHd820MagDb(f,rate,amp));
            })));"""
        at = [20, 68, 110, 280, 1000, 3450, 5000, 6000, 15000, 20000]
        loads = {"": {}, **{name: {"load": name} for name in PRESETS}, "custom:300:480:100": {"load": "custom"}}
        for z, peak, hz in ((16, 160, 300), (80, 16, 20)):
            loads[f"custom:{z}:{peak}:{hz}"] = {"load": "custom", "load_ohms": z, "peak_ohms": peak, "peak_hz": hz}
        for rate in (44100, 192000):
            cmd = ["node", "-e", script, js, json.dumps([rate, at, list(loads.values())])]
            curves = json.loads(subprocess.run(cmd, capture_output=True, check=True).stdout)
            for load, curve in zip(loads, curves, strict=True):
                with self.subTest(rate=rate, load=load):
                    got = self.fundamental(load, rate, at, chamber=50)
                    np.testing.assert_allclose(got, curve, atol=0.05 if load in ("", "hd820") else 0.0002)
