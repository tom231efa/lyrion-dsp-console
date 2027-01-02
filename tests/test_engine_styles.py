#!/usr/bin/env python3
"""Upsampling filters that are text files: what plays is what the file says, wherever the engine needs it, and a file that is
broken never stops the music. Needs numpy and the binary (HYPER_SINC, else the installed one)."""

import json
import math
import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import unittest

from tests import test_engine, test_engine_filters, test_engine_joins
from tests.filter_style_reference import design
from tests.test_engine import FULL, np

SHIPPED = Path(__file__).resolve().parents[1] / "filter-styles"


def gaussian(points, delay, cut=0.9175, narrow=2.8 * math.pi):
    """With delay 224 or 256 and these numbers, a filter that the engine has itself."""
    n = np.arange(-delay * points, delay * points + 1)
    return cut * np.sinc(cut * n / points) * np.exp(-0.5 * (narrow * n / (delay * points)) ** 2)


def rows(values, wide=7):
    return "\n".join(" ".join(f"{v:.17g}" for v in values[i:i + wide]) for i in range(0, len(values), wide))


class StyleTest(test_engine.EngineTest):
    report = test_engine_filters.FilterTest.report

    def setUp(self):
        rng = np.random.default_rng(3)
        self.lopsided = np.hanning(16 * 9 + 1)[1:-1] ** 2 * (1 + 0.3 * rng.standard_normal(16 * 9 - 1))
        self.lopsided[40:] *= np.exp(-np.arange(16 * 9 - 41) / 30)
        self.taps = gaussian(16, 24, 0.95, 4)
        self.mild = self.table("mild", 16, 24, self.taps)
        self.gauss = self.table("gauss", 16, 224, gaussian(16, 224))  # at its largest a file has room for this
        self.skew = self.table("skew", 16, 2, self.lopsided)

    def table(self, name, points, delay, taps):
        return self.style(name, f"taps {points} {len(taps)} {taps.sum() / points:.17g} {delay}\n{rows(taps)}")

    def style(self, name, design):
        (self.tmp / f"{name}.txt").write_text(f"fir 1\n# a test\nname {name}\nname.zh 测试\n\n{design}\n", encoding="utf-8")
        return self.option(name)

    def option(self, name, file=None):
        return "--window", f"style:{name}", "--style-file", self.tmp / (file or f"{name}.txt")

    def answer(self, *args, rate=44100, **kw):
        return self.engine(*args, "--style-response", rate=rate, **kw)

    def coefficients(self, option, ratio, rate):
        """What is in the entry of the cache, 1/8192 of which is one tile of the spectrum of each part of each phase: taps, delay, tail."""
        with tempfile.TemporaryDirectory(dir=self.tmp) as tmp:
            done = self.engine("--ratio", ratio, *option, "--cache-dir", tmp, "--taps", 65536, data=bytes(80), rate=rate)
            self.assertEqual(done.stderr, b"")
            entry, = Path(tmp).glob("hsinc_v6_w9_*.bin")
            raw = entry.read_bytes()
        L, n, block, parts, delay, tail = struct.unpack_from("=8xI20x5Q", raw)
        self.assertEqual(L, ratio)
        self.assertLessEqual(parts, 32)  # more would be stored in groups
        spectra = np.frombuffer(raw, complex, offset=112)
        edges = [*range(0, block, 128), block + 1]
        whole = np.concatenate([spectra[a * L * parts:b * L * parts].reshape(L, parts, b - a) for a, b in zip(edges, [*edges[1:-1], block + 1])], axis=2)
        return (np.fft.irfft(whole, 2 * block)[:, :, :block] * 2 * block).reshape(L, -1).T.ravel()[:n], delay, tail

    def impulse(self, *args, rate=44100, side=2048):
        """Response to an impulse with so many frames on each side."""
        x = np.zeros((2 * side + 1, 2))
        x[side, 0] = 0.5
        out = self.frames(*args, "--headroom", 0, "--block", 256, data=self.pcm(x), rate=rate) / (0.5 * (FULL - 4))  # full scale is 4 steps less
        self.level = 10 ** (self.report()["headroom_db"] / 20)  # turned down by as much as the filter raises
        self.assertFalse(out[:, 1].any())
        return out[:, 0] / self.level

    def agrees(self, option, ratio, rate=44100):
        """Coefficients and sound are those of the reference, as exactly as double precision and 32 bits allow."""
        want, before, after = design(option[3].read_bytes(), rate, ratio)
        taps, *times = self.coefficients(option, ratio, rate)
        self.assertEqual((len(taps), times), (len(want), [before, after]))
        self.assertLess(np.abs(taps - want).max(), 1e-12)
        side = max(2048, before, after)
        h = self.impulse("--ratio", ratio, *option, rate=rate, side=side)
        self.assertEqual(len(h), (2 * side + 1) * ratio)
        at = (side - before) * ratio
        self.assertLess(np.abs(h[at:at + len(want)] - want).max(), 1.01 / FULL / self.level)
        self.assertFalse(h[:at].any() or h[at + len(want):].any())
        report = self.report()
        self.assertEqual((report["window"], report["actual_taps"], report["stage1_delay_input_frames"]), (option[1], len(want), before))
        self.assertNotIn("style_error", report)
        return h, before, after


