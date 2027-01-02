"""Why the loudness of a track was not found in the database.

    python3 -m unittest tests.test_lufs_store
"""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from hifi_lufs import measure as measure_mod, measuring, missing, scanner, store  # noqa: E402
from hifi_pipeline.route_context import enqueue_lufs_miss  # noqa: E402

TRACK, METHOD = "/music/a/1.flac", "dsd_sox_v2_48000"
PCM = "pcm_v2_ar48000"


class LufsStoreTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.addCleanup(store.close_cached_ro_conns)
        self.db = Path(box.name) / "lufs.sqlite"
        self.conn = store.open_rw(str(self.db))
        self.addCleanup(self.conn.close)
        store.upsert_track_lufs(self.conn, TRACK, 10, 20, METHOD, -14.0, -1.0, "/music/a", dev=3, ino=4)

    def reason(self, ino=4, mode="track"):
        return store.lookup_fast(TRACK, 10, 20, METHOD, mode, db_path=str(self.db), timeout_sec=5, dev=3, ino=ino).reason

    def test_locked_database_is_not_a_missing_track(self):
        self.assertEqual(self.reason(), "track_hit")
        self.assertEqual(self.reason(ino=5), "track_miss")
        store.close_cached_ro_conns()
        self.conn.execute("PRAGMA journal_mode=DELETE")  # with WAL a writer would not keep readers out
        for cached in (False, True):
            if cached:  # A failed first lookup does not keep the connection.
                self.assertEqual(self.reason(), "track_hit")
            self.conn.execute("BEGIN EXCLUSIVE")
            for mode in ("track", "album"):
                self.assertEqual(self.reason(mode=mode), "budget_exceeded")
            self.conn.rollback()
        self.assertEqual(self.reason(), "track_hit")

    def test_album_lock_is_not_an_old_schema(self):
        class Locked:
            def __init__(self):
                self.left = 1

            def execute(self, *_):
                if self.left:
                    self.left -= 1
                    raise sqlite3.OperationalError("database is locked")
                return self

            def fetchone(self):
                return (-14.0, -1.0, 1, 0, 0, 0)

        with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
            store._fetch_album_row(Locked(), "/music/a", METHOD)

    def test_older_schema_is_still_read(self):
        old = sqlite3.connect(":memory:")
        self.addCleanup(old.close)
        old.execute("CREATE TABLE albums_lufs (album_key, method, album_lufs, album_tp_dbtp, complete)")
        old.execute("INSERT INTO albums_lufs VALUES ('/music/a', ?, -14.0, -1.0, 1)", (METHOD,))
        self.assertEqual(store._fetch_album_row(old, "/music/a", METHOD), (-14.0, -1.0, 1, 0, 0, 0, "", True))

    def test_true_peak_is_read_when_another_message_follows_at_once(self):
        # As FFmpeg wrote it now and then, when two of its threads ended at the same time.
        for rest in ("", "Encoder thread received EOF", "[out#1/null @ 0x55c3] All streams finished"):
            parser = measure_mod._Ebur128StreamParser()
            for line in ("[ebur128 @ 0x1] t: 0.4 M: -9.9 S:-120.7", "[Parsed_ebur128_1 @ 0x7f54] Summary:", "    I:          -9.9 LUFS",
                         "    LRA high:   -9.9 LUFS", "", "  True peak:", f"    Peak:       -5.8 dBFS{rest}"):
                parser.feed_line(line)
            self.assertEqual((parser.finish().ok, parser.summary_tp), (True, -5.8), rest)

    def test_a_file_that_was_read_in_part_is_not_measured(self):
        summary = "Summary:\n    I:          -9.9 LUFS\n    Peak:       -5.8 dBFS\n"
        for said, error in (("Input/output error", "worker_io_error"), ("Host is down", "worker_io_error"), ("Invalid data found when processing input", "")):
            decoder = ["sh", "-c", 'echo "$0" >&2', f"[in#0/flac @ 0x5560] Error during demuxing: {said}"]
            meter = ["sh", "-c", 'cat; printf "[ebur128 @ 0x1] t: 0.4 M: -9.9 S:-120.7\n%s" "$0" >&2', summary]
            result = measure_mod._run_piped_measure(decoder, meter, 5)
            self.assertEqual((*result[:2], result[2].ok, result[2].error), (0, 0, not error, error), said)


