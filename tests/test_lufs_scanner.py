"""What a scan of the library keeps while music is out of reach, and what it counts.

    python3 -m unittest tests.test_lufs_scanner
"""

import contextlib
import errno
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from hifi_lufs import measure as measure_mod, measuring, missing, progress, scanner, scanner_fs, stopping, store  # noqa: E402

PCM = "pcm_v2_native"
ALBUMS = {"one/a": 3, "one/b": 2, "nas/deep/c": 3, "nas/deep/d": 2}  # tracks of each
STEREO = b"fLaC\x80\0\0\x22" + bytes(12) + b"\x02" + bytes(21)  # the head of a FLAC file, so that nobody has to ask FFmpeg for its channels

class LibraryTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.addCleanup(store.close_cached_ro_conns)
        self.box, self.music = Path(box.name), Path(box.name) / "music"
        for album, tracks in ALBUMS.items():
            for n in range(tracks):
                self.add(f"{album}/{n}.flac")
        self.measured, self.level, self.fails = [], -14.0, {}
        self.assertEqual(self.scan()["measured"], 10)
        self.assertEqual(self.stats(), (10, 4))

    def add(self, name, size=100):
        file = self.music / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(STEREO.ljust(size, b"x"))

    def scan(self, *roots, **options):
        def measure(path, method, **_):
            name = str(Path(path).relative_to(self.music))
            self.measured.append(name)
            after = self.fails.get(name, lambda: None)()  # what happens meanwhile, or the error of the decoder
            if after:
                return measure_mod.MeasureResult(ok=False, error=after)
            return measure_mod.MeasureResult(ok=True, track_lufs=self.level, track_tp_dbtp=-1.0, block_energies=[0.04, 0.05], duration_frames=2, raw_rate=44100)

        self.measured.clear()
        self.log = io.StringIO()
        with mock.patch.object(measuring, "measure_file_lufs", measure), contextlib.redirect_stderr(self.log):
            return scanner.scan_folders([str(self.music / r) for r in roots] or [str(self.music)], workers=1, db_path=str(self.box / "db"),
                                        status_path=str(self.box / "status"), miss_queue_path=str(self.box / "queue"), **options)

    def stats(self):
        got = store.count_cached_stats(str(self.box / "db"))
        return got["tracks"], got["albums"]

    def kept(self):
        """The tracks and complete albums in the database, whether their files are there or not."""
        return self.sql("SELECT (SELECT COUNT(*) FROM lufs_blocks), (SELECT COUNT(*) FROM albums_lufs WHERE complete=1)")[0]

    def sql(self, *command):
        conn = sqlite3.connect(self.box / "db")
        with conn:
            rows = conn.execute(*command).fetchall()
        conn.close()
        return rows

    def lookup(self, name, mode="album"):
        st = (self.music / name).stat()
        return store.lookup_fast(str(self.music / name), st.st_size, st.st_mtime_ns, PCM, mode, db_path=str(self.box / "db"),
                                 timeout_sec=5, dev=st.st_dev, ino=st.st_ino).reason

    def away(self, folder):
        """The folder is empty until the share is back."""
        shutil.move(self.music / folder, self.box / "away")
        (self.music / folder).mkdir()

    def back(self, folder):
        shutil.rmtree(self.music / folder, ignore_errors=True)
        shutil.move(self.box / "away", self.music / folder)

    def test_nothing_is_lost_while_a_share_is_not_mounted(self):
        for folder, state, left in (("", "failed", (0, 0)), ("nas", "done", (5, 2)), ("nas/deep", "done", (5, 2)), ("nas/deep/c", "done", (7, 3))):
            for scope, force in (("missing", False), ("misses", False), ("library", True)):
                with self.subTest(folder=folder, scope=scope):
                    self.away(folder)
                    # A scan of the misses comes to albums by the notes that earlier scans left.
                    self.sql("INSERT INTO lufs_pending_albums VALUES (?, '**', ?)", (str(self.music / "nas"), str(self.music)))
                    got = self.scan(scope=scope, force=force)
                    self.assertEqual(got["state"], "done" if scope == "misses" else state)
                    self.assertEqual(got["last_error_code"], "root_unavailable" if got["state"] == "failed" else "")
                    self.assertEqual([self.stats(), self.kept()], [(10, 4) if scope == "misses" else left, (10, 4)])
                    self.back(folder)
                    self.assertEqual([self.scan(scope="missing")["reused"], self.measured, self.stats()], [10, [], (10, 4)])

    def test_a_mount_point_that_is_gone_or_has_other_files_in_it(self):
        for stray, left in (((), (5, 2)), (("nas/other/x.flac",), (6, 3)), (("nas/deep/c/x.flac",), (6, 3))):
            with self.subTest(stray=stray):
                self.away("nas")
                (self.music / "nas").rmdir()
                for name in stray:
                    self.add(name)
                for _ in range(2):
                    self.scan(scope="missing")
                    self.assertEqual([self.stats(), self.lookup("one/a/0.flac")], [left, "album_hit"])
                self.back("nas")
                self.scan(scope="missing")
                self.assertEqual([self.measured, self.stats(), self.lookup("nas/deep/c/0.flac")], [[], (10, 4), "album_hit"])

    def test_a_folder_without_one_of_its_files_is_computed_from_the_others(self):
        (self.music / "nas/deep/c/2.flac").rename(self.box / "aside")
        self.scan(scope="missing")
        self.assertEqual([self.stats(), self.kept(), self.lookup("nas/deep/c/0.flac")], [(9, 4), (10, 4), "album_hit"])
        self.assertEqual(self.sql("SELECT member_count FROM albums_lufs WHERE album_key LIKE '%/c'"), [(2,)])
        (self.box / "aside").rename(self.music / "nas/deep/c/2.flac")
        self.scan(scope="missing")
        self.assertEqual([self.measured, self.stats()], [[], (10, 4)])
        self.assertEqual(self.sql("SELECT member_count FROM albums_lufs WHERE album_key LIKE '%/c'"), [(3,)])

    def test_a_share_with_another_device_number_is_not_measured_again(self):
        for table in ("lufs_variants", "lufs_blocks"):
            self.sql(f"UPDATE {table} SET dev=7")
        self.assertEqual([self.lookup("nas/deep/c/0.flac", mode) for mode in ("track", "album")], ["track_hit", "album_hit"])
        self.assertEqual([self.scan(scope="missing")["queued"], self.stats()], [0, (10, 4)])
        # A file that was replaced is another one, even with the same size and date.
        file = self.music / "nas/deep/c/0.flac"
        st = file.stat()
        shutil.copy2(file, self.box / "copy")
        (self.box / "copy").replace(file)
        os.utime(file, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(self.lookup("nas/deep/c/0.flac"), "track_miss")
        self.scan(scope="missing")
        self.assertEqual([self.measured, self.stats()], [["nas/deep/c/0.flac"], (10, 4)])

    def test_a_folder_that_cannot_be_read_loses_nothing(self):
        """An automount that fails is listed and cannot be opened; a share may list its files and not let them be read."""
        real_scandir, real_listdir, real_open = os.scandir, os.listdir, scanner_fs._open_safe_regular_under_root_ex
        nas = str(self.music / "nas")
        for code in (errno.ENOENT, errno.EACCES, errno.EIO, errno.ESTALE, errno.EHOSTDOWN):
            def refuse(real, blocked):
                def call(path=".", *rest):
                    if blocked(str(path)):
                        raise OSError(code, os.strerror(code), str(path))
                    return real(path, *rest)
                return call

            for scope, force in (("missing", False), ("library", True)):
                with self.subTest(code=errno.errorcode[code], scope=scope):
                    with mock.patch.object(os, "scandir", refuse(real_scandir, lambda p: p.startswith(nas))), \
                            mock.patch.object(os, "listdir", refuse(real_listdir, lambda p: p.startswith(nas))):
                        self.scan(scope=scope, force=force)
                    self.assertEqual(self.kept(), (10, 4))
                    with mock.patch.object(scanner_fs, "_open_safe_regular_under_root_ex",
                                           lambda path, root: (None, code) if path.startswith(nas) else real_open(path, root)):
                        self.scan(scope=scope, force=force)
                    self.assertEqual(self.kept(), (10, 4))
                    # The same for one file of an album, which is not computed from the others.
                    with mock.patch.object(scanner_fs, "_open_safe_regular_under_root_ex",
                                           lambda path, root: (None, code) if path.endswith("c/1.flac") else real_open(path, root)):
                        for again in (scope, "misses"):
                            self.assertEqual(self.scan(scope=again, force=force)["last_error_code"], "discover_io_error")
                            self.assertEqual(self.sql("SELECT member_count FROM albums_lufs WHERE album_key LIKE '%/c' AND complete=1"), [(3,)])
                    self.scan(scope="missing")
                    self.assertEqual([self.stats(), self.sql("SELECT * FROM lufs_pending_albums")], [(10, 4), []])

        # Elsewhere, deleted music is noted all the same: a folder can be closed for good.
        shutil.rmtree(self.music / "one/b")
        with mock.patch.object(os, "scandir", refuse(real_scandir, lambda p: p.startswith(nas))):
            self.scan(scope="missing")
        self.assertEqual([self.stats(), self.kept()], [(8, 3), (10, 4)])

    def test_other_music_in_the_same_folder_does_not_get_the_old_value(self):
        for n in range(3):
            (self.music / f"nas/deep/c/{n}.flac").unlink()
        for n in range(3):
            self.add(f"nas/deep/c/{n}.flac", size=300)
        seen = []

        def look():
            while self.lookup("nas/deep/c/0.flac", "track") != "track_hit" and len(seen) < 500:
                seen.append(time.sleep(0.01))
            seen[:] = [self.lookup("nas/deep/c/0.flac")]

        self.fails = {"nas/deep/c/2.flac": look}
        self.scan(scope="missing")
        self.assertEqual([seen, self.stats(), self.lookup("nas/deep/c/0.flac")], [["album_incomplete"], (10, 4), "album_hit"])

    def test_one_of_several_music_folders_is_away(self):
        for gone in (False, True):
            self.away("nas")
            if gone:
                (self.music / "nas").rmdir()
            got = self.scan("nas", "one", scope="missing")
            self.assertEqual([got["state"], got["last_error_code"], got["reused"], self.stats()], ["failed", "root_unavailable", 5, (5, 2)])
            self.back("nas")
            self.assertEqual([self.scan("nas", "one", scope="missing")["reused"], self.stats()], [10, (10, 4)])
        self.scan("one", scope="missing")  # no longer a music folder
        self.assertEqual([self.stats(), self.kept()], [(5, 2), (10, 4)])

    def test_deleted_and_moved_music_is_no_longer_counted(self):
        def after(change, tracks, albums, measured=0, roots=()):
            change()
            self.scan(*roots, scope="missing")
            self.assertEqual([self.stats(), len(self.measured)], [(tracks, albums), measured])

        after((self.music / "one/a/2.flac").unlink, 9, 4)
        after(lambda: shutil.rmtree(self.music / "one/b"), 7, 3)
        after(lambda: (self.music / "nas/deep/c").rename(self.music / "one/c"), 7, 3, 3)
        after(lambda: shutil.rmtree(self.music / "nas"), 5, 2)
        # The whole library in another folder, which may be a music folder of its own.
        (self.music / "two").mkdir()
        after(lambda: [f.rename(self.music / "two" / f.name) for f in (self.music / "one").iterdir()], 5, 2, 5, ("one", "two"))
        # A link in place of what it leads to.
        (self.music / "two/a").rename(self.box / "elsewhere")
        after(lambda: (self.music / "two/a").symlink_to(self.box / "elsewhere"), 3, 1)

    def test_a_whole_music_folder_that_moved_is_counted_once(self):
        """Whether the old folder is still there, was removed, or is no longer a music folder."""
        (self.music / "two").mkdir()
        (self.music / "one").rename(self.music / "two/one")
        for roots in (("one", "two"), ("two",)):
            for _ in range(2):
                self.scan(*roots, scope="missing")
                self.assertEqual(self.stats(), (5, 2), roots)
        self.scan("one", "two", "nas", scope="missing")
        self.assertEqual([self.stats(), self.kept(), self.measured], [(10, 4), (15, 6), []])

    def test_a_track_uses_the_album_only_once_it_is_part_of_it(self):
        """New tracks while others cannot be read, or the scan ends early: the old ones keep the old value, the new ones get none."""
        for end in ("error", "killed"):
            with self.subTest(end=end):
                self.add("nas/deep/c/7.flac")
                self.add("nas/deep/c/8.flac")
                self.fails = {"nas/deep/c/8.flac": lambda: "timeout"} if end == "error" else {}
                with mock.patch.object(measuring, "recompute_album_lufs", side_effect=KeyboardInterrupt if end == "killed" else measuring.recompute_album_lufs):
                    try:
                        self.scan(scope="missing")
                    except KeyboardInterrupt:
                        pass
                self.assertEqual([self.lookup(f"nas/deep/c/{n}.flac") for n in (0, 7)], ["album_hit", "album_incomplete"])
                self.assertEqual(self.lookup("nas/deep/c/7.flac", "track"), "track_hit")
                self.fails = {}
                self.scan(scope="missing")
                self.assertEqual([self.lookup(f"nas/deep/c/{n}.flac") for n in (0, 7, 8)], ["album_hit"] * 3)
                # Without them for a while, and back before the next scan.
                for n in (7, 8):
                    (self.music / f"nas/deep/c/{n}.flac").rename(self.box / str(n))
                self.scan(scope="missing")
                (self.box / "7").rename(self.music / "nas/deep/c/7.flac")
                self.assertEqual([self.lookup(f"nas/deep/c/{n}.flac") for n in (0, 7)], ["album_hit", "album_incomplete"])
                self.assertEqual(self.lookup("nas/deep/c/7.flac", "track"), "track_hit")
                (self.music / "nas/deep/c/7.flac").unlink()
                (self.box / "8").unlink()
                self.scan(scope="missing")

    def test_an_album_measured_for_another_rate_is_not_used_for_a_track_that_it_lacks(self):
        """A player with a limit takes the album at its own rate, though the track is looked up at the rate of the file."""
        def lookup(n):
            file = self.music / f"nas/deep/c/{n}.flac"
            st = file.stat()
            got = store.lookup_fast(str(file), st.st_size, st.st_mtime_ns, PCM, "album", db_path=str(self.box / "db"), timeout_sec=5,
                                    pcm_rate_cap=22050, player_max_rate=22050, dev=st.st_dev, ino=st.st_ino)
            return got.reason, got.method

        capped = "pcm_v2_ar22050"

        def misses(*names):
            (self.box / "queue").write_text("".join(json.dumps({"path": str(self.music / f"nas/deep/c/{n}.flac"), "method": capped}) + "\n" for n in names))
            self.scan(scope="misses")

        misses(0)
        self.assertEqual([lookup(n) for n in range(3)], [("album_hit", capped)] * 3)
        self.add("nas/deep/c/7.flac")
        self.add("nas/deep/c/8.flac")
        seen = []

        def look():  # 7 is measured by now, at its own rate
            while self.lookup("nas/deep/c/7.flac", "track") != "track_hit" and len(seen) < 500:
                seen.append(time.sleep(0.01))
            seen[:] = [lookup(n)[0] for n in (0, 7)]

        self.fails = {"nas/deep/c/8.flac": look}
        self.scan(scope="missing")
        self.assertEqual(seen, ["album_hit", "album_incomplete"])
        # The scan measured the new ones at the rate of the album, too, so that nobody has to ask for it.
        self.assertEqual([lookup(n) for n in (0, 7, 8)], [("album_hit", capped)] * 3)
        # When that fails once, the next scan of any kind does it.
        for scope in ("missing", "library", "misses"):
            with self.subTest(scope=scope):
                self.add("nas/deep/c/9.flac", size=200 + len(scope))
                self.scan(scope="missing")
                self.sql("DELETE FROM lufs_variants WHERE path LIKE '%/c/9.flac' AND method=?", (capped,))
                self.fails = {"nas/deep/c/9.flac": lambda: "worker_io_error"}
                misses(9)
                self.assertEqual([lookup(n)[0] for n in (0, 9)], ["album_hit", "album_incomplete"])
                self.fails = {}
                self.scan(scope=scope)
                self.assertEqual([lookup(n) for n in (0, 9)], [("album_hit", capped)] * 2)

    def test_a_folder_that_fails_or_goes_away_before_its_tracks_are_listed_keeps_its_album(self):
        real = scanner._discover_album_siblings_ex
        queue = self.box / "queue"
        for force in (False, True):
            queue.write_text(json.dumps({"path": str(self.music / "nas/deep/c/0.flac"), "method": PCM}) + "\n")

            def gone(album, *rest):
                self.away("nas/deep/c")
                return real(album, *rest)

            with self.subTest(force=force), mock.patch.object(scanner, "_discover_album_siblings_ex", gone):
                self.assertEqual(self.scan(scope="misses", force=force)["state"], "done")
            self.back("nas/deep/c")
            self.assertEqual([self.lookup("nas/deep/c/0.flac"), self.kept()], ["album_hit", (10, 4)])
        os.utime(self.music / "nas/deep/c/0.flac", ns=(1, 1))
        real_open = scanner_fs._open_safe_regular_under_root_ex
        with mock.patch.object(scanner_fs, "_open_safe_regular_under_root_ex",
                               lambda path, root: (None, errno.EIO) if path.endswith("c/1.flac") else real_open(path, root)):
            self.assertTrue(self.scan(scope="missing")["retry"])
        self.assertEqual([self.lookup(f"nas/deep/c/{n}.flac") for n in (0, 1)], ["album_incomplete", "album_hit"])
        self.assertFalse(self.scan(scope="missing")["retry"])
        self.assertEqual([self.lookup("nas/deep/c/0.flac"), self.stats()], ["album_hit", (10, 4)])

    def test_music_that_is_found_by_a_scan_of_the_misses_counts_again(self):
        self.away("nas")
        self.scan(scope="missing")
        self.assertEqual(self.stats(), (5, 2))
        self.back("nas")
        (self.box / "queue").write_text(json.dumps({"path": str(self.music / "nas/deep/c/0.flac"), "method": PCM}) + "\n")
        self.scan(scope="misses")
        self.assertEqual([self.measured, self.stats()], [[], (8, 3)])

    def test_a_database_of_the_version_before_is_used_at_once(self):
        for table in ("lufs_missing", "lufs_not_in_album"):
            self.sql(f"DROP TABLE {table}")
        self.assertEqual([self.lookup("one/a/0.flac"), self.stats()], ["album_hit", (10, 4)])
        self.assertEqual([self.scan(scope="missing")["reused"], self.measured, self.lookup("one/a/0.flac")], [10, [], "album_hit"])

    def test_dsd_for_a_player_with_a_limit_is_measured_for_new_tracks_too(self):
        """The usual scan measures DSD at two rates. What else is in use, such as a low rate by sox-dsd, it learns from the album."""
        usual, low = "dsd_plus_v2_dsd-30k_176400", "dsd_sox_v2_88200"
        decoder = self.box / "sox-dsd"
        decoder.write_bytes(b"")

        def lookup(n):
            file = self.music / f"dsd/{n}.dsf"
            st = file.stat()
            return store.lookup_fast(str(file), st.st_size, st.st_mtime_ns, low, "album", db_path=str(self.box / "db"), timeout_sec=5, dev=st.st_dev, ino=st.st_ino).reason

        def ask(*names):
            (self.box / "queue").write_text("".join(json.dumps({"path": str(self.music / f"dsd/{n}.dsf"), "method": low}) + "\n" for n in names))

        with mock.patch.object(scanner, "_methods_for_file", lambda path, *a, **k: [usual] if path.endswith(".dsf") else [PCM]):
            def scan(**options):
                return self.scan(sox_dsd_bin=str(decoder), **options)

            self.add("dsd/0.dsf")
            ask(0)
            scan(scope="misses")
            self.assertEqual(lookup(0), "album_hit")
            self.add("dsd/1.dsf")
            scan(scope="missing")
            self.assertEqual([lookup(0), lookup(1)], ["album_hit"] * 2)
            # Asked for the first time, with one file that cannot be read, and then the whole folder away for a scan.
            self.sql("DELETE FROM albums_lufs WHERE method=?", (low,))
            self.sql("DELETE FROM lufs_variants WHERE method=?", (low,))
            ask(0)
            self.fails = {"dsd/1.dsf": lambda: "worker_io_error"}
            self.assertTrue(scan(scope="misses")["retry"])
            self.fails = {}
            self.away("dsd")
            scan(scope="missing")
            self.back("dsd")
            scan(scope="missing")
            self.assertEqual([lookup(0), lookup(1), self.sql("SELECT * FROM lufs_pending_albums")], ["album_hit", "album_hit", []])
            # Without the decoder nothing is tried that has to fail.
            decoder.unlink()
            self.add("dsd/2.dsf")
            for _ in range(2):
                self.assertEqual([scan(scope="missing")["failed"], lookup(0), lookup(2)], [0, "album_incomplete", "track_miss"])
            # Nor for a file of the other clock.
            decoder.write_bytes(b"")
            usual = "dsd_plus_v2_dsd-30k_192000"
            for n in range(3):
                (self.music / f"dsd/{n}.dsf").unlink()
            self.add("dsd/3.dsf")
            self.assertEqual([[scan(scope="missing")[key] for key in ("queued", "failed")] for _ in range(2)], [[1, 0], [0, 0]])

    def test_a_folder_with_tracks_that_cannot_be_measured_alike_has_no_value_for_any(self):
        self.add("nas/deep/c/7.flac")
        self.add("nas/deep/c/8.dsf")
        dsd = "dsd_plus_v2_dsd-30k_176400"
        for scope, force in (("missing", False), ("misses", False), ("library", True)):
            with self.subTest(scope=scope), mock.patch.object(scanner, "_methods_for_file", lambda path, *a, **k: [dsd] if path.endswith(".dsf") else [PCM]):
                self.scan(scope=scope, force=force)
                self.assertEqual([self.lookup(f"nas/deep/c/{n}.flac") for n in (0, 7)], ["album_incomplete"] * 2)
        (self.music / "nas/deep/c/8.dsf").unlink()
        self.scan(scope="missing")
        self.assertEqual([self.lookup(f"nas/deep/c/{n}.flac") for n in (0, 7)], ["album_hit"] * 2)

    def test_an_album_of_other_music_is_not_counted_before_it_has_a_value(self):
        for n in range(3):
            (self.music / f"nas/deep/c/{n}.flac").rename(self.box / str(n))
        for n in (7, 8):
            self.add(f"nas/deep/c/{n}.flac")
        self.fails = {"nas/deep/c/8.flac": lambda: "unavailable(LUFS=-inf)"}
        self.scan(scope="missing")
        self.assertEqual([self.stats(), self.lookup("nas/deep/c/7.flac")], [(8, 3), "album_incomplete"])

    @unittest.skipUnless(os.geteuid(), "root may read everything")
    def test_a_database_that_may_not_be_read_is_not_an_empty_one(self):
        closed = self.box / "closed"
        closed.mkdir()
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        with self.assertRaises(PermissionError):
            store.count_cached_stats(str(closed / "db"))
        self.assertFalse(store.count_cached_stats(str(self.box / "none"))["db_exists"])

    def test_a_scan_that_ends_during_a_lookup(self):
        """The lookup sees the album as it was before, not the one half and then the other."""
        self.add("nas/deep/c/7.flac")
        self.fails = {"nas/deep/c/7.flac": lambda: "worker_io_error"}
        self.scan(scope="missing")
        self.fails, real = {}, store._fetch_album_row
        with mock.patch.object(measuring, "recompute_album_lufs", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.scan(scope="missing")  # measured, and not in the album yet

        def meanwhile(*args):
            row = real(*args)
            with mock.patch.object(store, "_fetch_album_row", real):
                scans.append(self.scan(scope="missing")["state"])
            return row

        scans = []
        with mock.patch.object(store, "_fetch_album_row", meanwhile):
            self.assertEqual(self.lookup("nas/deep/c/7.flac"), "album_incomplete")
        self.assertEqual([scans, self.lookup("nas/deep/c/7.flac")], [["done"], "album_hit"])

    def test_an_old_database_with_an_album_that_lacks_a_track(self):
        """The version before computed an album without a track that was away, and kept the measurement."""
        tracks = ("nas/deep/c/0.flac", "nas/deep/d/0.flac")
        for time_stamp, tables in enumerate((("lufs_missing", "lufs_not_in_album"), ()), 1):  # and after a while with that version again
            with self.subTest(tables=tables):
                self.sql("UPDATE albums_lufs SET member_count=2 WHERE album_key LIKE '%/c'")
                for table in tables:
                    self.sql(f"DROP TABLE {table}")
                self.assertEqual([self.lookup(t) for t in tracks], ["album_incomplete", "album_hit"])
                self.fails = {"nas/deep/c/1.flac": lambda: "worker_io_error"}
                os.utime(self.music / "nas/deep/c/1.flac", ns=(time_stamp, time_stamp))
                self.scan(scope="missing")
                self.assertEqual([self.lookup(t) for t in tracks], ["album_incomplete", "album_hit"])
                self.fails = {}
                self.scan(scope="missing")
                self.assertEqual([[self.lookup(t) for t in tracks], self.measured], [["album_hit"] * 2, ["nas/deep/c/1.flac"]])

    def test_a_track_that_was_measured_in_one_of_two_ways_counts(self):
        self.sql("UPDATE tracks_lufs SET track_lufs=NULL WHERE path LIKE '%/c/0.flac'")
        self.assertEqual(self.stats(), (10, 4))
        lock = sqlite3.connect(self.box / "db", isolation_level=None)
        lock.execute("PRAGMA locking_mode=EXCLUSIVE")
        lock.execute("BEGIN EXCLUSIVE")
        self.addCleanup(lock.close)
        with self.assertRaises(sqlite3.OperationalError):  # which is not the same as an empty library
            self.stats()

    def test_an_album_that_is_measured_in_two_ways_is_one(self):
        self.sql("INSERT INTO albums_lufs SELECT album_key, 'pcm_v2_ar96000', generation, member_count, manifest, album_lufs, album_tp_dbtp, complete, "
                 "max_member_rate, max_44k_rate, max_48k_rate, member_rates FROM albums_lufs")
        self.assertEqual(self.stats(), (10, 4))

    def test_a_share_that_goes_away_during_a_scan_of_everything(self):
        self.fails = {"nas/deep/c/1.flac": lambda: self.away("nas")}
        for level in (-14.0, -13.0):  # as measured before, and by a decoder with other results
            with self.subTest(level=level):
                self.level = level
                got = self.scan(force=True)
                self.assertEqual([got["measured"], got["failed"], self.kept()], [6, 4, (10, 4)])
                self.back("nas")
                self.scan(scope="missing")
                self.assertEqual(self.stats(), (10, 4))

    def test_a_share_that_goes_away_before_its_new_music_is_measured(self):
        for album in ("c", "d"):
            self.add(f"nas/deep/{album}/9.flac")
        self.fails = {"nas/deep/c/9.flac": lambda: self.away("nas")}
        self.assertEqual([self.scan(scope="missing")["failed"], self.measured, self.kept()], [2, ["nas/deep/c/9.flac"], (10, 4)])
        self.back("nas")
        self.assertEqual([self.lookup(f"nas/deep/{album}/0.flac") for album in ("c", "d")], ["album_hit"] * 2)
        self.fails = {}
        self.assertEqual([self.scan(scope="missing")["measured"], self.stats()], [2, (12, 4)])

    def test_a_failed_second_measurement_leaves_the_first(self):
        self.fails = {"one/a/0.flac": lambda: "pcm_rc_1_0"}
        self.scan(force=True)
        self.assertEqual([self.lookup("one/a/0.flac"), self.stats()], ["album_hit", (10, 4)])
        self.add("one/a/0.flac", size=200)  # that one is of another file
        self.scan()
        self.assertEqual([self.lookup(f"one/a/{n}.flac") for n in (0, 1)], ["track_unavailable", "album_incomplete"])
        self.assertEqual(self.stats(), (9, 3))

    def test_a_queue_that_cannot_be_read_says_nothing_about_albums(self):
        with mock.patch.object(scanner, "_drain_miss_queue_ex", lambda *a, **k: ([], 0, 1, {"*"})):
            self.assertEqual(self.scan(scope="missing")["last_error_code"], "queue_read_error")
        self.assertEqual(self.stats(), (10, 4))

    def test_albums_can_be_used_as_soon_as_their_tracks_are_measured(self):
        names, seen = [f"{album}/{n}.flac" for album, tracks in sorted(ALBUMS.items()) for n in range(tracks)], []
        # Measured again with the same result, no album is away for a moment.
        self.fails = {name: lambda: seen.append(self.stats()[1]) for name in names}
        self.scan(force=True)
        self.assertEqual([self.measured, seen], [names, [4] * 10])

        def reached(albums):
            for _ in range(500):
                if self.stats()[1] == albums:
                    return seen.append(albums)
                time.sleep(0.01)

        def reached(albums):
            for _ in range(500):
                if self.stats()[1] == albums:
                    return seen.append(albums)
                time.sleep(0.01)

        seen.clear()
        (self.box / "db").unlink()  # for the first time
        self.fails = {"one/b/0.flac": lambda: reached(3)}
        self.scan(force=True)
        self.assertEqual([seen, self.stats()], [[3], (10, 4)])

    def test_a_scan_that_is_cut_off_leaves_the_albums(self):
        """Killed, or with a database that is busy for long: an album has its old value until the new one is computed."""
        self.level = -13.0
        for stop in (KeyboardInterrupt, sqlite3.OperationalError):
            real, calls = measuring.recompute_album_lufs, []

            def busy(*args, **options):
                calls.append(1)
                if len(calls) > 1:
                    raise stop("database is locked")
                return real(*args, **options)

            with self.subTest(stop=stop), mock.patch.object(measuring, "recompute_album_lufs", busy), self.assertRaises(stop):
                self.scan(force=True)
            self.assertEqual([self.stats(), self.lookup("nas/deep/c/0.flac")], [(10, 4), "album_hit"])

    def failures(self):
        """The list of the page, and what it is told of the last scan."""
        db = str(self.box / "db")
        return [(f["path"], f["reason"]) for f in progress.read_failures(db)], [progress.read_last(db)[key] for key in ("state", "failed", "error")]

    def test_what_could_not_be_measured_is_listed_with_the_reason(self):
        self.assertEqual(self.failures(), ([], ["done", 0, ""]))
        self.fails = {"one/b/1.flac": lambda: "pcm_rc_1_0", "one/a/2.flac": lambda: "timeout", "one/a/0.flac": (self.music / "one/a/0.flac").unlink, "nas/deep/d/0.flac": lambda: "no_gating_blocks(I=None,TP=None)"}
        got = self.scan(force=True)
        self.assertEqual(self.failures(), ([("nas/deep/d/0.flac", "other"), ("one/a/0.flac", "changed"), ("one/a/2.flac", "timeout"), ("one/b/1.flac", "broken")], ["done", 4, ""]))
        self.assertEqual([got["failed"], sorted(self.log.getvalue().splitlines())[-1]], [4, "Loudness scan: one/b/1.flac: pcm_rc_1_0"])
        # A folder, a file in another one, and one that is measured in the same scan.
        self.fails = {}
        real_scandir, real_open = os.scandir, scanner_fs._open_safe_regular_under_root_ex

        def refuse(path="."):
            if str(path).endswith("/deep"):
                raise OSError(errno.EIO, "no", str(path))
            return real_scandir(path)

        with mock.patch.object(os, "scandir", refuse), mock.patch.object(scanner_fs, "_open_safe_regular_under_root_ex",
                                                                          lambda path, root: (None, errno.EIO) if path.endswith("one/b/0.flac") else real_open(path, root)):
            self.assertEqual(self.scan(scope="missing")["failed"], 2)
        self.assertEqual(self.failures(), ([("nas/deep", "unreadable"), ("one/b/0.flac", "unreadable")], ["done", 2, ""]))
        with mock.patch.object(scanner, "_methods_for_file", side_effect=OSError(errno.EIO, "no")):
            self.assertEqual(self.scan(scope="missing")["failed"], 9)
        self.assertEqual(len(self.failures()[0]), 9)
        self.scan(scope="missing")
        self.assertEqual(self.failures(), ([], ["done", 0, ""]))

    def test_every_error_has_its_reason(self):
        for reason, codes in {
            "changed": ("file_changed", "file_changed_during_scan", "unsafe_or_missing", "unsafe_after_scan", "not_a_regular_file"),
            "unreadable": ("worker_io_error", "fd_stat_error", "discover_io_error", "probe_error:OSError"), "timeout": ("timeout",),
            "broken": ("probe_rate_failed", "pcm_rc_1_0", "dsd_plus_rc_1_0", "dsd_sox_rc_0_1", "ffmpeg_dsd_rc_1_1"),
            "other": ("no_gating_blocks(I=-70.0,TP=-inf)", "unavailable(I=-70.0,TP=None)", "dsd_plus_missing", "sox_dsd_missing", "dsd_plus_stat_error", "sox_dsd_stat_error",
                      "ffmpeg_exec:[Errno 2]", "dsd_plus_exec:x", "dsd_sox_exec:x", "ffmpeg_dsd_exec:x", "unsupported_method:x", "measure_failed", "queue_read_error"),
        }.items():
            self.assertEqual({code: progress.reason_of(code) for code in codes}, dict.fromkeys(codes, reason))
            for code in codes:
                self.known = getattr(self, "known", set()) | {re.match(r"[a-z_]*[a-z]", code)[0].removesuffix("_rc")}
        sources = "".join((SCRIPTS / f"hifi_lufs/{name}.py").read_text() for name in ("measure", "measuring"))
        named = set(re.findall(r'(?:error=f?|err_code = |None, )"([a-z_]+[a-z])', sources)) - {"stopped"}
        self.assertGreater(len(named), 20)
        self.assertEqual({name.removesuffix("_rc") for name in named} - self.known, set())

    def test_a_long_list_of_failures_is_cut(self):
        """As when a share goes away. The number is still that of all."""
        self.assertEqual(progress.MOST_FAILURES, 200)
        self.fails = {name: lambda: "worker_io_error" for name in [f"{album}/{n}.flac" for album, tracks in ALBUMS.items() for n in range(tracks)]}
        with mock.patch.object(progress, "MOST_FAILURES", 7):
            self.assertEqual(self.scan(force=True)["failed"], 10)
        listed = [path for path, _ in self.failures()[0]]
        self.assertEqual([len(listed), listed, self.log.getvalue().count("\n"), self.failures()[1]], [7, sorted(listed), 7, ["done", 10, ""]])

    def test_a_scan_that_cannot_go_on_says_why(self):
        for change, error in ((lambda: self.scan("gone"), "root_unavailable"), (lambda: self.scan("gone", "one"), "root_unavailable")):
            self.assertEqual([change()["state"], self.failures()[1]], ["failed", ["failed", 0, error]])
        before = progress.read_last(str(self.box / "db"))["settled"]
        with mock.patch.object(measuring, "upsert_track_lufs", side_effect=sqlite3.OperationalError("disk is full")), self.assertRaises(sqlite3.OperationalError):
            self.scan(force=True)
        self.assertEqual(self.failures()[1], ["failed", 0, "disk is full"])
        self.assertEqual(json.loads((self.box / "status").read_text())["state"], "failed")
        self.assertEqual(progress.read_last(str(self.box / "db"))["settled"], before)

    def test_only_a_scan_that_looked_at_the_library_settles_what_was_missed(self):
        db = str(self.box / "db")
        for scope, state, settles in (("misses", "done", False), ("missing", "done", True), ("library", "done", True), ("missing", "stopped", True), ("missing", "failed", False)):
            told = progress.Progress(str(self.box / "status"), db, scope, False, "x")
            self.assertEqual(progress.read_last(db)["error"], "interrupted")  # until it has ended
            told.doc["started_at"] = 7
            told._settled = 3
            told.end(state)
            settled = progress.read_last(db)["settled"]
            self.assertEqual(settled > 7 if state == "stopped" else settled == (7 if settles else 3), True, (scope, state, settled))

    def test_the_second_folder_is_not_begun_after_a_stop(self):
        """Nor is the track after the one that is measured, and the albums that are complete by then have their value."""
        (self.box / "db").unlink()
        stop = stopping.Stop()
        self.fails = {"nas/deep/d/0.flac": lambda: setattr(stop, "asked", True)}
        got = self.scan("nas", "one", stop=stop)
        self.assertEqual([got["state"], self.measured[-1], got["measured"], got["failed"], self.stats()], ["stopped", "nas/deep/d/0.flac", 4, 0, (4, 1)])
        self.assertEqual(self.failures(), ([], ["stopped", 0, ""]))

    def test_a_stop_before_the_first_track_and_after_the_last(self):
        early, late, later = stopping.Stop(), stopping.Stop(), stopping.Stop()
        early()
        self.assertEqual([self.scan(force=True, stop=early)["state"], self.measured], ["stopped", []])
        self.fails = {"one/b/1.flac": late}
        self.assertEqual([self.scan(force=True, stop=late)["state"], len(self.measured)], ["stopped", 10])
        self.assertEqual([self.stats(), self.lookup("one/b/1.flac")], [(10, 4), "album_hit"])
        self.fails, albums, real = {}, [], measuring.recompute_album_lufs

        def compute(*args, **options):
            albums.append(args[1])
            if len(albums) == 5:  # each of the four was computed after its last track, and now they are once more
                later()
            return real(*args, **options)

        with mock.patch.object(measuring, "recompute_album_lufs", compute):
            self.assertEqual([self.scan(force=True, stop=later)["state"], len(albums)], ["stopped", 5])
        self.assertEqual([self.stats(), self.scan(scope="missing")["reused"]], [(10, 4), 10])

    def test_a_stop_does_not_wait_for_the_track(self):
        stop = stopping.Stop()

        def endless():
            stop.programs.start(["sleep", "60"]).wait()
            return "pcm_rc_-9_-9"

        self.fails = {"nas/deep/d/0.flac": endless}
        with mock.patch.object(measuring, "LOOK_SEC", 30.0):
            threading.Timer(0.5, stop).start()
            began = time.monotonic()
            got = self.scan("nas/deep/d", force=True, stop=stop)
        self.assertEqual([got["state"], got["measured"], got["failed"], self.measured], ["stopped", 0, 0, ["nas/deep/d/0.flac"]])
        self.assertLess(time.monotonic() - began, 10)
        self.assertRaises(OSError, stop.programs.start, ["true"])

    def test_how_far_a_scan_is(self):
        """The tracks that are measured now and the time left, once a second at most and only when something is new."""
        now, written, real = [100.0], [], progress.write_json
        with mock.patch.object(progress, "time", mock.Mock(monotonic=lambda: now[0], time=lambda: now[0])), \
                mock.patch.object(progress, "write_json", lambda path, data: written.append(path) or real(path, data)):
            told = progress.Progress(str(self.box / "status"), str(self.box / "db"), "library", True, "x")
            told.folder("/music")

            def shown():
                return json.loads((self.box / "status").read_text())

            told.measuring([(f"/music/a/{n}.flac", 100) for n in range(10)], 1, True)
            self.assertEqual([shown()[key] for key in ("state", "force", "current", "eta_sec")], ["running", True, [], None])
            etas = []
            for n in range(6):
                told.started(n, f"/music/a/{n}.flac")
                now[0] += 10
                told.tell()
                self.assertEqual(shown()["current"], [f"a/{n}.flac"])
                told.took(f"/music/a/{n}.flac", 100, n != 4)  # one that could not be read in no time says nothing about the speed
                told.finished(n)
                now[0] += 2
                told.tell()
                etas.append(shown()["eta_sec"])
            self.assertEqual(etas, [None, None, 77, 67, 44, 54])  # so many tracks at 34/3, 46/4, 46/4 and 70/5 seconds each, without the time since
            written.clear()
            for _ in range(20):
                now[0] += 0.5
                told.tell()
            self.assertEqual(written, [])
            for n in range(20):
                now[0] += 0.25
                told.started(n, f"/music/b/{n}.flac")
                told.tell()
            self.assertLessEqual(len(written), 5)
            # Beside one that is not done yet, the same file measured in another way is one file. Other folders may hold more music.
            told.measuring([(f"/music/b/{n}.flac", 100) for n in range(10)], 2, False)
            told.started("one way", "/music/b/0.flac")
            for n in range(9):
                told.took(f"/music/b/{n}.flac", 100, True)
            told.write()
            self.assertEqual([shown()["current"], shown()["eta_sec"]], [[f"b/{n}.flac" for n in range(20)], None])
            with contextlib.redirect_stderr(io.StringIO()):
                told.fail("worker_io_error", os.fsdecode(b"/music/caf\xe9.flac"), "/music")  # a name that is no text, and the folder itself
            told.end("done")
            self.assertEqual([shown()["current"], shown()["eta_sec"], self.failures()[0]], [[], None, [("caf\ufffd.flac", "unreadable"), ("music", "unreadable")]])
        self.assertLess((self.box / "status").stat().st_size, 600)

    def test_the_time_left_is_known_only_in_the_last_folder(self):
        with mock.patch.object(progress.Progress, "measuring", autospec=True, side_effect=progress.Progress.measuring) as told:
            self.scan("nas", "one", force=True)
        self.assertEqual([(len(call.args[1]), *call.args[2:]) for call in told.call_args_list], [(5, 1, False), (5, 1, True)])

    def test_music_that_does_not_come_back_can_be_forgotten(self):
        def forget():
            conn = store.open_rw(str(self.box / "db"))
            self.addCleanup(conn.close)
            return missing.forget_missing(conn)

        self.assertEqual([forget(), self.kept()], [0, (10, 4)])
        (self.music / "one/a/2.flac").unlink()
        shutil.rmtree(self.music / "nas")
        self.scan(scope="missing")
        before, others = store.count_cached_stats(str(self.box / "db")), self.sql("SELECT * FROM albums_lufs WHERE album_key LIKE '%/one/%'")
        self.assertEqual([before["tracks"], before["missing"], self.kept()], [4, 6, (10, 4)])
        self.assertEqual(forget(), 6)
        self.assertEqual(store.count_cached_stats(str(self.box / "db")), before | {"missing": 0})
        self.assertEqual([self.kept(), self.sql("SELECT * FROM albums_lufs")], [(4, 2), others])
        for table in ("tracks_lufs", "lufs_variants", "lufs_blocks", "lufs_channels", "lufs_missing", "lufs_not_in_album"):
            self.assertEqual(self.sql(f"SELECT path FROM {table} WHERE path LIKE '%/nas/%' OR path LIKE '%/a/2.flac'"), [], table)
        self.assertEqual([self.lookup(f"one/{name}.flac") for name in ("a/0", "a/1", "b/0")], ["album_hit"] * 3)
        self.assertEqual([self.scan(scope="missing")["queued"], forget()], [0, 0])

    def test_how_loud_the_library_is(self):
        self.assertEqual([store.count_cached_stats(str(self.box / "none"))[key] for key in ("median_lufs", "range_lufs")], [None, None])
        for name, level in (("one/a/0", -20.04), ("one/a/1", -9.96), ("one/a/2", -12.0)):
            self.sql("UPDATE lufs_variants SET track_lufs=? WHERE path LIKE ?", (level, f"%/{name}.flac"))
        self.sql("UPDATE lufs_variants SET track_lufs=NULL WHERE path LIKE '%/one/b/%'")
        self.sql("INSERT INTO lufs_variants SELECT path, 'pcm_v2_ar48000', size, mtime_ns, track_lufs, track_tp_dbtp, album_key, updated_at, raw_rate, dev, ino FROM lufs_variants "
                 "WHERE path LIKE '%/one/a/1.flac'")  # counts once
        got = store.count_cached_stats(str(self.box / "db"))
        self.assertEqual([got["median_lufs"], got["range_lufs"]], [-14.0, [-20.0, -10.0]])
        self.away("nas")
        self.scan("one", "nas", scope="missing")
        self.sql("UPDATE lufs_variants SET track_lufs=NULL WHERE path LIKE '%/one/b/%' OR path LIKE '%/one/a/2.flac'")
        got = store.count_cached_stats(str(self.box / "db"))
        self.assertEqual([got["median_lufs"], got["range_lufs"]], [-15.0, [-20.0, -10.0]])

    @unittest.skipUnless(hasattr(os, "SCHED_IDLE"), "needs Linux")
    def test_a_scan_takes_only_time_that_is_left_over(self):
        code = ("import os, subprocess, sys; from hifi_lufs import scanner\n"
                "def scan(*a, **k):\n"
                "    child = [sys.executable, '-c', 'import os; print(os.sched_getscheduler(0))']\n"
                "    print(os.sched_getscheduler(0), subprocess.run(child, capture_output=True, text=True).stdout.strip())\n"
                "    return {'state': 'done'}\n"
                f"scanner.scan_folders = scan; sys.argv = ['scanner', '--lock', {str(self.box / 'lock')!r}]; sys.exit(scanner.main())")
        got = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(SCRIPTS)}, check=True)
        self.assertEqual(got.stdout.split(), [str(os.SCHED_IDLE)] * 2)


if __name__ == "__main__":
    unittest.main()