class SoundTest(StyleTest):
    def test_taps(self):
        rng = np.random.default_rng(6)
        for option in (self.mild, self.skew):
            for ratio in (2, 8, 16):
                with self.subTest(option=option[1], ratio=ratio):
                    h, before, after = self.agrees(option, ratio)
                    whole = self.impulse("--ratio", ratio, *option, "--no-trim-delay")
                    ahead = self.report()["limiter_delay_frames"]
                    self.assertEqual(len(whole), len(h) + (before + after) * ratio + ahead)
                    np.testing.assert_array_equal(whole[before * ratio + ahead:][:len(h)], h)
        for factor, delay in ((2, 0), (4, 5), (8, 11), (16, 2)):
            n = 12 * factor
            taps = np.hanning(n + 2)[1:-1] ** 2 * np.exp(-np.arange(n) / factor / 2) * (1 + 0.1 * rng.standard_normal(n))
            for ratio in (2, 4, 16):
                with self.subTest(factor=factor, delay=delay, ratio=ratio):
                    self.agrees(self.table("order", factor, delay, taps), ratio)

    def test_stages(self):
        rng = np.random.default_rng(6)

        def half(factor, n):
            own = np.hanning(n + 2)[1:-1] * (1 + 0.1 * rng.standard_normal(n))
            own = own + own[::-1]
            return f"stage {factor} {n} 1000\n" + rows((own * factor / own.sum() * 1000)[n // 2:])

        for stages in (((2, 7),), ((8, 40),), ((2, 21), (2, 6)), ((4, 30), (2, 9), (2, 4)), ((16, 1601),)):
            option = self.style("stages", "\n".join(half(*stage) for stage in stages))
            for ratio in (2, 4, 8, 16):
                with self.subTest(stages=stages, ratio=ratio):
                    self.agrees(option, ratio, 48000)

    def test_an_edge_and_a_curve(self):
        tone = ((5000, -0.6), (10000, -1.9), (20000, -4.8), (30000, -7.7))
        bumpy = ((60, 2), (200, 2), (1000.5, -3), (4000, 1), (9000, 5.5), (9500, -24), (16000, 6))
        for F, L, a, b, points, more in (
            (44100, 8, 20000, 44100, (), {}), (44100, 16, 19300, 23000, tone, {}), (48000, 4, 20000, 44100, (), {"phase": 60}), (96000, 1, 20000, 44100, (), {"phase": 60}),
            (96000, 8, 19300, 23000, tone, {"phase": 100}), (384000, 2, 20000, 44100, bumpy, {"phase": 12.5}), (8000, 16, 19300, 23000, bumpy, {"reach": 16}),
            (11025, 2, 3000, 5400.5, (), {"reach": 2048, "phase": 33}), (44100, 2, 0, 2000, tone[:1], {"reach": 600}),
        ):
            with self.subTest(F=F, L=L, edge=(a, b), more=more):
                self.agrees(self.style("edge", "\n".join([f"edge {a} {b}", "at-1x 0", *(f"tone {f} {db}" for f, db in points), *(f"{k} {v}" for k, v in more.items())])), L, F)

    def test_a_measured_curve(self):
        hz = ((20, 0.3), (1000, 0), (15000, -1), (19000.5, -6), (22050, -40), (24000, -110), (300000, -320))
        parts = ((0, -3), (0.2, 0), (0.45, -2), (0.55, -90))
        for F, L, unit, pairs, more in ((44100, 4, "hz", hz, {}), (96000, 8, "hz", hz, {"phase": 100}), (48000, 2, "rate", parts, {"phase": 50, "reach": 100}),
                                        (192000, 1, "rate", parts, {}), (384000, 1, "rate", ((0.3, 5), (0.4, 5)), {})):
            with self.subTest(F=F, L=L, unit=unit, more=more):
                self.agrees(self.style("curve", "\n".join([f"points {unit}", rows([v for pair in pairs for v in pair], 3), *(f"{k} {v}" for k, v in more.items()), "at-1x 192000"])), L, F)

    def test_a_sinc_under_a_window(self):
        for F, L, text in ((44100, 16, "sinc 0.465136 255.5 gauss"), (48000, 4, "sinc 0.421875 127.5 flat"), (192000, 1, "at-1x 0\nsinc 0.3625 49.65 gauss"),
                           (8000, 2, "sinc 0.1 16 gauss"), (11025, 16, "sinc .5 16 flat"), (88200, 8, "sinc 0.476757 65535.5 flat"), (352800, 2, "sinc 0.25 20000.3 flat"),
                           (44100, 4, "sinc 0.465136 131072 gauss")):
            with self.subTest(F=F, L=L, text=text):
                self.agrees(self.style("sinc", text), L, F)

    def test_the_shipped_files(self):
        files = sorted(SHIPPED.glob("*.txt"))
        self.assertGreaterEqual(len(files), 8)
        for file in files:
            text = file.read_text(encoding="utf-8")
            for F, L in ((44100, 2), (44100, 8), (44100, 16), (48000, 4), (96000, 8), (192000, 2), *([(44100, 1), (96000, 1)] if "\nat-1x 0\n" in text else [])):
                with self.subTest(file.name, F=F, L=L):
                    self.agrees(("--window", f"style:{file.stem}", "--style-file", file), L, F)

    def test_what_a_filter_raises_is_kept_free(self):
        for name, text in (("treble", "edge 20000 24000\ntone 1000 0\ntone 8000 6"), ("all but the bass", "points hz\n0 -5 200 0\n20000 0 24000 -120"),
                           ("narrow peak", "points hz\n0 0 2900 0\n3000 20 3100 0\n20000 0 24000 -120\nreach 2048"), ("quieter", "edge 20000 24000\ntone 8000 -6"),
                           ("a little", "edge 20000 24000\ntone 1000 0\ntone 8000 0.3")):
            option = self.style(name.replace(" ", "-"), text + "\nat-1x 88200")
            for F, L in ((44100, 4), (44100, 16), (96000, 2), (96000, 1)):
                with self.subTest(name, F=F, L=L):
                    size = 2**20
                    gain = np.abs(np.fft.rfft(design(option[3].read_bytes(), F, L)[0], size)) / L
                    raised, at = 20 * np.log10(gain.max()), int(gain.argmax()) * F * L / size
                    self.assertEqual(raised > 0.1, name != "quieter")
                    tone = 0.999 * np.sin(2 * np.pi * (at or 100) / F * np.arange(F // 5))
                    out = self.frames("--ratio", L, *option, "--headroom", -1, data=self.pcm(np.stack([tone, tone], 1)), rate=F) / FULL
                    report = self.report()
                    self.assertAlmostEqual(report["headroom_db"], -1 - (raised if raised > 0.1 else 0), delta=0.02)
                    self.assertEqual(report["pcm_clipped_samples"], 0)
                    self.assertLess(20 * np.log10(np.abs(out[len(out) // 3:-len(out) // 3]).max()), -0.9)  # but for the sudden start and end
        kept = []
        for text in ("edge 20000 24000", "edge 20000 24000\ntone 1000 0\ntone 8000 6"):  # in the first of two stages
            self.frames("--ratio", 16, *self.style("two", text), "--pass-h2", "0.5,neg", data=bytes(80))
            kept.append(self.report()["headroom_db"])
            self.assertLess(self.report()["stage1_ratio"], 16)
        self.assertAlmostEqual(kept[0] - kept[1], 6, delta=0.1)
        for file in SHIPPED.glob("*.txt"):
            self.frames("--ratio", 4, "--window", f"style:{file.stem}", "--style-file", file, "--headroom", 0, data=bytes(80))
            self.assertEqual(self.report()["headroom_db"], 0, file.name)

    def test_images_in_step_with_the_music_do_not_clip(self):
        """A filter that lets them through can double a tone at some of the output samples, though it raises no frequency."""
        tone = {hz: 0.95 * np.sin(2 * np.pi * hz / 44100 * np.arange(8820)) for hz in (1000, 4900, 5000)}
        later = np.zeros(177)
        later[0], later[176] = 2, -1  # one phase of eight; the others leave everything as it is
        for p in range(1, 8):
            later[p] = 1
        for name, option, hz, ratios in (("images", self.style("images", "points hz\n0 0 40000 0 44100 -100"), 5000, (2, 4, 16)),
                                         ("between the samples", self.style("images", "points hz\n0 0 40000 0 44100 -100"), 4900, (4,)),
                                         ("one phase", self.table("later", 8, 0, later), 1000, (8,))):
            for L in ratios:
                with self.subTest(name, L=L):
                    out = self.frames("--ratio", L, *option, data=self.pcm(np.stack([tone[hz]] * 2, 1)))
                    self.assertEqual(self.report()["pcm_clipped_samples"], 0)
                    self.assertGreater(self.report()["limiter_active_frames"], 0)
                    self.assertGreater(np.abs(out).max() / FULL, 0.9)
                    between = np.fft.irfft(np.fft.rfft(out[:, 0] / FULL), 8 * len(out)) * 8  # as a conversion to DSD finds it
                    self.assertLess(np.abs(between[len(out):-len(out)]).max(), 1)

    def test_a_tone_that_the_samples_do_not_show_in_full_does_not_clip(self):
        option = self.style("images", "phase 100\npoints hz\n0 0 18000 0 23500 -4 40000 -4 42700 -100")
        tone = np.tile([0.9, 0.9, -0.9, -0.9], 4410)  # 2 dB above full scale between them
        for L in (4, 8):
            self.frames("--ratio", L, *option, data=self.pcm(np.stack([tone] * 2, 1)))
            self.assertEqual(self.report()["pcm_clipped_samples"], 0)

    def test_such_a_tone_counts_where_the_response_is_steep(self):
        comb = np.zeros(63)
        for at, value in {
            0: -0.16706109007238482, 1: 1.4779313713531061, 2: 1.644992461425491, 14: 0.07551352870988669, 15: -0.668041930012302,
            16: -0.7435554587221888, 46: -0.060075182609355016, 47: 0.5314642504706656, 48: 0.5915394330800205, 56: 0.10911341016440708,
            57: -0.9652883974803701, 58: -1.0744018076447772, 60: -0.07052777556755394, 61: 0.6239347056689004, 62: 0.6944624812364544,
        }.items():
            comb[at] = value
        self.frames("--ratio", 2, *self.table("comb", 2, 1, comb), "--headroom", -4.5, data=bytes(80))  # at a third of the rate 4.83 dB, and in the bin below 4.49
        self.assertGreater(self.report()["limiter_delay_frames"], 0)

    def test_the_shipped_filters_need_no_limiter(self):
        for file in SHIPPED.glob("*.txt"):
            for F, L in ((44100, 2), (44100, 16), (48000, 4), (96000, 2)):
                with self.subTest(file.name, F=F, L=L):
                    self.frames("--ratio", L, "--window", f"style:{file.stem}", "--style-file", file, data=bytes(80), rate=F)
                    self.assertEqual(self.report()["limiter_delay_frames"], 0)

    def test_the_answer_is_that_of_the_first_of_two_stages(self):
        two = self.answer(*self.mild, "--ratio", 16, "--pass-h2", "0.5,neg").stdout
        self.assertTrue(two and two == self.answer(*self.mild, "--ratio", 4).stdout)

    def test_a_level_of_just_half_is_taken(self):
        for text in ("stage 4 40 20\n" + "1 " * 20, "taps 4 40 20 0\n" + "1 " * 40, "stage 8 80 20\n" + "1 " * 40, "stage 2 20 20\n" + "1 " * 10):
            option = self.style("half", text)
            with self.subTest(text[:12]):
                self.agrees(option, int(text.split()[1]))
                self.assertNotIn("style_error", self.report())

    def test_what_holds_for_which_rate(self):
        option = self.style("rates", "rate 48000\nedge 15000 21000\nphase 40\ntone 9000 -2\nrate 88200\nedge 20000 40000\nrate 192000\npoints rate\n0 0 0.2 -3\n0.3 -80")
        for F in (44100, 48000, 88200, 176400, 192000, 384000):
            with self.subTest(F=F):
                self.agrees(option, 2, F)

    def test_a_copy_of_the_gaussian_filter_plays_like_it(self):
        """Behind and in front of everything that takes notice of the filter."""
        data = {rate: self.noise(0.5, rate, 0.3) for rate in (44100, 96000)}
        for rate, points, *chain in ((44100, 4, "--ratio", 4), (96000, 8, "--ratio", 8), (44100, 8, "--ratio", 8, "--voicing", "wta-warm"),
                                     (44100, 4, "--ratio", 4, "--loudness-match", "1,0,na,-18,na,off", "--linkwitz", "60,0.7,30,0.7"),
                                     (44100, 4, "--ratio", 16, "--pass-h2", "0.5,neg", "--loudness-match", "1,0,na,-18,na,off"),  # the first of two stages
                                     (44100, 4, "--ratio", 8, "--brir", "studio_nearfield,1,1,30", "--loudness-match", "1,0,na,-18,na,off")):
            with self.subTest(rate=rate, chain=chain):
                want = self.frames(*chain, "--window", "gauss150", data=data[rate], rate=rate)
                its = self.report()
                got = self.frames(*chain, *self.table("copy", points, 224, gaussian(points, 224)), data=data[rate], rate=rate)
                own = self.report()
                self.assertEqual(len(got), len(want))
                self.assertLessEqual(np.abs(got.astype(np.int64) - want).max(), 2)
                self.assertAlmostEqual(own["loudness_dsp_gain_db"], its["loudness_dsp_gain_db"], delta=1e-9)
                for key in ("actual_taps", "stage1_ratio", "stage1_delay_input_frames", "total_delay_frames", "analog_rate", "headroom_db"):
                    self.assertEqual(own[key], its[key], key)

    def test_the_answer_is_the_response_that_plays(self):
        wide = self.style("wide", "edge 15000 40000\nat-1x 88200\ntone 8000 -2\nreach 40")
        for option, rate, ratios in ((self.mild, 44100, (2, 4, 8, 16)), (self.skew, 48000, (2, 16)), (self.gauss, 11025, (2, 4)), (wide, 44100, (1, 8)), (wide, 96000, (1, 4))):
            for ratio in ratios:
                with self.subTest(option=option[1], rate=rate, ratio=ratio):
                    done = self.answer(*option, "--ratio", ratio, rate=rate)
                    answer = json.loads(done.stdout)
                    self.assertEqual((done.stdout.count(b"\n"), done.stderr, sorted(answer)), (1, b"", ["db", "delay", "span", "step_hz"]))
                    db = np.array(answer["db"])
                    self.assertEqual((answer["step_hz"], len(db)), (50, min(rate * ratio / 2, 100000) // 50 + 1))
                    h = self.impulse("--ratio", ratio, *option, rate=rate)
                    want = abs(np.fft.rfft(h, rate * ratio))[::50][:len(db)]
                    np.testing.assert_allclose(10 ** (db / 20), want / want[0], rtol=1e-4, atol=2e-8)
                    self.assertGreaterEqual(db.min(), -200)
                    passes = option is wide and ratio == 1 and rate == 44100
                    span, delay = (0, 0) if passes else (answer["span"], self.report()["stage1_delay_input_frames"])
                    self.assertEqual((answer["span"], answer["delay"]), (span, delay))
                    if passes:
                        self.assertEqual(set(answer["db"]), {0})

    def test_the_worst_image_is_in_the_telemetry(self):
        for ratio, rate, first in ((8, 44100, 24100), (2, 96000, 76000), (2, 32000, 16000)):
            with self.subTest(ratio=ratio, rate=rate):
                h = self.impulse("--ratio", ratio, *self.mild, rate=rate)
                images = abs(np.fft.rfft(h, rate * ratio))[first:].max() / ratio
                self.assertAlmostEqual(self.report()["est_stopband_db"], -20 * np.log10(images), delta=0.05)
        narrow = self.style("narrow", "points hz\n0 0 20000 0\n22050 -120 43100 -120\n43125 0 43150 -120\n44100 -120\nreach 2048")
        images = abs(np.fft.rfft(self.impulse("--ratio", 2, *narrow), 2**20))[int(24100 / 88200 * 2**20):].max() / 2
        self.assertAlmostEqual(self.report()["est_stopband_db"], -20 * np.log10(images), delta=0.1)
        self.assertLess(self.report()["est_stopband_db"], 12)

    def test_loudness_agrees_with_a_measured_signal(self):
        """Tones at equal distances on the scale of pitch, weighted as in BS.1770, in front of and behind the filter."""
        rate, seconds = 44100, 2
        hz = np.unique(np.round(20 * 1000 ** (np.arange(1500) / 1499))).astype(int)
        t = np.arange(seconds * rate) / rate
        phase = np.random.default_rng(5).uniform(0, 2 * np.pi, len(hz))
        x = np.zeros(rate, complex)
        x[hz] = np.exp(1j * phase)
        tone = np.tile(np.fft.ifft(x).real * rate, seconds)
        tone *= 0.4 / np.abs(tone).max()

        def weight(f):
            z = np.exp(-2j * np.pi * f / 48000)
            high = np.polyval([1.19839281085285, -2.69169618940638, 1.53512485958697], z) / np.polyval([0.73248077421585, -1.69065929318241, 1], z)
            low = np.polyval([1, -2, 1], z) / np.polyval([0.99007225036621, -1.99004745483398, 1], z)
            return abs(high * low) ** 2

        # Each tone stands for the stretch of pitch around it.
        share = weight(hz) * np.gradient(np.log(hz))
        for option in (self.table("dull", 16, 8, gaussian(16, 8, 0.4, 3)), self.skew):
            for ratio in (2, 8):
                with self.subTest(option=option[1], ratio=ratio):
                    out = self.frames("--ratio", ratio, *option, "--headroom", 0, "--loudness-match", "1,0,na,-18,na,off", data=self.pcm(np.stack([tone] * 2, 1)))
                    gain = self.report()["loudness_dsp_gain_db"]
                    middle = out[rate // 2 * ratio:][:rate * ratio, 0] / FULL
                    heard = abs(np.fft.rfft(middle)[hz]) / len(middle)
                    put_in = abs(np.fft.rfft(tone[:rate])[hz]) / rate
                    kept = 10 * np.log10(np.sum(share * (heard / put_in) ** 2) / np.sum(share))
                    self.assertGreater(gain, 0.1)
                    self.assertAlmostEqual(kept, 0, delta=0.01)  # it makes up for exactly what the filter takes away

    def test_without_upsampling_nothing_is_touched(self):
        data = self.noise(0.3)
        for rate in (44100, 96000):
            plain = self.engine("--ratio", 1, "--window", "wta", data=data, rate=rate).stdout
            with self.subTest(rate=rate):
                self.assertTrue(self.engine("--ratio", 1, *self.mild, data=data, rate=rate).stdout == plain)
                self.assertEqual((self.report()["window"], self.report()["est_stopband_db"]), ("style:mild", 0))
        option = self.style("high", "edge 18000 30000\nat-1x 88200\nreach 100")
        plain = self.engine("--ratio", 1, "--window", "wta", data=data, rate=48000).stdout
        self.assertTrue(self.engine("--ratio", 1, *option, data=data, rate=48000).stdout == plain)
        for rate in (88200, 96000):
            with self.subTest("filters", rate=rate):
                self.agrees(option, 1, rate)
                self.assertGreater(self.report()["est_stopband_db"], 100)  # at half the input rate


class FileTest(StyleTest):
    def test_command_line(self):
        file = self.tmp / "mild.txt"
        for args in (("--window", "style:mild"), ("--style-file", file), ("--window", "gauss150", "--style-file", file), ("--window", "style:", "--style-file", file),
                     ("--window", "style:Mild", "--style-file", file), ("--window", "style:-a", "--style-file", file), ("--window", "style:" + "a" * 33, "--style-file", file),
                     ("--window", "style:a/b", "--style-file", file), ("--window", "mild", "--style-file", file), ("--window", "style:mild", "--style-file"),
                     ("--window", "style:mild", "--style-file", ""), ("--window", "nos", "--style-response"), ("--style-response",)):
            with self.subTest(args):
                done = self.engine(*args, data=self.noise(0.01), ok=False)
                self.assertEqual((done.returncode, done.stdout), (2, b""))
                self.assertTrue(done.stderr)
        self.engine(*self.option("a" * 32, "mild.txt"), data=self.noise(0.01))

    def broken(self):
        yield "nothing in it", "", 'line 1: the first line must be "fir 1"'
        yield "no version", "edge 20000 40000", 'line 1: the first line must be "fir 1"'
        yield "name first", "# a\nname X\nfir 1\nedge 20000 40000", 'line 2: the first line must be "fir 1"'
        for version in ("fir 2", "fir", "fir 1 1", "fir 1.0", "FIR 1"):
            yield version, version, 'line 1: the first line must be "fir 1"'
        for case, text, reason in (
            ("nothing but names", "name X\nname.zh Y\norder 3", 'line 4: "edge", "points", "sinc", "stage" or "taps" is missing'),
            ("misspelt", "name Mild\n\n# a\n\nedge 20000 40000\nspna 8", 'line 7: unknown word "spna"'),
            ("two names", "name A\nname.zh B\nname C\nedge 20000 40000", 'line 4: "name" is there twice'),
            ("no name", "edge 20000 40000\nname", 'line 3: "name" takes a text'),
            ("no language", "edge 20000 40000\nname. A", 'line 3: unknown word "name."'),
            ("order", "edge 20000 40000\norder -1", 'line 3: "-1" is not a whole number'),
            ("numbers behind a name", "edge 20000 40000\nname A\n5 5", "line 4: there is no list that these numbers could belong to"),
            ("numbers behind the version", "5 5", "line 2: there is no list that these numbers could belong to"),
            ("edge twice", "edge 20000 40000\nedge 20000 40000", 'line 3: "edge" is there twice'),
            ("one edge", "edge 20000", 'line 2: "edge" takes two numbers'),
            ("three edges", "edge 20000 40000 1", 'line 2: "edge" takes two numbers'),
            ("steep", "edge 20000 21999", 'line 2: "edge" takes two frequencies that are at least 2000 Hz apart, the lower one first'),
            ("backwards", "edge 40000 20000", 'line 2: "edge" takes two frequencies that are at least 2000 Hz apart, the lower one first'),
            ("comma", "edge 20000,5 40000", 'line 2: "20000,5" is not a number'),
            ("falling tones", "edge 20000 40000\ntone 500 1\ntone 500 2", "line 4: the frequencies must rise"),
            ("tone at 0 Hz", "edge 20000 40000\ntone 0 1", 'line 3: the curve begins at 0 Hz by itself, "tone" needs a frequency above it'),
            ("loud", "edge 20000 40000\ntone 500 6.1", "line 3: 6.1 is not between -24 and 6"),
            ("only tones", "tone 500 6", 'line 2: "edge", "points", "sinc", "stage" or "taps" is missing'),
            ("phase", "phase 101\nedge 20000 40000", "line 2: 101 is not between 0 and 100"),
            ("short", "reach 15\nedge 20000 40000", "line 2: 15 is less than 16"),
            ("long", "reach 99999999999999999999\nedge 20000 40000", "line 2: 99999999999999999999 is more than 2048"),
            ("half a sample", "reach 16.5\nedge 20000 40000", 'line 2: "16.5" is not a whole number'),
            ("at-1x", "at-1x 88.2k\nedge 20000 40000", 'line 2: "88.2k" is not a whole number'),
            ("any rate", "rate any\nedge 20000 40000", 'line 2: "any" is not a whole number'),
            ("rate twice", "rate 44100\nedge 20000 40000\nrate 044100\nedge 20000 40000", "line 4: the rates must rise"),
            ("rate without a filter", "rate 44100\nedge 20000 40000\nrate 88200\nphase 5", 'line 4: "edge", "points", "sinc", "stage" or "taps" is missing'),
            ("for all and for one", "phase 5\nrate 88200\nedge 20000 40000", 'line 3: "rate" must come before the first filter'),
            ("another rate broken", "rate 44100\nedge 20000 40000\nrate 88200\nedge 20000 nan", 'line 5: "nan" is not a number'),
            ("two ways", "edge 20000 40000\npoints hz\n0 0 9 0", 'line 3: "edge" and "points" cannot be used together'),
            ("points of nothing", "points\n0 0 9 0", 'line 2: "points" takes one word, "hz" or "rate"'),
            ("points of what", "points khz\n0 0 9 0", 'line 2: "points" takes one word, "hz" or "rate"'),
            ("points in the same line", "points hz 0 0 9 0", 'line 2: "points" takes one word, "hz" or "rate"'),
            ("one point", "points hz\n0 0", 'line 2: "points" needs at least two pairs of a frequency and a level on the next lines'),
            ("half a point", "points hz\n0 0 500 0\n900", 'line 2: "points" needs at least two pairs of a frequency and a level on the next lines'),
            ("falling points", "points hz\n0 0\n500 -3\n400 -6", "line 5: the frequencies must rise"),
            ("points below 0 Hz", "points hz\n-1 0\n500 -3", "line 3: a frequency is below 0 Hz"),
            ("points with tone", "points hz\n0 0 9 0\ntone 500 1", 'line 4: "tone" cannot be used with "points"'),
            ("quiet", "points hz\n0 -7\n20000 -7 22050 -100", "line 2: the level at 0 Hz is more than 6 dB away from 0 dB"),
            ("peaks", "points hz\n0 0 1000 0 2000 40 20000 40 22050 -100", "line 2: the filter could raise peaks by more than 30 dB"),
            ("half a sinc", "sinc 0.45 100", 'line 2: "sinc" takes a cutoff, a length and a window, "gauss" or "flat"'),
            ("sinc in Hz", "sinc 20000 255.5 gauss", "line 2: the cutoff is given in parts of the input rate, 0.05 to 0.5"),
            ("short sinc", "sinc 0.45 15.9 flat", "line 2: 15.9 is not between 16 and 262144"),
            ("another window", "sinc 0.45 100 hann", 'line 2: the window must be "gauss" or "flat"'),
            ("sinc and edge", "edge 20000 40000\nsinc 0.45 100 flat", 'line 3: "edge" and "sinc" cannot be used together'),
            ("sinc with reach", "sinc 0.45 100 flat\nreach 100", 'line 3: "reach" cannot be used with "sinc"'),
            ("quiet sinc", "sinc 0.05 16 gauss", "line 2: the level at 0 Hz is more than 6 dB away from 0 dB"),
            ("long sinc", "sinc 0.45 131073 flat", "line 2: the filter has more than 1048576 taps"),
            ("stage of nothing", "stage 2 3\n1 0.5", 'line 2: "stage" takes a factor, the number of taps and a divisor'),
            ("factor", "stage 3 3 1\n1 0.5", "line 2: the factor must be 2, 4, 8 or 16, also that of all stages together"),
            ("factors", "stage 8 3 1\n1 0.5\nstage 4 3 1\n1 0.5", "line 4: the factor must be 2, 4, 8 or 16, also that of all stages together"),
            ("no taps", "stage 2 0 1", "line 2: 0 is less than 1"),
            ("cut off", "stage 2 7 1\n1 0.6 0", "line 2: 7 taps need 4 numbers on the next lines, not 3"),
            ("cut off inside", "stage 2 7 1\n1 0.6 0 -", 'line 3: "-" is not a number'),
            ("divisor", "stage 2 1 0\n1", "line 2: the divisor must be above 0"),
            ("small divisor", "stage 2 1 1e-300\n1e300", "line 3: 1e300 divided by 1e-300 is too large"),
            ("sound behind the taps", "taps 2 4 1 2\n1 1 1 1", "line 2: the delay is longer than the filter"),
            ("sound beside the taps", "taps 2 4 1 0.5\n1 1 1 1", 'line 2: "0.5" is not a whole number'),
            ("two lists", "taps 2 2 1 0\n1 1\nstage 2 1 1\n1", 'line 4: "stage" and "taps" cannot be used together'),
            ("stage with phase", "stage 2 1 1\n2\nphase 5", 'line 4: "phase" cannot be used with "stage"'),
            ("stage at 1x", "at-1x 0\nstage 2 2 1\n1", 'line 2: "at-1x" cannot be used with coefficients'),
            ("one phase", "taps 4 4 1 0\n1 1 1 0.4", "line 2: the level at 0 Hz is more than 6 dB away from 0 dB"),
            ("upside down", "taps 4 4 -1 0\n1 1 1 1", "line 2: the divisor must be above 0"),
            ("cancelling", "taps 4 8 1 0\n100 1 1 1 -99 0 0 0", "line 2: the filter could raise peaks by more than 30 dB"),
            ("too long", "taps 4 16386 1 0\n" + "0.0001 " * 16386, "line 2: the filter is longer than 4096 input samples"),
            ("too long at another ratio", "taps 2 8193 4096 9\n" + "1 " * 8193, "line 2: the filter is longer than 4096 input samples"),
        ):
            yield case, "fir 1\n" + text, reason
        for value in ("nan", "inf", "-inf", "1e999", "1,5", "0x10", "1e", "--1", "+-1", ".", "1_0", "\"\\"):
            yield value, f"fir 1\ntaps 4 8 1 0\n1 1 1 1\n0 0 {value} 0", f'line 4: "{value}" is not a number'
        yield "unknown and unprintable", b"fir 1\n\x00\x07\"\\\xc3\xa4" + b"z" * 100 + b" 3\n", 'line 2: unknown word "??"\\??zzzzzzzzzzzzzzzzzz..."'
        yield "another encoding", "fir 1\nedge 20000 40000\nname süß\n".encode("latin-1"), "line 3: this is not UTF-8"
        yield "half a character", b"fir 1\nedge 20000 40000\nname \xe6\xb5", "line 3: this is not UTF-8"
        yield "too large", b"fir 1\nedge 20000 40000\n".ljust(262145, b"#"), "the file is larger than 262144 bytes"
        yield "binary", np.random.default_rng(1).bytes(200000), None
        yield "zeros", bytes(262144), None
        yield "one endless line", b"fir 1\n" + b"9" * 262000, None
        yield "one endless number", b"fir 1\npoints hz\n0 0 5 " + b"9" * 262000, 'line 3: "' + "9" * 24 + '..." is not a number'
        yield "one endless list", b"fir 1\nedge " + b"9 " * 131000, 'line 2: "edge" takes two numbers'
        yield "thousands of lines", b"fir 1\n" + b"a\n" * 120000, 'line 2: unknown word "a"'
        yield "thousands of rates", "fir 1\n" + "".join(f"rate {i}\nedge 0 2000\n" for i in range(1, 9000)) + "rate 5", "line 18000: the rates must rise"

    def test_a_broken_file_does_not_stop_the_music(self):
        data = self.noise(0.05)
        args = ("--ratio", 4, "--taps", 65536)
        plain = self.engine(*args, data=data).stdout
        for case, content, reason in self.broken():
            with self.subTest(case):
                (self.tmp / "bad.txt").write_bytes(content.encode() if isinstance(content, str) else content)
                done = self.engine(*args, *self.option("bad"), data=data)
                said = done.stderr.decode("ascii").rstrip("\n")
                self.assertTrue(done.stdout == plain)
                self.assertLess(len(said), 140)
                self.assertRegex(said, r"^bad\.txt( line \d+)?: [ -~]+$")
                if reason:
                    self.assertEqual(said, ("bad.txt " if reason.startswith("line") else "bad.txt: ") + reason)
                report = self.report()
                self.assertEqual((report["window"], report["style_error"]), ("p20", said))
                asked = self.answer(*self.option("bad"), "--ratio", 4, ok=False)
                self.assertEqual((asked.returncode, asked.stdout, asked.stderr.decode().rstrip("\n")), (1, b"", said))
                with self.assertRaises(ValueError):
                    design(content.encode() if isinstance(content, str) else content, 44100, 4)

    def test_small_changes_are_judged_as_by_the_reference(self):
        rng, files, taken = random.Random(4), sorted(SHIPPED.glob("*.txt")), 0
        words = ["", "0", "1", "-1", "2", "4", "1e3", "x", ".", "#", "name x", "phase 30", "rate 48000", "at-1x 1", "edge 20000 24100", "sinc .45 99 flat", "points hz\n0 0", "tone 9000 1", "stage 2 3 1\n1 .5", "\r"]
        for number in range(200):
            lines = [line.split(" ") for line in rng.choice(files).read_text(encoding="utf-8").split("\n")]
            line = rng.choice(lines)
            at = rng.randrange(len(line))
            line[at:at + rng.randrange(2)] = [rng.choice(words)] * rng.randrange(2)
            if rng.random() < 0.3:
                lines.insert(rng.randrange(len(lines)), lines.pop(rng.randrange(len(lines))))
            text = "\n".join(map(" ".join, lines)).encode()
            rate, ratio = rng.choice((44100, 48000, 96000)), rng.choice((1, 2, 8))
            with self.subTest(number, rate=rate, ratio=ratio, text=text):
                (self.tmp / "changed.txt").write_bytes(text)
                done = self.answer(*self.option("changed"), "--ratio", ratio, rate=rate, ok=False)
                try:
                    taps, before, after = design(text, rate, ratio)
                except ValueError:
                    self.assertEqual((done.returncode, done.stdout), (1, b""))
                    continue
                self.assertEqual(done.returncode, 0, done.stderr)
                answer = json.loads(done.stdout)
                self.assertEqual((answer["delay"], answer["span"]), (before, before + after))
                folded = np.bincount(np.arange(len(taps)) % (rate * ratio), taps, rate * ratio)  # one can be longer than a second
                level = abs(np.fft.rfft(folded))[::50][:len(answer["db"])]
                np.testing.assert_allclose(10 ** (np.array(answer["db"]) / 20), level / level[0], rtol=6e-5, atol=2e-10)
                taken += 1
        self.assertTrue(40 < taken < 160, taken)

    def test_what_is_no_file_is_not_waited_for(self):
        data = self.noise(0.02)
        plain = self.engine("--ratio", 16, "--taps", 1048576, data=data).stdout
        os.mkfifo(self.tmp / "pipe.txt")
        (self.tmp / "folder.txt").mkdir()
        locked = self.tmp / "locked.txt"
        locked.write_text("fir 1\n")
        locked.chmod(0)
        for name in ("pipe", "folder", "nowhere", *(["locked"] if os.geteuid() else [])):
            with self.subTest(name):
                self.assertTrue(self.engine("--ratio", 16, "--taps", 1048576, *self.option(name), data=data).stdout == plain)
                self.assertEqual((self.report()["window"], self.report()["style_error"]), ("q20", f"{name}.txt: the file cannot be read"))

    def test_the_same_numbers_in_another_dress(self):
        taps, by = self.taps, self.taps.sum() / 16
        want = self.impulse("--ratio", 4, *self.mild)
        head, n = f"taps 16 {len(taps)} {by:.17g} 24\n", len(taps)
        for case, text in (("windows", ("\ufefffir 1\n" + head + rows(taps)).replace("\n", "\r\n")),
                           ("in one line", "fir 1\n" + head + rows(taps, n)),
                           ("indented", "\n \t fir\t1 \n\t" + head.replace(" ", " \t ") + "  " + rows(taps, 1).replace("\n", " \n# 5\n\n  ") + "\nshort\tX\n"),
                           ("a name in between", "fir 1\n" + head + rows(taps, 100).replace("\n", "\nname X\n", 1).replace("\n", "\norder 5\n", 1) + "\nshort X Y"),
                           ("halves", f"fir 1\nstage 16 {n} {by:.17g}\n" + rows(taps[n // 2:])),
                           ("another scale", f"fir 1\ntaps 16 {n} {by * 1e6:.17g} 024\n" + " ".join(f"{v * 1e6:+.16e}" for v in taps) + "\norder 5")):
            with self.subTest(case):
                (self.tmp / "other.txt").write_bytes(text.encode())
                self.assertLess(np.abs(self.impulse("--ratio", 4, *self.option("other")) - want).max(), 2e-9)
                self.assertNotIn("style_error", self.report())

    def test_the_cache_follows_the_numbers(self):
        data = self.noise(0.1)
        with tempfile.TemporaryDirectory() as tmp:
            def render(name, hit, *more):
                out = self.engine("--ratio", 4, "--cache-dir", tmp, *self.option(name), *more, data=data).stdout
                self.assertIs(self.report()["cache_hit"], hit)
                return out, set(Path(tmp).glob("hsinc_v6_w9_*.bin"))

            first, (entry,) = render("mild", False)
            self.assertRegex(entry.name, r"_B\d+_s[0-9a-f]{32}\.bin$")
            path = self.tmp / "mild.txt"
            text = path.read_text()
            (self.tmp / "twin.txt").write_text("# another remark\n" + text.replace("name mild", "name Twin\nshort M"))
            for name in ("mild", "twin"):  # the lines for people do not matter
                self.assertTrue(render(name, True)[0] == first)
            path.write_text(text.replace(" 24\n", " 23\n"))
            moved, both = render("mild", False)
            path.write_text(text.replace(f"\n{self.taps[7 * 56]:.17g} ", "\n0.96 "))  # half a sample behind the centre
            changed, three = render("mild", False)
            self.assertEqual((len({first, moved, changed}), len(both), len(three)), (3, 2, 3))
            other, = three - both
            other.write_bytes(entry.read_bytes())  # as if two files had the same name in the cache
            self.assertTrue(render("mild", False)[0] == changed)
            self.assertTrue(render("mild", True)[0] == changed)
            _, more = render("mild", False, "--voicing", "wta-warm")
            self.assertEqual(len(more), 4)


class JoinTest(StyleTest):
    joined = test_engine_joins.JoinTest.joined
    converted_as = staticmethod(test_engine_joins.JoinTest.converted_as)

    def test_two_halves_equal_the_whole(self):
        high = self.style("high", "edge 18000 30000\nat-1x 88200\nphase 60")
        for rate, ratio, *chain in ((44100, 4, *self.mild), (48000, 16, *self.skew), (96000, 1, *high), (44100, 16, *self.gauss, "--brir", "studio_nearfield,1,1,30")):
            with self.subTest(rate=rate, ratio=ratio, chain=chain):
                whole, a, b = self.joined(("--ratio", ratio, *chain), rate)
                self.assertEqual((len(a), len(a) + len(b)), (66297 * ratio - rate * ratio // 50, len(whole)))
                limit = 1e-4 if "--brir" in chain else 1.01 / FULL
                self.assertLessEqual(np.abs(np.vstack([a, b]) - whole).max(), limit)

    def test_the_previous_track_keeps_its_own_filter(self):
        """After a change of the settings, or into another rate: its end as its own conversion would have gone on."""
        its_data, silence = self.noise(1.0, level=0.2), bytes(8 * 44100)
        before = self.tmp / "before.pcm"
        before.write_bytes(its_data)
        n = 4 * 44100
        for its, own in ((self.mild, self.skew), (self.skew, ("--window", "wta", "--taps", 65536)), (("--window", "wta", "--taps", 65536), self.mild)):
            with self.subTest(its=its[1], own=own[1]):
                want = self.frames("--ratio", 4, *its, data=its_data + silence)[n - 3528:n + 8820] / FULL
                got = self.frames("--ratio", 4, *own, "--lead-in", before, *self.converted_as("--ratio", 4, *its), data=silence)[:12348] / FULL
                self.assertGreater(np.abs(want).max(), 0.01)
                self.assertLess(np.abs(got - want).max(), 1e-6)
                self.assertEqual(self.report()["window"], own[1] if own[1] != "wta" else "p20")
        (self.tmp / "gone.txt").write_text("fir 1\n")
        want = self.frames("--ratio", 4, *self.mild, "--lead-in", before, *self.converted_as("--ratio", 4, "--taps", 65536), data=silence)
        got = self.frames("--ratio", 4, *self.mild, "--lead-in", before, *self.converted_as("--ratio", 4, "--taps", 65536, *self.option("gone")), data=silence)
        np.testing.assert_array_equal(got, want)
        self.assertNotIn("style_error", self.report())  # that was the other track

    def test_a_file_that_changes_does_not_change_the_track(self):
        data = self.noise(2.0, level=0.2)
        before = self.tmp / "before.pcm"
        before.write_bytes(self.noise(0.5, level=0.3))
        chain = ("--ratio", 8, "--block", 256, *self.mild, "--lead-in", before, *self.converted_as("--ratio", 4, *self.skew))
        want = self.engine(*chain, data=data).stdout
        with subprocess.Popen([test_engine.ENGINE, "--in-rate", "44100", "--out-bits", "32", "--threads", "4", "--cache-dir", "", "--telemetry", "", *map(str, chain)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as engine:
            engine.stdin.write(data[:8 * 4000])  # less than a pipe holds
            got = engine.stdout.read(8)
            for name in ("mild", "skew"):
                (self.tmp / f"{name}.txt").write_text("fir 1\nedge 2000 4000\n")
            got += engine.communicate(data[8 * 4000:], timeout=60)[0]
        self.assertEqual(engine.returncode, 0)
        self.assertTrue(got == want)


if __name__ == "__main__":
    unittest.main()
