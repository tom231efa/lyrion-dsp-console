"""Why the loudness of a track was not found in the database.

    python3 -m unittest tests.test_lufs_store
"""

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from hifi_lufs import measure as measure_mod, scanner, store  # noqa: E402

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

            with mock.patch.object(scanner, "measure_file_lufs", measure), \
                    mock.patch.object(scanner, "_methods_for_file", lambda *a, **k: [PCM]):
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


if __name__ == "__main__":
    unittest.main()
