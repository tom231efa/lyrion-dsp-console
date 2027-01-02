"""Albums whose tracks are not all measured in the same way: DSD of either clock, compressed DSD, and folders that also hold PCM. The files have
real headers. Only the decoders are stood in for."""

import contextlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from hifi_lufs import channels, measure as measure_mod, measuring, progress, scanner, scanner_fs, store  # noqa: E402

PCM, CD, DAT = "pcm_v2_native", 2822400, 3072000
PLUS = {CD: "dsd_plus_v2_dsd-30k_176400", DAT: "dsd_plus_v2_dsd-30k_192000"}


def dsf(clock, channels=2):
    fmt = struct.pack("<QIIIIIIQII", 52, 1, 0, channels, channels, clock, 1, 8, 1, 0)
    return b"DSD " + struct.pack("<QQQ", 28, 92 + channels, 0) + b"fmt " + fmt + b"data" + struct.pack("<Q", 12 + channels) + bytes(channels)


def flac(channels):
    return b"fLaC\x80\0\0\x22" + bytes(12) + bytes([channels - 1 << 1]) + bytes(21)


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

    def scan(self, scope="missing", broken=None, **options):
        """How many were tried, and how many in vain, as the track and way that are `broken`."""
        def measure(path, method, **_):
            other_clock, compressed = scanner_fs._probe_dsd_family_and_dst(path)
            self.measured.append((Path(path).stem, method))
            if self.measured[-1] == broken:
                return measure_mod.MeasureResult(ok=False, error="timeout")
            if path.endswith((".dsf", ".dff")) and (method.startswith("dsd_plus") and (int(method.removesuffix("_mix").rsplit("_", 1)[1]) % 48000 == 0) != other_clock
                                                    or compressed and not method.startswith("dsd_ffmpeg")):
                return measure_mod.MeasureResult(ok=False, error="dsd_plus_rc_1_0")
            return measure_mod.MeasureResult(ok=True, track_lufs=-14.0, track_tp_dbtp=-1.0, block_energies=[0.04, 0.05], duration_frames=2, raw_rate=44100)

        self.measured = []
        with mock.patch.object(measuring, "measure_file_lufs", measure), contextlib.redirect_stderr(io.StringIO()):
            got = scanner.scan_folders([str(self.box / "music")], workers=1, scope=scope, db_path=str(self.box / "db"), status_path=str(self.box / "status"),
                                       miss_queue_path=str(self.box / "queue"), dsd_plus_bin=self.plus, sox_dsd_bin=self.sox, **options)
        self.tracks = got["tracks"]
        return got["queued"], got["failed"]

    def album(self, **methods):
        """What each track gets, by its name without the suffix."""
        return [result.reason for result in self.looked_up(**methods)]

    def looked_up(self, **methods):
        results = []
        for name, method in methods.items():
            file = next((self.box / "music/album").glob(f"{name}.*"))
            st = file.stat()
            results.append(store.lookup_fast(str(file), st.st_size, st.st_mtime_ns, method, "album", db_path=str(self.box / "db"), timeout_sec=5,
                                             dev=st.st_dev, ino=st.st_ino))
        return results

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

    def test_more_than_two_channels_are_measured_as_their_mix(self):
        for rest, two, six, usual in ((".flac", flac(2), flac(6), (PCM,)), (".dsf", dsf(CD), dsf(CD, 6), (PLUS[CD], "dsd_plus_v2_dsd-30k_352800"))):
            with self.subTest(rest):
                mixes = [method + "_mix" for method in usual]
                self.add("album/a" + rest, six)
                self.assertEqual(self.scan(), (len(usual), 0))
                self.assertEqual(self.album(a=mixes[0]), ["album_hit"])
                # One with two channels gets both values: its own, and that of the mix for the album.
                self.add("album/b" + rest, two)
                self.assertEqual(self.scan(), (2 * len(usual), 0))
                self.assertEqual(set(self.measured), {("b", method) for method in (*usual, *mixes)})
                self.assertEqual(self.album(a=mixes[0], b=usual[0]), ["album_hit"] * 2)
                self.assertEqual(self.scan(), (0, 0))
                # Played before the scan got to it, by itself.
                self.add("album/c" + rest, six)
                self.ask("album/c" + rest, mixes[0])
                self.ask("album/c" + rest, usual[0])  # as a version that knew only two channels may have left it
                self.scan("misses")
                self.assertEqual(self.measured, [("c", mixes[0])])
                self.assertEqual(self.album(a=mixes[0], b=usual[0], c=mixes[0]), ["album_hit"] * 3)
                for name in "abc":
                    (self.box / f"music/album/{name}{rest}").unlink()

    def test_a_stereo_track_beside_others_gets_the_value_of_the_album_by_itself(self):
        """Also in a way that is only measured once it was asked for, and without the others being played."""
        for rest, two, six, low in ((".flac", flac(2), flac(6), "pcm_v2_ar48000"), (".dsf", dsf(CD), dsf(CD, 6), "dsd_sox_v2_88200")):
            with self.subTest(rest):
                self.add("album/a" + rest, two)
                self.add("album/b" + rest, six)
                self.scan()
                before, = self.looked_up(a=low)
                self.assertEqual((before.hit, before.method), (False, low + "_mix"))
                self.ask("album/a" + rest, before.method)
                self.assertEqual(self.scan("misses")[1], 0)
                after, = self.looked_up(a=low)
                self.assertEqual((after.reason, after.method), ("album_hit", low + "_mix"))
                for name in "ab":
                    (self.box / f"music/album/{name}{rest}").unlink()

    def test_whichever_track_is_played_first_all_get_the_value_of_the_album(self):
        """No scan saw the library before. The result is that of one, and only what is needed for it is measured. Here + stands for the mix."""
        two, six = flac(2), flac(6)
        for tracks, method, played, measured, looked_up, hit in (
            ({"a.flac": two, "b.flac": six}, PCM, "a", "a a+ b+", "a b+", True),
            ({"a.flac": two, "b.flac": six}, PCM, "b+", "a+ b+", "a b+", True),
            ({"a.flac": two, "b.flac": six}, "pcm_v2_ar48000", "a", "a a+ b+", "a b+", True),
            ({"a.flac": two, "b.flac": two}, PCM, "a", "a b", "a b", True),
            ({"a.flac": six, "b.flac": six}, PCM, "a+", "a+ b+", "a+ b+", True),
            ({"a.flac": two, "b.flac": six, "c.dsf": dsf(CD)}, PCM, "a", "a a+ b+", "a b+", False),
            ({"a.flac": two, "b.dsf": dsf(CD, 6)}, PCM, "a", "a", "a", False),
            ({"a.dsf": dsf(CD), "b.dsf": dsf(CD, 6)}, PLUS[CD], "a", "a a+ b+", "a b+", True),
            ({"a.dsf": dsf(CD), "b.dsf": dsf(CD, 6)}, PLUS[CD], "b+", "a+ b+", "a b+", True),
        ):
            with self.subTest(tracks=[*tracks], method=method, played=played, measured=measured):
                self.setUp()
                for name, content in tracks.items():
                    self.add("album/" + name, content)

                def ways(text):
                    return {way[0]: method + "_mix" * way.endswith("+") for way in text.split()}

                (first, way), = ways(played).items()
                file = next(name for name in tracks if name.startswith(first))

                def play_and_scan(scope):
                    self.ask("album/" + file, way)
                    failed = self.scan(scope)[1]
                    self.assertEqual((failed, {result.hit for result in self.looked_up(**ways(looked_up))}), (0, {hit}), scope)
                    return sorted(name + "+" * way.endswith("_mix") for name, way in self.measured if way.removesuffix("_mix") == method)

                self.assertEqual(play_and_scan("misses"), measured.split())
                self.assertEqual(play_and_scan("misses"), [])
                self.assertFalse({*play_and_scan("library")} & {*measured.split()})

    def test_a_track_counts_once(self):
        """However many ways it is measured in. It counts as measured only if all of them worked."""
        for name, content in (("a/1.dsf", dsf(CD)), ("a/2.dsf", dsf(CD)), ("a/3.flac", flac(2))):
            self.add(name, content)
        self.assertEqual([self.scan("library"), self.tracks], [(5, 0), {"queued": 3, "done": 3, "measured": 3, "failed": 0}])
        ways = [method for name, method in self.measured if name == "2"]
        self.assertEqual([self.scan(), self.tracks], [(0, 0), dict.fromkeys(("queued", "done", "measured", "failed"), 0)])
        for way in ways:
            self.assertEqual([self.scan("library", ("2", way), force=True), self.tracks], [(5, 1), {"queued": 3, "done": 3, "measured": 2, "failed": 1}])
        last, db = progress.read_last(str(self.box / "db")), str(self.box / "db")
        self.assertEqual([last["measured"], last["failed"], [f["path"] for f in progress.read_failures(db)]], [2, 1, ["a/2.dsf"]])

    def test_what_was_measured_of_two_channels_stays(self):
        """Only what the version before measured of more than two is done anew."""
        for name, content in (("two/a", flac(2)), ("two/b", flac(1)), ("six/a", flac(6)), ("album/a", flac(2)), ("album/b", flac(8))):
            self.add(name + ".flac", content)
        with mock.patch.object(scanner, "channels_of", lambda conn, path: 2):
            self.assertEqual(self.scan(), (5, 0))
        self.assertEqual(self.scan(), (3, 0))
        self.assertEqual(set(self.measured), {("a", PCM + "_mix"), ("b", PCM + "_mix")})
        self.assertEqual(self.scan(), (0, 0))
        self.assertEqual([(got.reason, got.method) for got in self.looked_up(a=PCM, b=PCM + "_mix")], [("album_hit", PCM + "_mix")] * 2)
        # Without the one with more channels, the others are measured as before only.
        (self.box / "music/album/b.flac").unlink()
        self.add("album/c.flac", flac(2))
        self.assertEqual(self.scan(), (1, 0))
        self.assertEqual([(got.reason, got.method) for got in self.looked_up(a=PCM, c=PCM)], [("album_hit", PCM)] * 2)

    def test_a_file_is_opened_once_to_count_its_channels(self):
        self.add("album/a.flac", flac(6))
        self.add("album/b.flac", flac(2))
        with mock.patch.object(channels, "_probe_src_channels", side_effect=channels._probe_src_channels) as probe:
            self.scan()
            self.scan()
            self.assertEqual(probe.call_count, 2)
            self.add("album/b.flac", flac(8) + b"another one")
            self.assertEqual(self.scan(), (1, 0))
            self.assertEqual((probe.call_count, self.measured), (3, [("b", PCM + "_mix")]))

    def test_a_file_that_could_not_be_counted_is_asked_again(self):
        self.add("album/a.flac", flac(6))
        with mock.patch.object(channels, "_probe_src_channels", lambda path: 0):
            self.scan()
        self.assertEqual(self.measured, [("a", PCM)])
        self.scan()
        self.assertEqual(self.measured, [("a", PCM + "_mix")])

    def test_a_player_with_a_limit_gets_more_channels(self):
        low = "pcm_v2_ar48000_mix"
        self.add("album/a.flac", flac(6))
        self.scan()
        self.ask("album/a.flac", low)
        self.assertEqual(self.scan("misses"), (1, 0))
        self.add("album/b.flac", flac(8))
        self.assertEqual(self.scan(), (2, 0))  # in this way as well
        self.assertEqual(self.album(a=low, b=low), ["album_hit"] * 2)


if __name__ == "__main__":
    unittest.main()
