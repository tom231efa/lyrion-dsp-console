#!/usr/bin/env python3
"""The two conversions of sox-dsd that are not left to the effects chain of SoX: not a bit may differ from what that makes, which is in the
same program. Needs numpy and the program. One test compiles it, with what packaging/build.sh keeps of SoX (SOX_LIB, else its cache).

    SOX_DSD=/path/to/sox-dsd python3 -m unittest tests.test_sox_dsd
"""

from itertools import product
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import time
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from tests.test_engine import one_bit, write_dsf
from tests.test_pipeline import SOX_DSD

ROOT = Path(__file__).resolve().parents[1]
SOX_LIB = Path(os.environ.get("SOX_LIB") or ROOT / "packaging/cache/deps")
RAW = ("-t", "raw", "-e", "signed-integer", "-c", "2", "-L")


def samples(frames, bits=32, peak=0.4):
    """Two channels that differ, noise over tones, in the lowest bytes as well."""
    t = np.arange(frames)
    noise = np.random.default_rng(frames).uniform(-0.05, 0.05, (frames, 2))
    x = np.round((peak * np.sin(t[:, None] * [0.013, 0.0071]) + noise) * 2 ** (bits - 1)).astype("<i4")
    return x.tobytes() if bits == 32 else x.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()


@unittest.skipUnless(np is not None and os.access(SOX_DSD, os.X_OK), "needs numpy and sox-dsd")
class SoxDsdTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)

    def made(self, *args, sound=b"", ok=True):
        done = subprocess.run([SOX_DSD, *map(str, args)], input=sound, capture_output=True, timeout=60)
        self.assertEqual(done.returncode == 0, ok, (args, done.stderr))
        return done.stdout if ok else done

    def assertSameDsd(self, sound, rate, bits, dsd_rate, modulator, drop=0):
        """Through a pipe, where the head cannot tell the length, and into a file."""
        into = self.box / "sox.dsf", self.box / "ours.dsf"
        pipes = []
        for file in (False, True):
            pipes += [self.made("-q", *RAW, "-r", rate, "-b", bits, "-", "-t", "dsf", "-b", 1, into[0] if file else "-", "rate", "-v", "-s", dsd_rate, "sdm", "-f", modulator,
                                *(["trim", f"{drop}s"] if drop else []), sound=sound),
                      self.made("modulate", rate, bits, dsd_rate, modulator, drop, into[1] if file else "-", sound=sound)]
        want, got = (path.read_bytes() for path in into)
        self.assertEqual((pipes[2:], pipes[0] == pipes[1], want == got), ([b"", b""], True, True))
        frames = len(sound) // (bits // 4)
        self.assertEqual(struct.unpack_from("<Q", got, 64)[0], max(0, (2 * frames * dsd_rate + rate) // (2 * rate) - drop) or 2 ** 64 - 1)
        self.assertEqual(pipes[1][92:], got[92:])

    def test_dsd_is_that_of_sox(self):
        kinds = tuple(product((24, 32), ("clans-7", "clans-5")))
        for i, (tier, base, times) in enumerate(product((64, 128, 256, 512), (44100, 48000), (1, 4, 8, 16))):
            bits, modulator = kinds[(i + i // 4) % 4]  # each of them at every base and tier
            with self.subTest(rate=base * times, tier=tier, bits=bits, modulator=modulator):
                self.assertSameDsd(samples(1000 * times + 7003, bits), base * times, bits, base * tier, modulator, 8192 * tier // times // 8 * (i // 2 % 2))

    def test_dsd_of_any_length(self):
        # Of no sound at all, of less than a byte, and with an end anywhere in the blocks of the file and of the program
        for frames, drop in product((0, 1, 3, 511, 4095, 4096, 4097, 8192, 50021), (0, 5, 262144)):
            with self.subTest(frames=frames, drop=drop):
                self.assertSameDsd(samples(frames), 352800, 32, 2822400, "clans-7", drop)
        whole = samples(5000, 24)
        self.assertEqual(self.made("modulate", 88200, 24, 2822400, "clans-5", 0, "-", sound=whole + b"12345"),  # less than a frame
                         self.made("modulate", 88200, 24, 2822400, "clans-5", 0, "-", sound=whole))

    def test_dsd_at_a_rate_that_does_not_divide(self):
        for rate, dsd_rate in ((302400, 12288000), (400000, 24576000), (352800, 12288000)):
            self.assertSameDsd(samples(20011), rate, 32, dsd_rate, "clans-7")

    def test_what_is_too_loud_is_clipped_alike_and_told(self):
        square = np.where(np.arange(20000) // 40 % 2, 2 ** 31 - 1, -2 ** 31)[:, None].repeat(2, 1).astype("<i4").tobytes()
        self.assertSameDsd(square, 705600, 32, 22579200, "clans-7")
        told = [re.findall(r"rate clipped \d+ samples", subprocess.run([SOX_DSD, *args], input=square, capture_output=True).stderr.decode()) for args in (
            ["modulate", "705600", "32", "22579200", "clans-7", "0", "-"],
            ["-q", *RAW, "-r", "705600", "-b", "32", "-", "-t", "dsf", "-b", "1", "-", "rate", "-v", "-s", "22579200", "sdm", "-f", "clans-7"])]
        self.assertEqual((told[0], len(told[0])), (told[1], 1))

    def assertSamePcm(self, rate, ours, sox, sound=b""):
        got = self.made("decode", rate, *ours, sound=sound)
        self.assertTrue(got == self.made("-q", *sox, *RAW, "-b", 32, "-", "gain", "-6.0", "rate", "-v", "-s", rate, sound=sound), (rate, ours))
        return got

    def test_samples_are_those_of_sox(self):
        bits = one_bit(0.3 * np.sin(np.arange(200003)[:, None] * [0.0011, 0.0023]))
        path = self.box / "x.dsf"
        for rate, length in ((2822400, 200003), (3072000, 200000), (11289600, 65536), (24576000, 200001), (22579200, 5)):
            file = write_dsf(path, bits[:length], rate).read_bytes()
            for out in ((48000 if rate % 44100 else 44100) * n for n in (1, 2, 4, 16)):
                with self.subTest(rate=rate, length=length, out=out):
                    got = self.assertSamePcm(out, [path], [path])
                    self.assertEqual(len(got), 8 * ((2 * length * out + rate) // (2 * rate)))
                    self.assertTrue(got == self.assertSamePcm(out, ["-", "dsf"], ["-t", "dsf", "-"], file))
        strange = path.rename(self.box / "a [b] é.dsf")
        self.assertEqual(self.made("decode", 176400, strange), self.made("decode", 176400, "-", "dsf", sound=file))

    def test_samples_of_other_sources_are_those_of_sox(self):
        bits = one_bit(0.3 * np.sin(np.arange(160000)[:, None] * [0.0011, 0.0023]))
        names = b"SND FS  " + struct.pack(">QI", 4, 2822400) + b"CHNL" + struct.pack(">QH", 10, 2) + b"SLFTSRGT"
        audio = np.packbits(bits, axis=0).tobytes()
        form = b"DSD PROP" + struct.pack(">Q", len(names)) + names + b"DSD " + struct.pack(">Q", len(audio)) + audio
        dff = self.box / "x.dff"
        dff.write_bytes(b"FRM8" + struct.pack(">Q", len(form)) + form)
        self.assertEqual(self.assertSamePcm(176400, [dff], [dff]), self.assertSamePcm(176400, ["-", "dff"], ["-t", "dff", "-"], dff.read_bytes()))

        left = bytearray(write_dsf(self.box / "x.dsf", bits[:, [0, 0]], 2822400).read_bytes())  # one channel, which is heard on both sides
        mono = left[:92] + b"".join(left[at:at + 4096] for at in range(92, len(left), 8192))
        struct.pack_into("<Q", mono, 12, len(mono)), struct.pack_into("<II", mono, 48, 1, 1), struct.pack_into("<Q", mono, 84, len(mono) - 80)
        self.assertEqual(self.assertSamePcm(176400, ["-", "dsf"], ["-t", "dsf", "-"], bytes(mono)), self.made("decode", 176400, "-", "dsf", sound=bytes(left)))

        for rate, out in ((176400, 44100), (176400, 176400), (192000, 768000), (192000, 712336)):  # as they come from dsd-plus; the second is there already
            self.assertSamePcm(out, ["-", rate], [*RAW, "-b", 32, "-r", rate, "-"], samples(30011))

    def test_it_ends_with_the_player(self):
        """And at once, whether the signal of the closed pipe ends it or not, though there is more to read."""
        sound = self.box / "sound"
        sound.write_bytes(samples(2000000))
        for caught, args in product((False, True), (("modulate", "352800", "32", "11289600", "clans-7", "0", "-"), ("decode", "705600", "-", "352800"))):
            with self.subTest(args, caught=caught), open(sound, "rb") as file:
                player = subprocess.Popen([SOX_DSD, *args], stdin=file, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                          preexec_fn=lambda: signal.signal(signal.SIGPIPE, signal.SIG_IGN if caught else signal.SIG_DFL), restore_signals=False)
                self.assertEqual(len(player.stdout.read(50000)), 50000)
                player.stdout.close()
                begun = time.monotonic()
                self.assertEqual(player.wait(20), 1 if caught else -signal.SIGPIPE)
                self.assertLess(time.monotonic() - begun, 1)
                self.assertEqual(player.stderr.read(), b"sox-dsd: cannot write: Broken pipe\n" if caught else b"")
                player.stderr.close()

    @unittest.skipUnless(Path("/proc/self/schedstat").exists(), "needs the figures of the Linux scheduler")
    def test_every_step_of_a_channel_has_a_thread_that_sleeps_meanwhile(self):
        with subprocess.Popen([SOX_DSD, "modulate", "352800", "32", "11289600", "clans-7", "0", "-"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as waiting:
            waiting.stdin.write(samples(20000))
            waiting.stdin.flush()
            before, until = [], time.monotonic() + 10
            while time.monotonic() < until:
                time.sleep(0.3)
                now = [int((task / "schedstat").read_text().split()[0]) for task in sorted(Path(f"/proc/{waiting.pid}/task").iterdir())]
                if now == before and len(now) == 6:  # one more reads, and one writes
                    break
                before = now
            else:
                self.fail(f"{before} ns of work, and no rest")
            waiting.stdin.close()
        self.assertEqual(waiting.returncode, 0)

    @unittest.skipUnless(shutil.which("g++") and (SOX_LIB / "lib/sox-main.o").exists(), "needs g++ and what packaging/build.sh keeps of SoX")
    def test_the_channels_end_one_after_the_other(self):
        """"rate" has a variable for its end that is the same for all channels. Here it takes its time, and tells of company."""
        (self.box / "test.cpp").write_text("""
            #define main program
            #include "sox_dsd.cpp"
            #undef main
            #include <atomic>

            decltype(sox_effect_handler_t::drain) drain;
            std::atomic_flag busy;

            int watched(sox_effect_t* effect, sox_sample_t* out, std::size_t* size) {
                if (busy.test_and_set()) fail("drain", "two at once");
                std::this_thread::sleep_for(std::chrono::milliseconds(100));
                const int result = drain(effect, out, size);
                busy.clear();
                return result;
            }

            int main(int argc, char** argv) {
                drain = std::exchange(const_cast<sox_effect_handler_t*>(sox_find_effect("rate"))->drain, watched);
                return program(argc, argv);
            }""")
        subprocess.run(["g++", "-std=c++20", "-march=x86-64-v3", "-fopenmp", "-no-pie", f"-I{ROOT / 'src'}", f"-I{SOX_LIB / 'include'}", self.box / "test.cpp", SOX_LIB / "lib/sox-main.o",
                        "-o", self.box / "test", f"-L{SOX_LIB / 'lib'}", "-lsox", "-lm", "-lpthread", "-ldl"], check=True)
        for args in (["modulate", "352800", "32", "2822400", "clans-7", "0", "-"], ["decode", "176400", "-", "352800"]):
            done = subprocess.run([self.box / "test", *args], input=samples(3000), capture_output=True, timeout=60)
            self.assertEqual((done.returncode, done.stderr), (0, b""))
            self.assertTrue(done.stdout == self.made(*args, sound=samples(3000)))

    @unittest.skipUnless(Path("/dev/full").exists(), "needs a disk that is full")
    def test_a_full_disk_is_told(self):
        """SoX writes beyond its buffer when it is told too late, and crashes. The end is written in another way than the rest."""
        for frames, args in product((20, 32768, 100000), (("modulate", "352800", "32", "11289600", "clans-7", "0", "-"), ("decode", "352800", "-", "352800"))):
            with self.subTest(args, frames=frames), open("/dev/full", "wb") as full:
                done = subprocess.run([SOX_DSD, *args], input=samples(frames), stdout=full, stderr=subprocess.PIPE)
                self.assertEqual((done.returncode, done.stderr), (1, b"sox-dsd: cannot write: No space left on device\n"))

    def test_wrong_arguments(self):
        """One line that tells, and nothing for the player."""
        right = ["modulate", "352800", "32", "11289600", "clans-7", "0", "-"]
        wrong = [[*right[:at], value, *right[at + 1:]] for at, values in {
            1: ("0", "x", "-352800", "352800.5", "4000000", ""), 2: ("16", "30", "33"), 3: ("352800", "49152000"), 4: ("clans-9", ""), 5: ("-1", "5s", "9999999999"), 6: (str(self.box / "no/x.dsf"),),
        }.items() for value in values]
        wrong += [right[:-1], [*right, "-"], ["decode"], ["decode", "176400"], ["decode", "0", "-", "dsf"], ["decode", "176400", str(self.box / "none.dsf")], ["decode", "176400", "-", "dxf"],
                  ["decode", "176400", "-", "5"], ["decode", "176400", "-", "dsf"], ["decode", "176400", "-"], ["decode", "176400", "-", "352800", "x"]]
        for args in wrong:
            with self.subTest(args):
                done = self.made(*args, sound=samples(100), ok=False)
                self.assertEqual((done.returncode, done.stdout, done.stderr.count(b"\n")), (1, b"", 1), done.stderr)

    def test_the_rest_is_left_to_sox(self):
        self.assertIn(b"SoX v", self.made("--version"))
        self.assertEqual(len(self.made("-q", "-n", *RAW, "-b", 16, "-r", 8000, "-", "trim", 0, 1)), 32000)
        self.assertNotEqual(self.made("no such file", "-n", ok=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
