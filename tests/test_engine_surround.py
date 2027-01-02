#!/usr/bin/env python3
"""More than two channels as loudspeakers in a room. Needs numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_surround
"""

import json
import os
import struct
import subprocess
import unittest

from tests.test_engine import ENGINE, FULL, EngineTest, np

FIVE, SEVEN = "FL,FR,FC,LFE,BL,BR", "FL,FR,FC,LFE,BL,BR,SL,SR"
ROOMS = "studio_nearfield", "reference_room", "jazz_salon", "concert_hall"
# Time between the ears in microseconds, positive if the left one is first, and how much louder that one is in dB, of the
# direct sound in the reference room: worked out from the same heads by a program of its own.
HEARD = {
    "ku100": {30: (309.4, 7.42), -30: (-322.1, -7.75), 0: (0, 0), 110: (746.3, 9.82), -110: (-727.1, -9.81), 90: (784.7, 9.01),
              -90: (-781.2, -9.44), 135: (457.0, 8.36), -135: (-429.5, -7.76), 180: (0, 0)},
    "fabian": {30: (278.5, 6.76), -30: (-314.1, -7.16), 0: (0, 0), 110: (746.2, 8.24), -110: (-732.6, -9.92), 90: (762.1, 8.21),
               -90: (-754.6, -9.47), 135: (503.4, 6.22), -135: (-462.9, -7.77), 180: (0, 0)},
}


