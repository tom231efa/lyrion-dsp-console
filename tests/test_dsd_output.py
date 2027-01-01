#!/usr/bin/env python3
"""DSD output cut at the end of a track and led over from the track before. Needs numpy, but none of the binaries.

    python3 -m unittest tests.test_dsd_output
"""

from contextlib import contextmanager
import io
import os
from pathlib import Path
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:
    np = None

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO), str(REPO / "scripts")]

from hifi_pipeline import dsd_slices, dsd_splice, dsd_stream, output_stages  # noqa: E402
from hifi_pipeline.constants import MANAGED_SIGNALS, SignalController  # noqa: E402
from hifi_pipeline.join_ticket import LEVEL_BYTES  # noqa: E402
from tests.test_engine import write_dsf  # noqa: E402

RATE, KEPT = 11289600, dsd_splice.SPLICE_BYTES * 8


def modulate(x, state):
    """Second-order one-bit modulator that starts in the given state, as its previous input would have left it."""
    out, (a, b) = np.empty(len(x), np.uint8), state
    for i, v in enumerate(x.tolist()):
        out[i] = bit = b >= 0
        a += v - (2 * bit - 1)
        b += a - 0.5 * (2 * bit - 1)
    return out


@unittest.skipUnless(np is not None, "needs numpy")
class DsdOutputTest(unittest.TestCase):
    CUT = 3 * 32768 + 12345

    @classmethod
    def setUpClass(cls):
        t = np.arange(cls.CUT + 6 * 32768 + 777) / RATE
        cls.sound = np.stack([0.1 * np.sin(2 * np.pi * 997 * t), 0.08 * np.sin(2 * np.pi * 440 * t + 1)], 1)
        cls.first = np.stack([modulate(cls.sound[:cls.CUT + KEPT + 5000, ch], (0.3, 0.1)) for ch in (0, 1)], 1)
        cls.second = np.stack([modulate(cls.sound[cls.CUT:, ch], (-0.9, 0.4)) for ch in (0, 1)], 1)

    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)
        self.keep = self.box / "join.done"
        self.keep.write_bytes(bytes(LEVEL_BYTES))

    def write(self, bits):
        return write_dsf(self.box / "x.dsf", bits, RATE)

    def read(self, data):
        """Bits per channel of a DSF file, whose header has to be right."""
        bits, blocks = struct.unpack_from("<Q", data, 64)[0], (len(data) - 92) // 8192
        self.assertEqual(struct.unpack_from("<Q", data, 12)[0], len(data))
        self.assertEqual(struct.unpack_from("<Q", data, 84)[0], len(data) - 80)
        self.assertEqual(blocks, -(-bits // 32768))
        body = np.frombuffer(data[92:], np.uint8).reshape(blocks, 2, 4096).transpose(1, 0, 2).reshape(2, -1)
        body = np.unpackbits(body, axis=1, bitorder="little").T
        self.assertFalse(body[bits:].any())
        return body[:bits]

    def stream(self, bits, promised, **options):
        """Through the pipe, with the header that sox-dsd writes when it does not know the length."""
        data = bytearray(self.write(bits).read_bytes())
        for at in (12, 64, 84):
            struct.pack_into("<Q", data, at, 0)
        out = mock.Mock(buffer=io.BytesIO())
        written = out.buffer
        with mock.patch.object(dsd_stream, "_write_stdout_interruptible", lambda b, _s: written.write(b)), \
                mock.patch.object(dsd_stream, "_flush_stdout_interruptible", lambda _s: None):
            ok = dsd_stream._stream_patched_dsf(io.BytesIO(data), promised, SignalController(), **options)
        return written.getvalue() if ok else None

    def inaudible(self, got, around):
        """Peak of the error below 20 kHz near a place, in dBFS."""
        half = RATE // 100
        lo = max(0, around - half)
        error = 2.0 * got[lo:around + half] - 1 - self.sound[lo:around + half]
        error *= np.hanning(len(error))[:, None]
        spectrum = np.fft.rfft(error, axis=0)
        spectrum[int(20000 * len(error) / RATE):] = 0
        return 20 * np.log10(np.abs(np.fft.irfft(spectrum, len(error), axis=0)).max())

    def test_two_streams_are_joined_without_a_tick(self):
        kept_out = []
        first = self.read(self.stream(self.first, self.CUT, surplus_bits=len(self.first) - self.CUT, _next_out=kept_out))
        dsd_splice.keep_start_of_next(str(self.keep), *kept_out[0])
        self.assertTrue(np.array_equal(first, self.first[:self.CUT]))
        before = dsd_splice.kept_start(str(self.keep), RATE)
        self.assertEqual(len(before), 2 * dsd_splice.SPLICE_BYTES)
        second = self.read(self.stream(self.second, len(self.second), before=before))
        self.assertEqual(len(second), len(self.second))
        self.assertTrue(np.array_equal(second[KEPT:], self.second[KEPT:]))
        plain, led = (self.inaudible(np.vstack([first, part]), self.CUT + KEPT // 2) for part in (self.second, second))
        self.assertGreater(plain, -65)
        self.assertLess(led, plain - 20)

        with self.subTest("by way of a file"):
            self.keep.write_bytes(bytes(LEVEL_BYTES))
            path = str(self.write(self.first))
            self.assertTrue(dsd_stream.crop_dsf_end(path, len(self.first) - self.CUT, str(self.keep)))
            self.assertTrue(np.array_equal(self.read(Path(path).read_bytes()), first))
            self.assertEqual(dsd_splice.kept_start(str(self.keep), RATE), before)
            path = str(self.write(self.second))
            dsd_stream.splice_dsf_start(path, before)
            self.assertTrue(np.array_equal(self.read(Path(path).read_bytes()), second))

    def test_whole_blocks_and_short_tracks_are_cut_right(self):
        for bits in (100, 32768, 32769, 65536, 3 * 32768):
            for surplus in (0, 1, 30000, 32768, 80000):
                with self.subTest(bits=bits, surplus=surplus):
                    data = self.first[:bits + surplus]
                    got = self.stream(data, bits, surplus_bits=surplus)
                    self.assertTrue(np.array_equal(self.read(got), data[:bits]))
                    path = self.write(data)
                    self.assertTrue(dsd_stream.crop_dsf_end(str(path), surplus))
                    self.assertTrue(np.array_equal(self.read(path.read_bytes()), data[:bits]))
        self.assertIsNone(self.stream(self.first[:70000], 40000, surplus_bits=20000))

    def test_joining_never_leaves_the_music(self):
        """Whatever the two streams are like, the result stays as close to them as they are to each other."""
        n, rng, flat = KEPT, np.random.default_rng(3), np.zeros(KEPT)
        idle = [modulate(flat + level, state) for level, state in ((0, (0, 0)), (0, (0.7, -1.3)), (2e-5, (0.4, 0.9)), (-2e-5, (-1.1, 0.2)))]
        wave = 0.5 * np.sin(2 * np.pi * 50 * np.arange(n) / RATE + 0.4)
        loud = [modulate(wave, state) for state in ((0, 0), (0.5, 1))]
        near = [modulate(1e-3 + level * np.sin(2 * np.pi * 150 * np.arange(n) / RATE), (0.2, level * 1e4)) for level in (0, 5e-6)]
        pairs = [(a, b) for a in idle for b in idle] + [tuple(loud), tuple(loud[::-1]), (loud[0], idle[0]), (idle[1], loud[1])]
        pairs += [tuple(near), tuple(near[::-1])]
        odd = [np.zeros(n, np.uint8), np.ones(n, np.uint8), np.arange(n) % 2, rng.integers(0, 2, n)]
        pairs += [(a, b) for a in odd for b in odd + idle[:1]]
        fades = [0.5 + 0.5 * np.cos(np.pi * k / 48000) for k in range(1, 48000)]
        longest = lambda x: max(len(run) for run in np.split(x, np.flatnonzero(np.diff(x.astype(int))) + 1))  # noqa: E731
        for i, (a, b) in enumerate(pairs):
            packed = (np.packbits(x.astype(np.uint8), bitorder="little").tobytes() for x in (a, b))
            out = np.unpackbits(np.frombuffer(dsd_splice._splice_channel(*packed, fades), np.uint8), bitorder="little")
            with self.subTest(pair=i):
                cut = np.flatnonzero(out != a)
                cut = cut[0] if len(cut) else n
                changed = np.cumsum(2.0 * (out - b.astype(float))[cut:])
                self.assertLessEqual(np.abs(changed).max(initial=0), 6)
                self.assertLessEqual(longest(out), max(longest(a), longest(b)) + 8)
                for alike in (loud, near):
                    if a is not b and any(a is x for x in alike):
                        self.assertEqual(np.array_equal(out, b), all(b is not x for x in alike))

    def test_every_reason_not_to_join(self):
        def packed(x, state=(0, 0)):
            return np.packbits(modulate(x, state), bitorder="little").tobytes()

        fades = [0.5 + 0.5 * np.cos(np.pi * k / 48000) for k in range(1, 48000)]
        z = np.zeros(KEPT)
        for label, x, y in (("another level", z + .001, z + .0014), ("another sound", z, .0005 * np.sin(2 * np.pi * np.arange(KEPT) / 512))):
            a, b = packed(x), packed(y, (.7, -1.3))
            with self.subTest(label):
                self.assertTrue(dsd_splice._splice_channel(a, b, fades) == b)
        a, b = packed(z), packed(z, (.7, -1.3))
        self.assertTrue(dsd_splice._splice_channel(a, b, fades) != b)
        z[2822400 // 50:] = .2  # at DSD64 the kept bits reach beyond the last 20 ms, where another track may follow
        self.assertTrue(dsd_splice._splice_channel(a, packed(z, (.7, -1.3)), fades)[:64] == a[:64])
        with mock.patch.object(dsd_splice, "nsmallest", return_value=[(40, 512, 0., 40.)]):
            self.assertTrue(dsd_splice._splice_channel(a, b, fades) == b)

    @contextmanager
    def dsf_plan(self, **changed):
        """Arguments for the encoder of a 1 s track, unless changed."""
        fx = mock.Mock(up_on=True, up_mode="dsd256", dsd_modulator="clans-7", conv_wav="", pre_stages_spec=[], brir_arg="")
        plan = mock.Mock(out_rate=352800, out_bits=24, ratio=8, dec_rate=44100, is_441_input=True, is_dsd_input=False, dsd_plus_active=False)
        args = dict(file_path="x", out_fmt="dsf", in_fmt="flc", detected_fmt="flc", in_bits=16, in_channels=2, is_big_endian_pcm=False,
                    player_max_rate=768000, raw_rate=44100, total_src_samples=44100, start_sec="", end_sec="", temp_files=[])
        for name, value in changed.items():
            if name in args:
                args[name] = value
            else:
                setattr(fx if hasattr(fx, name) and name in vars(fx) else plan, name, value)
        with mock.patch.object(output_stages, "_place_for", return_value=str(self.box)) as place:
            yield lambda **join: output_stages.build_output_stage(fx, plan, **args, **join), place

    def test_the_header_promises_what_the_join_leaves(self):
        for prev, following, ms in ((False, False, 1000), (False, True, 980), (True, False, 1020), (True, True, 1000)):
            with self.subTest(prev=prev, next=following), self.dsf_plan() as (build, place):
                out = build(joined_prev=prev, joined_next=following)
                self.assertEqual((out.patch_dsf_bits, out.seekable_dsf_tmp), (RATE * ms // 1000, None))
                self.assertEqual(out.dsf_edge_bits, (prev * 8192 * 32, following * 8192 * 32))
                place.assert_not_called()

    def test_a_range_or_another_format_starts_before_it_is_converted(self):
        """What the file does not tell is counted while the conversion runs already."""
        for changed in ({"start_sec": "0.25", "detected_fmt": "alc"}, {"total_src_samples": 0}, {"raw_rate": 48000}):
            with self.subTest(changed), self.dsf_plan(**changed) as (build, place):
                out = build(joined_prev=False, joined_next=True)
                self.assertEqual([out.patch_dsf_bits(n) for n in (1000, 882)], [(1000 - 882) * 256, 882 * 256])
                self.assertIn("-", out.stage_cmd[-10:])
                place.assert_not_called()
        with self.dsf_plan(pre_stages_spec=[("cmd", ["x"])], start_sec="0.25") as (build, place):
            out = build()  # nobody knows what another program makes of it
            self.addCleanup(Path(out.seekable_dsf_tmp).unlink, missing_ok=True)
            self.assertIsNone(out.patch_dsf_bits)
            place.assert_called_once_with(RATE * 0.75 / 4 + (64 << 20))
            self.assertEqual(Path(out.seekable_dsf_tmp).parent, self.box)

    def test_slice_alignment_has_an_independent_reference(self):
        from decimal import Decimal

        # Bits 6..28 become 8..28 for DSF and 8..32 for DFF. Neither expectation uses the slicer.
        for whole, bits in ((False, 20), (True, 24)):
            self.assertEqual(dsd_slices.cut_bits(128, 2822400, Decimal("0.000002"), Decimal("0.000010"), whole), (1, bits))
        self.assertEqual(dsd_slices.cut_bits(99, 2822400, Decimal(0), Decimal(2), False), (0, 99))

    def test_the_modulator_has_a_thread_for_each_channel(self):
        with self.dsf_plan() as (build, _):
            out = build()
        self.assertEqual((out.stage_cmd[0], "--multi-threaded" in out.stage_cmd), (output_stages.constants.SOX_DSD, True))
        # Only the last stage gets the number: the engine chooses its threads itself.
        code = "import os, sys; sys.exit(os.environ.get('OMP_NUM_THREADS') != sys.argv[1])"
        with mock.patch.dict(os.environ, {"OMP_NUM_THREADS": "7"}):
            stages = [[sys.executable, "-c", code, wanted] for wanted in ("7", "2")]
            self.assertEqual(dsd_stream.run_stages(stages, [], SignalController(), last_env=out.stage_env), 0)

    def test_disconnected_reader_is_not_a_completed_conversion(self):
        ctl = SignalController()
        def gone():
            raise BrokenPipeError
        self.assertEqual(dsd_stream.run_stages([[sys.executable, "-c", "pass"]], [], ctl, patch_dsf_bits=gone), 0)
        self.assertTrue(ctl.output_closed)

    def test_failed_stage_start_closes_edge_fds(self):
        read_fd, write_fd = os.pipe()
        try:
            with self.assertRaises(OSError):
                dsd_stream.run_stages([["/no such program"]], [], SignalController(), stage_fds={0: (write_fd,)})
            with self.assertRaises(OSError):
                os.fstat(write_fd)
        finally:
            os.close(read_fd)
            try:
                os.close(write_fd)
            except OSError:
                pass

    def test_passthrough_detects_early_eof(self):
        path = self.box / "music"
        path.write_bytes(bytes(140000))
        with mock.patch.object(dsd_stream, "_write_stdout_interruptible", side_effect=lambda *_: path.write_bytes(b"")):
            with self.assertRaises(OSError):
                dsd_stream._stream_file_interruptible(str(path), SignalController())

    def test_counting_does_not_delay_starting_the_encoder(self):
        procs, seen = [], []

        def count():
            seen.append(len(procs))
            return RATE

        with mock.patch.object(dsd_stream, "_stream_patched_dsf", return_value=True) as write:
            self.assertEqual(dsd_stream.run_stages([[sys.executable, "-c", "pass"]], procs, SignalController(), patch_dsf_bits=count), 0)
            self.assertEqual(seen, [1])
            self.assertEqual(write.call_args.args[1], RATE)

    def test_length_of_decoded_dsd(self):
        rate, bits = 2822400, 2822400 * 3 + 5
        plan = mock.Mock(is_dsd_input=True, dsd_plus_active=True, dec_rate=352800)
        for start, end, frames in (("", "", 1058401), ("0.1", "", 1023121), ("", "1.00000000001", 352801), ("0.5", "99", 882001), ("2", "1", 0), ("4", "", 0)):
            self.assertEqual(output_stages.decoded_frames(plan, "dsf", rate, bits, start, end), frames)
        plan.dsd_plus_active = False
        sound = self.first[:len(self.first) // 8 * 8]
        names = b"SND FS  " + struct.pack(">QI", 4, rate) + b"CHNL" + struct.pack(">QH", 10, 2) + b"SLFTSRGT"
        audio = np.packbits(sound, axis=0).tobytes()
        form = b"DSD PROP" + struct.pack(">Q", len(names)) + names + b"DSD " + struct.pack(">Q", len(audio)) + audio
        write_dsf(self.box / "x.dsf", sound, rate)
        (self.box / "x.dff").write_bytes(b"FRM8" + struct.pack(">Q", len(form)) + form)
        for fmt, cut in (("dsf", dsd_slices._stream_dsf_slice), ("dff", dsd_slices._stream_dff_slice)):
            for start, end in (("0.0101234", ""), ("0", "0.0123456"), ("0.00317", "0.0213"), ("0.01", "99")):
                with self.subTest(fmt=fmt, start=start, end=end):
                    written = []
                    with mock.patch.object(dsd_slices, "_write_stdout_interruptible", lambda b, _s, to=written: to.append(b)):
                        self.assertTrue(cut(str(self.box / f"x.{fmt}"), start, end, SignalController()))
                    left = struct.unpack_from("<Q", written[0], 64)[0] if fmt == "dsf" else struct.unpack(">Q", written[0][-8:])[0] * 4
                    self.assertEqual(output_stages.decoded_frames(plan, fmt, rate, len(sound), start, end), int(left / 8 + 0.5))

    def test_frames_are_counted_until_the_decoder_ends(self):
        listening, out = os.pipe()

        def count(code):
            with subprocess.Popen([sys.executable, "-c", "import sys, time; sys.stdout.buffer.write(bytes(8 * 300001)); " + code], stdout=subprocess.PIPE) as decoder:
                try:
                    return dsd_stream.count_frames(decoder, SignalController(), out)
                finally:
                    decoder.kill()

        self.assertEqual(count("sys.exit(0)"), 300001)
        for wrong in ("sys.exit(1)", "sys.stdout.buffer.write(b'1234')"):  # it fails, or stops in the middle of a frame
            with self.assertRaises(ValueError):
                count(wrong)
        threading.Timer(0.3, os.close, [listening]).start()
        begun = time.monotonic()
        with self.assertRaises(BrokenPipeError):  # nobody waits for the track any more
            count("sys.stdout.flush(); time.sleep(20)")
        self.assertLess(time.monotonic() - begun, 5)
        os.close(out)

    def test_length_of_a_part_of_a_file(self):
        """Round both endpoints to samples before subtracting."""
        plan = mock.Mock(is_dsd_input=False, dec_rate=44100)
        total = 10 * 44100 + 5
        for start, end, frames in (("", "", total), ("0.173333333333", "4.346666666666", 184044), ("1", "", total - 44100), ("9", "99", 44105), ("", "2.5", 110250), ("11", "", 0)):
            for fmt in ("flc", "wav", "aif"):
                self.assertEqual(output_stages.decoded_frames(plan, fmt, 44100, total, start, end), frames)
        self.assertEqual(output_stages.decoded_frames(plan, "alc", 44100, total, "4", ""), 0)  # has to be counted
        self.assertEqual(output_stages.decoded_frames(plan, "flc", 88200, total, "4", ""), 0)

    def test_a_whole_track_is_not_converted_for_nobody(self):
        listening, out = os.pipe()
        self.addCleanup(os.close, out)
        with subprocess.Popen(["sleep", "30"]) as writer:
            os.set_blocking(out, False)
            with self.assertRaises(BlockingIOError):  # the player only pauses
                while True:
                    os.write(out, bytes(65536))
            begun = time.monotonic()
            threading.Timer(0.3, os.close, (listening,)).start()
            try:
                self.assertFalse(dsd_stream._wait_for_file(writer, SignalController(), out))
                self.assertTrue(0.25 < time.monotonic() - begun < 5)
            finally:
                writer.kill()
        with subprocess.Popen(["true"]) as writer, self.keep.open("r+b") as sink:
            self.assertTrue(dsd_stream._wait_for_file(writer, SignalController(), sink.fileno()))

    @unittest.skipUnless(Path("/proc/self/schedstat").exists(), "needs the figures of the Linux scheduler")
    def test_work_and_output_of_a_process(self):
        worked, made = dsd_stream._work_of(os.getpid())
        lazy = threading.Thread(target=time.sleep, args=(0.4,))
        lazy.start()
        with open(os.devnull, "wb", buffering=0) as out:
            out.write(bytes(5000))
        until = time.monotonic() + 0.3
        while time.monotonic() < until:
            pass
        then, made_then = dsd_stream._work_of(os.getpid())
        self.assertAlmostEqual(then - worked, 0.3, delta=0.1)
        self.assertAlmostEqual(made_then - made, 5000, delta=500)
        lazy.join()
        self.assertRaises(OSError, dsd_stream._work_of, 2 ** 22 + 1)  # which no process has

    def test_speed_of_the_modulator_leaves_out_the_waiting(self):
        """A second of DSD256 has 2822400 bytes. The thread works a third of the time; the rest it waits for the player."""
        told, clock = [], [0.0]

        def work(pid):
            if clock[0] > 10:
                raise ProcessLookupError
            return clock[0] / 3, int(clock[0] * 2822400)

        with mock.patch.object(dsd_stream.time, "sleep", lambda sec: clock.append(clock.pop() + sec)), mock.patch.object(dsd_stream, "_work_of", work):
            dsd_stream._watch_modulator(1, RATE, told.append)
        self.assertEqual([round(x, 2) for x in told], [3.0] * 3)

    def test_measuring_holds_up_neither_the_music_nor_a_stop(self):
        """The state folder may be on a slow disk. A signal must reach the thread that waits in a system call."""
        never, blocked = threading.Event(), []

        def tell(_speed):
            blocked.append(signal.pthread_sigmask(signal.SIG_BLOCK, []))
            never.wait(30)

        code = "import time; until = time.monotonic() + 2\nwhile time.monotonic() < until: pass"
        begun = time.monotonic()
        try:
            self.assertEqual(dsd_stream.run_stages([[sys.executable, "-c", code]], [], SignalController(), expected_dsd_rate=RATE, tell_dsd_speed=tell), 0)
            self.assertLess(time.monotonic() - begun, 10)
            self.assertEqual([set(MANAGED_SIGNALS) <= b for b in blocked], [True])
        finally:
            never.set()

    def test_whole_tracks_go_where_there_is_room(self):
        usual, other = self.box / "usual", self.box / "other"
        usual.mkdir()
        other.mkdir()
        free = {str(usual): 100, str(other): 1000}
        with mock.patch.object(output_stages.constants, "TELEMETRY_DIR", str(usual)), mock.patch.object(tempfile, "gettempdir", lambda: str(other)), \
                mock.patch.object(shutil, "disk_usage", lambda p: mock.Mock(free=free[p])):
            for size, place in ((50, usual), (500, other), (5000, other), (float("inf"), other)):
                self.assertEqual(output_stages._place_for(size), str(place))
            usual.rmdir()
            self.assertEqual(output_stages._place_for(50), str(other))

    def test_only_the_same_music_is_joined(self):
        def kept(bits):
            return b"".join(np.packbits(bits[:KEPT, ch], bitorder="little").tobytes() for ch in (0, 1))

        other = np.stack([modulate(-self.sound[self.CUT:self.CUT + KEPT, ch], (0, 0)) for ch in (0, 1)], 1)
        softer = np.stack([modulate(10 ** (-0.1 / 20) * self.sound[self.CUT:self.CUT + KEPT, ch], (0.3, 0.1)) for ch in (0, 1)], 1)
        for name, before, bits in (("other music", kept(other), self.second), ("a tenth of a decibel softer", kept(softer), self.second), ("too short", kept(self.first[self.CUT:]), self.second[:KEPT])):
            with self.subTest(name):
                self.assertTrue(np.array_equal(self.read(self.stream(bits, len(bits), before=before)), bits))
                path = self.write(bits)
                dsd_stream.splice_dsf_start(str(path), before)
                self.assertTrue(np.array_equal(self.read(path.read_bytes()), bits))
        self.assertEqual(dsd_splice.kept_start(str(self.keep), RATE), b"")
        self.assertEqual(dsd_splice.kept_start(str(self.box / "nowhere"), RATE), b"")
        self.keep.write_bytes(bytes(LEVEL_BYTES) + RATE.to_bytes(4, "little") + bytes(2 * dsd_splice.SPLICE_BYTES))
        self.assertNotEqual(dsd_splice.kept_start(str(self.keep), RATE), b"")
        self.assertEqual(dsd_splice.kept_start(str(self.keep), 2 * RATE), b"")


if __name__ == "__main__":
    unittest.main()
