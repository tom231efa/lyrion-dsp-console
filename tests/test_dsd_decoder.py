#!/usr/bin/env python3
"""Behaviour of the compiled DSD decoder. Needs numpy and the binary (DSD_PLUS, else the installed one).

    DSD_PLUS=/path/to/dsd-plus python3 -m unittest tests.test_dsd_decoder
"""

from pathlib import Path
import subprocess
import tempfile
import unittest

from tests.test_engine import DSD_PLUS, DSD_READY, FULL, np, one_bit, write_dsf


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
        with tempfile.TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            tone = 0.25 * np.sin(2 * np.pi * 1000 * np.arange(self.RATE // 4) / self.RATE)
            bits, cut = one_bit(np.stack([tone, -tone], 1)), 4096 * 8 * 9
            whole, a, b = (write_dsf(self.dir / name, part, self.RATE) for name, part in (("whole.dsf", bits), ("a.dsf", bits[:cut]), ("b.dsf", bits[cut:])))
            want = self.decode(whole)[0]
            got = np.vstack([self.decode(a, "--next", b)[0], self.decode(b, "--prev", a)[0]])
            self.assertTrue(np.array_equal(got, want))
            self.assertFalse(np.array_equal(np.vstack([self.decode(a)[0], self.decode(b)[0]]), want))
            alone, said = self.decode(a, "--next", self.dir / "nowhere.dsf")
            self.assertTrue(np.array_equal(alone, self.decode(a)[0]))
            self.assertIn("neighbouring track ignored", said)

    def test_a_moving_cut_clips_the_output_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            bits = np.ones((32768 + 8, 2), dtype=np.uint8)
            track = write_dsf(Path(tmp) / "over.dsf", bits, self.RATE)
            y, said = self.decode(track, "--next", track)
            self.assertTrue(np.all(y == 2**31 - 1))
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


if __name__ == "__main__":
    unittest.main()