class SurroundTest(EngineTest):
    def play(self, layout, sounds, *chain, room="reference_room,1,1,30", rate=48000, **kw):
        """What comes out if the channels named in `sounds` have these signals and the others are silent."""
        names = layout.split(",")
        x = np.zeros((len(next(iter(sounds.values()))), len(names)), "<f4")
        for name, sound in sounds.items():
            x[:, names.index(name)] = sound
        return self.frames("--in-layout", layout, "--brir", room, *chain, data=x.tobytes(), rate=rate, **kw) / FULL

    def stereo(self, left, right, *chain, room="reference_room,1,1,30", rate=48000):
        x = np.stack([left, right], 1).astype("<f4")
        return self.frames("--in-f32", "--brir", room, *chain, data=x.tobytes(), rate=rate) / FULL

    def music(self, layout, seconds, rate=48000, level=0.05):
        """Noise of its own for every channel, without what lies next to the upper end of the band."""
        names, n = layout.split(","), int(seconds * rate)
        spectrum = np.fft.rfft(np.random.default_rng(3).standard_normal((len(names), n)))
        spectrum[:, np.fft.rfftfreq(n, 1 / rate) > 20000] = 0
        return dict(zip(names, level * np.fft.irfft(spectrum, n)))

    def pieces(self, layout, sounds, *cuts):
        """The input cut at some frames, as the bytes of every part."""
        x = np.stack([sounds[name] for name in layout.split(",")], 1).astype("<f4")
        return [part.tobytes() for part in np.split(x, cuts)]

    def told(self):
        return json.loads((self.tmp / "telemetry.json").read_text())

    def loudest_tone(self, layout, *chain, room, rate=48000):
        """The worst for what stands behind the room: every channel at full scale, at the frequency where the room is loudest, and so
        that all of it arrives at one ear at the same time. It comes and goes slowly."""
        h, n = {}, 1 << 19
        for name in layout.split(","):
            x = np.zeros(rate)
            x[rate // 10] = 0.05
            h[name] = np.fft.rfft(self.play(layout, {name: x}, "--ratio", 1, "--headroom", 0, *chain, room=room, rate=rate), n, axis=0)
        loud = sum(np.abs(v) for v in h.values())
        at, ear = np.unravel_index(loud.argmax(), loud.shape)
        t = np.arange(3 * rate) / rate - 1.5
        return {name: np.cos(np.pi * t / 3) ** 2 * np.cos(2 * np.pi * at * rate / n * t - np.angle(v[at, ear])) for name, v in h.items()}

    def assertConverterFits(self, layout, *chain, room):
        """None of the worst tone is cut off. Nor is there much more room than that, which would only bring more noise."""
        x = self.loudest_tone(layout, *chain, room=room)
        for mode in ("nos", "os"):
            over = []
            for gain in (1, 1.1):
                self.play(layout, {name: gain * v for name, v in x.items()}, "--ratio", 1, "--r2r-dac", f"pcm63k,{mode},1,0.5,0.5", *chain, room=room)
                over.append(self.told()["r2r_overloads"])
            self.assertEqual([n > 0 for n in over], [False, True], (layout, room, mode, over))

    def assertSame(self, got, want, limit, msg=None):
        self.assertEqual(got.shape, want.shape, msg)
        self.assertLess(20 * np.log10(np.abs(got - want).max() / np.sqrt(np.mean(want**2)) + 1e-20), limit, msg)


class PlaceTest(SurroundTest):
    PLACES = ((SEVEN, "FL", 30), (SEVEN, "FR", -30), (SEVEN, "FC", 0), (FIVE, "BL", 110), (FIVE, "BR", -110), (SEVEN, "SL", 90), (SEVEN, "SR", -90),
              (SEVEN, "BL", 135), (SEVEN, "BR", -135), ("FL,FR,FC,LFE,BC,SL,SR", "BC", 180))

    def response(self, layout, channel, room, *chain, rate=48000):
        x = np.zeros(rate * 3 // 2)
        x[rate // 10] = 0.05
        return self.play(layout, {channel: x}, "--ratio", 1, "--headroom", 0, *chain, room=room, rate=rate).T / 0.05

    @staticmethod
    def spectrum(h, rate=48000):
        """Spectra, their frequencies, and weights for the power of pink noise under the K curve of ITU-R BS.1770."""
        n = 1 << 18
        f = np.fft.rfftfreq(n, 1 / rate)
        z = np.exp(-2j * np.pi * f / rate)
        high = (1.53512485958697 - 2.69169618940638 * z + 1.19839281085285 * z * z) / (1 - 1.69065929318241 * z + 0.73248077421585 * z * z)
        low = (1 - z) ** 2 / (1 - 1.99004745483398 * z + 0.99007225036621 * z * z)
        weight = np.where((f >= 20) & (f <= 20000), np.abs(high * low) ** 2 / np.maximum(f, 1), 0)
        return np.fft.rfft(h, n), f, weight / weight.sum()

    def test_every_loudspeaker_is_heard_where_it_stands(self):
        for head, want in HEARD.items():
            for layout, channel, angle in self.PLACES:
                with self.subTest(head=head, angle=angle):
                    h, f, weight = self.spectrum(self.response(layout, channel, "reference_room,1,0,30", "--brir-head", head))
                    band = (f >= 100) & (f <= 1500)
                    w, phase = 2 * np.pi * f[band], np.unwrap(np.angle((h[1] * h[0].conj())[band]))
                    left, right = np.sum(np.abs(h) ** 2 * weight, 1)
                    self.assertAlmostEqual(-1e6 * np.dot(phase, w) / np.dot(w, w), want[angle][0], delta=1)
                    self.assertAlmostEqual(10 * np.log10(left / right), want[angle][1], delta=0.02)

    def test_all_loudspeakers_are_equally_loud_and_pairs_are_mirrored(self):
        for room in ROOMS:
            for head in HEARD:
                loud = {}
                for layout, channel, angle in self.PLACES:
                    h, _, weight = self.spectrum(self.response(layout, channel, f"{room},1,1,30", "--brir-head", head))
                    loud[angle] = np.sum(np.abs(h) ** 2 * weight, 1)
                for angle in (30, 90, 110, 135):
                    with self.subTest(room=room, head=head, angle=angle):
                        a, b = loud[angle], loud[-angle]
                        self.assertAlmostEqual(10 * np.log10((a.sum() + b.sum()) / 2), 0, delta=0.01)
                        self.assertLess(abs(10 * np.log10(a.sum() / b.sum())), 0.95)
                        self.assertTrue(a[0] > a[1] and b[1] > b[0])
                for angle in (0, 180):
                    self.assertAlmostEqual(10 * np.log10(loud[angle].sum()), 0, delta=0.01)

    def test_each_loudspeaker_has_reverberation_of_its_own(self):
        """With that of another one, what both play would come from between them. Nor do both ears hear the same of it."""
        late = {(channel, ear): h for layout, channel, _ in self.PLACES[:7]
                for ear, h in enumerate(self.response(layout, channel, "jazz_salon,1,1,30")[:, 4800 + 3000:4800 + 12000])}
        keys = list(late)
        for i, a in enumerate(keys):
            for b in keys[:i]:
                alike = np.dot(late[a], late[b]) / np.sqrt(np.dot(late[a], late[a]) * np.dot(late[b], late[b]))
                self.assertLess(abs(alike), 0.3, (a, b))

    def test_the_order_and_the_names_of_the_channels_count(self):
        sounds = {name: x for name, x in self.music("FL,FR,FC,BL,BR,LFE", 0.3).items() if name != "LFE"}
        want = self.play(FIVE, sounds)
        self.assertTrue(np.array_equal(self.play("BR,LFE,FL,FC,BL,FR", sounds), want))
        side = {{"BL": "SL", "BR": "SR"}.get(name, name): x for name, x in sounds.items()}
        self.assertTrue(np.array_equal(self.play("FL,FR,FC,LFE,SL,SR", side), want))  # an only pair is that of 5.1
        corners = {name: x for name, x in sounds.items() if name != "FC"}
        self.assertTrue(np.array_equal(self.play("FL,FR,BL,BR", corners), self.play(SEVEN, corners)))  # quadraphony: 135 degrees
        self.assertFalse(np.array_equal(self.play("FL,FR,BL,BR", corners), self.play(FIVE, corners)))

    def test_low_frequency_effects_come_from_both_loudspeakers_in_front(self):
        """Half of them from each, and with everything else as if they were not there."""
        x, room = self.music("FC,LFE", 0.3, level=0.2), "jazz_salon,0.7,0.8,25"
        half = {"FL": x["LFE"] / 2, "FR": x["LFE"] / 2}
        self.assertTrue(np.array_equal(self.play(SEVEN, x, room=room), self.play(SEVEN, {**half, "FC": x["FC"]}, room=room)))
        self.assertTrue(np.array_equal(self.play("LFE,FL,FR", {"LFE": x["LFE"]}, "--ratio", 1, room=room), self.stereo(*half.values(), "--ratio", 1, room=room)))
        self.assertTrue(np.array_equal(self.play("FL,FR,FC,BL,BR", {"FC": x["FC"]}), self.play(FIVE, {"FC": x["FC"]})))

    def test_the_share_without_the_room_is_the_mix_to_two_channels(self):
        """Next to nothing of a room is left: what remains has to be Lo/Ro and the low effects, in time with the direct sound."""
        q, gone = 0.5**0.5, {"rate": 48000, "room": "reference_room,0.000001,1,30"}
        for layout, names, left, right in ((SEVEN, ("FL", "FR", "FC", "SL", "SR", "BL", "BR", "LFE"), (1, 0, q, q, 0, q, 0, 0.5), (0, 1, q, 0, q, 0, q, 0.5)),
                                           ("FL,FR,FC,BC", ("BC",), (0.5,), (0.5,))):
            sounds = self.music(",".join(names), 0.2)
            got = self.play(layout, sounds, "--ratio", 1, "--headroom", 0, **gone)[:9600]
            want = np.stack([sum(g * sounds[name] for g, name in zip(side, names)) for side in (left, right)], 1)
            self.assertLess(np.abs(got - want).max(), 2e-6, layout)


class FrontTest(SurroundTest):
    """Music in the front pair alone sounds as it does as a stereo track with the same settings."""

    def pair(self, layout, room, *chain, rate=48000, seconds=0.5):
        x = self.music("FL,FR", seconds, rate)
        return self.stereo(x["FL"], x["FR"], *chain, room=room, rate=rate), self.play(layout, x, *chain, room=room, rate=rate)

    def test_to_the_last_bit_without_upsampling(self):
        for room in ROOMS:
            for head, mix, angle, rate, layout in (("ku100", "1,1", 30, 48000, FIVE), ("fabian", "0.6,0.5", 22.5, 44100, SEVEN), ("ku100", "1,1", 45, 96000, SEVEN)):
                if room == "concert_hall" and layout == SEVEN:
                    continue  # see below
                with self.subTest(room=room, head=head):
                    want, got = self.pair(layout, f"{room},{mix},{angle}", "--ratio", 1, "--brir-head", head, rate=rate)
                    self.assertTrue(np.array_equal(got, want))

    def test_to_the_last_detail_at_any_rate(self):
        """A stereo room stands behind the first upsampler. Its reverberation is another one at every rate, and this is the same."""
        for rate, ratio, more in ((44100, 2, ()), (44100, 16, ()), (48000, 4, ("--window", "apodizing")), (88200, 2, ()), (96000, 8, ())):
            with self.subTest(rate=rate, ratio=ratio):
                want, got = self.pair(FIVE, "jazz_salon,0.7,0.8,30", "--ratio", ratio, "--taps", 262144, *more, rate=rate)
                n, fs = min(len(want), len(got)), rate * ratio
                want, got = (np.fft.irfft(np.fft.rfft(x[:n], axis=0) * (np.fft.rfftfreq(n, 1 / fs) < 20000)[:, None], n, axis=0) for x in (want, got))
                self.assertSame(got[fs // 20:-fs // 20], want[fs // 20:-fs // 20], -75)

    def test_automatic_loudness_is_that_of_the_stereo_track(self):
        for rate, ratio, more in ((48000, 1, ()), (44100, 4, ()), (44100, 4, ("--otl-hd820", "43,50", "--quartet-eq", "4,0,0,0,0,0,0,0,-3,0"))):
            gains = []
            for layout in ((), ("--in-layout", FIVE)):
                self.engine("--ratio", ratio, "--taps", 262144, "--brir", "reference_room,0.9,1,30", "--in-f32", *more, *layout,
                            "--loudness-match", "1,0,na,-18,na,off", data=bytes(4 * 6 * 1000), rate=rate)
                gains.append(self.told()["loudness_dsp_gain_db"])
            self.assertAlmostEqual(*gains, delta=0.002)

    def test_in_the_concert_hall_the_side_loudspeakers_stand_inside(self):
        """The seat is off the centre there, and 10 m to its side is behind the wall. So with 7.1 the listener sits in the middle."""
        for layout, moved in ((FIVE, False), ("FL,FR,BL,BR", False), (SEVEN, True)):
            want, got = self.pair(layout, "concert_hall,1,1,30", "--ratio", 1)
            self.assertEqual(np.array_equal(got, want), not moved)
            gap = 10 * np.log10(np.mean(got**2) / np.mean(want**2))
            self.assertLess(abs(gap), 0.5)


class JoinTest(SurroundTest):
    def files(self, **parts):
        for name, data in parts.items():
            (self.tmp / name).write_bytes(data)
        return [self.tmp / name for name in parts]

    def convert(self, layout, data, *chain, rate):
        return self.frames("--in-layout", layout, *chain, data=data, rate=rate) / FULL

    def test_two_halves_equal_the_whole(self):
        room, tape = ("--brir", "studio_nearfield,1,1,30"), ("--pass-h2", "0.5,neg", "--pultec", "60,4,0,10000,3,5,10000,0")
        for layout, rate, chain in ((FIVE, 44100, ("--ratio", 4, "--taps", 1048576, *room)), (SEVEN, 96000, ("--ratio", 1, *room)),
                                    (FIVE, 44100, ("--ratio", 16, "--taps", 1048576, "--brir", "jazz_salon,0.7,1,30", *tape)),
                                    (SEVEN, 44100, ("--ratio", 2, "--window", "nos", "--brir", "concert_hall,1,1,30"))):
            with self.subTest(layout=layout, rate=rate, chain=chain):
                x, cut, ratio = self.music(layout, 3, rate), rate * 3 // 2 + 147, chain[1]
                first, second = self.pieces(layout, x, cut)
                before, after = self.files(before=first, after=second[:rate * 4 * len(x)])
                whole = self.convert(layout, first + second, *chain, rate=rate)
                a = self.convert(layout, first, *chain, "--lead-out", after, rate=rate)
                b = self.convert(layout, second, *chain, "--lead-in", before, rate=rate)
                self.assertEqual(len(a), (cut - rate // 50) * ratio)
                self.assertSame(np.vstack([a, b]), whole, -65)

    def test_an_end_without_a_next_track_decays(self):
        for layout, rate, ratio, room in ((FIVE, 44100, 4, "jazz_salon"), (SEVEN, 96000, 2, "concert_hall"), (FIVE, 48000, 1, "reference_room")):
            chain = ("--ratio", ratio, "--taps", 262144, "--brir", f"{room},1,1,30")
            with self.subTest(room=room):
                x = self.pieces(layout, self.music(layout, 0.5, rate))[0]
                tail = int(self.engine("--in-layout", layout, *chain, "--tail", rate=rate).stdout)
                self.assertEqual(tail, int(self.engine("--in-f32", "--ratio", 1, "--brir", f"{room},1,1,30", "--tail", rate=rate).stdout) * ratio)
                got = self.convert(layout, x, *chain, rate=rate)
                self.assertEqual(len(got), rate // 2 * ratio + tail)
                level = [20 * np.log10(np.std(part)) for part in np.array_split(got[rate // 2 * ratio:], 6)]
                self.assertTrue(all(a > b for a, b in zip(level, level[1:])), level)
                self.assertLess(level[-1] - level[0], -30)
                self.assertLess(np.abs(got[-20:]).max(), 1e-6)
                nothing = self.files(nothing=b"")[0]
                self.assertTrue(np.array_equal(self.convert(layout, x, *chain, "--lead-out", nothing, "--lead-in", nothing, rate=rate), got))

    def test_edges_are_put_out_in_a_fixed_length(self):
        rate, cut, edge, ratio = 48000, 72000, 4096, 4
        chain = ("--ratio", ratio, "--taps", 262144, "--brir", "studio_nearfield,1,1,30")
        first, second = self.pieces(FIVE, self.music(FIVE, 3), cut)
        before, after, empty = self.files(before=first, after=second, empty=b"")
        whole, more = self.convert(FIVE, first + second, *chain, rate=rate), ("--edge-frames", edge)
        at, last = ratio * cut - ratio * rate // 50, ratio * rate // 50
        a = self.convert(FIVE, first, *chain, *more, "--lead-out", after, rate=rate)
        b = self.convert(FIVE, second, *chain, *more, "--lead-in", before, rate=rate)
        self.assertEqual(len(a), at + edge)
        self.assertSame(a, whole[:at + edge], -65)
        self.assertSame(b, whole[at - edge:], -65)
        for data, side, want in ((first, "--lead-out", len(a)), (second, "--lead-in", len(b))):
            self.assertEqual(len(self.convert(FIVE, data, *chain, *more, side, empty, rate=rate)), want)
        self.assertEqual(last, 3840)

    def test_the_previous_track_may_have_had_other_channels(self):
        """After a late change of the queue its end still sounds as in its own conversion: 5.1 before stereo and the other way round."""
        rate, n, room = 48000, 48000, ("--brir", "jazz_salon,1,1,30")
        chain, names = ("--ratio", 4, "--taps", 262144), "FL,FR"
        sounds = self.music(SEVEN, 1)
        for its, its_rate, own, own_rate in ((FIVE, 48000, "", 48000), ("", 48000, FIVE, 48000), (SEVEN, 48000, FIVE, 96000), (FIVE, 48000, FIVE, 48000)):
            with self.subTest(its=its, own=own):
                def way(layout):
                    return ("--in-layout", layout) if layout else ("--in-f32",)
                before = self.files(before=self.pieces(its or names, sounds, n)[0])[0]
                want = self.frames(*way(its), *chain, *room, data=before.read_bytes(), rate=its_rate) / FULL
                other = "\x1f".join(map(str, (*way(its), *chain, *room, "--in-rate", its_rate)))
                silence = bytes(4 * len((own or names).split(",")) * own_rate)
                got = self.frames(*way(own), "--ratio", 4 * 48000 // own_rate, "--taps", 262144, *room, "--lead-in", before, "--lead-in-as", other,
                                  data=silence, rate=own_rate) / FULL
                self.assertSame(got[:3840 + 48000], want[4 * n - 3840:][:3840 + 48000], -90)

    def test_each_track_keeps_its_level_in_the_room(self):
        """The room goes on with the previous track in front of stages that depend on the level."""
        rate, t = 48000, np.arange(48000) / 48000
        tone = 0.06 * np.sin(2 * np.pi * 440 * t)
        before = self.files(before=self.pieces(FIVE, dict.fromkeys(FIVE.split(","), tone), rate)[0])[0]
        for gain in (12, -12):
            for model in (("--pass-h2", "0.5,neg"), ("--r2r-dac", "tda1541a,nos,1,0.5,0.5")):
                with self.subTest(gain=gain, model=model):
                    chain = ("--ratio", 4, "--taps", 262144, "--brir", "jazz_salon,1,1,30", *model)
                    want = self.convert(FIVE, before.read_bytes(), *chain, rate=rate)[4 * rate:][:4 * 4000, 0].std()
                    got = self.convert(FIVE, bytes(4 * 6 * rate), *chain, "--lead-in", before, "--lead-in-gain", gain, rate=rate)[3840:][:4 * 4000, 0].std()
                    self.assertAlmostEqual(20 * np.log10(got / want), gain, delta=0.1)
        # A louder one is not heard with more distortion either, for as long as the room is filled with it, be it with low effects only.
        before = self.files(before=self.pieces(FIVE, {**dict.fromkeys(FIVE.split(","), 0 * tone), "LFE": 4 * tone}, rate)[0])[0]
        chain = ("--ratio", 4, "--taps", 262144, "--brir", "concert_hall,1,1,30", "--pass-h2", "5,neg")
        want = self.convert(FIVE, before.read_bytes(), *chain, rate=rate)[4 * rate:][:32000] * 10 ** (12 / 20)
        got = self.convert(FIVE, bytes(4 * 6 * rate), *chain, "--lead-in", before, "--lead-in-gain", 12, rate=rate)[3840:][:32000]
        self.assertSame(got, want, -100)

    def test_noise_goes_on_while_the_room_decays(self):
        """The room comes before the record and the tape, so these do not stop with the last sample of the file."""
        x = {"FL": np.zeros(24000)}
        for model, options in (("--shellac", "orthophonic_1926,medium,0,1,1,0"), ("--tape", "0.5,0.8,0.17,1,0,15"), ("--tube-300b", "0.35,1")):
            with self.subTest(model=model):
                got = self.play(FIVE, x, "--ratio", 1, model, options, "--turntable-seed", 5, room="concert_hall,1,1,30")
                level = [np.std(part) for part in np.array_split(got[24000:-4800], 4)]
                self.assertGreater(min(level), 0.5 * np.std(got[4800:24000]))

    def test_a_sound_cut_open_is_raised_in_every_channel(self):
        x = np.full(4800, 0.1)
        for name in ("FL", "FC", "BR"):
            hard, soft = (self.play(FIVE, {name: x}, "--ratio", 1, *more) for more in ((), ("--soft-start",)))
            self.assertGreater(np.abs(np.diff(hard[:400], axis=0)).max(), 4 * np.abs(np.diff(soft[:400], axis=0)).max(), name)


class ChainTest(SurroundTest):
    def test_delay_and_tail_can_be_kept(self):
        x, chain = self.music(FIVE, 0.3), ("--ratio", 4, "--taps", 262144, "--pass-h2", "0.5,neg")
        cut, whole = (self.play(FIVE, x, *chain, *more) for more in ((), ("--no-trim-delay",)))
        delay = self.told()["total_delay_frames"]
        self.assertSame(whole[delay:][:57600], cut[:57600], -100)
        self.assertGreater(len(whole), delay + len(cut))
        self.assertLess(np.abs(whole[-100:]).max(), 1e-3)

    def test_every_way_to_upsample_and_every_model_play_it(self):
        x = self.music(FIVE, 0.4, 44100)
        models = (("--tape", "0.5,0.8,0.17,1,0,15"), ("--tube-300b", "0.35,0.5"), ("--turntable", "lp12_mc,0.7,0.35,0.75,1,0.5,0.5"),
                  ("--r2r-dac", "tda1541a,os,1,0.5,0.5"), ("--shellac", "orthophonic_1926,medium,0,1,1,1"), ("--otl-hd820", "43,50"),
                  ("--headphone", "1,3,P:1000:3:1"), ("--rme-loudness", "7,7,-30,-45"), ("--loudness-match", "1,-2,-16,-18,-1,track"))
        windows = [("--window", name) for name in ("wta", "p20", "nos", "fluency", "apodizing", "gauss150", "kaiser")]
        for ratio, more in [(4, way) for way in windows] + [(1, ()), (16, ())] + [(4, way) for way in models]:
            with self.subTest(ratio=ratio, more=more):
                got = self.play(FIVE, x, "--ratio", ratio, "--taps", 262144, *more, room="studio_nearfield,1,1,30", rate=44100)
                told = self.told()
                self.assertEqual(len(got), 17640 * ratio + told["brir_tail_frames"])
                self.assertTrue(-55 < 20 * np.log10(got.std()) < -10)
                self.assertEqual(told["nonfinite_recoveries"], 0)

    def test_dsd(self):
        x = self.music(FIVE, 0.5, 44100)
        data = self.pieces(FIVE, x)[0]
        for ratio, multiple in ((1, 64), (4, 256), (16, 512)):
            chain = ("--in-layout", FIVE, "--brir", "reference_room,1,1,30", "--ratio", ratio, "--taps", 262144)
            with self.subTest(multiple=multiple):
                dsf = self.engine(*chain, "--dsd", 44100 * multiple, "--turntable-seed", 1, data=data).stdout
                frames = len(self.frames(*chain, data=data))
                self.assertEqual((dsf[:4], struct.unpack_from("<I", dsf, 56)[0]), (b"DSD ", 44100 * multiple))
                blocks = -(-frames * multiple // ratio // 32768)
                self.assertEqual(len(dsf) - 92, blocks * 8192)

    def test_threads_do_not_matter_and_every_channel_can_be_at_full_scale(self):
        sounds = {name: np.sign(x) for name, x in self.music(SEVEN, 0.5).items()}
        one, more = (self.play(SEVEN, sounds, "--ratio", 4, "--taps", 262144, "--threads", n) for n in (1, 3))
        self.assertTrue(np.array_equal(one, more))
        self.assertLess(20 * np.log10(np.abs(one).max()), -0.5)
        self.assertEqual(self.told()["pcm_clipped_samples"], 0)
        self.play(FIVE, {name: 0.9 * np.sin(np.arange(24000) * 0.05) for name in FIVE.split(",")}, "--r2r-dac", "tda1541a,os,1,0.5,0.5", "--headroom", 0)
        self.assertEqual(self.told()["r2r_overloads"], 0)  # the converter has room for all of them together

    def test_the_converter_has_room_for_what_the_room_makes_of_all_channels(self):
        for layout, room, head in ((FIVE, "reference_room,1,1,30", "ku100"), ("FL,FR,FC", "studio_nearfield,0.8,1,30", "fabian"), (SEVEN, "jazz_salon,1,0.9,30", "ku100")):
            with self.subTest(layout=layout, room=room):
                self.assertConverterFits(layout, "--brir-head", head, room=room)
        chain, x = ("--ratio", 1, "--r2r-dac", "tda1541a,nos,1,0.5,0.5", "--turntable-seed", 1), self.music(SEVEN, 0.3)
        one, more = (self.play(SEVEN, x, *chain, "--threads", n) for n in (1, 3))
        self.assertTrue(np.array_equal(one, more))

    def test_what_is_kept_sounds_the_same(self):
        x = self.music(SEVEN, 0.3, 44100)
        for path in (self.tmp / "cache").glob("brir_v*"):
            path.unlink()
        first, second = (self.play(SEVEN, x, "--ratio", 4, "--taps", 262144, room="studio_nearfield,0.8,0.9,25", rate=44100) for _ in range(2))
        self.assertTrue(np.array_equal(first, second))
        kept = sorted(path.name for path in (self.tmp / "cache").glob("brir_v*_r*.bin"))
        self.assertEqual([name.split("_a2500")[1] for name in kept],
                         [f"{part}_from176400_fs44100.bin" for part in ("", "_s0", "_s135", "_s90")])

    def test_telemetry(self):
        x = self.music(SEVEN, 0.2)
        for layout, sources in ((FIVE, 5), (SEVEN, 7), ("FL,FR,FC,LFE,BC,SL,SR", 6), ("FL,FR", 2)):
            self.play(layout, {"FL": x["FL"]}, "--ratio", 2, "--taps", 262144, room="jazz_salon,0.8,0.9,25")
            told = self.told()
            self.assertEqual([told["brir_" + key] for key in ("active", "room", "head", "sources", "mix", "ambience", "angle_deg")],
                             [True, "jazz_salon", "ku100", sources, 0.8, 0.9, 25])
            self.assertGreaterEqual(told["total_delay_frames"], told["brir_delay_frames"])
        self.stereo(x["FL"], x["FR"])
        self.assertEqual(self.told()["brir_sources"], 2)
        self.engine(data=bytes(800))
        self.assertEqual(self.told()["brir_sources"], 0)

    def test_speed_and_memory(self):
        """A whole minute with eight channels at 192 kHz may not take more than a fraction of the machine."""
        for layout in (FIVE, SEVEN):
            with self.subTest(layout=layout):
                with subprocess.Popen([ENGINE, "--in-rate", "192000", "--ratio", "4", "--taps", "1048576", "--threads", "2", "--cache-dir",
                                       str(self.tmp / "cache"), "--telemetry", str(self.tmp / "telemetry.json"), "--in-layout", layout,
                                       "--brir", "concert_hall,1,1,30", "--benchmark"], stdout=subprocess.PIPE) as run:
                    told = json.loads(run.stdout.read())
                    _, status, used = os.wait4(run.pid, 0)
                    run.returncode = os.waitstatus_to_exitcode(status)
                self.assertEqual(run.returncode, 0)
                self.assertGreater(told["steady_realtime_factor"], 1.5)
                self.assertLess(used.ru_maxrss, 400 * 1024)


class OwnRoomTest(SurroundTest):
    """A room of the listener's own, from a file with a measurement of every loudspeaker."""
    # in the order of HeSuVi: how late each loudspeaker is heard at each ear, in samples, and how loud
    EARS = ("FL-L", 40, 0.50), ("FL-R", 53, 0.22), ("SL-L", 20, 0.61), ("SL-R", 51, 0.17), ("BL-L", 71, 0.42), ("BL-R", 90, 0.19), ("FC-L", 33, 0.47), \
           ("FR-R", 42, 0.48), ("FR-L", 57, 0.24), ("SR-R", 23, 0.58), ("SR-L", 52, 0.15), ("BR-R", 69, 0.40), ("BR-L", 93, 0.21), ("FC-R", 34, 0.46)
    WAYS = [name for name, _, _ in EARS]

    def room(self, name, h, *more, rate=48000):
        data = h.astype("<f4").tobytes()
        frame = 4 * h.shape[1]
        (self.tmp / name).write_bytes(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack(
            "<IHHIIHH", 16, 3, h.shape[1], rate, rate * frame, frame, 32) + b"data" + struct.pack("<I", len(data)) + data)
        return name

    def clicks(self, ahead=480, seconds=0.1, rate=48000):
        h = np.zeros((int(seconds * rate), 14))
        for i, (_, late, level) in enumerate(self.EARS):
            h[ahead + late, i] = level
        return h

    def reverberant(self, rate=48000, seconds=0.25):
        n = int(seconds * rate)
        h = self.clicks(rate // 100, seconds, rate) + 0.02 * np.random.default_rng(7).standard_normal((n, 14)) * 10 ** (-3 * np.arange(n) / n)[:, None]
        h[:rate // 100] = 0
        h[:, [2, 3, 9, 10]] = np.roll(h[:, [2, 3, 9, 10]], -(rate // 320), 0)  # the loudspeakers at the sides are 1 m closer
        return h

    def own(self, layout, sounds, *chain, wav, room="custom,1,1,30", **kw):
        return self.play(layout, sounds, *chain, "--brir-wav", wav, room=room, **kw)

    def refused(self, wav, layout, *more):
        """Why there is no sound, which the question for the tail has to tell too."""
        why = set()
        for ask in ((), ("--tail",)):
            done = self.engine("--in-layout", layout, "--brir", "custom,1,1,30", "--brir-wav", wav, *more, *ask, data=bytes(960), rate=48000, ok=False)
            self.assertEqual((done.returncode, done.stdout), (2, b""))
            why.add(done.stderr.decode().strip().splitlines()[-1])
        self.assertEqual(len(why), 1, why)
        return why.pop()

    def test_every_channel_comes_from_its_own_loudspeaker(self):
        """Each at its own time and level, all with the gain of the front pair. That holds for one that is heard long before it, too."""
        early = self.clicks()
        early[:, 2:4] = np.roll(early[:, 2:4], -400, 0)
        for wav, h in ((self.room("clicks.wav", self.clicks()), self.clicks()), (self.room("early.wav", early), early)):
            x = np.zeros(9600)
            x[1000] = 0.5
            gain = None
            for name in SEVEN.replace("LFE,", "").split(","):
                got = self.own(SEVEN, {name: x}, "--ratio", 1, "--headroom", 0, wav=wav)[:6000]
                want = np.stack([np.roll(h[:, self.WAYS.index(f"{name}-{ear}")], 1000 - 520) for ear in "LR"], 1)[:4800]
                gain = gain or got.max() / 0.25
                with self.subTest(wav=wav, name=name):
                    self.assertLess(np.abs(got[:4800] - 0.5 * gain * want).max(), 1e-7)
                    self.assertFalse(got[4800:].any())

    def test_times_and_levels_hold_at_another_rate(self):
        early = self.clicks()
        early[:, 2:4] = np.roll(early[:, 2:4], -333, 0)
        wav, x = self.room("early.wav", early), np.zeros(8820)
        x[2000] = 0.1
        heard = {name: self.own(SEVEN, {name: x}, "--ratio", 4, "--taps", 262144, wav=wav, rate=44100).T for name in ("FL", "FC", "SL", "BR")}
        n, f = 1 << 16, np.fft.rfftfreq(1 << 16, 1 / 176400)
        front, band = np.fft.rfft(heard["FL"][0], n), (f > 50) & (f < 19000)
        for name, h in heard.items():
            for ear in range(2):
                at = self.WAYS.index(f"{name}-{'LR'[ear]}")
                late, level = np.argmax(early[:, at]) - np.argmax(early[:, 0]), early[:, at].max() / 0.5
                got = (np.fft.rfft(h[ear], n) / front)[band]
                self.assertLess(np.abs(got - level * np.exp(-2j * np.pi * f[band] * late / 48000)).max(), 1e-4, (name, ear))

    def test_seven_channels_are_the_left_half(self):
        left, x = self.reverberant()[:, :7], self.music(SEVEN, 0.3)
        both = np.hstack([left, left])  # FR, SR and BR as FL, SL and BL are, the near ear first, and the centre
        a, b = (self.own(SEVEN, x, "--ratio", 2, "--taps", 262144, wav=self.room(name, h)) for name, h in (("seven.wav", left), ("both.wav", both)))
        self.assertTrue(a.any() and np.array_equal(a, b))

    def test_which_loudspeakers_stand_for_other_layouts(self):
        wav, x = self.room("own.wav", self.reverberant()), self.music("BL,BR,BC,LFE", 0.3)
        def play(layout, **names):
            return self.own(layout, {name: x[its] for name, its in names.items()}, "--ratio", 1, wav=wav)
        sides, back = play(SEVEN, SL="BL", SR="BR"), play(SEVEN, BL="BL", BR="BR")
        self.assertSame(play(FIVE, BL="BL", BR="BR"), sides, -120)  # the pair of 5.1 is at 110 degrees: closer to the sides
        self.assertSame(play("FL,FR,FC,SL,SR", SL="BL", SR="BR"), sides, -120)
        self.assertSame(play("FL,FR,BL,BR", BL="BL", BR="BR"), back, -120)  # quadraphony: at 135 degrees
        self.assertSame(play("FL,FR,FC,LFE,BC,SL,SR", BC="BC"), 0.5**0.5 * play(SEVEN, BL="BC", BR="BC"), -120)
        self.assertSame(play(SEVEN, LFE="LFE"), 0.5 * play(SEVEN, FL="LFE", FR="LFE"), -120)

    def test_the_front_pair_sounds_as_in_stereo(self):
        x = self.music("FL,FR", 0.5)
        for fs in (48000, 96000):
            wav = self.room("own.wav", self.reverberant(fs), rate=fs)
            for rate, ratio, mix in ((48000, 1, "1,1"), (44100, 1, "0.6,0.7"), (44100, 4, "0.6,0.7"), (96000, 8, "1,0.5")):
                with self.subTest(fs=fs, rate=rate, ratio=ratio):
                    x, chain, room = self.music("FL,FR", 0.5, rate), ("--ratio", ratio, "--taps", 262144), f"custom,{mix},30"
                    want = self.stereo(x["FL"], x["FR"], *chain, "--brir-wav", wav, room=room, rate=rate)
                    got, n, top = self.own(SEVEN, x, *chain, wav=wav, room=room, rate=rate), rate // 2 * ratio, rate * ratio
                    if ratio == 1:
                        self.assertSame(got, want, -130)
                        continue
                    want, got = (np.fft.irfft(np.fft.rfft(y[:n], axis=0) * (np.fft.rfftfreq(n, 1 / top) < 19500)[:, None], n, axis=0) for y in (want, got))
                    self.assertSame(got[top // 20:-top // 20], want[top // 20:-top // 20], -75)

    def test_the_share_without_the_room_is_the_mix_to_two_channels(self):
        q, wav = 0.5**0.5, self.room("own.wav", self.reverberant())
        sounds = self.music("FL,FC,SL,BR", 0.2)
        got = self.own(SEVEN, sounds, "--ratio", 1, "--headroom", 0, wav=wav, room="custom,0.000001,1,30")[:9600]
        want = np.stack([sounds["FL"] + q * (sounds["FC"] + sounds["SL"]), q * (sounds["FC"] + sounds["BR"])], 1)
        self.assertLess(np.abs(got - want).max(), 2e-6)

    def test_the_converter_has_room_for_it(self):
        for layout, channels in ((FIVE, 14), (SEVEN, 7)):
            self.assertConverterFits(layout, "--brir-wav", self.room("own.wav", self.reverberant()[:, :channels]), room="custom,1,1,30")

    def test_a_file_without_a_loudspeaker_that_is_needed_is_refused(self):
        whole = self.reverberant()
        def without(*names, channels=14):
            h = whole.copy()
            h[:, [self.WAYS.index(name) for name in names]] = 0
            return self.room("less.wav", h[:, :channels])
        cases = ((SEVEN, ("SL-L", "SL-R"), 14, "SL"), (FIVE, ("SR-L", "SR-R"), 14, "SR"), (SEVEN, ("BL-L", "BL-R", "BR-L", "BR-R", "FC-L", "FC-R"), 14, "FC, BL, BR"),
                 (FIVE, ("SL-L", "SL-R"), 7, "SL, SR"), ("FL,FR,FC,BC", ("BR-L", "BR-R"), 14, "BR"), ("FL,FR,FC", ("FC-L",), 7, "FC"))
        for layout, names, channels, missing in cases:
            with self.subTest(layout=layout, missing=missing):
                self.assertTrue(self.refused(without(*names, channels=channels), layout).endswith("needs: " + missing))
        self.assertTrue(self.own(FIVE, {"BL": self.music("BL", 0.1)["BL"]}, "--ratio", 1, wav=without("BL-L", "BL-R", "BR-L", "BR-R")).any())  # not needed
        for channels in (2, 4):
            self.assertIn("only the two loudspeakers in front", self.refused(self.room("front.wav", whole[:, :channels]), FIVE))

    def test_joins_edges_and_tail(self):
        """What is there for the built-in rooms is there for this one: a cut recording equals the whole, and the room decays."""
        for fs, layout, rate, ratio, more in ((48000, FIVE, 44100, 4, ()), (44100, SEVEN, 96000, 2, ("--edge-frames", 4096))):
            with self.subTest(layout=layout, rate=rate):
                wav = self.room("own.wav", self.reverberant(fs), rate=fs)
                chain = ("--in-layout", layout, "--ratio", ratio, "--taps", 262144, "--brir", "custom,0.9,0.8,30", "--brir-wav", wav)
                cut, edge = rate + 147, more[1] if more else 0
                first, second = self.pieces(layout, self.music(layout, 2, rate), cut)
                before, after = self.tmp / "before", self.tmp / "after"
                before.write_bytes(first), after.write_bytes(second)
                whole = self.frames(*chain, data=first + second, rate=rate) / FULL
                self.assertEqual(len(whole), 2 * rate * ratio + int(self.engine(*chain, "--tail", rate=rate).stdout))
                self.assertLess(np.abs(whole[-20:]).max(), 1e-6)
                at = (cut - rate // 50) * ratio
                a = self.frames(*chain, *more, "--lead-out", after, data=first, rate=rate) / FULL
                b = self.frames(*chain, *more, "--lead-in", before, data=second, rate=rate) / FULL
                self.assertSame(a, whole[:at + edge], -65)
                self.assertSame(b, whole[at - edge:], -65)
                other = "\x1f".join(map(str, (*chain, "--brir-dir", self.tmp, "--in-rate", rate)))
                silence = self.frames(*chain[2:6], "--in-f32", "--lead-in", before, "--lead-in-as", other, data=bytes(8 * rate), rate=rate) / FULL
                alone = self.frames(*chain, data=first, rate=rate)[at:] / FULL
                n = min(len(alone), len(silence), rate * ratio // 4)
                self.assertSame(silence[:n], alone[:n], -90)

    def test_what_is_kept_belongs_to_the_content_of_the_file(self):
        x, cache = self.music(SEVEN, 0.2, 44100), self.tmp / "cache"
        def play(h):
            return self.own(SEVEN, x, "--ratio", 4, "--taps", 262144, wav=self.room("own.wav", h), rate=44100)
        early = self.reverberant()[::-1] * 0.5
        early[300:340] += 0.8
        for h in (self.reverberant(), early):
            for path in cache.glob("brir_v*_own_*"):
                path.unlink()
            fresh = play(h)
            kept = sorted(cache.glob("brir_v*_own_*"))
            self.assertEqual(len(kept), 4)
            play(h[:, ::-1])  # under the same name
            self.assertTrue(np.array_equal(play(h), fresh))
            for path in kept:  # any of them may have had to make room
                path.unlink()
                self.assertTrue(np.array_equal(play(h), fresh), path.name)

    def test_the_longest_file_at_the_highest_rate_of_recordings(self):
        rate = 352800
        h = np.zeros((rate * 5 // 2, 14), "<f4")
        h[2000:2060] = h[-300:] = 0.1
        got = self.own(SEVEN, self.music("FL,BR", 0.05, rate), "--ratio", 1, wav=self.room("long.wav", h, rate=rate), rate=rate)
        self.assertEqual(len(got), rate // 20 + len(h) - 1 - self.told()["brir_delay_frames"] - (2000 - rate // 200))
        self.assertTrue(got[-200:].any())

    def test_dsd_and_telemetry(self):
        wav, x = self.room("own.wav", self.reverberant()), self.music(FIVE, 0.3, 44100)
        chain = ("--in-layout", FIVE, "--brir", "custom,0.8,0.9,30", "--brir-wav", wav, "--ratio", 4, "--taps", 262144)
        data = self.pieces(FIVE, x)[0]
        frames = len(self.frames(*chain, data=data))
        told = self.told()
        self.assertEqual([told["brir_" + key] for key in ("active", "room", "head", "wav", "sources", "channels", "mix", "ambience", "angle_deg")],
                         [True, "custom", None, wav, 5, 14, 0.8, 0.9, None])
        self.assertEqual(frames, 13230 * 4 + told["brir_tail_frames"])
        dsf = self.engine(*chain, "--dsd", 44100 * 256, data=data).stdout
        self.assertEqual((dsf[:4], len(dsf) - 92), (b"DSD ", -(-frames * 64 // 32768) * 8192))


class OptionTest(SurroundTest):
    def refused(self, *args, rate=48000):
        done = self.engine(*args, rate=rate, ok=False)
        self.assertEqual((done.returncode, done.stdout), (2, b""), args)
        return done.stderr.decode()

    def test_what_makes_no_sense_is_refused(self):
        room = ("--brir", "reference_room,1,1,30")
        for layout, why in (("FL,FR,XX", 'unknown channel "XX"'), ("", 'unknown channel ""'), ("FL,FR,", 'unknown channel ""'), ("fl,fr", 'unknown channel "fl"'),
                            ("FL,FR,FC,FL", "FL is there twice"), ("FC,BL,BR", "FL and FR are missing"), ("FL,FR,BL", "one channel of a pair is missing")):
            self.assertIn(why, self.refused("--in-layout", layout, *room))
        for options in ((), ("--brir", "reference_room,0,1,30"), (*room, "--brir-preview")):
            self.assertIn("without a room", self.refused("--in-layout", FIVE, *options))
        self.assertIn("44100 or more", self.refused("--in-layout", FIVE, *room, rate=32000))
        self.assertIn("Duplicate --in-layout", self.refused("--in-layout", FIVE, "--in-layout", FIVE, *room))
        for other in (("--crossfeed", "meier"), ("--conv", "x.wav"), ("--linkwitz", "80,0.7,40,0.7"), ("--xtc", "race,20,1")):
            self.assertIn("conflict", self.refused("--in-layout", FIVE, *room, *other))
        self.assertIn("--in-layout", self.engine("--help").stderr.decode())

    def test_an_input_cut_inside_a_frame_still_plays(self):
        data = self.pieces(FIVE, self.music(FIVE, 0.2))[0]
        done = self.engine("--in-layout", FIVE, "--ratio", 1, "--brir", "reference_room,1,1,30", data=data[:-4], rate=48000, ok=False)
        self.assertEqual(done.returncode, 1)
        self.assertIn(b"inside a frame", done.stderr)
        whole = self.engine("--in-layout", FIVE, "--ratio", 1, "--brir", "reference_room,1,1,30", data=data[:-24], rate=48000).stdout
        self.assertEqual(done.stdout, whole)


if __name__ == "__main__":
    unittest.main()
