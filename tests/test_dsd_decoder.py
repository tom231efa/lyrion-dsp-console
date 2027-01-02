#!/usr/bin/env python3
"""Behaviour of the compiled DSD decoder. Needs numpy and the binary (DSD_PLUS, else the installed one).

    DSD_PLUS=/path/to/dsd-plus python3 -m unittest tests.test_dsd_decoder
"""

import hashlib
import io
import os
from pathlib import Path
import resource
import signal
import struct
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from hifi_pipeline import dsd_slices  # noqa: E402
from hifi_pipeline.constants import SignalController  # noqa: E402
from hifi_pipeline.dsd_file import needs_new_header, read_dsd  # noqa: E402
from tests.test_engine import DSD_PLUS, DSD_READY, FULL, np, one_bit, write_dsf  # noqa: E402


@unittest.skipUnless(DSD_READY, "needs numpy and a dsd-plus binary")
class DsdJoinTest(unittest.TestCase):
    RATE = 2822400

    def decode(self, path, *options):
        done = subprocess.run([DSD_PLUS, path, "--mode", "dsd-30k", "--rate", "176400", *options], capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        return np.frombuffer(done.stdout, "<i4").reshape(-1, 2), done.stderr.decode()

    def test_decimation_preserves_channels_and_consecutive_samples(self):
        # The right channel has a much faster tone, so its odd/even difference is larger.
        with tempfile.TemporaryDirectory() as tmp:
            t = np.arange(self.RATE // 4) / self.RATE
            x = np.column_stack([0.25 * np.sin(2 * np.pi * t * hz) for hz in (1000, 7000)])
            y = self.decode(write_dsf(Path(tmp) / "tones.dsf", one_bit(x), self.RATE))[0] / FULL
            self.assertEqual(len(y), 44100)
            for ch, hz in enumerate((1000, 7000)):
                signal = y[100:-100, ch]
                step = np.std(signal[1::2] - signal[::2]) / np.std(signal)
                self.assertAlmostEqual(step, 2 * np.sin(np.pi * hz / 176400), delta=0.005)

    def test_cut_recording_decodes_as_one(self):
        """The higher the rate, the more bytes of its neighbour does a track need."""
        with tempfile.TemporaryDirectory() as tmp:
            self.dir, cut = Path(tmp), 4096 * 8 * 9
            tone = 0.25 * np.sin(2 * np.pi * 1000 * np.arange(self.RATE // 4) / self.RATE)
            for rate, bits in ((90316800, np.random.default_rng(1).integers(0, 2, (2 * cut, 2), dtype=np.uint8)), (self.RATE, one_bit(np.stack([tone, -tone], 1)))):
                whole, a, b = (write_dsf(self.dir / name, part, rate) for name, part in (("whole.dsf", bits), ("a.dsf", bits[:cut]), ("b.dsf", bits[cut:])))
                want = self.decode(whole)[0]
                got = np.vstack([self.decode(a, "--next", b)[0], self.decode(b, "--prev", a)[0]])
                self.assertTrue(np.array_equal(got, want), rate)
                self.assertFalse(np.array_equal(np.vstack([self.decode(a)[0], self.decode(b)[0]]), want))
            alone, said = self.decode(a, "--next", self.dir / "nowhere.dsf")
            self.assertTrue(np.array_equal(alone, self.decode(a)[0]))
            self.assertIn("neighbouring track ignored", said)

    def test_a_moving_cut_clips_the_output_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            bits = np.tile(np.uint8([1, 0]), (32768 + 8, 1))
            track = write_dsf(Path(tmp) / "over.dsf", bits, self.RATE)
            y, said = self.decode(track, "--next", track)
            self.assertTrue(np.all(y == [2**31 - 1, -2**31]))
            self.assertEqual(said.strip(), f"Clipped samples: {y.size}")

    def test_cut_inside_a_decoder_frame_does_not_skip(self):
        """The second track counts its frames from the cut, here half a frame (2.8 us) before the first track's grid."""
        with tempfile.TemporaryDirectory() as tmp:
            tone = 0.25 * np.sin(2 * np.pi * 9000 * np.arange(self.RATE // 4) / self.RATE)
            bits, cut = one_bit(np.stack([tone, -tone], 1)), 4096 * 8 * 9 + 8
            a, b = (write_dsf(Path(tmp) / name, part, self.RATE) for name, part in (("a.dsf", bits[:cut]), ("b.dsf", bits[cut:])))
            first = self.decode(a, "--next", b)[0]
            y = np.vstack([first, self.decode(b, "--prev", a)[0]]) / FULL
            off = np.abs(y[2:] + y[:-2] - 2 * np.cos(2 * np.pi * 9000 / 176400) * y[1:-1]).max(1)  # 0 for the tone alone
            self.assertLess(off[len(first) - 4:len(first) + 4].max(), 1.5 * off[2000:len(first) - 5000].max())

    def test_a_higher_rate_sounds_the_same(self):
        """Every bit two or four times in a row is the same signal, some nanoseconds later."""
        with tempfile.TemporaryDirectory() as tmp:
            bits = one_bit(0.3 * np.sin(np.arange(1 << 19)[:, None] * [0.0005, 0.002]))  # 1.8 and 7.2 kHz at DSD512
            once, twice, four = (self.decode(write_dsf(Path(tmp) / "tone.dsf", np.repeat(bits, times, 0), times * 22579200))[0] / FULL for times in (1, 2, 4))
            self.assertGreater(np.abs(once).max(), 0.14)
            turn = 2j * np.pi * np.fft.rfftfreq(len(once), 1 / 176400)[:, None]
            for got, late in ((twice, 1 / 4 / 22579200), (four, 3 / 8 / 22579200)):
                want = np.fft.irfft(np.fft.rfft(once, axis=0) * np.exp(-turn * late), len(once), 0)
                self.assertLess(np.abs(got - want)[300:-300].max(), 1e-5)

    def test_strong_treble_at_a_cut_is_not_made_worse(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rate in (self.RATE, 4 * self.RATE):
                step = rate // 176400
                bits = one_bit(0.235 * np.sin(2 * np.pi * 9000 / rate * np.arange(rate // 25)[:, None] + [0.08, 0.47]))
                whole = self.decode(write_dsf(Path(tmp) / "whole.dsf", bits, rate))[0] / FULL
                for a in range(3500, 3520, 2):
                    b = a + 1764
                    y, said = self.decode(write_dsf(Path(tmp) / "cut.dsf", bits[a * step:b * step], rate))
                    off = np.abs(y / FULL - whole[a:b])
                    self.assertEqual(said, "")
                    self.assertLess(max(off[:150].max(), off[-150:].max()), 0.36, (rate, a))
                    self.assertFalse(off[200:-200].any())

    def test_the_first_frames_alone_are_those_of_the_whole_track(self):
        """Also where the track is moved towards the one that follows."""
        with tempfile.TemporaryDirectory() as tmp:
            bits, cut = one_bit(0.2 * np.sin(np.arange(60000)[:, None] * [0.004, 0.02])), 40008
            a, b = (write_dsf(Path(tmp) / name, part, self.RATE) for name, part in (("a.dsf", bits[:cut]), ("b.dsf", bits[cut:])))
            whole = self.decode(a, "--next", b)[0]
            for frames in (1, 2, 3, 40):
                part = self.decode(a, "--next", b, "--end", f"{(frames - 0.5) / 176400:.9f}")[0]
                self.assertIn(len(part), (frames - 1, frames))
                self.assertTrue(np.array_equal(part, whole[:len(part)]), frames)

    def test_what_is_ready_is_passed_on_before_an_error(self):
        """The file becomes shorter while nobody takes the first frames. Of the last 20 ms, where the next track begins to count, there is nothing."""
        with tempfile.TemporaryDirectory() as tmp:
            bits = np.random.default_rng(1).integers(0, 2, (100001 * 8, 2), dtype=np.uint8)
            track = write_dsf(Path(tmp) / "track.dsf", bits, self.RATE)
            following = write_dsf(Path(tmp) / "next.dsf", bits[:80000], self.RATE)
            with subprocess.Popen([DSD_PLUS, track, "--rate", "176400", "--next", following], stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0) as player:
                got = player.stdout.read(1)
                os.truncate(track, os.path.getsize(track) - 4096)
                got += player.stdout.readall()
                self.assertEqual(player.stderr.read(), b"short read\n")
            self.assertEqual(player.returncode, 1)
            self.assertEqual(divmod(len(got), 8), (50001 - 3528, 0))

    def test_a_cut_makes_no_tick(self):
        """A file that is cut out of a recording says nothing about what was beside it, and still begins and ends without a jump."""
        with tempfile.TemporaryDirectory() as tmp:
            tone = 0.25 * np.sin(2 * np.pi * 1000 * np.arange(self.RATE // 4) / self.RATE)
            bits, step, error = one_bit(np.stack([tone, -tone], 1)), self.RATE // 176400, []
            want = self.decode(write_dsf(Path(tmp) / "whole.dsf", bits, self.RATE))[0] / FULL
            for k in range(16):
                a, b, missing = 11025 + 11 * k, 33075 + 7 * k, k % 2 * 5  # not every file ends with a whole byte
                got = self.decode(write_dsf(Path(tmp) / "cut.dsf", bits[a * step:b * step - missing], self.RATE))[0] / FULL
                error += [np.abs(got[side] - want[a:b][side]).max() for side in (slice(150), slice(-150, None))[:1 if missing else 2]]
                self.assertTrue(np.array_equal(got[150:-150], want[a:b][150:-150]))
            self.assertLess(max(error), 0.12)  # 0.27 without the image; this modulator is noisier than those of recordings


def noise(size, name):
    """Bytes that are the same on every system."""
    return b"".join(hashlib.sha256(f"{name} {k}".encode()).digest() for k in range(size // 32 + 1))[:size]


def wave(size, period):
    """Bytes of two channels of a triangle wave. Its values are exact, so they are the same on every system too."""
    t = np.arange(8 * size)[:, None] + [0, period // 5]
    return [side.tobytes() for side in np.packbits(one_bit((176 * np.abs(t % period - period // 2) // period - 44) / 1024), 0, "little").T]


def dsf(rate, channels, missing=0, low_first=True, block=4096, kind=2):
    """A DSF file of the bytes of each channel. So many bits of the last byte do not count, and the channel type is `kind`."""
    count = len(channels[0])
    blocks = [[c[k:k + block].ljust(block, b"\0") for c in channels] for k in range(0, count, block)]
    audio = b"".join(map(b"".join, blocks))
    fmt = b"fmt " + struct.pack("<QIIIIIIQII", 52, 1, 0, kind, len(channels), rate, 1 if low_first else 8, 8 * count - missing, block, 0)
    return b"DSD " + struct.pack("<QQQ", 28, 92 + len(audio), 0) + fmt + b"data" + struct.pack("<Q", 12 + len(audio)) + audio


def chunk(name, body):
    """of DSDIFF"""
    return name + struct.pack(">Q", len(body)) + body + bytes(len(body) % 2)


def dsdiff(rate, channels, names, kind=b"DSD "):
    """An uncompressed DSDIFF file of the bytes of each channel, and the names of these."""
    properties = chunk(b"FS  ", struct.pack(">I", rate)) + chunk(b"CHNL", struct.pack(">H", len(channels)) + b"".join(names)) + chunk(b"CMPR", kind + b"\0\0")
    audio = bytes(v for frame in zip(*channels) for v in frame)
    return chunk(b"FRM8", b"DSD " + chunk(b"FVER", b"\1\5\0\0") + chunk(b"PROP", b"SND " + properties) + chunk(b"DSD ", audio))


def patched(data, *changes):
    data = bytearray(data)
    for at, new in changes:
        data[at:at + len(new)] = new
    return bytes(data)


def u32(v):
    return struct.pack("<I", v)


def u64(v):
    return struct.pack("<Q", v)


def big(v):
    return struct.pack(">Q", v)


class DsdFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def file(self, name, data):
        (self.dir / name).write_bytes(data)
        return self.dir / name

    def run_it(self, *args, threads=3, **options):
        env = {**os.environ, "OMP_NUM_THREADS": str(threads)}
        return subprocess.run([DSD_PLUS, *map(str, args)], env=env, timeout=60, **{"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **options})


@unittest.skipUnless(DSD_READY, "needs numpy and a dsd-plus binary")
class DsdFileTest(DsdFiles):
    def test_output_is_that_of_the_first_version_to_the_last_bit(self):
        """Every filter with all that the ends of a file can bring. The sums are those of dsd-plus of version 1.4.1, which was written in C++,
        and for DSD1024 and DSD2048 those of 1.5.0, the first that took them."""
        want = {
            2822400: "ab37194c818836aa", 3072000: "54370ec8bb8c8c81", 5644800: "789512bd80b6131d", 6144000: "3dabe8a8e9bfdbbb",
            11289600: "71f4bc55e5bfe960", 12288000: "efe3760809190519", 22579200: "b7aebd264379bc4a", 24576000: "ba252a560829030b",
            45158400: "9d4b4cc145ad0a77", 49152000: "4c016ff7ff83a1ba", 90316800: "17885d5482a76bf9", 98304000: "1282d61a5114a56a",
        }
        for rate in want:
            with self.subTest(rate=rate):
                clock = 352800 if rate % 352800 == 0 else 384000
                step, got = rate // clock // 8, hashlib.sha256()
                left, right, *others = (noise(34000 * step + 5, f"{rate} {k}") for k in range(5))  # more than one batch
                # The image is used in part; noise bends too much for it, and with dsd-30k a shorter file has none.
                slow = wave((571 if rate > 24576000 else 568) * step, 1500 * step)
                loud = bytes(v | 0x5b for v in left[:9000 * step + 1])
                before, after = self.file("before", dsf(rate, [right[:5000], left[:5000]], low_first=False)), self.file("after", dsf(rate, [left[:300], right[:300]]))
                tracks = [
                    (self.file("long", dsf(rate, [left, right])), ("--next", after)),  # ends inside a frame of the output
                    (self.file("part", dsf(rate, [right[:7001 * step], left[:7001 * step]], 3, False, 1000)), ("--prev", before)),
                    (self.file("loud", dsf(rate, [loud, right, *others])), ("--start", "0:0.0012345")),
                    (self.file("five", dsdiff(rate, [others[0][:6000], right[:6000], left[:6000]], [b"C   ", b"MRGT", b"MLFT"])), ("--prev", after, "--end", ".004")),
                    (self.file("mono", dsdiff(rate, [left[:600 * step]], [b"C   "])), ()),
                    (self.file("slow", dsf(rate, slow)), ()),
                    (self.file("slow mono", dsf(rate, slow[1:], 3)), ()),
                    (self.file("tiny", dsf(rate, [left[:3], right[:3]])), ("--prev", before, "--next", after)),
                ]
                for track, options in tracks:
                    for mode in ("dsd-30k", "dsd-50k"):
                        for out in (clock // 2, clock):
                            done = self.run_it(track, "--mode", mode, "--rate", out, *options)
                            self.assertEqual(done.returncode, 0, done.stderr)
                            got.update(done.stdout + done.stderr)
                self.assertEqual(got.hexdigest()[:16], want[rate])

    def test_products_are_added_before_they_are_rounded(self):
        """Out of some 700 files of noise like these, one sample shows whether the second filter does so. The sums are those of version 1.4.1."""
        for rate, mode, name, want in ((2822400, "dsd-30k", 358, "71c162669a2f2792"), (2822400, "dsd-50k", 70, "bb3bfdace6dd4ced"), (3072000, "dsd-50k", 470, "1806be972f8bfbd8"),
                                       # One sample each: the order of the last sums, the tables and the gain; the tap in the middle.
                                       (2822400, "dsd-50k", 7112, "460350bda954060b"), (2822400, "dsd-50k", 4399, "7842156ef2390b1a")):
            track = self.file("track", dsf(rate, [noise(8000 * rate // 2822400, f"tie {name} {side}") for side in ("left", "right")]))
            self.assertEqual(hashlib.sha256(self.run_it(track, "--mode", mode).stdout).hexdigest()[:16], want)

    def test_any_number_of_threads_gives_the_same(self):
        for rate, seconds in ((2822400, 0.3), (24576000, 0.1), (98304000, 0.05)):
            size = int(rate * seconds) // 8
            track = self.file("track", dsf(rate, [noise(size, "left"), noise(size, "right")]))
            want = self.run_it(track, threads=1).stdout
            for threads in (2, 5, 12, 40, "4,2", "no number"):
                self.assertTrue(self.run_it(track, threads=threads).stdout == want, (rate, threads))

    def test_threads_sleep_while_nobody_reads(self):
        track = self.file("track", dsf(2822400, [noise(300000, "left")] * 2))
        env = {**os.environ, "OMP_NUM_THREADS": "5,2", "OMP_WAIT_POLICY": "PASSIVE"}
        with subprocess.Popen([DSD_PLUS, track], stdout=subprocess.PIPE, env=env) as player:
            def worked():
                return sum(map(int, Path(f"/proc/{player.pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13]))
            time.sleep(0.4)
            self.assertEqual(len(os.listdir(f"/proc/{player.pid}/task")), 5)
            before = worked()
            time.sleep(0.6)
            self.assertLessEqual(worked() - before, 2)  # hundredths of a second
            player.kill()

    def test_damaged_files_are_refused(self):
        left, right = noise(20000, "left"), noise(20000, "right")
        good = dsf(2822400, [left, right])
        other = dsdiff(2822400, [left, right], [b"SLFT", b"SRGT"])
        rate, channels, kind = map(other.index, (b"FS  ", b"CHNL", b"CMPR"))
        audio = len(other) - 40000 - 12
        cases = [
            (good[:27], "open or size"), (b"RIFF" + good[4:], "expected DSF/DFF"), (good[:60], "file bounds"), (good[:8283], "no audio"),
            (patched(good, (28, b"data")), "DSF fmt"), (patched(good, (32, u64(51))), "DSF fmt"), (patched(good, (32, u64(2**64 - 1))), "DSF fmt"),
            (patched(good, (32, u64(2**31))), "file bounds"), (patched(good, (40, u32(2))), "DSF fmt"), (patched(good, (44, u32(1))), "DSF fmt"),
            (patched(good, (52, u32(0))), "DSF fields"), (patched(good, (52, u32(7))), "DSF fields"), (patched(good, (56, u32(2822401))), "DSD rate"),
            (patched(good, (56, u32(44100))), "DSD rate"), (patched(good, (56, u32(180633600))), "DSD rate"), (patched(good, (60, u32(2))), "DSF fields"),
            (patched(good, (72, u32(0))), "DSF fields"), (patched(good, (72, u32(2**32 - 1))), "no audio"), (patched(good, (80, b"junk")), "DSF data"),
            (other[:15], "open or size"), (other[:audio + 13], "no audio"), (patched(other, (12, b"SACD")), "DFF form"), (patched(other, (rate + 4, big(5))), "DSD rate"),
            (patched(other, (rate + 12, struct.pack(">I", 44100))), "DSD rate"), (patched(other, (rate + 4, big(2**63 - 1))), "DSD rate"),
            (patched(other, (channels + 4, big(1))), "DFF channels"), (patched(other, (channels + 12, b"\0\0")), "DFF channels"),
            (patched(other, (channels + 12, b"\0\3")), "DFF channels"), (patched(other, (channels + 12, b"\0\x41")), "DFF channels"),
            (patched(other, (kind + 12, b"DST ")), "compressed DFF"), (patched(other, (audio, b"DST ")), "DST unsupported"),
            (patched(other, (audio, b"NONE")), "no audio"), (patched(other, (audio + 4, big(1))), "no audio"),
            (other[:audio] + chunk(b"DST ", b"") + other[audio:], "DST unsupported"), (other[:32] + other[audio:] + chunk(b"DST ", b"") + other[32:audio], "DST unsupported"),
        ]
        for data, said in cases:
            with self.subTest(said=said, size=len(data)):
                track = self.file("track", data)
                done = self.run_it(track)
                self.assertEqual((done.returncode, done.stdout, done.stderr.decode()), (1, b"", said + "\n"))
                with open(track, "rb") as f:
                    dsd = read_dsd(f)
                self.assertTrue(not dsd or dsd.dst or dsd.rate not in (2822400, 3072000))
        for name in (self.dir, self.dir / "nowhere", "/dev/null", ""):
            done = self.run_it(name)
            self.assertEqual((done.returncode, done.stderr), (1, b"open or size\n"))

    def test_a_wrong_header_does_not_matter(self):
        """Files that were cut, tagged or written without putting the header right play all that is in them, and the pipeline knows how
        much that is. With a new header, every program can read them."""
        left, right = noise(20000, "left"), noise(20000, "right")
        good = dsf(2822400, [left, right])
        shorter = dsf(2822400, [left[:16384], right[:16384]])
        other = dsdiff(2822400, [left, right], [b"SLFT", b"SRGT"])
        audio, tag = len(other) - 40000 - 12, chunk(b"ID3 ", b"ID3\4\0\0\0\0\0\0...")
        rate, names, kind, sound = (other[a:b] for a, b in ((48, 64), (64, 86), (86, audio), (audio, None)))

        def put(*properties, size=None, before=b"", after=sound):
            body = b"DSD " + chunk(b"FVER", b"\1\5\0\0") + before + chunk(b"PROP", b"SND " + b"".join(properties)) + after
            return b"FRM8" + big(len(body) if size is None else size) + body

        self.assertEqual(put(rate, names, kind), other)
        picture = b"ID3\4\0\0" + noise(30000, "picture")
        tagged = patched(good[:-8192] + picture, (12, u64(len(good) - 8192 + len(picture))), (20, u64(len(good) - 8192)))
        cases = [
            # The tag was removed or added, or nobody has filled in how long it has become.
            (patched(good, (12, u64(len(good) + 5000)), (20, u64(len(good)))), good), (good + tag, good), (patched(good + tag, (20, u64(len(good) + 1))), good),
            (patched(good, (12, u64(0))), good), (patched(good, (12, u64(2**64 - 1))), good), (patched(good, (4, u64(0))), good),
            (patched(good, (64, u64(0))), good), (patched(good, (64, u64(8 * 20480 + 1))), good), (patched(good, (64, u64(2**64 - 1))), good),
            (patched(good, (84, u64(0))), good), (patched(good, (84, u64(40960))), good), (patched(good + tag, (84, u64(12 + 40960 + len(tag)))), good),
            (patched(good, (84, u64(2**64 - 1))), good), (good[:-1], shorter), (good[:-8192], shorter), (good[:-9000 + 808], shorter),
            (patched(dsf(3072000, [left, right], low_first=False, block=1000), (64, u64(0))), dsf(3072000, [left, right], low_first=False, block=1000)),
            # No size at all, or the end is missing, and somebody has added a picture since.
            (patched(good + picture, (20, u64(len(good))), (64, u64(2**64 - 1)), (84, u64(12))), good), (tagged, shorter),
            # The same in DSDIFF, and what its chunks may look like besides.
            (other + tag, other), (other[:-4001], dsdiff(2822400, [left[:-2001], right[:-2001]], [b"SLFT", b"SRGT"])), (put(rate, names, kind, size=0), other),
            (put(rate, names, kind, size=2**64 - 1), other), (put(rate, names, kind, size=len(other) - 11), other), (put(rate, names, kind, after=sound + tag[:-1]), other),
            (put(rate, names, kind, b"\0\0"), other), (put(rate, kind), other), (put(names, rate), other), (put(rate, names, kind, before=sound, after=b""), other),
            (put(rate, names, kind, after=b"DSD " + big(40001) + sound[12:] + b"xy"), other), (put(rate, names, kind, after=b"DSD " + big(2**63) + sound[12:]), other),
            (put(rate, names, kind, after=b"DSD " + big(0) + sound[12:]), other), (put(rate, names, kind, size=audio, after=b"DSD " + big(0) + sound[12:]), other),
            (other + chunk(b"DST ", b""), other), (put(rate, names, kind, after=sound + chunk(b"DST ", noise(99, "compressed"))), other), (put(rate, names, kind, size=20), other),
            (put(rate, names, kind, before=chunk(b"DSD ", b"")), other), (put(rate, names, kind, before=chunk(b"DSD ", b""), after=sound + chunk(b"DST ", b"")), other),
        ]
        for nth, (data, same) in enumerate(cases):
            with self.subTest(nth=nth):
                track, want = self.file("track", data), self.file("want", same)
                done = self.run_it(track)
                self.assertEqual((done.returncode, done.stderr), (0, b""))
                self.assertTrue(done.stdout == self.run_it(want).stdout)
                with open(track, "rb") as a, open(want, "rb") as b:
                    dsd = read_dsd(a)
                    self.assertEqual((dsd.bits, dsd.rate, dsd.channels), ((whole := read_dsd(b)).bits, whole.rate, whole.channels))
                self.assertEqual((needs_new_header(want), dsd.fmt), (False, "dsf" if data[:4] == b"DSD " else "dff"))
                written = []
                with mock.patch.object(dsd_slices, "_write_stdout_interruptible", lambda data, _signals, to=written: to.append(data)):
                    self.assertTrue(getattr(dsd_slices, f"_stream_{dsd.fmt}_slice")(str(track), "", "", SignalController()))
                written = self.file("written", b"".join(written))
                self.assertFalse(needs_new_header(written))
                self.assertTrue(self.run_it(written).stdout == done.stdout)
        self.assertTrue(needs_new_header(self.file("track", tagged)))  # other programs take the picture for the missing end
        self.assertTrue(read_dsd(io.BytesIO(put(rate, names, before=chunk(b"DSD ", b""), after=chunk(b"DST ", b"compressed")))).dst)

    def test_other_programs_read_no_further_than_the_whole_is_said_to_be(self):
        """Its size may have stayed what it was before the audio came, while that of the audio is right. In the second file the audio
        has an odd length, and a byte behind it that fills up."""
        for data, names in (([noise(20000, "left"), noise(20000, "right")], [b"SLFT", b"SRGT"]), ([noise(20001, "one")], [b"C   "])):
            good = dsdiff(2822400, data, names)
            size, audio = len(good) - 12, len(good) - (len(data) * len(data[0]) + 1) // 2 * 2 - 12
            self.assertEqual(good[audio:audio + 4], b"DSD ")
            tag = chunk(b"ID3 ", b"ID3\4\0\0")
            for file, new in ((good, False), (good + tag, False), (patched(good + tag, (4, big(size + len(tag)))), False), (good + chunk(b"DST ", b""), False),
                              *((patched(good, (4, big(told))), True) for told in (20, audio - 12, audio, size - 2, size - 1, size + 1))):
                with self.subTest(channels=len(data), told=int.from_bytes(file[4:12], "big"), size=len(file)):
                    self.assertEqual(needs_new_header(self.file("track", file)), new)

    def test_the_end_is_found_in_blocks_of_any_size(self):
        """Without the number of samples, it is where the last block holds nothing but zeros. What a block is, the file says."""
        for block in (1, 1000, 65536, 65537, 200001):
            for filled in sorted({n for n in (0, 1, block - 65537, block - 65536, block - 65535, block - 1, block) if 0 <= n <= block}):
                for others in (0, filled // 2, filled):
                    with self.subTest(block=block, filled=filled, others=others):
                        sides = [b"i" * block + b"i" * n + bytes(block - n) for n in (others, filled)]
                        track = self.file("track", patched(dsf(2822400, sides, block=block), (64, u64(0))))
                        with open(track, "rb") as f:
                            self.assertEqual(read_dsd(f).bits, 8 * (block + filled))
                        self.assertEqual(len(self.run_it(track).stdout), 8 * (block + filled))  # a byte for each frame
        size = 256 << 20  # the file takes no space, and the block no memory
        head = patched(dsf(2822400, [b"i"], kind=1)[:92], (12, u64(92 + size)), (64, u64(0)), (72, u32(size)), (84, u64(12 + size)))
        with open(track, "wb") as f:
            f.write(head)
            f.seek(92 + size - 70000)
            f.write(b"i")
            f.truncate(92 + size)
        done = self.run_it(track, "--end", "0.001", threads=1, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_AS, (size // 2, size // 2)))
        self.assertEqual((done.returncode, len(done.stdout)), (0, 8 * 353), done.stderr)
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with open(track, "rb") as f:
            self.assertEqual(read_dsd(f).bits, 8 * (size - 69999))
        self.assertLess(tracemalloc.get_traced_memory()[1], 1 << 20)

    def test_a_damaged_neighbour_is_left_out(self):
        good = dsf(2822400, [noise(6000, "left"), noise(6000, "right")])
        track, alone = self.file("track", good), self.run_it(self.file("track", good)).stdout
        odd = self.file("odd", dsf(2822400, [noise(6000, "left"), noise(6000, "right")], 3))
        for name, data, said in (("--prev", good[:50], "file bounds"), ("--next", good[:8283], "no audio"), ("--prev", dsf(3072000, [b"i" * 99] * 2), "other rate"),
                                 ("--prev", odd.read_bytes(), "cut inside a byte"), ("--next", b"", "open or size")):
            done = self.run_it(track, name, self.file("other", data))
            self.assertEqual((done.returncode, done.stderr.decode()), (0, f"dsd-plus: neighbouring track ignored: {said}\n"))
            self.assertTrue(done.stdout == alone)
        self.assertEqual(self.run_it(odd, "--next", track).stderr, b"dsd-plus: neighbouring track ignored: cut inside a byte\n")

    def test_options(self):
        track = self.file("track", dsf(2822400, [noise(8000, "left"), noise(8000, "right")]))
        whole = self.run_it(track, "--rate", "176400").stdout
        self.assertEqual(len(whole), 8 * 4000)
        for options, first, last in (
            (("--start", "0.01"), 1764, 4000), (("--start", "0:0.010000000001"), 1765, 4000), (("--start", "0:00:.01", "--end", "00.02"), 1764, 3528),
            (("--end", "5."), 0, 4000), (("--start", "9223372036854775807:59:59", "--end", "1:0"), 4000, 4000), (("--end", "1", "--end", "0"), 0, 0),
        ):
            self.assertTrue(self.run_it(track, "--rate", "176400", *options).stdout == whole[8 * first:8 * last], options)
        for options, said in (
            (("--start",), "missing value"), (("--start", ""), "empty option"), (("--speed", "1"), "unknown option"), (("--rate", "44100"), "PCM rate/family"),
            (("--rate", "192000"), "PCM rate/family"), (("--rate", "-176400"), "number"), (("--mode", "dsd-20k"), "mode"), (("--start", "1:2:3:4"), "time format"),
            (("--start", "1e3"), "number"), (("--start", "."), "seconds"), (("--start", "0.0000000000001"), "seconds"), (("--start", ":1"), "number"),
            (("--start", "9223372036854775808"), "number"), (("--start", "0.02", "--end", "0.01"), "reversed range"),
            *((("--channels", "mix", "--levels", text), "levels") for text in ("1,1,1", "1,1,1,1,1", "1,1,-1,1", "1,1,nan,1", "1,inf,1,1", "1,1,,1", "1,1, 1,1", "one,1,1,1")),
        ):
            done = self.run_it(track, *options)
            self.assertEqual((done.returncode, done.stdout, done.stderr.decode()), (1, b"", said + "\n"), options)
        self.assertIn(b"dsd-plus FILE", self.run_it().stderr)

    def test_an_output_that_takes_no_more(self):
        """The pipeline tells by SIGPIPE that the player has left, from an error that the track is lost."""
        size = 200000
        track = self.file("track", dsf(2822400, [noise(size, "left"), noise(size, "right")]))
        with open("/dev/full", "wb") as full:
            done = self.run_it(track, stdout=full)
            self.assertEqual((done.returncode, done.stderr), (1, b"write\n"))
            done = self.run_it(track, "--end", "0.001", stdout=full)
            self.assertEqual((done.returncode, done.stderr), (1, b"flush\n"))
        done = self.run_it(track, preexec_fn=lambda: os.close(1), stdout=None)
        self.assertEqual((done.returncode, done.stderr), (1, b"write\n"))
        with subprocess.Popen([DSD_PLUS, track], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as player:
            player.stdout.read(1)
            player.stdout.close()
            self.assertEqual((player.wait(20), player.stderr.read()), (-signal.SIGPIPE, b""))


NAMED = {"FL": b"MLFT", "FR": b"MRGT", "FC": b"C   ", "LFE": b"LFE ", "BL": b"LS  ", "BR": b"RS  "}
FIVE_ONE = [*NAMED]  # as `all` puts them out
Q = 0.5**0.5
BACKWARDS = bytes(int(f"{v:08b}"[::-1], 2) for v in range(256))


@unittest.skipUnless(DSD_READY, "needs numpy and a dsd-plus binary")
class DsdChannelsTest(DsdFiles):
    """More than two channels. The front alone, as whole numbers, is what the other tests are about; here it is the measure."""

    def decode(self, track, channels, *options, **more):
        done = self.run_it(track, "--channels", channels, *options, **more)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        return done.stdout

    def apart(self, rate, channels, *options, missing=0, low_first=True, before=None, after=None):
        """Each channel decoded in a file of its own."""
        made = {}
        for name, data in channels.items():
            for option, other in (("--prev", before), ("--next", after)):
                if other:
                    options = (*options, option, self.file(f"alone{option}", dsf(rate, [other[name]])))
            done = self.run_it(self.file("alone", dsf(rate, [data], missing, low_first)), *options)
            self.assertEqual((done.returncode, done.stderr), (0, b""))
            made[name] = np.frombuffer(done.stdout, "<i4").reshape(-1, 2)[:, 0] / FULL
        return made

    def same(self, got, want):
        """to within the rounding to 32 bits, once in either number"""
        want = np.stack(want, 1)
        got = np.frombuffer(got, "<f4").reshape(-1, want.shape[1])
        self.assertEqual(got.shape, want.shape)
        self.assertLessEqual((np.abs(got - want) - 2.0**-24 * np.abs(want)).max(initial=0), 2.0**-30)

    def test_each_channel_is_what_it_is_called(self):
        """What the channel types of DSF and the names in DSDIFF mean, and what is made of those that say nothing. Every rate has its turn."""
        rates = [clock * times for times in (64, 128, 256, 512, 1024, 2048) for clock in (44100, 48000)]
        named = [*NAMED.values()]
        files = [  # the channel type or the names, and what the channels are, in the order of the file
            (3, ["FL", "FR", "FC"]), (4, ["FL", "FR", "BL", "BR"]), (5, ["FL", "FR", "FC", "LFE"]), (6, ["FL", "FR", "FC", "BL", "BR"]), (7, FIVE_ONE),
            (7, ["FL", "FR", "BL", "BR"]), (5, FIVE_ONE), (2, ["FL", "FR", "FC", "BL", "BR"]), (0, ["FL", "FR", "FC"]), (1, ["FL", "FR"]),
            ([named[k] for k in (3, 5, 0, 2, 4, 1)], ["LFE", "BR", "FL", "FC", "BL", "FR"]), ([b"C   ", b"RS  ", b"LS  ", b"SRGT", b"SLFT"], ["FC", "BR", "BL", "FR", "FL"]),
            ([b"RS  ", b"LS  ", b"MLFT", b"MRGT"], ["BR", "BL", "FL", "FR"]), ([b"LFE ", b"MRGT", b"MLFT"], ["LFE", "FR", "FL"]), ([b"MRGT", b"MLFT"], ["FR", "FL"]),
            ([b"C%03d" % k for k in range(6)], FIVE_ONE), ([b"C%03d" % k for k in range(8)], [*FIVE_ONE, "7", "8"]),
            ([*named[::-1], b"C006"], ["FC", "LFE", "BL", "BR", "FR", "FL", "7"]), ([*named[:3], *named[2:5]], FIVE_ONE),
            ([b"C   ", b"MRGT", b"MLFT", b"C003"], ["BL", "FR", "FL", "BR"]), ([b"C   ", b"LFE ", b"LS  ", b"RS  "], ["FL", "FR", "BL", "BR"]),
        ]
        for nth, (told, names) in enumerate(files):
            with self.subTest(told=told, names=names):
                rate = rates[nth % 12]
                channels = {name: noise(700 * (rate // 2822400) + nth, f"{nth} {name}") for name in names}
                data, missing, low_first = [*channels.values()], 0, False
                if isinstance(told, list):
                    track = self.file("track", dsdiff(rate, data, told))
                else:
                    missing, low_first = nth % 3, nth % 4 < 2
                    track = self.file("track", dsf(rate, data, missing, low_first, (4096, 1000, 1, 512)[nth % 4], told))
                options = ("--mode", ("dsd-30k", "dsd-50k")[nth % 2], "--rate", (176400, 192000)[nth % 2] * (1 + nth % 4 // 2))
                want = self.apart(rate, channels, *options, missing=missing, low_first=low_first)
                self.same(self.decode(track, "all", *options), [want[name] for name in FIVE_ONE if name in names])
                silent = 0 * want["FL"]
                want = {name: want.get(name, silent) for name in FIVE_ONE}
                def mixed(front=1, centre=1, surround=1, lfe=1):
                    return [front * want["F" + side] + Q * (centre * want["FC"] + surround * want["B" + side]) + 0.5 * lfe * want["LFE"] for side in "LR"]

                self.same(self.decode(track, "mix", *options), mixed())
                for front, centre, surround, lfe in ((1, 0.25, 1.5, 0), (0.75, 0, 0.5, 2)):
                    told = ("--levels", f"{front},{centre},{surround},{lfe}", *options)
                    self.same(self.decode(track, "mix", *told), mixed(front, centre, surround, lfe))
                    each = zip(FIVE_ONE, (front, front, centre, lfe, surround, surround))
                    self.same(self.decode(track, "all", *told), [level * want[name] for name, level in each if name in names])
                want |= {"SL": want["BL"], "SR": want["BR"]}  # the surrounds go by either name
                for a, b in (("FL", "FR"), ("FC", "LFE"), ("BL", "BR"), ("SL", "SR"), ("BR", "FC"), ("LFE", "FR")):
                    got = self.decode(track, f"{a},{b}", *options)
                    self.same(got, [want[a], want[b]])
                    for side, name in enumerate((a, b)):  # not only soft
                        self.assertEqual(np.frombuffer(got, "<f4")[side::2].any(), want[name].any())
                front = self.run_it(track, *options).stdout
                self.assertTrue(front == self.decode(track, "front", *options))
                self.same(self.decode(track, "FL,FR", *options), np.frombuffer(front, "<i4").reshape(-1, 2).T / FULL)

    def test_a_single_channel_is_left_and_right(self):
        track = self.file("track", dsf(2822400, [noise(5000, "one")], kind=1))
        stereo = self.file("stereo", dsf(2822400, [noise(5000, "left"), noise(5000, "right")]))
        for options in ((), ("--prev", stereo), ("--next", stereo)):
            front = np.frombuffer(self.run_it(track, *options).stdout, "<i4").reshape(-1, 2).T / FULL
            for channels in ("mix", "all", "FL,FR"):
                self.same(self.decode(track, channels, *options), front)
        self.assertEqual(self.decode(track, "FC,LFE"), bytes(8 * 5000))

    def test_neighbours_and_parts_make_the_whole(self):
        """Also where the neighbour keeps the same channels in another order, in the other kind of file."""
        for rate in (2822400, 24576000):
            step = rate // (384000 if rate % 48000 == 0 else 352800) // 8
            size, cut = 36000 * step + 3, 34000 * step  # more than one batch
            channels = {name: noise(size, f"{rate} {name}") for name in FIVE_ONE}
            shuffled = ["BR", "FC", "FL", "LFE", "FR", "BL"]
            whole = self.file("whole", dsf(rate, [*channels.values()], low_first=False, kind=7))
            a = self.file("a", dsf(rate, [v[:cut].translate(BACKWARDS) for v in channels.values()], block=1000, kind=7))
            b = self.file("b", dsdiff(rate, [channels[name][cut:] for name in shuffled], [NAMED[name] for name in shuffled]))
            clock = rate // step // 8
            for wanted in ("mix", "all", "FC,LFE"):
                with self.subTest(rate=rate, wanted=wanted):
                    want = self.decode(whole, wanted)
                    self.assertTrue(self.decode(a, wanted, "--next", b) + self.decode(b, wanted, "--prev", a) == want)
                    times = ["0", *(f"{(at - 0.5) / clock:.12f}" for at in (1, 700, 33000, 35990)), "1:0"]
                    self.assertTrue(b"".join(self.decode(whole, wanted, "--start", x, "--end", y) for x, y in zip(times, times[1:])) == want)

    def test_a_cut_inside_a_frame_moves_every_channel(self):
        names, sizes = ["FL", "FR", "FC", "BL", "BR"], {"before": 3000, "track": 9001, "after": 3000}
        parts = {part: {name: noise(size, f"{part} {name}") for name in names} for part, size in sizes.items()}
        rate = 5644800
        track, before, after = (self.file(part, dsf(rate, [*parts[part].values()], kind=6)) for part in ("track", "before", "after"))
        want = self.apart(rate, parts["track"], before=parts["before"], after=parts["after"])
        # Where the neighbours stand on the command line does not matter.
        self.same(self.run_it(track, "--prev", before, "--channels", "all", "--next", after).stdout, [want[name] for name in names])
        self.same(self.decode(track, "mix", "--prev", before, "--next", after), [want["F" + side] + Q * (want["FC"] + want["B" + side]) for side in "LR"])

    def test_each_channel_has_an_image_of_its_own(self):
        """Beyond the ends of a file, which goes by how loud and how deep the channel is there."""
        size = 2000
        channels = {name: wave(size, period)[nth % 2] for nth, (name, period) in enumerate(zip(FIVE_ONE, (1500, 700, 2300, 1100, 40, 1900)))}
        track = self.file("track", dsf(2822400, [*channels.values()], kind=7))
        want = self.apart(2822400, channels)
        self.same(self.decode(track, "all"), [*want.values()])
        self.same(self.decode(track, "BL,FC"), [want["BL"], want["FC"]])
        self.assertTrue(all(np.abs(want[name][[0, -1]]).min() > 0.01 for name in ("FL", "FC", "LFE", "BR")))

    def test_a_neighbour_with_other_channels_is_left_out(self):
        data = [noise(6000, f"{k}") for k in range(6)]
        track, quad = self.file("track", dsf(2822400, data, kind=7)), self.file("quad", dsf(2822400, data[:4], kind=4))
        for one, kind, count in ((track, 2, 2), (track, 6, 5), (quad, 5, 4)):
            other = self.file("other", dsf(2822400, data[:count], kind=kind))
            for channels in ("mix", "all", "FL,FR"):
                for option in ("--prev", "--next"):
                    done = self.run_it(one, "--channels", channels, option, other)
                    self.assertEqual((done.returncode, done.stderr), (0, b"dsd-plus: neighbouring track ignored: other channels\n"))
                    self.assertTrue(done.stdout == self.decode(one, channels))
            self.assertEqual(self.run_it(one, "--next", other).stderr, b"")  # the front alone has no need to care

    def test_any_number_of_threads_gives_the_same(self):
        for rate, size, kind, count in ((2822400, 70000, 7, 6), (98304000, 500000, 6, 5)):
            track = self.file("track", dsf(rate, [noise(size, f"{k}") for k in range(count)], kind=kind))
            following = self.file("next", dsf(rate, [noise(20000, f"next {k}") for k in range(count)], kind=kind))
            for channels in ("mix", "all", "BL,LFE"):
                want = self.decode(track, channels, "--next", following, threads=1)
                for threads in (2, 5, 40):
                    self.assertTrue(self.decode(track, channels, "--next", following, threads=threads) == want, (rate, channels, threads))

    def test_a_mix_may_be_louder_than_full_scale(self):
        track = self.file("track", dsf(2822400, [b"\xff" * 20000] * 6, kind=7))
        front = self.run_it(track)
        self.assertIn(b"Clipped samples", front.stderr)
        mix = np.frombuffer(self.decode(track, "mix"), "<f4")[2000:-2000]
        # All bits at 1 are 6 dB above 0 dB of SACD, which is -6 dBFS.
        self.assertLess(np.abs(mix - 2 * 10**(-6 / 20) * (1.5 + 2 * 0.5**0.5)).max(), 1e-6)

    def test_what_channels_may_be(self):
        track = self.file("track", dsf(2822400, [noise(3000, f"{k}") for k in range(6)], kind=7))
        for wrong in ("front,mix", "Mix", "FC", "FC,", "FL,FR,FC", "FL,BC", "fl,fr", "FL FR", ","):
            done = self.run_it(track, "--channels", wrong)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (1, b"", b"channels\n"), wrong)
        self.assertEqual(self.run_it(track, "--channels").stderr, b"missing value\n")
        for levels in ("0,1,1,1", "0.5,0,0,0"):  # the front as it is has none
            self.assertTrue(self.decode(track, "front", "--levels", levels) == self.run_it(track).stdout, levels)
        self.assertEqual(self.decode(track, "FL,FR", "--levels", "0,1,1,1"), bytes(8 * 3000))
        self.assertTrue(self.decode(track, "all", "--channels", "mix") == self.decode(track, "mix"))  # the last one counts


if __name__ == "__main__":
    unittest.main()
