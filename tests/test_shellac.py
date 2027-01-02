#!/usr/bin/env python3
"""Measurements at the output of the 78 rpm player, including recording and playback."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest

from tests import test_engine
from tests.test_engine import FULL, np
from tests.test_headphones import headphone_option

ACOUSTIC, ORTHO, RADIO = MODELS = ("acoustic_1910", "orthophonic_1926", "radiogram_1938")
NEEDLES = ("soft", "medium", "loud")
MATCH = ("--loudness-match", "1,0,na,-18,na,off")
FS = 44100


def machine(model=ORTHO, needle="medium", level=0, noise=0, crackle=0, wow=0):
    return "--shellac", f"{model},{needle},{level},{noise},{crackle},{wow}"


def db(x):
    return 20 * np.log10(np.maximum(np.abs(x), 1e-12))


def tone(hz, level, seconds=1.25, rate=FS):
    return 10 ** (level / 20) * np.sin(2 * np.pi * hz * np.arange(int(seconds * rate)) / rate)


class ShellacTest(test_engine.EngineTest):
    def play(self, x, *options, rate=FS, ratio=1, seed=91, **knobs):
        if x.ndim == 1:
            x = np.column_stack((x, x))
        fixed = () if seed is None else ("--turntable-seed", seed)
        return self.frames("--ratio", ratio, "--taps", 26368, *machine(**knobs), *fixed, *options,
                           rate=rate, data=self.pcm(x)) / FULL

    def told(self):
        return json.loads((self.tmp / "telemetry.json").read_text())

    def test_controls(self):
        self.engine("--ratio", 1)
        self.assertFalse(self.told()["shellac_active"])
        self.assertEqual(self.told()["shellac_model"], "off")
        for model in MODELS:
            for level, v in ((-6, 0), (6, 2)):
                self.play(np.ones(8), model=model, level=level, noise=v, crackle=v, wow=v)
                self.assertTrue(self.told()["shellac_active"])
                self.assertEqual(self.told()["shellac_model"], model)
        for arg in ("", ",medium,0,1,1,1", "old,medium,0,1,1,1", f"{ORTHO},hard,0,1,1,1",
                    *(f"{ORTHO},medium,{s}" for s in ("0,1,1", "0,1,1,1,", "0,1,1,1,0", "6.01,1,1,1",
                      "-6.01,1,1,1", "0,1,2.01,1", "0,-0.1,1,1", "0,1,1,3", "0,nan,1,1", "inf,1,1,1", "0,1,,0"))):
            with self.subTest(arg):
                self.assertEqual(self.engine("--ratio", 1, "--shellac", arg, ok=False).returncode, 2)
        for conflict in (machine(), ("--r2r-dac", "tda1541a,nos,0,0,0"), ("--tape", "0,0,0,0"), ("--turntable", "lp12_mc,0,0,0,0")):
            with self.subTest(conflict):
                done = self.engine("--ratio", 1, *conflict, *machine(), ok=False)
                self.assertEqual(done.returncode, 2)
                self.assertIn(b"--shellac", done.stderr)

    def test_one_groove_including_the_dither(self):
        for hz in (180, 997, 2980):
            x = tone(hz, -35, 0.4)
            same, opposite, left, right = [self.play(pair)[FS // 5:, 0].std()
                                           for pair in (x, np.c_[x, -x], np.c_[x, x*0], np.c_[x*0, x])]
            self.assertGreater(same, 1e-5)
            np.testing.assert_allclose(db(np.array((opposite, left, right)) / same), [0, -3.01, -3.01], atol=0.15)
        for bits, ratio in ((24, 1), (24, 4), (24, 16), (32, 2)):
            with self.subTest(bits=bits, ratio=ratio):
                raw = self.engine("--ratio", ratio, "--taps", 26368, "--out-bits", bits, *machine(noise=1, crackle=1, wow=1),
                                  data=self.noise(0.16)).stdout
                channels = np.frombuffer(raw, np.uint8).reshape(-1, 2, bits // 8)
                np.testing.assert_array_equal(channels[:, 0], channels[:, 1])

    def test_rate_extremes_short_tracks_and_bad_input(self):
        for rate, ratio in ((8000, 1), (8000, 16), (32000, 8), (44100, 16), (192000, 2), (705600, 1), (768000, 1)):
            with self.subTest(rate=rate, ratio=ratio):
                x = np.array([[np.nan, -np.inf], [0, 0], [np.inf, 1]], "<f4")
                out = self.frames("--ratio", ratio, "--taps", 26368, "--in-f32", *machine(RADIO, "loud", 6, 2, 2, 2),
                                  data=x.tobytes(), rate=rate)
                self.assertEqual(out.shape, (3 * ratio, 2))
                self.assertEqual(self.told()["nonfinite_recoveries"], 3)
                x = np.sign(tone(710, 0, 0.16, rate))
                y = self.play(x, ratio=ratio, rate=rate, model=RADIO, needle="loud", level=6, noise=2, crackle=2, wow=2)
                self.assertEqual(len(y), len(x) * ratio)
                self.assertLess(np.abs(y).max(), 1)
                self.assertEqual(self.told()["nonfinite_recoveries"], 0)

    def test_delay_and_reference_level(self):
        for rate, ratio in ((8000, 1), (44100, 4), (96000, 1), (44100, 16), (768000, 1)):
            with self.subTest(rate=rate, ratio=ratio):
                x = tone(741, -23, 0.15, rate)
                y = self.play(x, rate=rate, ratio=ratio, wow=1)
                t = self.told()
                self.assertGreater(t["shellac_delay_frames"], 0)
                self.assertEqual(t["shellac_delay_frames"], t["analog_delay_frames"])
                self.assertAlmostEqual(t["coloration_peak_db"], t["shellac_peak_db"], delta=0.001)
                raw = self.play(x, "--no-trim-delay", rate=rate, ratio=ratio, wow=1)
                start = t["total_delay_frames"]
                np.testing.assert_array_equal(y, raw[start:start+len(y)])
        for model in MODELS:
            x = tone(611, -9, 0.23)
            a, b = [self.play(x, "--headroom", v, model=model, noise=1, crackle=1) * 10**(-v/20) for v in (-18, -30)]
            np.testing.assert_allclose(a, b, atol=2e-8)

    def test_one_roll_per_track_and_identical_with_a_seed(self):
        for rate, ratio in ((11025, 1), (44100, 1), (44100, 4), (192000, 1)):
            data = self.noise(0.42, rate)
            def run(threads, block, *seed):
                return self.engine("--ratio", ratio, "--taps", 26368, *machine(ACOUSTIC, noise=1, crackle=1, wow=1),
                                   "--block", block, "--threads", threads, *seed, data=data, rate=rate).stdout
            with self.subTest(rate=rate, ratio=ratio):
                fixed = "--turntable-seed", 7
                self.assertTrue(run(1, 16384, *fixed) == run(3, 256, *fixed) == run(2, 64, *fixed))
                self.assertTrue(run(1, 4096) != run(1, 4096))

    def test_amplifiers_room_and_automatic_gain(self):
        chain = ("--neve-1073", "0.45,1", "--pultec", "60,4,2,8000,3,5,10000,0",
                 "--tube-300b", "0.5,1", "--pass-h2", "1,neg", "--otl-hd820", "43,50",
                 "--headphone", headphone_option("hd820", "harman"), *MATCH)
        for more in (("--brir", "studio_nearfield,1,1,30"), ("--crossfeed", "low")):
            with self.subTest(more):
                y = self.play(tone(597, -20, 0.24), *chain, *more, noise=1, crackle=1, wow=1)
                self.assertGreater(y.std(), 1e-3)
                t = self.told()
                self.assertTrue(t["loudness_match_active"])
                self.assertEqual(t["nonfinite_recoveries"], 0)
                self.assertEqual(t["clipped_samples"], 0)
                self.assertEqual(t["shellac_makeup_db"], t["shellac_peak_db"])

    def test_auto_gain_sends_the_same_groove_to_both_speakers(self):
        # The same K-weighted pink reference as the meter, periodic to omit room transients.
        rate = 48000
        f = np.arange(rate // 2 + 1)
        angle = np.random.default_rng(201).uniform(-np.pi, np.pi, len(f))
        pink = np.fft.irfft(np.exp(1j*angle) * ((f >= 20) & (f <= 20000)) / np.sqrt(np.maximum(f, 1)))
        x = np.tile(pink * (0.015 / pink.std()), 3)
        reference = self.loudness(np.column_stack((x, x)))
        for model, path in ((RADIO, ("--crossfeed", "meier-strong")),
                            (RADIO, ("--crossfeed", "high")),
                            (ACOUSTIC, ("--brir", "reference_room,1,1,30", "--brir-head", "ku100"))):
            with self.subTest(model=model, path=path):
                y = self.play(x, *MATCH, *path, model=model, rate=rate)
                self.assertAlmostEqual(self.loudness(y[rate:2*rate]) + 4.5, reference, delta=0.08)

    def test_surface_noise_enters_and_leaves_without_a_step(self):
        for model in MODELS:
            for ratio in (1, 4):
                with self.subTest(model=model, ratio=ratio):
                    y = self.play(np.zeros(3 * 4096 + 1), model=model, ratio=ratio, noise=1, crackle=1, wow=1)
                    self.assertGreater(y.std(), 0.001)
                    self.assertLess(np.max(np.abs(y[[0, -1]])), 1e-4)

    def test_pcm_join_does_not_mute_the_surface_between_tracks(self):
        x = np.zeros(2 * FS + 91)
        edge = self.tmp / "silence.pcm"
        edge.write_bytes(self.pcm(np.c_[x, x]))
        room = ("--brir", "reference_room,1,1,30", "--brir-head", "ku100")
        for path in ((), room, ("--crossfeed", "high"), (*room, "--otl-hd820", "43,50", "--tube-300b", "0.35,1")):
            with self.subTest(path=path):
                a = self.play(x, *path, "--lead-out", edge, ratio=4, seed=31, noise=1, wow=1)
                b = self.play(x, *path, "--lead-in", edge, ratio=4, seed=43, noise=1, wow=1)
                width = 4 * FS // 200
                for samples in (a[::-1], b):
                    bed = samples[width:21*width].std()
                    self.assertGreater(samples[:width].std(), 0.35 * bed)
                    self.assertLess(np.abs(samples[0]).max(), 0.02 * bed)

    def test_overlapping_conversions_meet_in_the_same_groove(self):
        edge = 3528
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        for model, room in ((ACOUSTIC, ()), (ORTHO, ("--brir", "studio_nearfield,1,1,30")), (RADIO, ())):
            for volume in (0, 1):
                with self.subTest(model=model, volume=volume):
                    x = volume * tone(731, -15, 3.1)
                    a, b = x[:2 * FS + 11], x[2 * FS + 11:]
                    before.write_bytes(self.pcm(np.c_[a, a]))
                    after.write_bytes(self.pcm(np.c_[b, b]))
                    def each(y, seed, *join):
                        return self.play(y, *room, *join, "--edge-frames", edge, model=model,
                                         seed=seed, noise=1, crackle=1, wow=1, ratio=4)
                    first = each(a, 57, "--lead-out", after)
                    second = each(b, 58, "--lead-in", before)
                    self.assertEqual(len(first) + len(second) - 2 * edge, 4 * len(x) + self.told()["brir_tail_frames"])
                    self.assertLess(np.abs(first[-2*edge:] - second[:2*edge]).max(), 2e-6 if volume else 2e-7)
                    if volume == 0:
                        self.assertGreater(first[4*FS:5*FS].std(), 1e-4)
                        self.assertLess(np.abs(first[-2*edge:]).max(), 2e-7)

    def spectrum(self, model, needle, rate=FS):
        # The four-point derivative cancels the second and third harmonics without having to
        # measure the stopband of the machine at the quantisation floor of the file.
        x = np.zeros(rate)
        x[rate // 10] = 0.085
        a, b, c, d = (self.play(u, "--headroom", 0, rate=rate, model=model, needle=needle)[:, 0] for u in (x, -x, 2*x, -2*x))
        h = np.fft.rfft(8*(a - b) - (c - d))
        return np.maximum(-80, db(h / h[1000]))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js for the panel preview")
    def test_panel_curves_match_the_engine(self):
        js = "\n".join((Path(__file__).resolve().parents[1] / "web/dsp_app/static" / name).read_text() for name in ("i18n.js", "shellac.js"))
        hz = np.unique(np.r_[np.geomspace(25, 20000, 180).round(), 1000]).astype(int)
        cases = [(model, needle, rate) for model in MODELS for needle in NEEDLES for rate in (44100, 96000)]
        code = f"""
        const at = {hz.tolist()};
        if (shellacPrepare(44100, {{enabled:false}})(50)) throw Error();
        process.stdout.write(JSON.stringify({json.dumps(cases)}.map(([model,needle,rate]) =>
            at.map(shellacPrepare(rate, {{enabled:true, model, needle}})))));
        """
        drawn = json.loads(subprocess.check_output(["node", "-e", js + code], timeout=20))
        for case, want in zip(cases, drawn, strict=True):
            with self.subTest(case):
                got = self.spectrum(*case)[hz]
                self.assertEqual(want[list(hz).index(1000)], 0)
                np.testing.assert_allclose(got, want, atol=0.08)

    def test_aliases(self):
        # After a whole second, the earpiece, cabinet and level control have settled. Mask all
        # genuine harmonics but none of the frequencies where those above Nyquist fold back.
        for model, rate, hz in ((ACOUSTIC, FS, 1949), (ORTHO, FS, 3457), (ORTHO, 48000, 3989),
                                (RADIO, 32000, 5671), (RADIO, FS, 7349), (RADIO, FS, 7951), (RADIO, 96000, 6967)):
            for level in (0, 6):
                with self.subTest(model=model, rate=rate, hz=hz, level=level):
                    y = self.play(tone(hz, -1, 2, rate), "--headroom", -24, rate=rate, level=level, model=model)[:, 0]
                    p = np.abs(np.fft.rfft(y[-rate:] * np.hanning(rate)))
                    fund = p[hz]
                    for i in range(0, len(p), hz):
                        p[max(i - 12, 0):i + 13] = 0
                    self.assertLess(db(p.max() / fund), -70, f"at {p.argmax()} Hz")

    @staticmethod
    def loudness(x):
        # BS.1770-4 tables 1 and 2, stationary two-channel signals at 48 kHz (no gating needed).
        z = np.exp(-2j * np.pi * np.fft.rfftfreq(len(x)))
        h = (1.53512485958697 - 2.69169618940638*z + 1.19839281085285*z*z) / (1 - 1.69065929318241*z + 0.73248077421585*z*z)
        h *= (1-z)**2 / (1 - 1.99004745483398*z + 0.99007225036621*z*z)
        spectrum = np.fft.rfft(x, axis=0) * h[:, None] / len(x)
        return -0.691 + 10 * np.log10(2 * np.sum(np.abs(spectrum)**2))

    def test_loudness_of_quiet_and_hot_masters(self):
        rate = 48000
        f = np.fft.rfftfreq(3 * rate, 1 / rate)[:, None]
        rng = np.random.default_rng(8177)
        raw = np.fft.rfft(rng.standard_normal((3 * rate, 2)), axis=0)
        raw *= ((f >= 20) & (f <= 20000)) / np.sqrt(np.maximum(f, 1))
        pink = np.fft.irfft(raw, axis=0)
        pink[:, 1] = 0.8 * pink[:, 0] + 0.6 * pink[:, 1]
        for model in MODELS:
            for loudness, more in ((-23, ()), (-14, ()), (-8, ()), (-14, MATCH)):
                with self.subTest(model=model, loudness=loudness, options=more):
                    x = np.clip(pink * 10**((loudness - self.loudness(pink))/20), -0.999, 0.999)
                    y = self.play(x, *more, model=model, rate=rate, noise=1, crackle=1, wow=1)
                    self.assertAlmostEqual(self.loudness(y) + 4.5, self.loudness(x), delta=1)

    def test_turn_and_drift(self):
        # Instantaneous pitch of a steady 1.7 kHz tone over five milliseconds. Keep only
        # its sidebands so the harmonics do not enter the estimate.
        hz = 1700
        x = tone(hz, -19, 12)
        def speed(model, amount):
            y = self.play(x, model=model, wow=amount)[:, 0]
            fade = np.sin(np.linspace(0, np.pi / 2, FS // 100))**2
            y[:len(fade)] *= fade
            y[-len(fade):] *= fade[::-1]
            bins = np.fft.fft(y)
            bins[:12*(hz-500)] = bins[12*(hz+500):] = 0
            phase = np.unwrap(np.angle(np.fft.ifft(bins))) - np.arange(len(y)) * (2*np.pi*hz / FS)
            return (phase[220:] - phase[:-220]) * (100 * FS / (220*2*np.pi*hz))
        for model in MODELS:
            with self.subTest(model):
                steady = speed(model, 0)[FS:-FS]
                self.assertLess(np.abs(steady).max(), 0.001)
                pitch = speed(model, 1)
                self.assertLess(np.abs(pitch[FS//20:FS//14]).max(), 0.005)
                mid = pitch[FS:11*FS]
                line = np.abs(np.fft.rfft(mid)) * 2 / len(mid)
                self.assertEqual(np.argmax(line), 13)  # 78.26 rpm
                self.assertGreater(np.linalg.norm(line[1:9]), 0.005)
                self.assertGreater(np.linalg.norm(line[60:300]), 0.002)
                double = speed(model, 2)[FS:11*FS]
                self.assertAlmostEqual(double.std() / mid.std(), 2, delta=0.03)

    def test_silence_is_still_a_record(self):
        n = int(FS * 4.2)
        empty = np.zeros(n)
        for model in MODELS:
            with self.subTest(model):
                self.assertFalse(self.play(empty, model=model).any())
                y = self.play(empty, noise=1, model=model)[:, 0]
                self.assertGreater(y[:FS//10].std(), 0.3*y.std())
                self.assertGreater(y[-FS//10:].std(), 0.3*y.std())
                quieter = self.play(empty, noise=1, model=model, level=6)[:, 0]
                self.assertAlmostEqual(db(quieter.std()/y.std()), -6, delta=0.02)
                # Adjacent turns are neither unrelated nor a sample loop.
                turn = round(FS * 60 / 78.26)
                self.assertTrue(0.035 < np.corrcoef(y[:-turn], y[turn:])[0, 1] < 0.65)
                self.assertLess(abs(np.corrcoef(y[:-FS], y[FS:])[0, 1]), 0.05)

    def test_horn_and_cabinet_against_reference_points(self):
        # Constant-pressure recording plus constant-velocity playback. Moyer fig.4 A/C,
        # Vollmer & Bolles (2024, Zenodo 10493795, CC BY 4.0) close #11 and external horns,
        # Woodward & Halter fig.12 + Olney fig.4 + Chinn & Eisenberg fig.1 for the cabinet.
        hz = [200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000]
        for model, target in (
            (ORTHO, [-6.5, -6.3, -6.5, -7.2, -6.6, -5.9, -0.9, 0, -0.1, 2.4, -0.6, -0.7, 0.1, -3.4]),
            (RADIO, [4.2, 3.1, 6.3, 6.4, 3.0, 4.3, 1.5, 0, -2.1, -2.2, -3.9, -3.9, -3.2, 1.9]),
        ):
            with self.subTest(model):
                h = self.spectrum(model, "medium")
                np.testing.assert_allclose(h[hz], target, atol=0.8)
                self.assertLess(h[6000], -12)
        # With the acoustic recorder, compare the envelope in third-octave bands and
        # independently check the recorded resonances (Brock-Nannestad 1983 fig.4).
        h = self.spectrum(ACOUSTIC, "medium")
        smoothed = [h[round(f/2**(1/6)):round(f*2**(1/6))].mean() for f in hz]
        np.testing.assert_allclose(smoothed, [-37, -30, -16, -11.7, -8.9, -7.6, -2.4, 0, 0.3, -4.4, -6.1, -9.7, -19.7, -38], atol=4)
        self.assertGreater(h[519] - h[614], 8)
        self.assertGreater(h[912] - h[817], 6)
        self.assertGreater(h[1091] - h[1204], 4)
        self.assertLess(h[2343], h[2470] - 2)

    def test_needles_and_harmonics(self):
        # EMG Xb, soft to loud steel (emgmark7 fig.4). Gain at 1 kHz removed.
        for model in MODELS:
            with self.subTest(model):
                soft, loud = (self.spectrum(model, n) for n in ("soft", "loud"))
                np.testing.assert_allclose((loud-soft)[[250, 1000, 2000, 3000, 4000, 5000]], [0, 0, 4, 7.5, 10, 10], atol=1)
                def harmonics(level, drive):
                    y = self.play(tone(1000, level), "--headroom", -24, model=model, level=drive)[-FS:, 0]
                    lines = np.abs(np.fft.rfft(y * np.hanning(FS)))[1000:9000:1000]
                    return 100 * np.linalg.norm(lines[1:]) / lines[0], db(lines[0])
                # A quiet groove is substantially linear. The geometric term and the
                # diaphragm/pentode grow with the cut, without gaining 12 dB in loudness.
                small, full = (harmonics(l, 0)[0] for l in (-40, 0))
                self.assertLess(small, 0.08)
                self.assertTrue(1 < full < (6.3 if model == ACOUSTIC else 4.0))
                (low, a), (high, b) = (harmonics(-6, v) for v in (-6, 6))
                self.assertGreater(high, 2.8*low)
                self.assertLess(abs(a-b), 1.5)

    def test_noise_after_the_pickup_and_horn(self):
        # Velocity spectrum from Moir fig.7.7 / Scroggie figs.1-2, plus the machines above.
        # Compare the PSD (not energy per octave) with the level around 1 kHz. The three
        # reference beds are 27/30/37 dB down in the groove, before replay and K matching.
        for model, rms, target in ((ACOUSTIC, -41, [-18, -11, 0, -1, -17]),
                                   (ORTHO, -48, [-2, -5, 0, -2, -7]),
                                   (RADIO, -51, [12, 5, 0, -6, -3])):
            with self.subTest(model):
                y = self.play(np.zeros(6*FS), model=model, noise=1)[:, 0]
                self.assertAlmostEqual(db(y.std()) + 4.5, rms, delta=1.2)
                power = np.abs(np.fft.rfft(y.reshape(-1, FS), axis=1))**2
                bands = 10*np.log10([power[:, int(0.87*f):round(1.14*f)].mean() for f in (250, 500, 1000, 2000, 4000)])
                np.testing.assert_allclose(bands - bands[2], target, atol=2.4)

    def test_crackle_and_scratches(self):
        # 90 excerpts of the Gramophone Record Noise Dataset (Moliner & Välimäki 2022):
        # the population above 16 times the noise floor is around 11/s before playback.
        # A single strike can ring for several ms at the output of the machine.
        turn = round(FS * 60 / 78.26)
        for model in MODELS:
            with self.subTest(model):
                x = self.play(np.zeros(12*FS), model=model, crackle=1)[:, 0]
                peaks = np.flatnonzero(np.abs(x) > 8*x.std())
                rate = np.count_nonzero(np.diff(peaks, prepend=-FS) > 0.006*FS) / 12
                self.assertTrue(6 < rate < 21, rate)
                self.assertGreater(db(np.max(np.abs(x)) / x.std()), 24)
                def correlation(offset):
                    return np.corrcoef(x[offset:], x[:-offset])[0, 1]
                self.assertTrue(0.018 < correlation(turn) < 0.35)
                self.assertLess(abs(correlation(turn + FS//25)), 0.025)
        # The same scratch passes for several turns. A fixed seed makes its position reproducible.
        y = self.play(np.zeros(21*FS), crackle=1)[:, 0]
        repeated = np.abs(y)
        for k in range(1, 4):
            lag = round(k * FS * 60 / 78.26)
            repeated = np.minimum(repeated[:len(y)-lag], np.maximum.reduce(
                [np.roll(np.abs(y), i)[lag:] for i in (-1, 0, 1)]))
        self.assertGreater(repeated.max(), 6*y.std())


if __name__ == "__main__":
    unittest.main()
