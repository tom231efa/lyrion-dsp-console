#!/usr/bin/env python3
"""How the compiled engine joins tracks that are converted by a process each. Needs numpy and the binary (HYPER_SINC, else
the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_joins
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


class JoinTest(test_engine.EngineTest):
    """An album played straight through: two tracks cut from one recording must add up to the recording. The last 20 ms of
    a track that runs into the next one are put out by the conversion of that one."""

    def joined(self, chain, rate=44100, cut=66297, seconds=3.0):
        data, frame = self.noise(seconds, rate, 0.1), 8
        first, second = data[:cut * frame], data[cut * frame:]
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        before.write_bytes(first[-3 * rate * frame:])
        after.write_bytes(second[:rate * frame])
        whole = self.frames(*chain, data=data, rate=rate) / FULL
        a = self.frames(*chain, "--lead-out", after, data=first, rate=rate) / FULL
        b = self.frames(*chain, "--lead-in", before, data=second, rate=rate) / FULL
        return whole, a, b

    def silence(self, frames):
        path = self.tmp / "silence.pcm"
        path.write_bytes(bytes(8 * frames))
        return path

    @staticmethod
    def converted_as(*options):
        """What tells the engine that the previous track had another conversion."""
        return "--lead-in-as", "\x1f".join(map(str, options))

    def test_two_halves_equal_the_whole(self):
        room = ("--brir", "studio_nearfield,1,1,30")
        for rate, ratio, chain in (
            (44100, 4, ("--taps", 1048576)), (44100, 4, ("--taps", 1048576, "--window", "apodizing")),
            (44100, 16, ("--taps", 1048576, *room)), (96000, 1, room), (44100, 4, ("--window", "nos")),
        ):
            with self.subTest(rate=rate, ratio=ratio, chain=chain):
                whole, a, b = self.joined(("--ratio", ratio, *chain), rate)
                self.assertEqual(len(a), 66297 * ratio - rate * ratio // 50)
                self.assertEqual(len(a) + len(b), len(whole))
                error = np.vstack([a, b]) - whole
                self.assertLess(20 * np.log10(np.abs(error).max() / np.sqrt(np.mean(whole**2)) + 1e-20), -65)

    def test_short_interpolators_join_between_blocks(self):
        for window in ("fluency", "apodizing"):
            for rate, ratio in ((44100, 4), (48000, 1)):
                with self.subTest(window=window, rate=rate):
                    whole, a, b = self.joined(("--ratio", ratio, "--window", window), rate, cut=rate * 3 // 2 + 147)
                    self.assertEqual(len(a), (rate * 3 // 2 + 147 - rate // 50) * ratio)
                    error = (np.vstack([a, b]) - whole) * FULL
                    self.assertLessEqual(np.max(np.abs(error)), 1 if window == "apodizing" else 0)

    def test_very_short_track_between_two_others(self):
        chain, data = ("--ratio", 4, "--taps", 1048576), self.noise(3.0, level=0.1)
        lo, hi = 60000 * 8, 60300 * 8
        before, after = self.tmp / "b.pcm", self.tmp / "a.pcm"
        before.write_bytes(data[:lo])
        after.write_bytes(data[hi:])
        middle = self.frames(*chain, "--lead-in", before, "--lead-out", after, data=data[lo:hi]) / FULL
        whole = self.frames(*chain, data=data) / FULL
        self.assertEqual(len(middle), 3528 + 1200)  # too short to leave anything to the next one
        self.assertLess(np.abs(middle - whole[240000 - 3528:241200]).max(), 1e-5)

    def test_tracks_of_a_few_milliseconds_lose_nothing(self):
        lengths = (44100, 588, 300, 1, 882, 883, 2000, 44100)
        data = self.noise(sum(lengths) / 44100, level=0.1)
        ends = np.cumsum((0, *lengths)) * 8
        tracks, got = [data[a:b] for a, b in zip(ends, ends[1:])], []
        chain, before, after = ("--ratio", 2, "--window", "nos"), self.tmp / "before.pcm", self.tmp / "after.pcm"
        for i, track in enumerate(tracks):
            options = []
            if i > 0:
                before.write_bytes(tracks[i - 1])
                options += ["--lead-in", before, *(["--lead-in-short"] if lengths[i - 1] <= 882 else [])]
            if i + 1 < len(tracks):
                after.write_bytes(tracks[i + 1])
                options += ["--lead-out", after]
            got.append(self.frames(*chain, *options, data=track))
            self.assertGreater(len(got[-1]), 0)
        self.assertTrue(np.array_equal(np.vstack(got), self.frames(*chain, data=data)))

    def test_the_end_of_a_track_does_not_depend_on_what_follows(self):
        """The queue may change once the end has been sent to the player. What is put in still follows without a click."""
        data = self.noise(3.0, level=0.1)
        first, second, other = data[:66297 * 8], data[66297 * 8:], self.noise(1.0, level=0.9)
        before, announced = self.tmp / "before.pcm", self.tmp / "announced.pcm"
        before.write_bytes(first[:-4410 * 8] + bytes(4410 * 8))  # a silent end
        announced.write_bytes(other)
        for chain in (("--ratio", 4, "--taps", 1048576), ("--ratio", 1), ("--ratio", 2, "--window", "nos")):
            with self.subTest(chain=chain):
                end = 66297 * chain[1] - 882 * chain[1]
                want = self.frames(*chain, data=before.read_bytes() + second) / FULL
                a = self.frames(*chain, "--lead-out", announced, data=before.read_bytes()) / FULL
                b = self.frames(*chain, "--lead-in", before, data=second) / FULL
                self.assertEqual((len(a), len(a) + len(b)), (end, len(want)))
                self.assertLess(np.abs(np.vstack([a, b]) - want).max(), 0.008)  # white noise, so at the very edge of the band

    def test_missing_neighbour_changes_nothing(self):
        """An empty --lead-out is how the pipeline says that nothing follows after all: the room decays as usual."""
        data, empty = self.noise(0.5), self.tmp / "empty.pcm"
        empty.write_bytes(b"")
        for room in ((), ("--brir", "studio_nearfield,1,1,30")):
            chain = ("--ratio", 4, "--taps", 1048576, *room)
            plain = self.frames(*chain, data=data)
            for path in (empty, self.tmp / "nowhere.pcm"):
                with self.subTest(room=room, path=path.name):
                    for option in ("--lead-in", "--lead-out"):
                        self.assertTrue(np.array_equal(self.frames(*chain, option, path, data=data), plain), option)

    def test_edges_are_put_out_in_a_fixed_length(self):
        """What the DSD converter hears of the neighbours: their own sound, or silence when they turn out to be missing."""
        frame, cut, edge, last = 8, 66297, 8190, 3528
        data = self.noise(3.0, level=0.1)
        first, second = data[:cut * frame], data[cut * frame:]
        before, after, empty = self.tmp / "before.pcm", self.tmp / "after.pcm", self.tmp / "empty.pcm"
        before.write_bytes(first)
        after.write_bytes(second[:44100 * frame])
        empty.write_bytes(b"")
        for room in ((), ("--brir", "studio_nearfield,1,1,30")):
            with self.subTest(room=room):
                chain, more = ("--ratio", 4, "--taps", 1048576, *room), ("--edge-frames", edge)
                whole = self.frames(*chain, data=data) / FULL
                a = self.frames(*chain, *more, "--lead-out", after, data=first) / FULL
                b = self.frames(*chain, *more, "--lead-in", before, data=second) / FULL
                at = 4 * cut - last
                self.assertEqual((len(a), len(b)), (at + edge, len(whole) - at + edge))
                self.assertLess(np.abs(a - whole[:at + edge]).max(), 1e-5)
                self.assertLess(np.abs(b - whole[at - edge:]).max(), 1e-4)
                alone = self.frames(*chain, data=second) / FULL
                b = self.frames(*chain, *more, "--lead-in", empty, "--lead-out", empty, data=second) / FULL
                self.assertEqual(len(b), 4 * (len(second) // frame) + 2 * edge)
                self.assertLess(np.abs(b[edge + last:-edge] - alone[:len(b) - 2 * edge - last]).max(), 1e-5)

    def test_long_overlap_keeps_the_previous_track(self):
        rate, edge = 44100, 65536
        before = self.tmp / "long.pcm"
        before.write_bytes(self.noise(3.0, level=0.2))
        data = self.noise(0.25, level=0.2)
        for window in ("wta", "fluency", "apodizing"):
            with self.subTest(window=window):
                chain = ("--ratio", 1, "--window", window)
                whole = self.frames(*chain, data=before.read_bytes() + data)
                got = self.frames(*chain, "--lead-in", before, "--edge-frames", edge, data=data)
                np.testing.assert_array_equal(got, whole[3 * rate - edge - rate // 50:])
        rate, room = 16000, self.tmp / "room.wav"  # where it is longer than what the stages behind a room correction hear
        with wave.open(str(room), "wb") as f:
            f.setparams((1, 2, rate, 0, "NONE", ""))
            f.writeframes(np.r_[16384, np.zeros(4 * rate - 1), 8192].astype("<i2").tobytes())
        before.write_bytes(self.noise(4.5, rate, 0.2))
        whole = self.frames("--ratio", 1, "--conv", room, data=before.read_bytes() + data, rate=rate)
        for its in ((), self.converted_as("--in-rate", rate, "--ratio", 1, "--conv", room)):
            got = self.frames("--ratio", 1, *(() if its else ("--conv", room)), "--lead-in", before, *its, "--edge-frames", edge, data=bytes(len(data)) if its else data, rate=rate)
            at = int(4.5 * rate) - edge - rate // 50
            np.testing.assert_allclose(got[:edge] / FULL, whole[at:at + edge] / FULL, rtol=0, atol=1e-6)

    def test_tape_stays_still_for_the_entire_overlap(self):
        rate, edge = 44100, 8192
        t = np.arange(5 * rate) / rate
        data = self.pcm(0.25 * np.cos(2 * np.pi * t[:, None] * [470, 3456]))
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        before.write_bytes(data[:3 * rate * 8])
        after.write_bytes(data[3 * rate * 8:])
        chain = ("--ratio", 1, "--edge-frames", edge, "--tape", "0.8,0.8,0.17,1,0,15")
        a = self.frames(*chain, "--turntable-seed", 37, "--lead-out", after, data=before.read_bytes())
        b = self.frames(*chain, "--turntable-seed", 38, "--lead-in", before, data=after.read_bytes())
        self.assertLess(np.abs((a[-2 * edge:] - b[:2 * edge]) / FULL).max(), 1e-6)

    def test_level_stays_even_when_a_long_filter_rings_across_the_join(self):
        """Two tracks that are equally loud only after each has got its own gain, in front of a stage that is driven no
        harder than usual."""
        peq = self.tmp / "peq.txt"
        peq.write_text("Preamp: 0 dB\nFilter 1: ON PK Fc 40.4 Hz Gain -12 dB Q 10\n")
        n, at = 44100, np.arange(2 * 44100)
        tone = np.repeat((0.2 * np.sin(2 * np.pi * 40.4 * at / 44100))[:, None], 2, 1)
        first, second, edge = tone[:n], tone[n:], self.tmp / "edge.pcm"
        for mode in ("linear", "minimum"):
            chain = ("--ratio", 1, "--pass-h2", "0.5,neg", "--peq", peq, "--peq-mode", mode)
            whole = self.frames(*chain, data=self.pcm(tone)) / FULL
            for gain in (-12, 12):
                own = 10 ** (-gain / 20)
                for side, data, other, part in (("in", second, first, whole[n - 882:]), ("out", first, second, whole[:n - 882])):
                    with self.subTest(mode=mode, gain=gain, side=side):
                        edge.write_bytes(self.pcm(other * own / max(own, 1)))
                        got = self.frames(*chain, f"--lead-{side}", edge, f"--lead-{side}-gain", gain, data=self.pcm(data / max(own, 1))) / FULL * max(own, 1)
                        level = [np.sqrt(np.mean(x[: len(part) // 2205 * 2205].reshape(-1, 2205, 2) ** 2, axis=(1, 2))) for x in (got, part)]
                        self.assertLess(np.abs(20 * np.log10(level[0] / level[1])).max(), 0.05)

    def test_next_gain_cannot_change_audio_already_sent(self):
        after = self.tmp / "after.pcm"
        after.write_bytes(self.noise(0.2, level=0.1))
        data = self.noise(1.0, level=0.2)
        chain = ("--ratio", 1, "--pass-h2", "5,neg", "--lead-out", after)
        a, b = (self.frames(*chain, "--lead-out-gain", db, data=data) / FULL for db in (0, 12))
        self.assertEqual(len(a), 44100 - 882)
        self.assertLess(np.abs(a[:-128] - b[:-128]).max(), 1e-6)  # leave the short half-band filter out

    def test_raising_the_previous_track_does_not_overdrive_the_chain(self):
        """12 dB louder in front of the converter model, its peaks would reach the limiter in there. Then the decay comes
        out too soft, or the next track starts held down."""
        n = 44100
        for since_peak in (0.94, 0.002):
            t = np.arange(n) / n
            sound = 0.06 * np.sin(2 * np.pi * 440 * t)
            sound[round(n * (1 - since_peak)) - 30:][:30] = 0.4
            before = self.tmp / "before.pcm"
            before.write_bytes(self.pcm(np.stack([sound, sound], 1)))
            chain = ("--ratio", 8, "--taps", 262144, "--r2r-dac", "tda1541a,os,1,0.5,0.5", "--loudness-match", "0,-6,-12,-18,-10,track")
            tone = 0.1 * np.sin(2 * np.pi * 440 * t[:n // 2])
            for name, own, room, raised in (("decay", 0 * tone, ("--brir", "studio_nearfield,1,1,30"), 12), ("start", tone, (), 0)):
                with self.subTest(name, since_peak=since_peak):
                    data = self.pcm(np.stack([own, own], 1))
                    low, high = (self.frames(*chain, *room, "--lead-in", before, "--lead-in-gain", gain, data=data)[7056 + 500:][:19500, 0].astype(float).std() for gain in (0, 12))
                    self.assertAlmostEqual(20 * np.log10(high / low), raised, delta=0.05)

    def test_a_quieter_previous_track_does_not_reach_into_the_next_one(self):
        """What a filter still holds of the previous track must not be raised to the level of the next one."""
        n, rate = 44100, 44100
        t = np.arange(n) / rate
        sound = 0.25 * np.sin(2 * np.pi * 440 * t)
        sound[-441:] = 0.85 * np.sin(2 * np.pi * 3000 * t[-441:]) * np.minimum(1, np.arange(441) / 220)
        own = np.where(t < 0.003, 0, 0.03 * np.sin(2 * np.pi * 440 * t))
        before = self.tmp / "before.pcm"
        before.write_bytes(self.pcm(np.stack([sound, sound], 1)))
        for window in ("wta", "apodizing", "nos"):
            with self.subTest(window=window):
                chain = ("--ratio", 4, "--taps", 262144, "--window", window, "--pass-h2", "0.5,neg", "--loudness-match", "0,11,-29,-18,-10,track")
                data = self.pcm(np.stack([own, own], 1))
                alone, joined = (self.frames(*chain, *more, data=data)[at:at + 8820, 0].astype(float).std() for at, more in ((882, ()), (882 + 3528, ("--lead-in", before, "--lead-in-gain", -17.5))))
                self.assertAlmostEqual(20 * np.log10(joined / alone), 0, delta=0.05)

    def test_speaker_correction_rings_on_at_the_level_of_its_track(self):
        rate, taps = 44100, 8193
        ir = np.zeros((taps, 2), "<i2")
        ir[0], ir[taps // 2 - 1:taps // 2 + 2] = 12000, [[2000], [20000], [2000]]
        path = self.tmp / "speaker.wav"
        with wave.open(str(path), "wb") as f:
            f.setparams((2, 2, rate, 0, "NONE", ""))
            f.writeframes(ir.tobytes())
        t = np.arange(rate) / rate
        sound = self.pcm(np.stack([0.06 * np.sin(2 * np.pi * 440 * t)] * 2, 1))
        before = self.tmp / "before.pcm"
        before.write_bytes(sound)
        silence = bytes(8 * rate)
        for gain in (12, -12):
            for model in ("--pass-h2", "0.5,neg"), ("--r2r-dac", "tda1541a,nos,1,0.5,0.5"):
                with self.subTest(gain=gain, model=model):
                    chain = ("--ratio", 4, "--taps", 262144, "--conv", path, *model)
                    want = self.frames(*chain, data=sound)[4 * rate:][:4 * 4000, 0].astype(float).std()
                    got = self.frames(*chain, "--lead-in", before, "--lead-in-gain", gain, data=silence)[3528:][:4 * 4000, 0].astype(float).std()
                    self.assertAlmostEqual(20 * np.log10(got / want), gain, delta=0.1)

    def test_a_track_that_has_faded_out_leaves_the_next_one_alone(self):
        """The next one is driven as hard as when it is played alone, however long a correction could have rung."""
        rate = 44100
        ir = np.zeros((rate + 1, 2), "<i2")
        t = np.arange(rate)[:, None] / rate
        for name, gain, peaks in (("minimum", 12, (0, 0)), ("linear", 12, (rate // 2, rate // 2)), ("right first", -12, (rate // 2, rate * 2 // 5))):
            ir[:] = 0
            for ch, peak in enumerate(peaks):
                ir[peak:rate, ch] = (30 * np.exp(-6 * t[:rate - peak]) * np.cos(2 * np.pi * 40 * t[:rate - peak]))[:, 0]
                ir[peak, ch] = 20000
            path = self.tmp / "speaker.wav"
            with wave.open(str(path), "wb") as f:
                f.setparams((2, 2, rate, 0, "NONE", ""))
                f.writeframes(ir.tobytes())
            own = 0.4 * np.sin(2 * np.pi * 440 * t)
            before = 0.1 * np.sin(2 * np.pi * 440 * t) * (t < 0.2)
            edge = self.tmp / "before.pcm"
            edge.write_bytes(self.pcm(np.repeat(before, 2, 1)))
            chain = ("--ratio", 4, "--taps", 65536, "--conv", path, "--tape", "0.8,0.8,0.17,1,0,15", "--loudness-match", "0,-12,-6,-18,-10,track")
            data = self.pcm(np.repeat(own, 2, 1))
            alone = self.frames(*chain, data=data) / FULL
            joined = self.frames(*chain, "--lead-in", edge, "--lead-in-gain", gain, data=data)[3528:] / FULL
            for ch, peak in enumerate(peaks):
                for ms in (5, 90):
                    with self.subTest(name, ch=ch, ms=ms):
                        level = [np.sqrt(np.mean(x[4 * peak:][:176 * ms, ch] ** 2)) for x in (alone, joined)]
                        self.assertAlmostEqual(20 * np.log10(level[1] / level[0]), 0, delta=0.1)

    def test_a_previous_track_that_needs_other_deemphasis(self):
        """After a late change of the queue, its end still sounds as in its own conversion."""
        data, silence = self.noise(1.0, level=0.2), bytes(8 * 44100)
        before = self.tmp / "before.pcm"
        before.write_bytes(data)
        chain, n = ("--ratio", 4, "--taps", 262144), 4 * 44100
        for its, own in (("minimum", "off"), ("off", "minimum"), ("linear", "off"), ("off", "linear")):
            with self.subTest(its=its, own=own):
                want = self.frames(*chain, "--deemph", its, data=data + silence)[n - 3528:n + 8820] / FULL
                got = self.frames(*chain, "--deemph", own, "--lead-in", before, *self.converted_as(*chain, "--deemph", its), data=silence)[:12348] / FULL
                self.assertLess(np.abs(got - want).max(), 1e-6)
        tone = 0.3 * np.sin(2 * np.pi * 13700 * np.arange(44100) / 44100)  # still loud at the end, before a track of one frame
        before.write_bytes(self.pcm(np.stack([tone, tone], 1)))
        room = (*chain, "--brir", "studio_nearfield,1,1,30")
        want = self.frames(*room, "--deemph", "minimum", data=before.read_bytes() + bytes(8)) / FULL
        got = self.frames(*room, "--lead-in", before, *self.converted_as(*room, "--deemph", "minimum"), data=bytes(8)) / FULL
        self.assertLess(np.abs(got - want[n - 3528:]).max(), 1e-6)

    def test_the_previous_track_keeps_its_window_before_the_tap_limit(self):
        """At 16x the choice depends on the original tap count, even when the replay uses a shorter filter."""
        edge = self.tmp / "before.pcm"
        edge.write_bytes(self.noise(0.11, rate=44100, level=0.4))
        for rate, ratio in ((88200, 8), (48000, 16)):
            def rendered(taps, window):
                other = self.converted_as("--in-rate", 44100, "--ratio", 16, "--taps", taps,
                                          "--window", window, "--cache-dir", self.tmp / "cache")
                return self.frames("--ratio", ratio, "--taps", 65536, "--lead-in", edge, *other,
                                   data=bytes(8 * (rate // 20)), rate=rate)

            for taps, expected in ((1048576, "q20"), (2097152, "p20"), (4194304, "p20")):
                with self.subTest(rate=rate, taps=taps):
                    auto = rendered(taps, "wta")
                    self.assertEqual(len(auto), rate * ratio * 7 // 100)
                    self.assertTrue(np.any(auto))
                    self.assertTrue(np.array_equal(auto, rendered(taps, expected)))
                    self.assertFalse(np.array_equal(auto, rendered(taps, "p20" if expected == "q20" else "q20")))

    def test_what_is_long_forgotten_is_not_converted(self):
        """The previous track is heard for as long as filters, rooms and tape remember it, however much of it there is."""
        room, model = ("--brir", "studio_nearfield,1,1,30"), ("--r2r-dac", "tda1541a,nos,0.25,0.5,0.5", "--turntable-seed", 5)
        rules, before = self.tmp / "bass.txt", self.tmp / "before.pcm"
        rules.write_text("Filter 1: ON PK Fc 20 Hz Gain 6 dB Q 20\n")
        bass, own = np.zeros((3 * 44100, 2)), self.noise(0.2, level=0.1)
        bass[:57330] = 0.6 * np.sin(2 * np.pi * 20 / 44100 * np.arange(57330))[:, None]  # up to 1.7 seconds before the end
        for chain, forgotten in ((room, True), ((*model, *room), True), ((*room, "--peq", rules, "--peq-mode", "minimum"), False),
                                 ((*room, "--tape", "0.8,0.8,0.17,1,0,15"), False)):
            with self.subTest(chain=chain):
                got = []
                for data in (bass, 0 * bass):
                    before.write_bytes(self.pcm(data))
                    got.append(self.frames("--ratio", 4, "--taps", 131072, *chain, "--lead-in", before, data=own))
                self.assertEqual(np.array_equal(*got), forgotten)
        whole, a, b = self.joined(("--ratio", 4, *model, *room))
        self.assertLess(np.abs(np.vstack([a, b]) - whole).max(), 3e-5)  # its noise

    def test_a_quiet_ending_does_not_drive_the_next_track_harder(self):
        """Its first notes have to reach the tape at their own level, however faint what is left of the louder one."""
        rate = 44100
        t = np.arange(3 * rate) / rate
        tone = np.sin(2 * np.pi * 440 * t)
        before = self.tmp / "before.pcm"
        own = self.pcm(np.stack([0.4 * tone[:rate]] * 2, 1))
        chain = ("--ratio", 4, "--taps", 65536, "--brir", "studio_nearfield,1,1,30", "--tape", "0.8,0.8,0.17,1,0,15", "--headroom", 0)
        alone = self.frames(*chain, data=own)
        hiss = np.random.default_rng(13).normal(0, 0.003, (len(t), 2))
        faint = 0.0001 * tone[:, None]
        for name, ending in (("faint", 0.25 * ((t < 0.32) * tone)[:, None] + faint), ("last note long ago", faint), ("noisy", hiss)):
            with self.subTest(ending=name):
                before.write_bytes(self.pcm(np.broadcast_to(ending, (len(t), 2))))
                got = self.frames(*chain, "--lead-in", before, "--lead-in-gain", 12, data=own)[4 * rate // 50:]
                for ms in (5, 20, 90):
                    n = 4 * rate * ms // 1000
                    self.assertAlmostEqual(10 * np.log10(np.mean(got[:n] ** 2.0) / np.mean(alone[:n] ** 2.0)), 0, delta=0.05)

    def test_a_last_note_is_left_alone_when_this_track_begins_with_a_pause(self):
        """Nothing would be won by changing its level early, as there is time enough before the first note."""
        rate = 44100
        before, peq = self.tmp / "bass.pcm", self.tmp / "boost.txt"
        peq.write_text("Filter 1: ON PK Fc 100 Hz Gain 6 dB Q 2\n")
        t = np.arange(rate) / rate
        bass = 0.078 * np.sin(2 * np.pi * 100 * t) * np.minimum(1, (1 - t) / 0.002)
        before.write_bytes(self.pcm(np.stack([bass] * 2, 1)))
        chain = ("--ratio", 1, "--tape", "0.8,0.8,0.17,1,0,15", "--peq", peq, "--peq-mode", "minimum", "--headroom", -12)
        alone = self.frames(*chain, data=before.read_bytes())[-rate // 50:] * 10 ** (13 / 20)
        for pause in (0.025, 0.06):
            note = 0.8 * np.sin(2 * np.pi * 632 * t) * (t >= pause)
            joined = self.frames(*chain, "--lead-in", before, "--lead-in-gain", 13, data=self.pcm(np.stack([note] * 2, 1)))[:rate // 50]
            for n in (rate // 200, rate // 50):
                with self.subTest(pause=pause, frames=n):
                    self.assertAlmostEqual(10 * np.log10(np.mean(joined[-n:] ** 2.0) / np.mean(alone[-n:] ** 2.0)), 0, delta=0.05)

    def test_a_previous_track_of_another_rate(self):
        """Many stages depend on the rate, so its end comes out of a conversion like its own, whatever this one does."""
        def noise(rate):  # what a file has at any rate: nothing next to its upper end
            spectrum = np.zeros((rate + 1, 2), complex)
            spectrum[100:36000] = np.random.default_rng(8).standard_normal((35900, 2, 2)) @ (1, 1j)
            return np.fft.irfft(spectrum, 2 * rate, axis=0) * rate / 2700

        before = self.tmp / "before.pcm"
        chain = ("--taps", 262144, "--rme-loudness", "7,7,-30,-45", "--quartet-eq", "2,0,0,-1.5,0,0,0,3,-3,4")
        for more, limit in (((), -115), (("--window", "apodizing", "--phase-invert"), -115), (("--r2r-dac", "tda1541a,nos,1,0.5,0.5"), -55),  # its noise
                            (("--brir", "studio_nearfield,1,1,30", "--loudness-match", "1,0,na,-18,na,off"), -115)):
            for its, own in ((44100, 88200), (88200, 44100), (48000, 44100)):
                data = self.pcm(noise(its))
                before.write_bytes(data[len(data) // 4:])  # its last 1.5 s
                out = 192000 if its == 48000 else 176400  # the player changes its rate then, but goes on without a pause
                want = self.frames(*chain, *more, "--ratio", out // its, data=data + bytes(8 * its), rate=its)[:3 * out] / FULL
                want = np.fft.irfft(np.fft.rfft(want, axis=0)[:3 * 88200], 3 * 176400, axis=0) * 176400 / out if out != 176400 else want
                other = self.converted_as(*chain, *more, "--in-rate", its, "--ratio", out // its)
                got = self.frames(*chain, *more, "--ratio", 176400 // own, "--lead-in", before, *other, data=bytes(8 * own), rate=own)
                got, want = got[:109368] / FULL, want[352800 - 3528:352800 + 105840]  # longer than a piece that is resampled
                with self.subTest(more=more, its=its, own=own):
                    self.assertGreater(np.abs(want).max(), 0.01)
                    self.assertLess(20 * np.log10(np.abs(got - want).max() / np.abs(want).max() + 1e-20), limit)
        before.write_bytes(self.pcm(noise(88200)))
        other = self.converted_as(*chain, "--in-rate", 88200, "--ratio", 2)

        def at_gain(db):
            got = self.frames(*chain, "--ratio", 4, "--lead-in", before, "--lead-in-gain", db, *other, data=bytes(8 * 44100))
            self.assertEqual(len(got), 3528 + 4 * 44100)
            return got[:3528] / FULL

        normal = at_gain(0)
        self.assertGreater(np.abs(normal).max(), 0.001)
        np.testing.assert_allclose(at_gain(-6), normal * 10 ** (-6 / 20), atol=1e-7)
        before.write_bytes(b"")  # nothing could be decoded
        self.assertEqual(len(self.frames(*chain, "--ratio", 4, "--lead-in", before, *other, data=bytes(8 * 44100))), 4 * 44100)

    def test_a_long_room_correction_hears_all_of_the_track_before(self):
        """It plays what was heard more than three seconds ago. The stages behind it do without anything that old."""
        rate, taps = 44100, 5 * 44100
        room, before = self.tmp / "room.wav", self.tmp / "before.pcm"
        with wave.open(str(room), "wb") as f:
            f.setparams((1, 4, rate, 0, "NONE", ""))
            f.writeframes(np.int32(2**30 * np.sinc(0.5 * (np.arange(taps) - 3.4 * rate)) * np.hanning(taps)).tobytes())
        for its, own, chain in ((1, 0, ()), (4, 0, ("--taps", 262144)), (4, 0, ("--taps", 262144, "--window", "apodizing")), (4, 0, ("--neve-1073", "0.45,1", "--peq", "")),
                                (4, 88200, ("--taps", 262144)), (4, 44100, ("--taps", 262144, "--pass-h2", "0.5,neg"))):
            with self.subTest(chain=chain, its=its, own=own):
                chain = ("--conv", room, *chain)
                first, second = self.noise(6.3, level=0.1), bytes(8 * rate) if own else self.noise(1.0, level=0.1)
                before.write_bytes(first)
                whole = self.frames(*chain, "--ratio", its, data=first + second) / FULL
                other = self.converted_as(*chain, "--in-rate", rate, "--ratio", its) if own == 88200 else ()
                got = self.frames(*chain, "--ratio", its * rate // (own or rate), "--lead-in", before, *other, data=second if own != 88200 else bytes(16 * rate), rate=own or rate) / FULL
                at, size = int(6.3 * rate) * its - its * rate // 50, its * rate * 3
                self.assertGreater(np.abs(whole[at:at + size]).max(), 0.01)
                self.assertLess(20 * np.log10(np.abs(got[:size] - whole[at:at + size]).max() / np.abs(whole).max() + 1e-20), -100)

    def test_stages_behind_a_long_room_correction_keep_time(self):
        """They count from the first frame that they hear, which is not the first that there is. Both conversions put out
        what is around the join. Speed wobble rests there, and the noise of a converter begins anew."""
        rate, ratio, edge, cut = 44100, 4, 8192, int(4.25 * 44100)
        room, before, after = (self.tmp / name for name in ("room.wav", "before.pcm", "after.pcm"))
        with wave.open(str(room), "wb") as f:
            f.setparams((1, 2, rate, 0, "NONE", ""))
            f.writeframes(np.r_[24576, np.zeros(3 * rate - 1), 4096].astype("<i2").tobytes())
        tone = np.repeat(0.2 * np.sin(2 * np.pi * 997 * np.arange(6 * rate) / rate)[:, None], 2, 1)
        for stage, level, near, most in ((("--turntable", "garrard_spu,0.75,0.45,0.80,1,0,1"), 1, rate * ratio // 1000, 1e-5),
                                         (("--r2r-dac", "tda1541a,nos,1,0.5,0.5"), 0, edge, 1e-8)):
            data = self.pcm(level * tone)
            before.write_bytes(data[:8 * cut])
            after.write_bytes(data[8 * cut:] if level else bytes(8 * rate))
            chain = ("--conv", room, "--taps", 65536, *stage)
            a = self.frames("--ratio", ratio, *chain, "--edge-frames", edge, "--lead-out", after, data=data[:8 * cut]) / FULL
            for own, its in ((rate, ()), (2 * rate, self.converted_as("--ratio", ratio, "--in-rate", rate, *chain))):
                if its and not level:
                    continue  # the noise of a track of another rate is its own
                if its:  # it ends in silence there
                    a = self.frames("--ratio", ratio, *chain, "--edge-frames", edge, "--lead-out", self.silence(rate), data=data[:8 * cut]) / FULL
                with self.subTest(stage=stage, own=own):
                    b = self.frames("--ratio", ratio * rate // own, *chain, "--edge-frames", edge, "--lead-in", before, *its,
                                    data=bytes(8 * own) if its else data[8 * cut:], rate=own) / FULL
                    x, y = a[-edge - near:len(a) - edge + near], b[edge - near:edge + near]
                    self.assertGreater(np.abs(x).max(), 1e-7)
                    self.assertLess(np.abs(x - y).max(), most)

    def test_the_level_of_the_previous_track_is_soon_over(self):
        """However long the file of a speaker correction is: what counts is how long it rings."""
        rate = 44100
        ir = np.zeros((2 * rate + 1, 2), "<i2")
        ir[0], ir[-1] = 30000, 1
        path = self.tmp / "speaker.wav"
        with wave.open(str(path), "wb") as f:
            f.setparams((2, 2, rate, 0, "NONE", ""))
            f.writeframes(ir.tobytes())
        sound = self.pcm(np.repeat(0.06 * np.sin(2 * np.pi * 440 * np.arange(rate) / rate)[:, None], 2, 1))
        before = self.tmp / "before.pcm"
        before.write_bytes(sound)
        chain = ("--ratio", 4, "--taps", 262144, "--conv", path, "--pass-h2", "0.5,neg", "--lead-in", before, "--lead-out", before)
        ends = [self.frames(*chain, "--lead-in-gain", gain, data=sound)[-2 * rate:] / FULL for gain in (12, 0)]
        self.assertLess(np.abs(ends[0] - ends[1]).max(), 1e-7)

    def test_statistics_cover_what_is_sent_to_the_player(self):
        """That includes the last 20 ms of the track before, but not what only the DSD converter hears."""
        loud, quiet = np.full((30000, 2), 0.9), np.full((30000, 2), 0.01)
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        after.write_bytes(self.pcm(loud))
        for loud_to_the_end in (False, True):
            before.write_bytes(self.pcm(loud if loud_to_the_end else np.concatenate([loud, quiet[:882]])))
            for more in ((), ("--loudness-match", "0,6,-24,-18,-1,track")):
                with self.subTest(loud_to_the_end=loud_to_the_end, more=more):
                    self.frames("--ratio", 1, *more, "--lead-in", before, "--lead-out", after, "--edge-frames", 8192, data=self.pcm(quiet))
                    stats = json.loads((self.tmp / "telemetry.json").read_text())
                    self.assertEqual(stats["peak_dbfs"] > -20, loud_to_the_end)
                    self.assertEqual((stats["clipped_samples"], stats["emitted_output_frames"]), (0, 30000 + 2 * 8192))
                    self.assertAlmostEqual(stats["processed_seconds"], 30000 / 44100, places=3)

    def test_each_neighbour_keeps_its_own_level(self):
        """With a gain per track, the decay and the filters must hear the neighbour at the level it is played at."""
        frame, cut = 8, 66297
        data = self.noise(3.0, level=0.05)
        first, second = data[:cut * frame], data[cut * frame:]
        level = np.repeat([10 ** (-6 / 20), 10 ** (6 / 20)], [cut, len(second) // frame])[:, None]
        whole = self.pcm(np.frombuffer(data, "<i4").reshape(-1, 2) / FULL * level)
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        before.write_bytes(first)
        after.write_bytes(second[:44100 * frame])
        for limit, model in ((-60, ()), (-30, ("--r2r-dac", "tda1541a,nos,1,0.5,0.5"))):  # the model is not linear
            with self.subTest(model=model):
                chain = ("--ratio", 4, "--taps", 1048576, "--brir", "studio_nearfield,1,1,30", *model)
                want = self.frames(*chain, "--loudness-match", "1,0,na,-18,na,off", data=whole) / FULL
                a = self.frames(*chain, "--loudness-match", "1,-6,-12,-18,-20,track", "--lead-out", after, "--lead-out-gain", 12, data=first) / FULL
                b = self.frames(*chain, "--loudness-match", "1,6,-24,-18,-20,track", "--lead-in", before, "--lead-in-gain", -12, data=second) / FULL
                self.assertEqual(len(a) + len(b), len(want))
                self.assertLess(20 * np.log10(np.abs(np.vstack([a, b]) - want).max() / want.std()), limit)

    def test_limiter_starts_a_track_as_the_previous_one_left_it(self):
        """A loud passage just before the cut still holds the gain down when the next track begins."""
        rate, cut = 352800, 352800
        t = np.arange(2 * rate) / rate
        x = 0.05 * np.sin(2 * np.pi * 1000 * t)
        x[(t > 0.80) & (t < 0.88)] *= 16
        data = self.pcm(np.stack([x, x], 1))
        before = self.tmp / "before.pcm"
        before.write_bytes(data[:cut * 8])
        chain = ("--ratio", 2, "--taps", 262144, "--headroom", 0, "--loudness-match", "0,8,-26,-18,-20,track")
        want = self.frames(*chain, data=data, rate=rate)[2 * cut:] / FULL
        got = self.frames(*chain, "--lead-in", before, data=data[cut * 8:], rate=rate)[2 * rate // 50:] / FULL
        self.assertLess(np.abs(got - want).max() / np.abs(want).max(), 0.01)

    def test_record_player_wobble_meets_at_the_join(self):
        """Speed wobble is random in every track; the waveform must still run on without a jump."""
        n, cut = 5 * 22050, 5 * 11025 + 13
        tone = 0.2 * np.sin(2 * np.pi * 440 * np.arange(n) / 44100)
        silent_end = tone * np.clip((cut - 2205 - np.arange(n)) / 441, 0, 1)
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        chain = ("--ratio", 4, "--taps", 1048576, "--turntable", "garrard_spu,0.75,0.45,0.80,1,0,0.30")

        def click(*joined):
            a = self.frames(*chain, *joined[:2], data=data[:cut * 8])
            b = self.frames(*chain, *joined[2:], data=data[cut * 8:])
            x = np.vstack([a, b])[4 * cut - 22050:4 * cut + 22050, 0] / FULL * np.hanning(44100)
            spectrum = np.fft.rfft(x)
            spectrum[:1250] = spectrum[5000:] = 0  # leaves 5 to 20 kHz
            return 20 * np.log10(np.abs(np.fft.irfft(spectrum)[21000:23100]).max() / 0.2)

        # A room still remembers how the previous track wobbled, and without a long filter its end comes as a surprise.
        for sound, more in ((tone, ()), (silent_end, ("--window", "nos", "--brir", "concert_hall,1,1,30"))):
            data = self.pcm(np.stack([sound, sound], 1))
            before.write_bytes(data[:cut * 8])
            after.write_bytes(data[cut * 8:(cut + 44100) * 8])
            chain += more
            joined = [click("--lead-out", after, "--lead-in", before) for _ in range(3)]
            self.assertLess(max(joined), -70 if more else -50, joined)
            if not more:
                alone = [click() for _ in range(3)]
                self.assertGreater(max(alone), -35, alone)

    def test_wobble_meets_on_both_sides_of_a_very_short_track(self):
        rate, long, short = 44100, 66150, 1323
        tone = 0.2 * np.sin(2 * np.pi * 440 * np.arange(2 * long + short) / rate)
        data = self.pcm(np.stack([tone, tone], 1))
        parts = [data[:long * 8], data[long * 8:-long * 8], data[-long * 8:]]
        files = [self.tmp / f"{k}.pcm" for k in range(3)]
        for path, part in zip(files, parts):
            path.write_bytes(part)
        ticks = []
        for wobble in (0, 1):
            chain = ("--ratio", 4, "--taps", 262144, "--turntable", f"garrard_spu,0.75,0.45,0.80,1,0,{wobble}")
            out = []
            for k, part in enumerate(parts):
                before = ("--lead-in", files[k - 1]) if k else ()
                after = ("--lead-out", files[k + 1]) if k < 2 else ()
                out.append(self.frames(*chain, *before, *after, data=part))
            x = np.vstack(out)[4 * long - 44100:4 * (long + short) + 44100, 0] / FULL
            spectrum = np.fft.rfft(x * np.hanning(len(x)))
            spectrum[:len(x) * 5000 // 176400] = spectrum[len(x) * 20000 // 176400:] = 0
            ticks.append(20 * np.log10(np.abs(np.fft.irfft(spectrum)).max()))
        self.assertLess(ticks[1], ticks[0] + 1)

    def test_wobble_in_a_long_room_meets_after_a_short_silent_track(self):
        rate = 44100
        t = np.arange(77175) / rate
        tone = 0.02 * np.sin(2 * np.pi * 997 * t) * np.minimum(1, t / 0.012)  # too quiet for harmonics of the cartridge
        silence, data = bytes(8 * 52920), self.pcm(np.stack([tone, tone], 1))
        first, last, own = (self.tmp / name for name in ("first.pcm", "last.pcm", "own.pcm"))
        first.write_bytes(silence)
        last.write_bytes(silence[:8 * rate])
        own.write_bytes(data)
        chain = ("--ratio", 4, "--window", "nos", "--turntable", "garrard_spu,0.75,0.45,0.80,1,0,0.3", "--brir", "concert_hall,1,1,30")
        a = self.frames(*chain, "--lead-in", first, "--lead-out", last, data=data) / FULL
        b = self.frames(*chain, "--lead-in", own, data=silence) / FULL
        spectrum = np.fft.rfft(np.r_[a[-3528:, 0], b[:3528, 0]] * np.hanning(7056))
        spectrum[:200] = spectrum[800:] = 0  # 5 to 20 kHz
        self.assertLess(20 * np.log10(np.abs(np.fft.irfft(spectrum))[3484:3572].max()), -128)

    def test_record_noise_is_drawn_anew_and_runs_on_without_a_tick(self):
        """Every conversion makes hiss and crackle of its own. Its rumble must meet that of the next one at the join."""
        cut, n = 5 * 44100, 8 * 44100
        data = bytes(8 * n)
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        before.write_bytes(data[:2 * 44100 * 8])
        after.write_bytes(data[:2 * 44100 * 8])
        chain = ("--ratio", 4, "--taps", 65536, "--turntable", "garrard_spu,0.75,0.45,0.80,1,1,0.30")
        # Exercise entropy with identical calls. A single random click must not decide the quantitative checks.
        def fresh():
            return self.frames(*chain, "--lead-out", after, data=data[:2 * 44100 * 8])[:, 0] / FULL

        self.assertLess(abs(np.corrcoef(np.diff(fresh()), np.diff(fresh()))[0, 1]), 0.1)  # hiss
        firsts = [self.frames(*chain, "--turntable-seed", i, "--lead-out", after, data=data[:cut * 8]) / FULL for i in range(1, 6)]
        seconds = [self.frames(*chain, "--turntable-seed", i, "--lead-in", before, data=data[cut * 8:]) / FULL for i in range(6, 11)]
        at = 4 * cut - 3528
        for x in firsts:
            self.assertEqual(len(x), at)
        for x in seconds:
            self.assertEqual(len(x), 4 * n - at)

        level = []
        window = np.hanning(176400)
        for b in seconds:
            for a in firsts:
                joined = np.concatenate([a[-88200:, 0], b[:88200, 0]])
                spectrum = np.fft.rfft(joined * window)
                spectrum[:700] = spectrum[4000:] = 0  # where a jump of the rumble would be heard
                power = np.convolve(np.fft.irfft(spectrum) ** 2, np.ones(352) / 352, "same")
                level.append(power[88200] / np.median(power[70000:106000]))
        self.assertLess(10 * np.log10(np.mean(level)), 5, level)
        quiet = np.mean([np.mean(x[-88200:] ** 2) for x in firsts] + [np.mean(x[:88200] ** 2) for x in seconds])
        usual = np.mean([np.mean(x[176400:352800] ** 2) for x in firsts])
        self.assertAlmostEqual(10 * np.log10(quiet / usual), 0, delta=3)  # single clicks matter a lot

    def test_wobble_keeps_its_strength_around_a_join(self):
        n, cut = 10 * 44100, 5 * 44100
        data = self.pcm(np.repeat(0.2 * np.sin(2 * np.pi * 3150 * np.arange(n) / 44100)[:, None], 2, 1))
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        before.write_bytes(data[(cut - 3 * 44100) * 8:cut * 8])
        after.write_bytes(data[cut * 8:(cut + 2 * 44100) * 8])
        chain = ("--ratio", 4, "--taps", 65536, "--turntable", "garrard_spu,0.75,0.45,0.80,1,0,1", "--brir", "concert_hall,1,1,30")

        def pitch(x):
            carrier = x * np.exp(-2j * np.pi * 3150 * np.arange(len(x)) / 176400)
            slow = carrier[:len(x) // 1764 * 1764].reshape(-1, 1764).mean(1)
            return np.diff(np.unwrap(np.angle(slow)))

        near, usual = [], []
        for _ in range(3):
            a = self.frames(*chain, "--lead-out", after, data=data[:cut * 8])[:, 0] / FULL
            b = self.frames(*chain, "--lead-in", before, data=data[cut * 8:])[:, 0] / FULL
            deviation = pitch(np.concatenate([a, b]))
            near.append(np.std(deviation[350:650]))
            usual += [np.std(deviation[100:300]), np.std(deviation[700:900])]
        self.assertAlmostEqual(np.mean(near) / np.mean(usual), 1, delta=0.35)

    def test_converter_noise_is_the_same_on_both_sides_of_a_join(self):
        """A DSD converter has to be led over from one conversion to the other, which only works while they sound the same."""
        cut, ratio, edge, last = 5 * 44100, 8, 8192, 7056
        before, after = self.tmp / "before.pcm", self.tmp / "after.pcm"
        n = cut + 3 * 44100
        for chain, level in ((("--r2r-dac", "tda1541a,os,1,0.5,0.5"), 1e-6), (("--r2r-dac", "tda1541a,nos,1,0.5,0.5"), 0.0), (("--r2r-dac", "pcm63k,os,1,0.5,0.5"), 0.0)):
            tone = level * np.sin(2 * np.pi * 220 * np.arange(n) / 44100)
            data = self.pcm(np.stack([tone, tone], 1))
            before.write_bytes(data[(cut - 2 * 44100) * 8:cut * 8])
            after.write_bytes(data[cut * 8:(cut + 2 * 44100) * 8])
            chain = ("--ratio", ratio, "--taps", 262144, *chain, "--edge-frames", edge)
            with self.subTest(chain=chain):
                a = self.frames(*chain, "--lead-out", after, data=data[:cut * 8]) / FULL
                b = self.frames(*chain, "--lead-in", before, data=data[cut * 8:]) / FULL
                self.assertEqual(len(a), cut * ratio - last + edge)
                x, y = a[-2 * edge:], b[:2 * edge]
                noise = np.abs(x).max()
                self.assertGreater(noise, 1e-7)
                self.assertLess(np.abs(x - y).max(), 0.05 * noise)


class SeekTest(test_engine.EngineTest):
    def test_a_sound_cut_open_is_raised_in_two_milliseconds(self):
        for rate, chain in ((44100, ("--ratio", 4, "--taps", 65536)), (176400, ("--ratio", 1, "--brir", "studio_nearfield,1,1,30"))):
            with self.subTest(rate=rate):
                x, n = 0.2 * np.sin(2 * np.pi * 440 * np.arange(rate // 2) / rate + [[1.3], [0.4]]).T, rate // 500
                raised = x.copy()
                raised[:n] *= np.sin(np.pi * (np.arange(n) + 0.5) / (2 * n))[:, None] ** 2
                got, want = self.frames(*chain, "--soft-start", data=self.pcm(x), rate=rate), self.frames(*chain, data=self.pcm(raised), rate=rate)
                self.assertLess(np.abs(got / FULL - want / FULL).max(), 1e-7)


if __name__ == "__main__":
    unittest.main()
