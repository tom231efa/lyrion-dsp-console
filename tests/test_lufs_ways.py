"""Albums whose tracks are not all measured in the same way: DSD of either clock, compressed DSD, and folders that also hold PCM. The files have
real headers. Only the decoders are stood in for."""

import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from hifi_lufs import measure as measure_mod, scanner, scanner_fs, store  # noqa: E402

PCM, CD, DAT = "pcm_v2_native", 2822400, 3072000
PLUS = {CD: "dsd_plus_v2_dsd-30k_176400", DAT: "dsd_plus_v2_dsd-30k_192000"}


def dsf(clock):
    return b"DSD " + bytes(24) + b"fmt " + bytes(24) + struct.pack("<I", clock) + bytes(8)


def dst(clock):
    def part(name, content):
        return name + struct.pack(">Q", len(content)) + content
    return b"FRM8" + bytes(8) + b"DSD " + part(b"PROP", b"SND " + part(b"FS  ", struct.pack(">I", clock)) + part(b"CMPR", b"DST "))


class WaysTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.addCleanup(store.close_cached_ro_conns)
        self.box, self.decoder = Path(box.name), Path(box.name) / "decoder"
        self.decoder.touch()
        self.plus = self.sox = str(self.decoder)

    def add(self, name, content=b"fLaC"):
        file = self.box / "music" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)

    def ask(self, name, method):
        with open(self.box / "queue", "a") as queue:
            queue.write(json.dumps({"path": str(self.box / "music" / name), "method": method}) + "\n")

    def scan(self, scope="missing", **options):
        """How many were tried, and how many in vain."""
        def measure(path, method, **_):
            other_clock, compressed = scanner_fs._probe_dsd_family_and_dst(path)
            if path.endswith((".dsf", ".dff")) and (method.startswith("dsd_plus") and (int(method.rsplit("_", 1)[1]) % 48000 == 0) != other_clock
                                                    or compressed and not method.startswith("dsd_ffmpeg")):
                return measure_mod.MeasureResult(ok=False, error="dsd_plus_rc_1_0")
            return measure_mod.MeasureResult(ok=True, track_lufs=-14.0, track_tp_dbtp=-1.0, block_energies=[0.04, 0.05], duration_frames=2, raw_rate=44100)

        with mock.patch.object(scanner, "measure_file_lufs", measure):
            got = scanner.scan_folders([str(self.box / "music")], workers=1, scope=scope, db_path=str(self.box / "db"), status_path=str(self.box / "status"),
                                       miss_queue_path=str(self.box / "queue"), dsd_plus_bin=self.plus, sox_dsd_bin=self.sox, **options)
        return got["queued"], got["failed"]

    def album(self, **methods):
        """What each track gets, by its name without the suffix."""
        reasons = []
        for name, method in methods.items():
            file = next((self.box / "music/album").glob(f"{name}.*"))
            st = file.stat()
            reasons.append(store.lookup_fast(str(file), st.st_size, st.st_mtime_ns, method, "album", db_path=str(self.box / "db"), timeout_sec=5,
                                             dev=st.st_dev, ino=st.st_ino).reason)
        return reasons

    def test_tracks_that_cannot_be_measured_alike_lose_the_value_after_any_scan(self):
        for old, new, methods in (
            (("a.flac", b"fLaC"), ("b.dsf", dsf(CD)), (PCM, PLUS[CD])),
            (("a.dsf", dsf(CD)), ("b.flac", b"fLaC"), (PLUS[CD], PCM)),
            (("a.dsf", dsf(CD)), ("b.dsf", dsf(DAT)), (PLUS[CD], PLUS[DAT])),
        ):
            with self.subTest(old=old[0], new=new[0]):
                self.add("album/" + old[0], old[1])
                self.scan()
                self.assertEqual(self.album(a=methods[0]), ["album_hit"])
                self.add("album/" + new[0], new[1])
                self.ask("album/" + new[0], methods[1])
                for scope in ("misses", "misses", "missing"):
                    self.assertEqual(self.scan(scope)[1], 0)
                    self.assertEqual(self.album(a=methods[0], b=methods[1]), ["album_incomplete"] * 2, scope)
                for file in (old[0], new[0]):
                    (self.box / "music/album" / file).unlink()

    def test_the_value_stays_until_a_new_track_is_measured_in_the_other_ways(self):
        self.add("album/a.dsf", dsf(CD))
        self.scan()
        self.add("album/b.dsf", dsf(CD))
        self.ask("album/b.dsf", "dsd_sox_v2_88200")
        self.scan("misses")
        self.assertEqual(self.album(a=PLUS[CD], b=PLUS[CD]), ["album_hit", "track_miss"])
        self.scan()
        self.assertEqual(self.album(a=PLUS[CD], b=PLUS[CD]), ["album_hit"] * 2)

    def test_a_player_below_48_khz_gets_new_tracks_of_the_other_clock_right_away(self):
        for plus, sox, low in ((self.plus, self.sox, "dsd_sox_v2_44100"), ("", self.sox, "dsd_sox_v2_44100"), ("", "", "dsd_ffmpeg_v2_44100")):
            for clock in (DAT, CD):
                with self.subTest(low=low, plus=bool(plus), clock=clock):
                    self.plus, self.sox = plus, sox
                    self.add("album/a.dsf", dsf(DAT))
                    self.ask("album/a.dsf", low)
                    self.scan()
                    self.add("album/b.dsf", dsf(clock))
                    self.assertEqual(self.scan()[1], 0)
                    self.assertEqual(self.album(a=low, b=low), ["album_hit"] * 2)
                    self.assertEqual(self.scan(), (0, 0))
                    for name in "ab":
                        (self.box / f"music/album/{name}.dsf").unlink()

    def test_playing_an_album_of_both_clocks_does_not_try_what_has_to_fail(self):
        self.add("album/a.dsf", dsf(CD))
        self.add("album/b.dsf", dsf(DAT))
        self.add("album/c.dff", dst(CD))
        self.assertEqual(self.scan()[1], 0)
        for scope in ("missing", "misses", "missing"):
            self.ask("album/a.dsf", PLUS[CD])
            self.ask("album/b.dsf", PLUS[DAT])
            self.ask("album/c.dff", "dsd_ffmpeg_v2_176400")
            tried, failed = self.scan(scope)
            self.assertEqual(failed, 0, scope)
        self.assertEqual(self.scan(), (0, 0))

    def test_both_clocks_for_a_player_with_a_limit(self):
        """Its rate depends on the clock. Once a track of each was played, all have a value at both rates, and new ones get it by themselves."""
        low = {CD: "dsd_sox_v2_88200", DAT: "dsd_sox_v2_96000"}
        self.add("album/a.dsf", dsf(CD))
        self.add("album/b.dsf", dsf(DAT))
        self.ask("album/a.dsf", low[CD])
        self.ask("album/b.dsf", low[DAT])
        self.assertEqual(self.scan()[1], 0)
        self.add("album/c.dsf", dsf(DAT))
        self.assertEqual(self.scan()[1], 0)
        self.assertEqual(self.album(a=low[CD], b=low[DAT], c=low[DAT]), ["album_hit"] * 3)
        # A rate that no track there is played at any more is not kept up.
        (self.box / "music/album/a.dsf").unlink()
        self.add("album/d.dsf", dsf(DAT))
        self.assertEqual([self.scan(), self.scan()], [(3, 0), (0, 0)])  # twice for DSD+, once for the limit

    def test_a_file_that_cannot_be_read_now_is_left_for_the_next_scan(self):
        self.add("album/a.dsf", dsf(CD))
        self.add("album/b.dsf", dsf(CD))
        self.scan()
        self.ask("album/a.dsf", "dsd_sox_v2_88200")
        with mock.patch.object(scanner, "_methods_for_file", side_effect=OSError(5, "I/O error")):
            self.assertEqual(self.scan("misses"), (2, 0))
        self.assertEqual(self.album(a="dsd_sox_v2_88200", b=PLUS[CD]), ["album_hit"] * 2)


if __name__ == "__main__":
    unittest.main()
