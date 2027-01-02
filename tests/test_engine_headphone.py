#!/usr/bin/env python3
"""The correction for a headphone in the compiled engine. Needs numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_headphone
"""

import json
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from tests import test_engine
from tests.test_headphones import headphone_option


def sections(bands, rate, hz):
    """Their response by the cookbook of Robert Bristow-Johnson."""
    z, out = np.exp(-2j * np.pi * np.asarray(hz) / rate), 1
    for kind, f0, db, q in bands:
        a, w = 10 ** (db / 40), 2 * np.pi * f0 / rate
        c, al = np.cos(w), np.sin(w) / 2 / q
        if kind == "P":
            b, d = (1 + al * a, -2 * c, 1 - al * a), (1 + al / a, -2 * c, 1 - al / a)
        else:
            s, sq = 1 if kind == "L" else -1, 2 * a**0.5 * al
            b = a * ((a + 1) - s * (a - 1) * c + sq), s * 2 * a * ((a - 1) - s * (a + 1) * c), a * ((a + 1) - s * (a - 1) * c - sq)
            d = (a + 1) + s * (a - 1) * c + sq, -s * 2 * ((a - 1) + s * (a + 1) * c), (a + 1) + s * (a - 1) * c - sq
        out = out * np.polyval(b[::-1], z) / np.polyval(d[::-1], z)
    return out


class HeadphoneTest(test_engine.EngineTest):
    def response(self, value, rate, hz, seconds):
        x = np.zeros((int(rate * seconds), 2))
        x[100] = 0.05
        y = self.frames("--ratio", 1, "--headroom", 0, "--headphone", value, data=self.pcm(x), rate=rate)[100:, 0]
        return 20 * np.log10(np.abs(np.exp(-2j * np.pi * np.outer(hz, np.arange(len(y))) / rate) @ y))

    def test_sections_sound_as_they_are_written(self):
        """Narrow ones in the bass ring for seconds; the filter has to hold them at every rate. A cut rings at half strength."""
        hz = np.r_[np.geomspace(20, 300, 40), 1000, 8000]
        for rate, bands, strength in (
            (44100, [("P", 26, 8, 6)], 1), (48000, [("P", 26, -12, 6)], 0.5), (44100, [("P", 20, -24, 0.1)], 1), (96000, [("L", 40, 12, 4), ("H", 9000, -6, 0.7)], 1),
            (44100, [("P", 10, 6, 1), ("P", 34, 2, 0.05), ("H", 20000, 5, 0.3), ("P", 21000, -8, 2), ("P", 249, -1.6, 0.03), ("P", 5496, -3.9, 0.01)], 1), (192000, [("L", 12, 9, 0.5), ("P", 22050, -6, 0.1)], 1),
            (44100, [("P", 31, 4, 3), ("P", 33, 4, 3), ("P", 32, -6, 3)], 1), (44100, [("P", 20 * 1.24**n, (-1) ** n * 6, 2.5) for n in range(32)], 1),
        ):
            with self.subTest(rate=rate, bands=bands[:3], strength=strength):
                got = self.response(headphone_option("", "", strength, 0, bands), rate, hz, 4)
                want = 20 * strength * np.log10(np.abs(sections(bands, rate, hz)))
                np.testing.assert_allclose(got - got[-2], want - want[-2], atol=0.05)

    def test_bass_works_without_sections(self):
        hz = [25, 105, 1000]
        got = self.response("1.0,4.0", 48000, hz, 1)
        np.testing.assert_allclose(got - got[-1], 20 * np.log10(np.abs(sections([("L", 105, 4, 0.7)], 48000, hz))), atol=0.02)
        data = self.noise(0.2)
        for idle in ("1,0", headphone_option("hd820", "harman", 0)):
            self.assertEqual(self.engine("--ratio", 1, "--headphone", idle, data=data).stdout, self.engine("--ratio", 1, data=data).stdout)

    def test_what_is_wrong_is_refused(self):
        for value in ("", "1", "1.1,0", "1,6.1", "1,0,", "1,0,P:20:1", "1,0,P:20:1:1:1", "1,0,X:20:1:1", "1,0,PK:20:1:1", "1,0,P:9.9:1:1", "1,0,P:22051:1:1", "1,0,P:20:24.1:1", "1,0,P:20:1:0.009",
                      "1,0,P:20:1:10.1", "1,0,P:20:nan:1", "1,0,P:20: 1:1", "1,0" + ",P:20:1:1" * 33):
            with self.subTest(value=value):
                done = self.engine("--ratio", 1, "--headphone", value, data=bytes(800), ok=False)
                self.assertEqual([done.returncode, done.stdout], [2, b""])
                self.assertIn(b"--headphone", done.stderr)

    def test_a_long_decay_runs_on_in_the_next_track(self):
        rate, chain = 44100, ("--ratio", 1, "--headphone", "1,0,P:26:12:8")
        tone, pause = self.pcm(np.tile(0.05 * np.sin(2 * np.pi * 26 * np.arange(3 * rate) / rate)[:, None], 2)), bytes(8 * rate)
        before = self.tmp / "before.pcm"
        before.write_bytes(tone)
        whole = self.frames(*chain, data=tone + pause, rate=rate)[-len(pause) // 8 - rate // 50:]
        error = self.frames(*chain, "--lead-in", before, data=pause, rate=rate) - whole.astype(float)
        self.assertLess(20 * np.log10(np.abs(error).max() / np.abs(whole).max() + 1e-20), -90)

    def test_with_loudness_and_a_room(self):
        for target in ("harman", "diffuse"):
            chain = ("--ratio", 1, "--headphone", headphone_option("ie900", target), "--brir", "reference_room,1,1,30",
                     "--rme-loudness", "7,7,-30,-38", "--loudness-match", "1,0,na,-18,na,off")
            with self.subTest(target=target):
                self.engine(*chain, data=self.noise(0.5, 48000), rate=48000)
                info = json.loads((self.tmp / "telemetry.json").read_text())
                self.assertTrue(info["field_active"] and info["brir_active"] and info["loudness_match_active"] and info["rme_loudness_active"])
                self.assertEqual((info["clipped_samples"], info["limiter_active_frames"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