class MusicFolders(unittest.TestCase):
    """A server can have several music folders; one scan covers them all and is reported as one job."""

    def test_folders_are_scanned_as_one_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            box = Path(tmp)
            for name in ("one/a.flac", "two/b.flac", "two/inner/c.flac", "elsewhere/d.flac"):
                (box / name).parent.mkdir(parents=True, exist_ok=True)
                (box / name).write_bytes(b"not audio")
            queue = box / "queue.jsonl"
            queue.write_text("".join(json.dumps({"path": str(box / p), "method": PCM}) + "\n"
                                     for p in ("two/b.flac", "elsewhere/d.flac")), encoding="utf-8")
            seen = []

            def measure(path, *args, **kwargs):
                seen.append(str(Path(path).relative_to(box)))
                return measure_mod.MeasureResult(ok=False, error="unreadable")

            with mock.patch.object(measuring, "measure_file_lufs", measure), \
                    mock.patch.object(scanner, "_methods_for_file", lambda *a, **k: [PCM]), contextlib.redirect_stderr(io.StringIO()):
                options = {"db_path": str(box / "db.sqlite"), "status_path": str(box / "status.json"),
                           "miss_queue_path": str(queue)}
                doc = scanner.scan_folders([str(box / "one"), str(box / "two"), str(box / "two/inner")], scope="misses", **options)
                self.assertEqual(seen, ["two/b.flac"])  # the queue entry of the second folder outlives the scan of the first
                seen.clear()
                doc = scanner.scan_folders([str(box / "one"), str(box / "two"), str(box / "two/inner")], **options)
                self.assertEqual(sorted(seen), ["one/a.flac", "two/b.flac", "two/inner/c.flac"])
                self.assertEqual((doc["discovered"], doc["queued"], doc["failed"], doc["state"]), (3, 3, 3, "done"))
                self.assertEqual(json.loads((box / "status.json").read_text())["discovered"], 3)
                doc = scanner.scan_folders([str(box / "gone"), str(box / "one")], **options)
                self.assertEqual((doc["discovered"], doc["state"], doc["last_error_code"]), (1, "failed", "root_unavailable"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs FFmpeg")
    def test_silence_adds_nothing_to_its_album(self):
        """Nor does what is too quiet to count, or too short. Of a file without any sound in it, nothing is known."""
        with tempfile.TemporaryDirectory() as tmp:
            box = Path(tmp)
            (box / "music").mkdir()
            for name, sound in (("tone", "sine=440:r=44100:d=2"), ("silence", "anullsrc=r=44100:d=2"), ("hiss", "anoisesrc=r=44100:a=0.00001:d=2"), ("short", "sine=440:r=44100:d=0.2")):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", sound, "-ac", "2", "-sample_fmt", "s32", str(box / f"music/{name}.flac")], check=True)
            options = {"db_path": str(box / "db"), "status_path": str(box / "status"), "miss_queue_path": str(box / "queue")}
            for measured in (4, 0):
                doc = scanner.scan_folders([str(box / "music")], **options)
                self.assertEqual((doc["state"], doc["measured"], doc["failed"], doc["reused"]), ("done", measured, 0, 4 - measured))
            self.addCleanup(store.close_cached_ro_conns)
            def looked_up(name):
                st = (box / f"music/{name}.flac").stat()
                return store.lookup_fast(str(box / f"music/{name}.flac"), st.st_size, st.st_mtime_ns, "pcm_v2_native", "album", db_path=options["db_path"], timeout_sec=5)
            tone = looked_up("tone")
            self.assertEqual((tone.reason, tone.album_lufs, tone.album_tp_dbtp), ("album_hit", tone.track_lufs, tone.track_tp_dbtp))
            self.assertEqual([looked_up(name).reason for name in ("silence", "hiss", "short")], ["track_unavailable"] * 3)
            stats = store.count_cached_stats(options["db_path"])
            self.assertEqual([stats[key] for key in ("tracks", "albums", "missing", "median_lufs")], [4, 1, 0, round(tone.track_lufs, 1)])
            for name in ("silence", "short"):
                (box / f"music/{name}.flac").unlink()
            scanner.scan_folders([str(box / "music")], **options)
            store.close_cached_ro_conns()
            self.assertEqual(store.count_cached_stats(options["db_path"])["missing"], 2)
            with contextlib.closing(store.open_rw(options["db_path"])) as conn:
                self.assertEqual(missing.forget_missing(conn), 2)
        parser = measure_mod._Ebur128StreamParser()
        for line in ("[Parsed_ebur128_1 @ 0x7f54] Summary:", "    I:         -70.0 LUFS", "  True peak:", "    Peak:       -inf dBFS"):
            parser.feed_line(line)
        self.assertEqual((parser.summary_i, parser.finish().ok), (-70.0, False))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs FFmpeg")
    def test_a_silent_track_may_be_shorter_than_the_meter_needs(self):
        """It shows nothing in less than 0.1 s. A short track with sound in it is not known to be silent, nor is a file without any samples."""
        with tempfile.TemporaryDirectory() as tmp:
            file = str(Path(tmp) / "track.wav")
            for sound, error in (("anullsrc=r=44100:d=0.099", ""), ("anullsrc=r=96000:d=0.05", ""), ("anullsrc=r=48000:d=0.01", ""),
                                 ("anoisesrc=r=48000:a=0.00001:d=0.05", "no_gating_blocks"), ("anullsrc=r=48000,atrim=end_sample=0", "pcm_rc")):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", sound, "-ac", "2", "-c:a", "pcm_s24le", file], check=True)
                result = measure_mod.measure_file_lufs(file, "pcm_v2_native")
                self.assertEqual((result.ok, result.track_lufs, result.block_energies), (not error, None, []), sound)
                self.assertTrue(result.error.startswith(error), result.error)

    def test_a_name_need_not_be_utf_8(self):
        def measure(path, *_, **__):
            return measure_mod.MeasureResult(ok=True, track_lufs=-14.0, track_tp_dbtp=-1.0, block_energies=[0.04], duration_frames=1, raw_rate=44100)

        def scan(**more):
            with mock.patch.object(measuring, "measure_file_lufs", measure), contextlib.redirect_stderr(io.StringIO()):
                doc = scanner.scan_folders([str(box / "music")], db_path=str(box / "db"), status_path=str(box / "status"), miss_queue_path=str(box / "queue"), **more)
            return doc["state"], doc["measured"], doc["failed"]

        with tempfile.TemporaryDirectory() as tmp:
            box = Path(tmp)
            tracks = [Path(os.fsdecode(os.fsencode(box / "music") + b"/" + name.encode("gbk") + b".flac")) for name in ("周杰伦/月神", "周杰伦/夜曲", "周杰伦/夜的第七章")]
            try:
                tracks[0].parent.mkdir(parents=True)
            except OSError:
                self.skipTest("the file system takes no such names")
            for track in tracks[:2]:
                track.write_bytes(b"fLaC")
            self.assertEqual(scan(), ("done", 2, 0))
            tracks[2].write_bytes(b"fLaC")
            with mock.patch.dict(os.environ, HIFI_LUFS_MISS_QUEUE=str(box / "queue")):
                self.assertTrue(enqueue_lufs_miss(str(tracks[2]), "pcm_v2_native"))
            self.assertEqual(scan(scope="misses"), ("done", 1, 0))
            self.addCleanup(store.close_cached_ro_conns)
            for track in tracks:
                st = track.stat()
                got = store.lookup_fast(str(track), st.st_size, st.st_mtime_ns, "pcm_v2_native", "album", db_path=str(box / "db"), timeout_sec=5, dev=st.st_dev, ino=st.st_ino)
                self.assertEqual((got.reason, got.track_lufs, round(got.album_lufs, 2)), ("album_hit", -14.0, -14.67))
            tracks[0].unlink()
            self.assertEqual(scan(), ("done", 0, 0))
            self.assertEqual([store.count_cached_stats(str(box / "db"))[key] for key in ("tracks", "missing")], [2, 1])

    def test_every_path_comes_back_as_it_was(self):
        """So no two tracks share what was measured, whatever characters are in their names. Those in UTF-8 are as the version before stored them."""
        names = [[os.fsdecode(b"/" + name) for name in some] for some in (
            (b"bytes:", "月神".encode(), b"\xc2\x90", b"\xf4\x8f\xbe\x90", b"\xf4\x8f\xbf\xbf/a"),
            ("月神".encode("gbk"), b"\x90", b"\xff/a", b"\xf4\x8f\xbe\x90\x90", b"\xc2\x90\x90"))]
        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(store.open_rw(tmp + "/db")) as conn:
            with contextlib.closing(sqlite3.connect(tmp + "/db")) as before, before:
                before.executemany("INSERT INTO lufs_missing(path) VALUES (?)", [(path,) for path in names[0]])
            conn.executemany("INSERT INTO lufs_missing(path) VALUES (?)", [(path,) for path in names[1]])
            self.assertEqual(sorted(path for (path,) in conn.execute("SELECT path FROM lufs_missing")), sorted(names[0] + names[1]))
            for path in names[0] + names[1]:
                self.assertEqual(conn.execute("SELECT path FROM lufs_missing WHERE path=?", (path,)).fetchall(), [(path,)])


if __name__ == "__main__":
    unittest.main()
