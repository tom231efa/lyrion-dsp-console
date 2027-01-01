#!/usr/bin/env python3
"""Behaviour of the compiled engine. Needs numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine
"""

import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import wave

try:
    import numpy as np
except ImportError:
    np = None

ENGINE = os.environ.get("HYPER_SINC", "/opt/hifi-dsp/bin/hyper-sinc")
DSD_PLUS = os.environ.get("DSD_PLUS", "/opt/hifi-dsp/bin/dsd-plus")
READY = np is not None and os.access(ENGINE, os.X_OK)
DSD_READY = np is not None and os.access(DSD_PLUS, os.X_OK)
FULL = 2.0**31


@unittest.skipUnless(READY, "needs numpy and a hyper-sinc binary")
class EngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._dir = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._dir.name)

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()

    def engine(self, *args, data=b"", rate=44100, ok=True):
        done = subprocess.run(
            [ENGINE, "--in-rate", str(rate), "--out-bits", "32", "--threads", "4", "--cache-dir", str(self.tmp / "cache"),
             "--telemetry", str(self.tmp / "telemetry.json"), "--brir-dir", str(self.tmp), *map(str, args)],
            input=data, capture_output=True, timeout=120,
        )
        if ok:
            self.assertEqual(done.returncode, 0, done.stderr.decode())
        return done

    def frames(self, *args, **kw):
        return np.frombuffer(self.engine(*args, **kw).stdout, "<i4").reshape(-1, 2)

    @staticmethod
    def pcm(x):
        return np.round(np.clip(x, -1, 1 - 1 / FULL) * FULL).astype("<i4").tobytes()

    def impulses(self, *chain, fs):
        """Response of [output, sample] to an impulse on each input, as [input, output, sample]."""
        out = []
        for side in range(2):
            x = np.zeros((fs, 2))
            x[fs // 10, side] = 0.05
            out.append(self.frames("--ratio", 1, "--headroom", 0, *chain, data=self.pcm(x), rate=fs).T / FULL / 0.05)
        return np.stack(out)

    def noise(self, seconds, rate=44100, level=0.5):
        x = np.random.default_rng(1).standard_normal((int(seconds * rate), 2))
        return self.pcm(level * x / np.abs(x).max())


class StreamTest(EngineTest):
    def test_skipping_the_filter_delay_changes_nothing(self):
        """With the delay kept, every block is computed; cutting it off afterwards must give the same samples."""
        data = self.noise(1.5, level=1.0)
        for chain in (("--ratio", 16, "--taps", 4194304), ("--ratio", 4, "--taps", 1048576, "--force-proof"),
                      ("--ratio", 4, "--taps", 1048576, "--brir", "studio_nearfield,1,1,30")):
            with self.subTest(chain=chain):
                short, whole = self.frames(*chain, data=data), self.frames(*chain, "--no-trim-delay", data=data)
                n = int(1.5 * 44100) * chain[1]  # beyond this a room response is faded out for trimmed output only
                first = next(i for i in range(len(whole) - n) if np.array_equal(whole[i:i + 64], short[:64]) and short[:64].any())
                self.assertTrue(np.array_equal(whole[first:first + n], short[:n]))

    def test_analogue_stages_keep_their_calibration(self):
        # 1 kHz on the left and 7 kHz on the right, measured over half a second after settling.
        t = np.arange(44100) / 44100
        data = self.pcm(np.column_stack([0.35 * np.sin(2 * np.pi * t * hz) for hz in (1000, 7000)]))
        common = ("--headroom", 0, "--ratio", 4, "--taps", 65536)
        for chain, hz, channel, amplitude in (
            (("--pass-h2", "5,neg"), 2000, 0, 0.005324),  # less than the square law of 5 % at full scale: the circuit bends upwards
            (("--r2r-dac", "tda1541a,nos,1,0.5,0.5"), 37100, 1, 0.04293),
            (("--turntable", "garrard_spu,0.75,0.45,0.80,1,0.35,0.30", "--turntable-seed", 123), 1000, 0, 0.2961),
        ):
            with self.subTest(chain=chain):
                x = self.frames(*common, *chain, data=data)[44100:-44100, channel] / FULL
                self.assertEqual(len(x), 88200)
                level = 2 * abs(np.fft.rfft(x)[hz // 2]) / len(x)
                self.assertAlmostEqual(level, amplitude, delta=amplitude * 0.05)

        b = self.engine(*common, "--out-bits", 24, "--shaper", "ns192", data=data).stdout
        a = np.frombuffer(b, np.uint8).reshape(-1, 2, 3).astype(np.int32)
        x = (a[..., 0] << 8 | a[..., 1] << 16 | a[..., 2] << 24) / FULL
        power = abs(np.fft.rfft(x[44100:-44100, 0])) ** 2
        self.assertLess(power[2000:4000].mean(), 0.05 * power[-3000:].mean())

    def test_quiet_prefix_keeps_the_second_stage_history(self):
        chain = ("--ratio", 16, "--taps", 262144, "--pass-h2", "0.5,neg")
        data = self.noise(0.2)
        trimmed = self.engine(*chain, data=data).stdout
        whole = self.engine(*chain, "--no-trim-delay", data=data).stdout
        self.assertEqual(len(trimmed), len(data) * 16)
        self.assertTrue(trimmed in whole)

    def test_truncated_neighbour_is_discarded_as_a_whole(self):
        broken, data = self.tmp / "partial.pcm", self.noise(0.25)
        broken.write_bytes(data + b"x")
        plain = self.engine("--ratio", 1, data=data).stdout
        for option in ("--lead-in", "--lead-out"):
            with self.subTest(option=option):
                self.assertTrue(self.engine("--ratio", 1, option, broken, data=data).stdout == plain)

    def test_thread_count_does_not_matter(self):
        data = self.noise(1.0)
        chain = ("--ratio", 8, "--taps", 1048576, "--rme-loudness", "7,7,-30,-38", "--brir", "reference_room,1,1,30",
                 "--loudness-match", "1,0,na,-18,na,off")
        one, many = self.frames(*chain, "--threads", 1, data=data), self.frames(*chain, "--threads", 7, data=data)
        self.assertTrue(np.array_equal(one, many))

    def test_announced_room_tail_is_exact(self):
        """DSF headers are written from this number before the first sample exists."""
        ir = np.zeros((9000, 4))
        ir[300], ir[330] = (0.5, 0, 0, 0.5), (0, 0.3, 0.3, 0)
        ir[330:] += 0.02 * np.random.default_rng(2).standard_normal((8670, 4)) * np.exp(-np.arange(8670) / 1500)[:, None]
        for name, channels in (("room.wav", 4), ("correction.wav", 2)):
            with wave.open(str(self.tmp / name), "wb") as w:
                w.setparams((channels, 2, 48000, 0, "NONE", ""))
                w.writeframes((ir[:, :channels] * 32767).astype("<i2").tobytes())
        for rate in (44100, 48000):
            data = self.noise(0.5, rate)
            for room in ("studio_nearfield", "concert_hall", "custom"):
                for ratio in (4, 16):
                    chain = ["--ratio", ratio, "--taps", 1048576, "--brir", f"{room},1,1,30"]
                    if room == "custom":
                        chain += ["--brir-wav", "room.wav"]
                    with self.subTest(rate=rate, room=room, ratio=ratio):
                        tail = int(self.engine(*chain, "--tail", rate=rate).stdout)
                        self.assertEqual(len(self.frames(*chain, data=data, rate=rate)), rate // 2 * ratio + tail)
        for rate in (22050, 44100, 48000, 96000):
            chain = ("--ratio", 4, "--taps", 262144, "--conv", self.tmp / "correction.wav")
            with self.subTest(correction=rate):
                tail = int(self.engine(*chain, "--tail", rate=rate).stdout)
                self.assertGreater(tail, 4 * 9000 * rate // 48000 - 5)
                self.assertEqual(len(self.frames(*chain, data=self.noise(0.5, rate), rate=rate)), rate // 2 * 4 + tail)

    def test_speed_reading_holds_while_the_player_stops_and_starts(self):
        """The first 12 s of input only fill the filter history at almost no cost; pauses are the player's."""
        source, report = self.tmp / "source.pcm", self.tmp / "telemetry.json"
        source.write_bytes(self.noise(24.0))
        second = 4 * 44100 * 8
        with source.open("rb") as stdin, subprocess.Popen(
            [ENGINE, "--in-rate", "44100", "--out-bits", "32", "--threads", "4", "--cache-dir", str(self.tmp / "cache"),
             "--telemetry", str(report), "--ratio", "4", "--taps", "4194304"], stdin=stdin, stdout=subprocess.PIPE,
        ) as engine:
            limit = threading.Timer(60, engine.kill)
            limit.start()
            for pause in (1.2, 1.2, 0.3):
                engine.stdout.read(2 * second)
                time.sleep(pause)
            midway = json.loads(report.read_text())
            while engine.stdout.read(second):
                pass
            limit.cancel()
        self.assertEqual(engine.returncode, 0)
        final = json.loads(report.read_text())
        self.assertEqual((midway["tel_state"], final["tel_state"]), ("running", "final"))
        self.assertLess(final["realtime_factor"], 24 / 2.7)
        self.assertGreater(final["dsp_realtime_factor"], 2 * final["realtime_factor"])
        self.assertLess(abs(np.log2(midway["dsp_realtime_factor"] / final["dsp_realtime_factor"])), 1)

    def test_wav_header_is_a_whole_number_of_frames(self):
        """Squeezelite drops the end of a track when a frame straddles the end of its buffer."""
        data = self.noise(0.1)
        for bits in (24, 32):
            chain = ("--ratio", 1, "--taps", 256, "--out-bits", bits)
            out = self.engine(*chain, "--wav-header", data=data).stdout
            start = out.index(b"data") + 8
            self.assertEqual(start % (2 * bits // 8), 0)
            self.assertEqual(out[start:], self.engine(*chain, data=data).stdout)

    def test_input_cut_inside_a_frame_still_plays(self):
        data = self.noise(1.0)
        chain = ("--ratio", 4, "--taps", 1048576)
        broken = self.engine(*chain, data=data + b"x", ok=False)
        self.assertEqual(broken.returncode, 1)
        self.assertEqual(broken.stdout, self.engine(*chain, data=data).stdout)

    def test_half_read_equaliser_lines_are_reported(self):
        rules = self.tmp / "peq.txt"
        for text, said in (("Gain 5.5 dB Q 0.7", False), ("Gain 5.5 dB Q 0.7 # note", False), ("Gain 5,5 dB Q 0.7", True), ("Gain 5.5 dB BW Oct 1", False), ("Gain 5.5 dB S 1", True)):
            rules.write_text(f"Filter 1: ON PK Fc 1000 Hz {text}\r\n")
            done = self.engine("--ratio", 2, "--taps", 8192, "--peq", rules, data=self.noise(0.05))
            self.assertEqual(b"PEQ line" in done.stderr, said, text)

    def test_music_goes_on_without_a_bad_room_correction_file(self):
        bad = self.tmp / "bad.wav"
        taps = np.zeros(4000, "<f4")
        taps[0], taps[100] = 1.0, np.nan
        body = taps.tobytes()
        head = (b"RIFF" + (36 + len(body)).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little")
                + (3).to_bytes(2, "little") + (1).to_bytes(2, "little") + (44100).to_bytes(4, "little")
                + (176400).to_bytes(4, "little") + (4).to_bytes(2, "little") + (32).to_bytes(2, "little")
                + b"data" + len(body).to_bytes(4, "little"))
        bad.write_bytes(head + body)
        chain, data = ("--ratio", 4, "--taps", 1048576), self.noise(0.2)
        self.assertEqual(self.engine(*chain, "--conv", bad, data=data).stdout, self.engine(*chain, data=data).stdout)


class RoomTest(EngineTest):
    """The synthetic rooms against six measured listening rooms (IoSR, Surrey A/B/D, WDR CR1/CR7, loudspeakers at +-30
    degrees). Direct sound = up to 2.5 ms after the onset; early = up to 80 ms. This code gives for the measured rooms:
    direct-to-room energy near ear 4.2..10.6 dB, far ear -3.7..0.9, phantom centre 2.1..8.0; early coherence of the
    phantom centre 0.65..0.78, without the direct sound 0.29..0.55. The limits add a margin for the larger rooms."""

    FS = 48000

    def response(self, room, head, mix="1,1", angle=30, fs=FS):
        """Impulse responses [loudspeaker, ear, sample], starting 1 ms before the first arrival."""
        h = self.impulses("--brir", f"{room},{mix},{angle}", "--brir-head", head, fs=fs)
        level = np.abs(h[0, 0])
        return h[:, :, int(np.argmax(level > 0.2 * level.max())) - fs // 1000:]

    def coherence(self, left, right):
        """Interaural cross-correlation maximum within 1 ms, mean of the 500, 1000 and 2000 Hz octaves."""
        n = 2 * len(left)
        f = np.fft.rfftfreq(n, 1 / self.FS)
        out = []
        for centre in (500, 1000, 2000):
            band = (f > centre / 2**0.5) & (f < centre * 2**0.5)
            a, b = np.fft.rfft(left, n) * band, np.fft.rfft(right, n) * band
            c = np.fft.irfft(np.conj(a) * b, n)
            power = np.fft.irfft(np.abs(a) ** 2, n)[0] * np.fft.irfft(np.abs(b) ** 2, n)[0]
            out.append(max(c[:49].max(), c[-48:].max()) / power**0.5)
        return float(np.mean(out))

    def direct_to_room(self, h):
        spec = np.fft.rfft(h)
        f = np.fft.rfftfreq(len(h), 1 / self.FS)
        h = np.fft.irfft(spec * ((f > 200) & (f < 16000)), len(h))
        return float(10 * np.log10(np.sum(h[:168] ** 2) / np.sum(h[168:] ** 2)))

    def test_rooms_match_measured_listening_rooms(self):
        early = 48 + 3840
        for head in ("ku100", "fabian"):
            for room in ("studio_nearfield", "reference_room", "jazz_salon", "concert_hall"):
                with self.subTest(room=room, head=head):
                    h = self.response(room, head)
                    centre = h[0] + h[1]
                    self.assertTrue(4 < self.direct_to_room(h[0, 0]) < 13, "near ear, direct to room energy")
                    self.assertTrue(-4 < self.direct_to_room(h[0, 1]) < 2, "far ear, direct to room energy")
                    for ear in centre:
                        self.assertTrue(2 < self.direct_to_room(ear) < 10.5, "phantom centre, direct to room energy")
                    self.assertTrue(0.6 < self.coherence(*centre[:, :early]) < 0.85, "phantom centre, early coherence")
                    self.assertTrue(0.18 < self.coherence(*centre[:, 168:early]) < 0.6, "phantom centre, reflections only")

    def test_a_centred_voice_holds_together_at_every_angle(self):
        """The loudspeaker angles at which the two arrivals agree least; the panel allows 15 to 45 degrees."""
        for room, head, angles in (("reference_room", "ku100", (22, 24, 26)), ("jazz_salon", "ku100", (23, 26)), ("jazz_salon", "fabian", (26, 27))):
            for angle in angles:
                with self.subTest(room=room, head=head, angle=angle):
                    centre = self.response(room, head, angle=angle).sum(0)[:, :48 + 3840]
                    self.assertTrue(0.6 < self.coherence(*centre) < 0.85, "early coherence")
                    self.assertTrue(0.18 < self.coherence(*centre[:, 168:]) < 0.6, "reflections only")

    @staticmethod
    def time_difference(near, far, fs, whiten=False):
        """Microseconds by which the direct sound reaches the far ear later; `whiten` counts every frequency equally."""
        n, direct = fs // 10, fs * 7 // 2000
        f = np.fft.rfftfreq(n, 1 / fs)
        cross = np.fft.rfft(far[:direct], n) * np.conj(np.fft.rfft(near[:direct], n)) * ((f > 100) & (f < 1500))
        if whiten:
            cross /= np.abs(cross) + 1e-30
        return int(np.argmax(np.fft.irfft(cross, 16 * n)[: 16 * fs // 1000])) / 16 / fs * 1e6

    @staticmethod
    def bands(ear, fs, per_octave, lo, hi):
        """Level in dB at log-spaced frequencies, averaged over 1/per_octave octave."""
        power = np.abs(np.fft.rfft(ear, 2 * fs)) ** 2
        f = np.fft.rfftfreq(2 * fs, 1 / fs)
        half = 2 ** (0.5 / per_octave)
        centres = lo * 2 ** np.arange(0, np.log2(hi / lo), 0.5 / per_octave)
        return np.array([10 * np.log10(power[(f >= c / half) & (f < c * half)].mean()) for c in centres])

    def test_direct_sound_points_at_the_loudspeaker(self):
        for head in ("ku100", "fabian"):
            h = self.response("reference_room", head)
            for side in range(2):
                with self.subTest(head=head, side=side):
                    near, far = h[side, side, :168], h[side, 1 - side, :168]
                    self.assertTrue(6 < 10 * np.log10(np.sum(near**2) / np.sum(far**2)) < 15, "level difference")
                    lag = self.time_difference(near, far, self.FS)
                    self.assertTrue(230 < lag < 400, f"time difference {lag:.0f} us")

    def test_direct_sound_keeps_the_detail_of_the_measured_heads(self):
        """Loudspeakers at 30 degrees, read from the original responses (SADIE II subject D1, FABIAN), each ear relative to
        its own diffuse field: level difference between the ears in sixths of an octave from 1 kHz up in steps of a third,
        and interaural delay from the phase between 100 and 1500 Hz."""
        measured = {
            ("ku100", 0): (308.8, [7.8, 6.5, 5.3, 6.6, 10.2, 9.8, 12.7, 12.4, 10.5, 15.4, 6.9, 10.4, 15.9]),
            ("ku100", 1): (322.1, [8.7, 7.7, 6.2, 7.4, 11.2, 11.5, 14.1, 12.7, 8.5, 21.4, 18.9, 12.2, 15.4]),
            ("fabian", 0): (278.3, [9.1, 6.3, 5.2, 6.4, 8.3, 6.7, 8.7, 10.3, 5.7, 15.3, 13.2, 13.9, 12.4]),
            ("fabian", 1): (314.0, [9.3, 7.8, 5.9, 5.0, 8.9, 7.8, 10.4, 12.0, 14.8, 4.1, 14.1, 3.4, 9.5]),
        }
        for head in ("ku100", "fabian"):
            h = self.response("reference_room", head, mix="1,0")
            for side in range(2):
                with self.subTest(head=head, side=side):
                    lag, level = measured[head, side]
                    near, far = h[side, side], h[side, 1 - side]
                    gap = (self.bands(near, self.FS, 6, 1000, 17000) - self.bands(far, self.FS, 6, 1000, 17000))[::4] - level
                    self.assertLess(np.abs(gap - gap.mean()).max(), 0.6)  # the ears are trimmed as a whole, to centre mono
                    self.assertAlmostEqual(self.time_difference(near, far, self.FS, whiten=True), lag, delta=5)

    def test_level_difference_of_the_measured_heads_is_kept_whole(self):
        """The same reading from 250 Hz up at other angles, an equal shift of all frequencies included."""
        measured = {
            ("fabian", 18): ([1.0, 1.1, 1.4, 1.9, 2.5, 3.9, 5.5, 2.7, 3.7, 4.9, 4.7, 3.7, 4.2, 5.4, 3.0, 3.9, 8.3, 12.5, 11.3],
                             [1.3, 1.4, 1.7, 2.2, 2.7, 3.9, 5.9, 3.9, 4.5, 3.6, 5.3, 5.4, 5.2, 8.1, 10.5, 3.6, 8.8, 2.8, 6.0]),
            ("ku100", 45): ([2.0, 2.8, 3.8, 4.9, 6.2, 8.4, 12.3, 13.9, 10.4, 7.8, 9.7, 16.7, 15.6, 17.4, 14.8, 23.1, 15.5, 10.6, 15.7],
                            [2.3, 2.9, 3.7, 5.0, 6.8, 8.6, 12.2, 15.7, 12.0, 9.2, 9.9, 16.8, 17.5, 16.6, 13.3, 23.0, 25.1, 16.2, 17.7]),
        }
        for (head, angle), sides in measured.items():
            for room in ("reference_room", "jazz_salon"):
                h = self.response(room, head, mix="1,0", angle=angle)
                for side, level in enumerate(sides):
                    with self.subTest(head=head, angle=angle, room=room, side=side):
                        near, far = (self.bands(h[side, ear], self.FS, 6, 250, 17000)[::4] for ear in (side, 1 - side))
                        self.assertLess(np.mean((near - far - level) ** 2) ** 0.5, 0.5)

    @staticmethod
    def octaves(h, lo, hi, fs=FS):
        n = 2 * h.shape[-1]
        f = np.fft.rfftfreq(n, 1 / fs)
        return np.fft.irfft(np.fft.rfft(h, n) * ((f > lo) & (f < hi)), n)[..., : h.shape[-1]]

    def test_first_reflections_are_not_bare_echoes(self):
        """Seven measured rooms (WDR control rooms and studios, Surrey A/B/D) with this code: kurtosis from 4 to 20 ms 3.1 to
        20.2, which is 3 for noise and large for single spikes; strongest half millisecond around the floor reflection of the
        two studios, 1 to 8 kHz, 6.7 and 8.4 dB below the direct sound, and echo density there at 30 ms 0.70 and 0.73."""
        for head in ("ku100", "fabian"):
            for room in ("studio_nearfield", "reference_room", "jazz_salon", "concert_hall"):
                with self.subTest(room=room, head=head):
                    h = self.response(room, head)
                    part = h[..., 48 + 192:48 + 960]
                    self.assertLess(np.mean(np.mean(part**4, -1) / np.mean(part**2, -1) ** 2), 21)
                    if room == "concert_hall":
                        energy = np.sum(self.octaves(h, 1000, 8000) ** 2, 1)
                        for x in energy:
                            x = np.convolve(x, np.ones(24), "valid")
                            self.assertLess(10 * np.log10(x[48 + 24:48 + 96].max() / x[:96].max()), -5)
                        window = h[..., 48 + 960:48 + 1920]
                        crossing = np.mean(np.abs(window) > window.std(-1, keepdims=True)) / 0.3173
                        self.assertGreater(crossing, 0.68)

    def decay_time(self, band):
        level = np.sum(band**2, (0, 1))
        level = np.cumsum(level[::-1])[::-1]
        level = 10 * np.log10(level[48:] / level[48])
        part = np.flatnonzero((level < -5) & (level > -25))
        return -60 / np.polyfit(part / self.FS, level[part], 1)[0]

    def test_reverberation_follows_the_measured_rooms_over_frequency(self):
        """Reverberation time relative to 1 kHz with this code: control rooms 0.88 and 1.12 at 8 kHz; small and large studio
        0.67 and 0.52 at 8 kHz, 0.49 and 0.28 at 16 kHz."""
        for room, hz, low, high in (("studio_nearfield", 8000, 0.8, 1.2), ("reference_room", 8000, 0.8, 1.2),
                                    ("concert_hall", 8000, 0.5, 0.7), ("concert_hall", 16000, 0.25, 0.5)):
            with self.subTest(room=room, hz=hz):
                h = self.response(room, "ku100")
                self.assertTrue(low < self.decay_time(self.octaves(h, hz / 2**0.5, hz * 2**0.5))
                                / self.decay_time(self.octaves(h, 1000 / 2**0.5, 1000 * 2**0.5)) < high)

    def test_reference_room_early_energy_and_decay(self):
        """WDR CR7, KU100 facing forward, both monitor measurements. Times relative to the first arrival."""
        h = self.response("reference_room", "ku100")
        power = np.sum(self.octaves(h, 200, 16000) ** 2, (0, 1))
        for ms, measured in ((2.5, 4.54), (50, 16.76), (80, 23.46)):
            with self.subTest(split_ms=ms):
                cut = 48 + int(ms * 48)
                self.assertAlmostEqual(10 * np.log10(power[:cut].sum() / power[cut:].sum()), measured, delta=0.6)
        early = h[..., 48:48 + 960]
        density = np.mean(np.abs(early) > early.std(-1, keepdims=True)) / 0.31731
        self.assertAlmostEqual(density, 0.411, delta=0.05)
        part = early[..., 192:]
        kurtosis = np.mean(np.mean(part**4, -1) / np.mean(part**2, -1)**2)
        self.assertAlmostEqual(kurtosis, 4.614, delta=1)
        late = h[..., 1008:1968]
        self.assertAlmostEqual(np.mean(np.abs(late) > late.std(-1, keepdims=True)) / 0.31731, 0.959, delta=0.025)
        energy = np.sum(self.octaves(h[0], 1000, 8000) ** 2, 0)
        half_ms = np.convolve(energy, np.ones(24), "valid")
        for start, end, measured in ((24, 96, -9.23), (96, 288, -12.97)):
            with self.subTest(start=start):
                peak = half_ms[48 + start:48 + end].max()
                self.assertAlmostEqual(10 * np.log10(peak / half_ms[:96].max()), measured, delta=1.5 if start == 24 else 1)
        # At 75% the direct sound is unchanged. The 2–6 ms peak should follow the
        # ambience gain (inferred from the separated arrivals, no 75% CR7 recording).
        daily = self.response("reference_room", "ku100", mix="1,0.75")
        daily_power = np.sum(self.octaves(daily[0], 1000, 8000) ** 2, 0)
        daily_peak = np.convolve(daily_power, np.ones(24), "valid")
        self.assertAlmostEqual(10 * np.log10(daily_peak[144:336].max() / daily_peak[:96].max()),
                               -12.97 + 20 * np.log10(0.75), delta=0.6)
        # Use the same third-order octave filters as the CR7 decay measurement. Sharp FFT
        # cuts ring long enough to bias the slope in the lowest band of this short room.
        n = 2 * h.shape[-1]
        f = np.fft.rfftfreq(n, 1 / self.FS)
        spectrum = np.fft.rfft(h, n)
        times = []
        for hz in (250, 500, 1000, 2000, 4000):
            u = np.maximum(f / hz, 1e-30)
            weight = 1 / np.sqrt(1 + (2**0.5 * (u - 1 / u))**6)
            times.append(self.decay_time(np.fft.irfft(spectrum * weight, n)[..., :h.shape[-1]]))
        self.assertAlmostEqual(np.mean(times), 0.248, delta=0.02)

    def test_room_off_axis_balance_and_reflections(self):
        # Neutrality guard inferred from the earlier KU100 mix. York does not measure 18 degrees.
        h = self.response("studio_nearfield", "ku100", angle=18)
        f = np.fft.rfftfreq(131072, 1 / self.FS)
        p = (np.abs(np.fft.rfft(h, 131072))**2).mean((0, 1))
        mid = [200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000]
        edge = 2 ** (1 / 6)
        levels = [10 * np.log10(p[(f >= hz / edge) & (f < hz * edge)].mean()) for hz in mid]
        self.assertLess(np.ptp(levels), 2.30)
        # Same measured-room limit as at 30 degrees, including the strongest seat reflections.
        h = self.response("concert_hall", "fabian", angle=29)[..., 240:1008]
        self.assertLess(np.mean(np.mean(h**4, -1) / np.mean(h**2, -1)**2), 21)

    def test_room_high_frequency_envelope_delay(self):
        """Near to far ear delay in microseconds, from the diffuse-field normalised D1 and FABIAN HRIRs."""
        n = 4096
        f = np.fft.rfftfreq(n, 1 / self.FS)
        cases = [("reference_room", "ku100", 44, 0, (413, 387)), ("reference_room", "fabian", 16, 0, (144, 153))]
        for room in ("studio_nearfield", "reference_room", "jazz_salon", "concert_hall"):
            cases.extend([(room, "ku100", 30, 0, (296, 253)), (room, "fabian", 44, 1, (373, 422))])
        for room, head, angle, side, measured in cases:
            h = self.response(room, head, mix="1,0", angle=angle)[side]
            for (lo, hi), lag in zip(((4000, 8000), (8000, 14000)), measured):
                with self.subTest(room=room, head=head, angle=angle, side=side, hz=lo):
                    band = np.fft.rfft(h, n) * ((f >= lo) & (f <= hi))
                    envelope = np.abs(np.fft.ifft(band, 4 * n))
                    a, b = np.fft.rfft(envelope)
                    cross = np.fft.irfft(a.conj() * b if side == 0 else b.conj() * a, 32 * n)
                    delay = np.argmax(cross[:32 * self.FS // 1000]) * 1e6 / (32 * self.FS)
                    self.assertAlmostEqual(delay, lag, delta=12 if head == "fabian" else 18)

    def test_direct_sound_of_an_imported_room_is_the_first_arrival(self):
        """A reflection stronger than the direct sound, or noise ahead of it, leaves the direct sound as it is."""
        pulse, start = np.hanning(9)[1:-1], 720
        def direct_only(name, reflection, noise):
            x = np.zeros((4800, 4))
            for ear, (lag, level, share) in enumerate(((0, 0.5, 1), (14, 0.2, 0.7), (14, 0.2, 0.7), (0, 0.5, 1))):
                x[start + lag:start + lag + 7, ear] = level * pulse
                x[start + 160 + lag:start + 167 + lag, ear] = reflection * share * pulse
            x[:start - 170] += noise * np.sin(np.arange(start - 170) / 4.5)[:, None]
            with wave.open(str(self.tmp / name), "wb") as w:
                w.setparams((4, 2, self.FS, 0, "NONE", ""))
                w.writeframes((x * 32767).round().astype("<i2").tobytes())
            h = self.impulses("--brir", "custom,1,0,30", "--brir-wav", name, fs=self.FS)
            first = int(np.argmax(np.abs(h[0, 0])))
            return h[:, :, first - 240:first + 480] / h[0, 0, first]
        plain = direct_only("plain.wav", 0.2, 0)
        self.assertAlmostEqual(np.abs(plain[0, 1]).max(), 0.4, delta=0.01)
        for case in (("strong.wav", 0.575, 0), ("noisy.wav", 0.2, 0.0002), ("noisier.wav", 0.2, 0.015)):
            with self.subTest(case=case):
                self.assertLess(np.abs(direct_only(*case) - plain).max(), 0.04)

    def test_room_is_the_same_at_every_rate_and_follows_the_angle(self):
        low, high = (self.response("reference_room", "ku100", angle=45, fs=fs) for fs in (48000, 192000))
        for ear in range(2):
            gap = self.bands(low[0, ear], 48000, 3, 100, 16000) - self.bands(high[0, ear], 192000, 3, 100, 16000)
            self.assertLess(np.abs(gap).max(), 0.6)
        half = [self.bands(self.response("concert_hall", "fabian", mix="0.5,1", angle=28, fs=fs)[0, 0], fs, 3, 100, 16000) for fs in (44100, 48000)]
        self.assertLess(np.abs(half[0] - half[1]).max(), 0.3)
        lag = {fs: self.time_difference(h[0, 0], h[0, 1], fs) for fs, h in ((48000, low), (192000, high))}
        self.assertLess(abs(lag[48000] - lag[192000]), 10)
        narrow = self.response("reference_room", "ku100", angle=15)
        self.assertTrue(80 < self.time_difference(narrow[0, 0], narrow[0, 1], self.FS) < 230)
        self.assertTrue(400 < lag[48000] < 600, f"time difference {lag[48000]:.0f} us")

    def test_a_kept_room_sounds_the_same(self):
        """The level of a room is kept as well as the room. It must neither differ nor be taken for that of another one."""
        def played(room):
            return self.frames("--ratio", 1, "--brir", room, data=self.noise(0.3, level=0.1))
        rooms = "studio_nearfield,1,1,30", "studio_nearfield,1,0.5,30", "studio_nearfield,1,1,40"
        def there():
            return set((self.tmp / "cache").glob("brir_v*_level_*.bin"))
        before = there()
        first = [played(room) for room in rooms]
        kept = there() - before
        self.assertEqual(len(kept), 3)
        for spoilt in (lambda b: b, lambda b: b[:20], lambda b: bytes(len(b)), lambda b: b[:48] + bytes(8) + b[56:]):
            for path in kept:
                path.write_bytes(spoilt(path.read_bytes()))
            for room, sound in zip(rooms, first):
                self.assertTrue(np.array_equal(played(room), sound))
        # Nor does a damaged room leave behind anything that would outlast it.
        for path in kept:
            path.rename(self.tmp / path.name)
        paths = list((self.tmp / "cache").glob("brir_v*_a3000_fs44100.bin"))
        self.assertTrue(paths)
        for path in paths:
            good = path.read_bytes()
            try:
                path.write_bytes(good[:36] + np.full((len(good) - 36) // 8, 9.0).tobytes())
                self.engine("--ratio", 1, "--brir", rooms[0], data=bytes(800), ok=False)
            finally:
                path.write_bytes(good)
        self.assertTrue(np.array_equal(played(rooms[0]), first[0]))

    def test_keeping_a_room_does_not_hold_up_the_sound(self):
        """What takes longer to write than to work out again is written after the first output."""
        source, cache = self.tmp / "source.pcm", self.tmp / "late"
        chain = [ENGINE, "--in-rate", "44100", "--cache-dir", str(cache), "--loudness-match", "1,0,na,-18,na,off"]
        source.write_bytes(self.noise(3.0, level=0.1))
        # After this end of another track the first piece is 55 frames long. It has to arrive even if the next one is still to come.
        with subprocess.Popen([*chain, "--ratio", "1", "--taps", "1048576", "--out-bits", "24", "--wav-header", "--lead-in", str(source),
                               "--brir", "jazz_salon,0.8,1,30"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as engine:
            self.assertTrue(select.select([engine.stdout], [], [], 30)[0])
            self.assertEqual(len(os.read(engine.stdout.fileno(), 65536)), 72 + 6 * 55)
            engine.stdin.write(self.noise(0.5, level=0.1))
            engine.stdin.close()
            self.assertTrue(engine.stdout.read())
        self.assertEqual(engine.returncode, 0)
        for path in cache.glob("*spectrum*"):
            path.unlink()
        source.write_bytes(self.noise(1.0, level=0.1))
        with source.open("rb") as stdin, subprocess.Popen([*chain, "--ratio", "16", "--taps", "26368", "--out-bits", "32",
                                                           "--brir", "studio_nearfield,0.8,1,30"], stdin=stdin, stdout=subprocess.PIPE) as engine:
            self.assertTrue(select.select([engine.stdout], [], [], 30)[0])  # now it waits for somebody to read the rest
            self.assertEqual(list(cache.glob("*spectrum*")), [])
            self.assertTrue(engine.stdout.read())
        self.assertEqual(engine.returncode, 0)
        self.assertEqual(len(list(cache.glob("*spectrum*.bin"))), 1)

    def test_partial_room_mix_has_no_deep_notch(self):
        """The dry share must meet the near ear's direct sound in time, or the presence range is hollowed out."""
        for head, room, angle in (("ku100", "reference_room", 30), ("ku100", "studio_nearfield", 45), ("fabian", "jazz_salon", 15)):
            with self.subTest(head=head, room=room, angle=angle):
                ear = self.response(room, head, mix="0.5,0.5", angle=angle)[0, 0]
                self.assertGreater(self.bands(ear, self.FS, 6, 1000, 14000).min(), -7)

    def test_partial_room_mix_changes_smoothly_with_the_angle(self):
        """Between these pairs, a hundredth of a degree apart, the time of the direct sound passes the middle of a sample."""
        for room, fs, angles in (("reference_room", 48000, (23.06, 23.07)), ("reference_room", 44100, (25.15, 25.16)), ("concert_hall", 48000, (43.83, 43.84))):
            with self.subTest(room=room, fs=fs):
                a, b = (self.response(room, "fabian", mix="0.5,0.5", angle=angle, fs=fs)[1, 1] for angle in angles)
                self.assertLess(np.abs(self.bands(a, fs, 6, 1000, 17000) - self.bands(b, fs, 6, 1000, 17000)).max(), 0.2)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js for the panel preview")
    def test_panel_curve_is_the_smoothed_response(self):
        """Every point of the panel's chart and its readings against the response: power of both loudspeakers and ears, averaged
        over logarithmic frequency under a raised cosine that is a sixth of an octave wide at half height."""
        rng, x = np.random.default_rng(5), np.zeros((9600, 4))
        x[300:] = 0.1 * rng.standard_normal((9300, 4)) * 10 ** (-np.arange(9300) / 4000)[:, None]
        for ear, lag in enumerate((0, 14, 14, 0)):
            x[240 + lag, ear] = 0.8 if lag == 0 else 0.4
        with wave.open(str(self.tmp / "own.wav"), "wb") as w:
            w.setparams((4, 2, self.FS, 0, "NONE", ""))
            w.writeframes((x.clip(-1, 1) * 32767).round().astype("<i2").tobytes())
        js = (Path(__file__).resolve().parents[1] / "web/dsp_app/static/brir_preview.js").read_text()
        for room, option, fs in (("reference_room", ("--brir-head", "ku100"), 176400), ("concert_hall", ("--brir-head", "fabian"), 44100),
                                 ("custom", ("--brir-wav", "own.wav"), 44100)):
            top = min(80000, fs / 2)
            hz = np.r_[20 * (top / 20) ** (np.arange(181) / 180), [20, 20000], [45000] if top > 45000 else []]
            data = self.engine("--ratio", 1, "--brir", f"{room},1,1,30", *option, "--brir-preview", rate=fs).stdout.decode()
            mixes = ((1, 1), (1, 0.75), (0.5, 0.5))
            state = json.dumps({"enabled": True, "room": room, "head": option[1], "wav_file": option[1], "angle_deg": 30})
            code = f"""{js}
                const st = {state}, hz = {hz.tolist()};
                BRIR_PREVIEW_CACHE.set(brirPreviewKey(st, {fs}), {data});
                process.stdout.write(JSON.stringify({json.dumps(mixes)}.map(([mix, ambience]) => hz.map(brirPrepareCurve({{ ...st, mix, ambience }}, {fs}).fn))));"""
            script = self.tmp / "curve.js"
            script.write_text(code)
            drawn = json.loads(subprocess.check_output(["node", str(script)], timeout=20))
            for mix, curve in zip(mixes, drawn):
                h = self.impulses("--brir", f"{room},{mix[0]},{mix[1]},30", *option, fs=fs)
                n = 2 ** int(np.ceil(np.log2(8 * fs)))
                power, f = np.sum(np.abs(np.fft.rfft(h, n)) ** 2, (0, 1)) / 2, np.fft.rfftfreq(n, 1 / fs)
                want = []
                for c in hz:
                    part = slice(*np.searchsorted(f, (c * 2 ** (-1 / 6), c * 2 ** (1 / 6))))
                    weight = (1 + np.cos(6 * np.pi * np.log2(f[part] / c))) / f[part]
                    want.append(10 * np.log10(np.sum(weight * power[part]) / np.sum(weight)))
                with self.subTest(room=room, mix=mix):
                    np.testing.assert_allclose(curve, want, atol=0.1)

    def test_centred_sound_is_balanced(self):
        for room in ("reference_room", "concert_hall"):
            h = self.response(room, "ku100")
            left, right = (np.sum(ear**2) for ear in h[0] + h[1])
            self.assertLess(abs(10 * np.log10(left / right)), 1.0)


class FieldTest(EngineTest):
    """Sound-field effects, measured with impulses at 48 kHz."""

    FS = 48000

    def spectra(self, *chain):
        h = self.impulses(*chain, fs=self.FS)
        return np.fft.rfftfreq(h.shape[2], 1 / self.FS), np.fft.rfft(h)

    # MIT KEMAR (Gardner & Martin 1994), which the engine's table does not include: a loudspeaker 15 degrees off centre
    # reaches the far ear at these frequencies (Hz) this much weaker (dB) and later (us) than the near ear.
    KEMAR = np.array([(500, 1.48, 204.7), (700, 2.63, 177.6), (1000, 4.58, 168.1), (2000, 5.04, 140.2), (2800, 1.90, 144.1), (3500, 6.10, 129.7)]).T

    def separation(self, f, h, shift=0.0):
        """Own ear over other ear in dB at the KEMAR frequencies, for a sound in one channel only. shift: head, metres."""
        hz, loss, delay = self.KEMAR
        at = [np.argmin(np.abs(f - v)) for v in hz]
        out = []
        for side in (1, -1):  # moving sideways makes one path difference longer and the other shorter
            path = 10 ** (-loss / 20) * np.exp(-2j * np.pi * hz * (delay * 1e-6 + side * 2 * shift * np.sin(np.pi / 12) / 343))
            back = 10 ** (-loss / 20) * np.exp(-2j * np.pi * hz * (delay * 1e-6 - side * 2 * shift * np.sin(np.pi / 12) / 343))
            out.append(20 * np.log10(np.abs(h[0, 0, at] + back * h[0, 1, at]) / np.abs(h[0, 1, at] + path * h[0, 0, at])))
        return np.min(out, axis=0)

    def centre(self, f, h):
        """Level of a sound common to both channels between 20 Hz and 8 kHz, dB without the automatic attenuation."""
        level = 20 * np.log10(np.abs(h[0, 0] + h[0, 1]))
        return level[(f >= 20) & (f <= 8000)] - level[np.argmin(np.abs(f - 100))]

    def test_the_level_kept_free_does_not_depend_on_threads(self):
        free = set()
        for threads in (1, 2, 8) + (8,) * 7:
            self.frames("--ratio", 1, "--xtc", "regularized,30,1", "--threads", threads, data=bytes(80), rate=self.FS)
            free.add(json.loads((self.tmp / "telemetry.json").read_text())["headroom_db"])
        self.assertEqual(len(free), 1)

    def test_crosstalk_cancellation_fits_a_measured_head(self):
        for mode in ("regularized", "race"):
            for strength, mean, moved in ((0.6, 15, 10), (1, 21, 10.5)):
                f, h = self.spectra("--xtc", f"{mode},30,{strength}")
                with self.subTest(mode=mode, strength=strength):
                    apart = self.separation(f, h)
                    self.assertGreater(apart.mean(), mean)
                    self.assertGreater(apart[:4].min(), 12)
                    self.assertGreater(self.separation(f, h, 0.03)[:4].mean(), moved)
                    self.assertTrue(np.allclose(h[0, 0], h[1, 1], atol=1e-4) and np.allclose(h[0, 1], h[1, 0], atol=1e-4))

    def test_crosstalk_cancellation_keeps_voices_natural(self):
        for span in (10, 20, 30, 60, 70):
            for mode in ("regularized", "race"):
                for strength, ripple in ((0.6, 4.5), (1, 5.5)):
                    f, h = self.spectra("--xtc", f"{mode},{span},{strength}")
                    level = self.centre(f, h)
                    with self.subTest(span=span, mode=mode, strength=strength):
                        self.assertLess(np.ptp(level), ripple)
                        self.assertLess(level.max(), 3)
        level = self.centre(*self.spectra("--xtc", "regularized,30,0.01"))
        self.assertLess(np.abs(level).max(), 0.1)  # the slider starts from the untouched sound

    @unittest.skipUnless(shutil.which("node"), "needs Node.js for the panel preview")
    def test_panel_curves_match_the_engine(self):
        """Centred sounds: field effects and crossfeed as drawn by the panel."""
        cases = [("--xtc", f"{mode},{span},{strength}", f"xtcCentreDb(f, {{ mode: '{mode}', span_deg: {span}, strength: {strength} }})")
                 for mode in ("regularized", "race") for span in (10, 30, 70) for strength in (0.3, 1)]
        cases += [("--crossfeed", level, f"crossfeedCentreDb(f, '{level}', {self.FS})")
                  for level in ("low", "mid", "high", "meier", "bs2b-default", "bs2b-cmoy", "bs2b-jmeier", "bs2b-cmoy-flat")]
        cases.append(("--stereo-field", "4,1", "centreToneDb(f)"))
        for room, target in (("reference_room", "harman"), ("custom", "diffuse")):
            for strength, bass in ((1, 0), (0.35, 3)):
                effects = {"brir": {"room": room}, "headphone_target": {
                    "enabled": True, "model": "ie900", "target": "auto", "strength": strength, "bass_db": bass}}
                cases.append(("--headphone-eq", f"ie900_{target},{strength},{bass}",
                              f"fieldPrepareCurve({json.dumps({'effects': effects})}, {self.FS}, true)(f)"))
        hz = np.unique(np.geomspace(30, 20000, 200).round())
        js = (Path(__file__).resolve().parents[1] / "web/dsp_app/static/field_effects.js").read_text()
        code = f"{js}\nconst hz = {hz.tolist()};\nprocess.stdout.write(JSON.stringify([{', '.join(f'hz.map(f => {c[2]})' for c in cases)}]));"
        drawn = json.loads(subprocess.check_output(["node", "-e", code], timeout=20))
        for (option, value, _), want in zip(cases, drawn):
            f, h = self.spectra(option, value)
            at = [np.argmin(np.abs(f - v)) for v in hz]
            level = 20 * np.log10(np.abs(h[0, 0] + h[0, 1]))[at]
            with self.subTest(option=option, value=value):
                np.testing.assert_allclose(level - level[0], np.array(want) - want[0], atol=0.05)

    def test_diffuse_sound_correction_follows_the_paper(self):
        """Gunnarsson 2024, figure 17, read from its vector curve: the side signal at full centre correction."""
        f, h = self.spectra("--stereo-field", "0,1")
        level = 20 * np.log10(np.abs(h[0, 0] - h[0, 1]))
        def off(hz, want):
            return np.array([level[np.argmin(np.abs(f - v))] for v in hz]) - want
        gap = off((400, 500, 630, 800, 1000, 1250, 2000, 3150, 5000, 8000, 12500, 16000),
                  (0.32, -0.10, -0.49, -0.34, 0.46, 0.86, -1.23, -0.96, -1.76, 1.64, -1.62, -2.64))
        level -= gap.mean()  # automatic attenuation
        self.assertLess(np.abs(gap - gap.mean()).max(), 0.12)
        gap = off((1100, 1400, 1800, 2250, 2800, 3600, 4400, 5550, 7200, 9000), (0.84, 0.63, -0.66, -1.72, -1.33, -1.50, -2.17, -0.96, 1.49, 1.19))
        self.assertLess(np.abs(gap).max(), 0.2)
        gap = off((10900, 11700, 13200, 15000, 17500, 19000), (0.80, -0.28, -2.48, -2.69, -2.10, -1.71))
        self.assertLess(np.abs(gap).max(), 0.5)

    def test_stereo_field_widens_the_bass_only(self):
        f, h = self.spectra("--stereo-field", "6,0")
        side = 20 * np.log10(np.abs(h[0, 0] - h[0, 1]) / np.abs(h[0, 0] + h[0, 1]))
        self.assertGreater(side[np.argmin(np.abs(f - 150))], 4.5)
        self.assertLess(np.abs(side[(f > 3000) & (f < 20000)]).max(), 0.3)

    def test_speaker_phase_undoes_the_crossover(self):
        """The phase of a 4th-order Linkwitz-Riley crossover at 500 Hz disappears; the level stays flat."""
        f, h = self.spectra("--xo-phase", "500:4")
        band = (f > 30) & (f < 5000)
        s = 1j * f[band] / 500
        crossover = (s * s - 2**0.5 * s + 1) / (s * s + 2**0.5 * s + 1)
        total = h[0, 0][band] * crossover
        self.assertLess(np.ptp(20 * np.log10(np.abs(total))), 0.05)
        turn = np.unwrap(np.angle(total))
        self.assertLess(np.abs(turn - np.polyval(np.polyfit(f[band], turn, 1), f[band])).max(), 0.05)

    def test_headphone_preset_has_the_published_shape(self):
        f, h = self.spectra("--headphone-eq", "hd820_harman,1,0")
        level = {hz: 20 * np.log10(np.abs(h[0, 0][np.argmin(np.abs(f - hz))])) for hz in (50, 150, 300, 1000, 4000)}
        for hz, want in {50: -1.22, 150: -6.10, 300: 9.08, 4000: 7.00}.items():  # AutoEq parameters, relative to 1 kHz
            self.assertAlmostEqual(level[hz] - level[1000], want, delta=0.2)

    def test_ie900_response_and_peak_allowance(self):
        # AutoEq and the smoothed KEMAR correction, relative to 1 kHz.
        hz = [26, 100, 200, 1500, 3000, 4000, 6100, 10000]
        for target, want in (("harman", [-2.75, -1.29, -2.34, -1.77, 6.53, 6.76, 1.00, -1.60]),
                             ("diffuse", [-12.61, -7.84, -5.04, -0.80, 9.73, 8.78, 1.82, 2.30])):
            with self.subTest(target=target):
                _, h = self.spectra("--headphone-eq", f"ie900_{target},1,0")
                level = 20 * np.log10(np.abs(h[0, 0]))
                np.testing.assert_allclose(level[hz] - level[1000], want, atol=0.2)
                self.assertAlmostEqual(level.max(), 0, delta=0.001)

    def test_ie900_diffuse_treble_stays_gentle_at_high_rates(self):
        h = self.impulses("--headphone-eq", "ie900_diffuse,1,0", fs=384000)
        level = 20 * np.log10(np.abs(np.fft.rfft(h[0, 0])))
        self.assertLessEqual(level[7000:20001].max() - level[1000], 2.5)
        self.assertAlmostEqual(level[6100] - level[1000], 1.82, delta=0.45)

    def test_ie900_with_loudness_and_a_room(self):
        for target in ("harman", "diffuse"):
            chain = ("--ratio", 1, "--headphone-eq", f"ie900_{target},1,0", "--brir", "reference_room,1,1,30",
                     "--rme-loudness", "7,7,-30,-38", "--loudness-match", "1,0,na,-18,na,off")
            with self.subTest(target=target):
                self.engine(*chain, data=self.noise(0.5, self.FS), rate=self.FS)
                info = json.loads((self.tmp / "telemetry.json").read_text())
                self.assertTrue(info["field_active"] and info["brir_active"] and info["loudness_match_active"] and info["rme_loudness_active"])
                self.assertEqual((info["clipped_samples"], info["limiter_active_frames"]), (0, 0))


class EqualiserTest(EngineTest):
    def test_long_linear_fir_channels_remain_bit_exact(self):
        rules = self.tmp / "parallel.txt"
        rules.write_text("Filter 1: ON PK Fc 40.4 Hz Gain -12 dB Q 10\n")
        rate = 705600
        data = self.noise(1.6, rate)
        edge = self.tmp / "parallel.pcm"
        edge.write_bytes(data[:32768 * 8])
        chain = ("--ratio", 1, "--peq", rules, "--peq-mode", "linear")
        for options in ((), ("--lead-in", edge, "--lead-out", edge)):
            single, pair = (self.engine(*chain, *options, "--threads", n, rate=rate, data=data).stdout for n in (1, 2))
            self.assertEqual(len(single), len(data))
            self.assertTrue(single == pair)

    def test_narrow_bass_filter_is_right_at_every_rate(self):
        rules = self.tmp / "narrow.txt"
        rules.write_text("Filter 1: ON PK Fc 40.4 Hz Gain -12 dB Q 10\n")
        for rate in (44100, 96000, 352800):
            for mode in ("linear", "minimum"):
                with self.subTest(rate=rate, mode=mode):
                    x = np.zeros((4 * rate, 2))
                    x[2 * rate] = 0.05
                    out = self.frames("--ratio", 1, "--headroom", 0, "--peq", rules, "--peq-mode", mode, data=self.pcm(x), rate=rate)
                    level = 20 * np.log10(np.abs(np.fft.rfft(out[:, 0] / FULL / 0.05, 8 * rate)))
                    for hz, want in ((40.375, -12.0), (20, -0.02), (1000, 0.0)):
                        self.assertAlmostEqual(level[int(hz * 8)], want, delta=0.1)


def write_dsf(path, bits, rate):
    """Stereo DSF file from an array of [bit, channel]."""
    n, block = len(bits), 4096
    body = [np.packbits(bits[:, ch], bitorder="little") for ch in range(2)]
    blocks = -(-len(body[0]) // block)
    body = np.stack([np.pad(c, (0, blocks * block - len(c))).reshape(blocks, block) for c in body], 1).tobytes()
    u32, u64 = (lambda v: int(v).to_bytes(4, "little")), (lambda v: int(v).to_bytes(8, "little"))
    fmt = b"fmt " + u64(52) + u32(1) + u32(0) + u32(2) + u32(2) + u32(rate) + u32(1) + u64(n) + u32(block) + u32(0)
    head = b"DSD " + u64(28) + u64(28 + 52 + 12 + len(body)) + u64(0)
    path.write_bytes(head + fmt + b"data" + u64(12 + len(body)) + body)
    return path


def one_bit(x):
    """First-order sigma-delta of a signal of [sample, channel] within -0.5..0.5."""
    return np.diff(np.floor(np.cumsum(x + 0.5, 0)), axis=0, prepend=0).astype(np.uint8)


if __name__ == "__main__":
    unittest.main()
