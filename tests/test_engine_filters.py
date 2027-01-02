#!/usr/bin/env python3
"""Short interpolation kernels, their panel curves and their on-disk FFTs."""

import json
import mmap
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

from tests.test_engine import EngineTest, FULL, np


RATIOS = (1, 2, 4, 8, 16)


class FilterTest(EngineTest):
    def report(self):
        return json.loads((self.tmp / "telemetry.json").read_text())

    def response(self, window, ratio, rate=44100, *extra):
        # An impulse and a bipolar step just before a block boundary, far from both edges.
        data = np.zeros((4096, 2))
        data[1023, 0] = 0.25
        data[:1023, 1] = -0.25
        data[1023:, 1] = 0.25
        out = self.frames("--window", window, "--ratio", ratio, "--headroom", 0, "--block", 256,
                          *extra, rate=rate, data=self.pcm(data)) / (0.25 * FULL)
        self.assertEqual(len(out), ratio * len(data))
        impulse, step = out.T
        # Integer Hz bins, referenced to DC. Each phase must settle to the same plateau.
        spec = np.abs(np.fft.rfft(impulse, n=rate * ratio)) / ratio
        self.assertAlmostEqual(spec[0], 1, delta=1e-6)
        self.assertLess(spec.max(), 1.000001)
        self.assertLess(np.max(abs(step[2500 * ratio:3000 * ratio] - 1)), 2e-6)
        return 20 * np.log10(np.maximum(spec, 1e-12)), impulse, step

    def check_tail(self, h, rate, db, lo, hi):
        post = np.abs(h[np.argmax(h):]) / h.max()
        ms = np.flatnonzero(post > 10.0 ** (-db / 20))[-1] * 1000 / rate
        self.assertTrue(lo <= ms <= hi, f"last sample above -{db} dB at {ms:.6f} ms")

    def test_fluency_cd(self):
        for r in RATIOS:
            with self.subTest(r=r):
                db, h, step = self.response("fluency", r)
                if r == 1:
                    self.assertEqual(np.count_nonzero(h), 1)
                    self.assertLess(abs(db).max(), 1e-6)
                    continue
                # DV-50 fig. 2 ends at about 18.2 kHz. The text gives the 20 kHz estimate.
                np.testing.assert_allclose(db[[10000, 11600, 13300, 15000, 16000, 16800, 17700, 18000, 18200]],
                                           [-0.19, -0.38, -0.64, -0.98, -1.19, -1.38, -1.58, -1.63, -1.67], atol=0.10)
                self.assertTrue(-2.2 <= db[20000] <= -1.9)
                self.assertTrue(-3.9 <= db[24100] - db[20000] <= -3.3)
                self.assertLess(db[25000:].max(), -7.5)
                self.assertAlmostEqual(self.report()["est_stopband_db"], -db[22050], delta=1e-5)
                peak = 1023 * r
                self.assertEqual(np.argmax(h), peak)
                np.testing.assert_array_equal(h[peak:peak + 6*r], h[peak:peak - 6*r:-1])
                # DV-50 fig. 4 shows one short overshoot on either side of the edge.
                self.assertTrue(1.15 <= np.max(np.abs(step[900*r:1200*r])) <= 1.21)
                self.assertLessEqual(np.max(np.abs(step[peak+r:peak+6*r] - 1)), 0.05)
                self.assertLessEqual(np.max(np.abs(step[peak+2*r:peak+6*r] - 1)), 0.03)
                self.check_tail(h, 44100*r, 30, 0, 0.055)
                self.check_tail(h, 44100*r, 40, 0, 0.098)
                self.check_tail(h, 44100*r, 60, 0, 0.13)

    def test_fluency_images(self):
        fs = 44100
        tones = np.array([1000, 5000, 10000, 15000, 19000, 20000])
        hz = np.arange(1, fs // 2 + 1)
        for r in RATIOS[1:]:
            with self.subTest(r=r):
                db, _, _ = self.response("fluency", r)
                # Exact spectrum of the uncompensated m=3 quadratic spline sampled at r times Fs.
                x = np.arange(len(db)) / fs
                baseline = np.abs((np.sinc(x) / np.sinc(x / r))**3 * np.cos(np.pi*x/r) * (2 - np.cos(np.pi*x)))
                out = 10**(db / 20)
                images = np.array([k*fs + sign*hz for k in range(1, r//2 + 1)
                                   for sign in (-1, 1) if sign < 0 or k < r//2])
                self.assertTrue(np.all(db[fs - tones] - db[tones] < [-75, -50, -24.5, -16, -5.9, -3.3]))
                # The kernel scales with the input rate, so what is 1 kHz here is 8.7 kHz at 384 kHz.
                limit = np.maximum(baseline[images] / baseline[hz] * 10**(0.5/20), 10**(-98/20))
                self.assertTrue(np.all(out[images] / out[hz] <= limit + 3e-8))  # S32 rounding

                def power(spec, band):
                    folded = np.sum(spec[images[:, band]]**2, axis=0)
                    main = spec[hz[band]]**2
                    return [folded.sum(), folded.sum() / main.sum(),
                            np.sum(folded / hz[band]) / np.sum(main / hz[band])]

                for rate in (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000):
                    band = slice(20 * fs // rate, 20000 * fs // rate)  # 20 Hz to 20 kHz at that rate
                    np.testing.assert_array_less(power(out, band), power(baseline, band), err_msg=str(rate))

    def test_apodizing_has_no_pre_ringing(self):
        for rate in (44100, 48000):
            for r in RATIOS:
                with self.subTest(rate=rate, r=r):
                    db, h, _ = self.response("apodizing", r, rate)
                    peak = np.argmax(h)
                    self.assertFalse(h[:1023*r].any())
                    self.assertTrue(np.all(np.diff(h[:peak + 1]) >= -1e-8))
                    self.assertLess(db[rate//2:].max(), -105)
                    self.assertAlmostEqual(db[20000], -0.2, delta=0.05)
                    self.assertAlmostEqual(db[15000], -0.10, delta=0.035)
                    self.check_tail(h, rate*r, 30, 0.28 if r == 1 else 0.60, 0.78)
                    self.check_tail(h, rate*r, 40, 0.95 if r == 1 else 1.30, 1.54)
                    self.check_tail(h, rate*r, 60, 1.5, 3.1)
                    if rate == 44100 and r > 1:
                        # 808i.2 fig. 11, 19 + 20 kHz tones at the digital input.
                        images = db[[24100, 25100]] - db[[20000, 19000]]
                        self.assertTrue(np.all((-120 <= images) & (images <= -108)))

    def test_apodizing_decay(self):
        # 808i.2 fig. 2, peak-normalised envelope within three image pixels of each time.
        times = [0.13, 0.20, 0.25, 0.35, 0.50, 0.75, 1.00, 1.25]
        levels = [0.295, 0.191, 0.171, 0.124, 0.077, 0.044, 0.023, 0.010]
        for r in RATIOS[1:]:
            _, h, _ = self.response("apodizing", r)
            post = h[np.argmax(h):] / h.max()
            ms = np.arange(len(post)) * 1000 / (44100 * r)
            for t, ref in zip(times, levels):
                with self.subTest(r=r, ms=t):
                    level = np.max(abs(post[abs(ms - t) <= 0.035]))
                    self.assertAlmostEqual(level, ref, delta=0.03 if t == 0.13 else 0.015)

    def test_apodizing_high_rate_bandwidth(self):
        # 808i.2 fig. 3, sparse sample points before the steep roll-off.
        for fs, edge, top in ((88200, 40300, -22), (96000, 42700, -3.2)):
            for r in (1, 2, 4, 8):
                with self.subTest(fs=fs, r=r):
                    db, h, _ = self.response("apodizing", r, fs)
                    np.testing.assert_allclose(db[[20000, 24000, 27500, 31500, 36000]],
                                               [-0.15, -0.30, -0.27, -0.55, -0.85], atol=0.15)
                    self.assertTrue(np.all(np.diff(db[20000:38001:50]) < 0))
                    self.assertLess(db[fs//2:].max(), -105)
                    self.assertAlmostEqual(db[38000], -1, delta=0.1)
                    self.assertAlmostEqual(db[41500], top, delta=2 if fs == 88200 else 0.5)
                    self.assertAlmostEqual(np.flatnonzero(db < -18)[0], edge, delta=500)
                    self.assertTrue(np.all(np.diff(h[:np.argmax(h) + 1]) >= -1e-8))
        for fs in (192000, 384000):
            db, _, _ = self.response("apodizing", 1, fs)
            self.assertAlmostEqual(db[fs * 38 // 96], -1, delta=0.1)

    def test_fir_voicing_keeps_the_same_base_response(self):
        hz = np.arange(100, 20001, 100)
        for window in ("fluency", "apodizing"):
            with self.subTest(window=window):
                base, _, _ = self.response(window, 4)
                warm, _, _ = self.response(window, 4, 44100, "--voicing", "wta-warm")
                np.testing.assert_allclose(warm[hz] - base[hz], -0.6 * (hz / 20000)**2, atol=0.00001)
                self.assertEqual(self.report()["stage1_delay_input_frames"], 512 + (6 if window == "fluency" else 0))
                self.assertAlmostEqual(self.report()["est_stopband_db"], -warm[22050], delta=0.06)

    def test_trim_and_loudness(self):
        data = self.noise(0.4, level=0.2)
        for window, delay, tail, gain in (("fluency", 6, 6, 0.17994), ("apodizing", 0, 448, 0.02228)):
            with self.subTest(window=window):
                args = ("--window", window, "--ratio", 4, "--block", 64)
                cut = self.frames(*args, data=data)
                full = self.frames(*args, "--no-trim-delay", data=data)
                self.assertEqual(len(full) - len(cut), (delay + tail) * 4)
                np.testing.assert_array_equal(full[delay*4:delay*4 + len(cut)], cut)
                self.frames(*args, "--loudness-match", "1,0,na,-18,na,off", data=data)
                report = self.report()
                self.assertAlmostEqual(report["loudness_dsp_gain_db"], gain, delta=0.0001)
                self.assertEqual(report["headroom_db"], -4.5)
                self.assertEqual(report["clipped_samples"], 0)

    def test_room_spectrum_is_checked_before_loudness_matching(self):
        data = self.noise(0.07, level=0.35)
        with tempfile.TemporaryDirectory() as tmp:
            def render(mix, threads):
                out = self.engine("--ratio", 1, "--brir", f"reference_room,{mix},1,30",
                                  "--loudness-match", "1,0,na,-18,na,off", "--cache-dir", tmp,
                                  "--threads", threads, data=data).stdout
                return out, self.report()["loudness_dsp_gain_db"]

            first = render(1, 1)
            entries = list(Path(tmp).glob("brir_v*_spectrum_*.bin"))
            self.assertEqual(len(entries), 1)
            path, = entries
            good = path.read_bytes()
            self.assertEqual(render(1, 2), first)
            render(0.6, 2)
            other, = set(Path(tmp).glob("brir_v*_spectrum_*.bin")) - {path}
            broken = bytearray(good)
            broken[len(good) // 2] ^= 1
            for bad in (broken, good[:64], other.read_bytes()):
                path.write_bytes(bad)
                self.assertEqual(render(1, 4), first)
                self.assertEqual(path.read_bytes(), good)

    def test_quantizer_keeps_sequence_across_slice_boundaries(self):
        # An odd last frame and alternating full-scale transients exercise packing and feedback resets.
        data = self.pcm(np.random.default_rng(45).uniform(-1.1, 1.1, (4101, 2)))
        for bits, mode in ((24, "none"), (24, "tpdf"), (24, "ns192"), (24, "ns768"), (32, "none")):
            with self.subTest(bits=bits, mode=mode):
                args = ("--ratio", 1, "--headroom", 0, "--out-bits", bits, "--shaper", mode)
                a = self.engine(*args, "--block", 64, data=data).stdout
                b = self.engine(*args, "--block", 4096, data=data).stdout
                self.assertEqual(len(a), 4101 * bits // 4)
                self.assertEqual(a, b)

    def test_tiled_filter_cache_integrity_and_retirement(self):
        # A partial group of partitions, a Nyquist bin and more than one wrap of the history.
        data = self.noise(0.55)
        with tempfile.TemporaryDirectory() as tmp:
            args = ("--ratio", 4, "--taps", 34816, "--block", 256, "--cache-dir", tmp)
            first = self.engine(*args, "--threads", 1, data=data).stdout
            self.assertFalse(self.report()["cache_hit"])
            entry, = Path(tmp).glob("hsinc_v6_*.bin")
            good = entry.read_bytes()
            self.assertEqual(struct.unpack_from("=I", good, 4)[0], 6)
            old = entry.with_name(entry.name.replace("hsinc_v6_", "hsinc_v5_"))
            prior = bytearray(good)
            struct.pack_into("=I", prior, 4, 5)
            old.write_bytes(prior)
            for pos in (4, 96, 112, len(good) // 2, len(good) - 1):
                with self.subTest(pos=pos):
                    bad = bytearray(good)
                    bad[pos] ^= 1
                    entry.write_bytes(bad)
                    self.assertEqual(self.engine(*args, "--threads", 3, data=data).stdout, first)
                    self.assertFalse(self.report()["cache_hit"])
                    self.assertEqual(entry.read_bytes(), good)
                    self.assertEqual(old.read_bytes(), prior)

            with old.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mapping:
                os.utime(old, (1, 1))
                self.assertEqual(self.engine(*args, "--threads", 4, data=data).stdout, first)
                self.assertTrue(self.report()["cache_hit"])
                self.assertFalse(old.exists())
                self.assertEqual(mapping[:], prior)

    def test_only_recalibrated_windows_use_new_cache_entries(self):
        data = self.noise(0.1)
        for window, voice, changed in (("fluency", "wta-hf", True), ("apodizing", "wta-ref", True),
                                        ("apodizing", "wta-hf", True), ("gauss150", "wta-ref", False),
                                        ("p20", "wta-ref", False)):
            with self.subTest(window=window, voice=voice), tempfile.TemporaryDirectory() as tmp:
                args = ("--window", window, "--voicing", voice, "--ratio", 4, "--taps", 26368, "--cache-dir", tmp)
                first = self.frames(*args, data=data)
                self.assertFalse(self.report()["cache_hit"])
                entry, = Path(tmp).glob("hsinc_v6_*.bin")
                with entry.open("rb") as src:
                    revision = struct.unpack("=8I", src.read(32))[-1]
                self.assertEqual(revision, 7 if changed else 4)
                np.testing.assert_array_equal(self.frames(*args, data=data), first)
                self.assertTrue(self.report()["cache_hit"])
                if changed:
                    # Even a valid payload found only under the old name must be ignored.
                    self.assertTrue(entry.stem.endswith("_d7"))
                    for suffix in ("", "_d5", "_d6"):
                        older = entry.with_name(entry.stem.removesuffix("_d7") + suffix + ".bin")
                        entry.rename(older)
                        np.testing.assert_array_equal(self.frames(*args, data=data), first)
                        self.assertFalse(self.report()["cache_hit"])
                        self.assertTrue(older.exists() and entry.exists())
                    # A stale header under the current path also forces a rebuild.
                    for revision in (4, 5, 6):
                        with entry.open("r+b") as dst:
                            dst.seek(28)
                            dst.write(struct.pack("=I", revision))
                        np.testing.assert_array_equal(self.frames(*args, data=data), first)
                        self.assertFalse(self.report()["cache_hit"])
                else:
                    self.assertNotIn("_d", entry.stem)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js for the panel preview")
    def test_preview_matches_pcm(self):
        points, expected = [], []
        for window in ("fluency", "apodizing"):
            for fs, ratio in [(44100, r) for r in RATIOS] + [(48000, 4), (64000, 2), (88200, 2), (96000, 1), (192000, 2)]:
                db, _, _ = self.response(window, ratio, fs)
                for hz in range(25, fs // 2, 25):
                    if db[hz] > -45:
                        points.append([hz, {"window": window, "enabled": True}, fs, ratio])
                        expected.append(db[hz])
        js = Path(__file__).resolve().parents[1] / "web/dsp_app/static/dsp_preview_math.js"
        code = js.read_text() + """
const samples = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(samples.map(args => interpMagDb(...args))));
"""
        actual = subprocess.check_output(["node", "-e", code], input=json.dumps(points).encode(), timeout=20)
        np.testing.assert_allclose(json.loads(actual), expected, atol=0.0001)

    def test_an_unknown_voicing_is_refused(self):
        for name in ("wta-ref", "lab-red"):
            self.engine("--ratio", 1, "--voicing", name, data=bytes(800))
        for name in ("", "wta", "WTA-HF", "off"):
            done = self.engine("--ratio", 1, "--voicing", name, data=bytes(800), ok=False)
            self.assertEqual((done.returncode, done.stdout), (2, b""))
            self.assertIn(b"--voicing", done.stderr)
