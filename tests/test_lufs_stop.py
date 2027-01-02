"""Scans that the user stops. The scanner is a real process here, and so are its decoders.

    python3 -m unittest tests.test_lufs_stop
"""

import asyncio
import contextlib
import fcntl
import json
import math
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import wave

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "scripts"), str(REPO / "web")]
from hifi_lufs import scanner_fs, store  # noqa: E402

try:
    from aiohttp.test_utils import TestClient, TestServer
    from dsp_app import api, constants, lufs_api, lufs_schedule
except ImportError:
    api = None

PCM = "pcm_v2_native"


def write_song(path, seconds=1.0, level=0.3):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as f:
        f.setparams((2, 2, 44100, 0, "NONE", ""))
        f.writeframes(b"".join(struct.pack("<hh", *[int(32767 * level * math.sin(n * 0.06))] * 2) for n in range(int(44100 * seconds))))


def write_endless(path):
    """Hours of silence, which take a decoder minutes and the disk nothing."""
    size = 1800 * 2**20
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", size + 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16) + b"data" + struct.pack("<I", size))
        f.truncate(size + 44)


def processes():
    """The parent and the command of each process."""
    found = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            with contextlib.suppress(OSError):
                state, parent = Path(f"/proc/{entry}/stat").read_text().rpartition(")")[2].split()[:2]
                if state != "Z":
                    found[int(entry)] = int(parent), Path(f"/proc/{entry}/cmdline").read_bytes().decode(errors="replace").split("\0")
    return found


def decoders_of(pid):
    return {child for child, (parent, _) in processes().items() if parent == pid}


async def set_up_console(test):
    """One that runs without the plug-in, with all its files in a folder of its own. No scan of it outlives the test."""
    box = tempfile.TemporaryDirectory()
    test.addCleanup(box.cleanup)
    test.addCleanup(store.close_cached_ro_conns)
    folder = Path(box.name).resolve()
    paths = {"CONFIG_DIR": "configs", "PROFILES_FILE": "configs/profiles.json", "EFFECTS_FILE": "configs/effects.json", "LMS_RESTART_MARKER": "marker",
             "FILTERS_DIR": "filters", "BRIR_DIR": "filters/brir", "PLAYER_CAPS_FILE": "caps.json", "LMS_CUSTOM_CONVERT": "custom-convert.conf",
             "RUN_DIR": "run", "LMS_STATE_FILE": "run/server.json", "LUFS_DB_FILE": "cache/lufs.sqlite", "LUFS_SCAN_STATUS_FILE": "run/status.json"}
    patches = [mock.patch.object(constants, name, folder / path) for name, path in paths.items()]
    patches += [mock.patch.object(constants, "SCRIPTS_DIR", REPO / "scripts"), mock.patch.object(lufs_api, "_SCAN_LOCK_FILE", folder / "run/lock"),
                mock.patch.object(lufs_schedule, "_RUNNING", None), mock.patch.dict(lufs_api._ACTIVE_SCAN_META, clear=True),
                mock.patch.dict(os.environ, {"PYTHONPATH": str(folder / "python")})]
    for patch in patches:
        patch.start()
        test.addCleanup(patch.stop)
    for name in ("run", "configs", "music", "python"):
        (folder / name).mkdir()
    # A scan takes only the time that nothing else wants, as tests/test_lufs_scanner.py makes sure. Here the other tests would leave it none.
    (folder / "python/sitecustomize.py").write_text("import os\nos.nice = os.sched_setscheduler = lambda *args: None\n")
    (folder / "configs/effects.json").write_text(json.dumps(constants.DEFAULT_EFFECTS_CATALOG).replace("/opt/hifi-dsp", str(folder)))
    (folder / "run/server.json").write_text(json.dumps({"music_dirs": [str(folder / "music")]}))
    client = TestClient(TestServer(api.create_app()))
    await client.start_server()
    test.addAsyncCleanup(client.close)

    def end_what_is_left():
        for pid, (_, command) in processes().items():
            if any(str(folder) in part for part in command):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)

    test.addCleanup(end_what_is_left)
    return folder, client


@unittest.skipUnless(api and shutil.which("ffmpeg") and os.path.isdir("/proc/self/fdinfo"), "needs aiohttp, FFmpeg and Linux")
class StopTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.box, self.client = await set_up_console(self)
        self.music, self.queue = self.box / "music", self.box / "run/lufs_miss_queue.jsonl"

    async def status(self):
        return await (await self.client.get("/api/lufs/status")).json()

    async def post(self, what, body=None, **options):
        reply = await self.client.post(f"/api/lufs/{what}", json=body, **options)
        return reply.status, await reply.json()

    async def until(self, found, seconds=30):
        for _ in range(int(seconds / 0.05)):
            got = await self.status()
            if found(got):
                return got
            await asyncio.sleep(0.05)
        self.fail(f"this did not happen: {got}")

    def sql(self, command):
        conn = sqlite3.connect(self.box / "cache/lufs.sqlite")
        rows = conn.execute(command).fetchall()
        conn.close()
        return rows

    def pid(self):
        return json.loads((self.box / "run/status.json").read_text())["pid"]

    def start_by_hand(self, *options, code=None):
        """Without the console, as from a terminal or by a console that was there before."""
        command = [sys.executable, *(["-c", code] if code else ["-m"]), "hifi_lufs.scanner", "--root", str(self.music), "--db", str(constants.LUFS_DB_FILE),
                   "--status", str(constants.LUFS_SCAN_STATUS_FILE), "--lock", str(lufs_api._SCAN_LOCK_FILE), "--miss-queue", str(self.queue), *options]
        process = subprocess.Popen(command, env={**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO / "scripts"), os.environ["PYTHONPATH"]])}, start_new_session=True, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    async def stop(self, seconds=2.5):
        """Returns what is known afterwards; nothing of the scan may be left."""
        scanner_pid = self.pid()
        decoders, began = decoders_of(scanner_pid), time.monotonic()
        self.assertEqual(await self.post("stop"), (200, {"ok": True}))
        self.assertLess(time.monotonic() - began, seconds)
        for _ in range(20):  # the last ones end at the same moment
            left = {scanner_pid, *decoders} & set(processes())
            if not left:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(left, set())
        got = await self.status()
        self.assertEqual([got["state"], got["active"], got["current"], got["eta_sec"]], ["stopped", False, [], None])
        self.assertEqual(got["last"]["state"], "stopped")
        return got

    async def test_what_was_measured_stays_and_the_rest_is_no_failure(self):
        for name in ("one/1", "one/2", "two/1"):
            write_song(self.music / f"{name}.wav")
        for name in ("two/8", "two/9", "two/99"):
            write_endless(self.music / f"{name}.wav")
        (self.music / "two/0.wav").write_bytes(b"no music")
        self.queue.write_text(json.dumps({"path": str(self.music / "two/8.wav"), "method": PCM}) + "\n")
        self.assertEqual((await self.post("scan", {"scope": "missing"}))[0], 202)
        got = await self.until(lambda s: s["measured"] == 3 and len(s["current"]) == 2)
        self.assertEqual([got["state"], got["active"], got["force"], got["current"], got["failed"]], ["running", True, False, ["two/8.wav", "two/9.wav"], 1])
        self.assertIsNone(got["last"])
        self.assertEqual(got["failures"], [{"path": "two/0.wav", "reason": "broken"}])
        await self.until(lambda s: len(decoders_of(self.pid())) == 4)  # two for each track, once its sample rate is known
        self.assertEqual((await self.post("forget"))[0], 409)
        got = await self.stop()
        self.assertEqual([got["measured"], got["failed"], got["queued"], got["cache"]["tracks"], got["cache"]["albums"]], [3, 1, 7, 3, 1])
        self.assertEqual([got["last"][key] for key in ("scope", "force", "measured", "failed", "error")], ["missing", False, 3, 1, ""])
        self.assertEqual(self.sql("SELECT * FROM lufs_pending_albums"), [])
        self.assertEqual(self.sql("SELECT path FROM lufs_variants WHERE path LIKE '%/two/%' AND track_lufs IS NULL AND path NOT LIKE '%/0.wav'"), [])
        self.assertEqual(scanner_fs._drain_miss_queue_ex(str(self.queue), str(self.music))[0], [(str(self.music / "two/8.wav"), PCM)])
        # Nothing is in the way of the next one.
        for path in (self.music / "two").glob("[89]*.wav"):
            path.unlink()
        (self.music / "two/0.wav").unlink()
        self.assertEqual((await self.post("scan", {"scope": "missing"}))[0], 202)
        got = await self.until(lambda s: not s["active"] and s["state"] == "done")
        self.assertEqual([got["measured"], got["reused"], got["failures"], got["cache"]["albums"]], [0, 3, [], 2])
        self.assertEqual((await self.post("stop"))[0], 409)

    async def test_albums_keep_their_value_as_after_a_scan_that_was_killed(self):
        write_song(self.music / "a/1.wav")
        self.start_by_hand()
        await self.until(lambda s: not s["active"] and s["state"] == "done")
        before = self.sql("SELECT album_lufs, member_count, complete FROM albums_lufs")
        write_song(self.music / "a/2.wav", level=0.1)
        write_endless(self.music / "a/3.wav")
        self.start_by_hand("--workers", "1")
        await self.until(lambda s: s["measured"] == 1 and s["current"])
        await self.stop()
        self.assertEqual(self.sql("SELECT album_lufs, member_count, complete FROM albums_lufs"), before)

        def album(name):
            st = (self.music / f"a/{name}.wav").stat()
            return store.lookup_fast(str(self.music / f"a/{name}.wav"), st.st_size, st.st_mtime_ns, PCM, "album", db_path=str(constants.LUFS_DB_FILE), timeout_sec=5,
                                     dev=st.st_dev, ino=st.st_ino).reason

        self.assertEqual([album(1), album(2)], ["album_hit", "album_incomplete"])

    async def test_a_scan_that_the_console_did_not_start(self):
        """Nor does it know of one that it started before it was started anew. In a terminal, Ctrl-C does the same."""
        write_endless(self.music / "1.wav")
        for options in ((), ("--job-id", "abc")):
            with self.subTest(options):
                self.start_by_hand(*options)
                await self.until(lambda s: s["current"])
                await self.stop()
        by_hand = self.start_by_hand()
        await self.until(lambda s: s["current"])
        by_hand.send_signal(signal.SIGINT)
        self.assertEqual(by_hand.wait(5), 0)
        self.assertEqual((await self.status())["last"]["state"], "stopped")

    async def test_a_scan_that_still_looks_for_music(self):
        slow = ("import os, sys, time; from hifi_lufs import scanner\n"
                "del sys.argv[1]\n"  # that only makes it known as the scanner
                "os.scandir = lambda path: (open(os.environ['SLOW'], 'w').close(), time.sleep(60))\n"
                "sys.exit(scanner.main())")
        write_song(self.music / "1.wav")
        self.queue.write_text(json.dumps({"path": str(self.music / "1.wav"), "method": PCM}) + "\n")
        with mock.patch.dict(os.environ, {"SLOW": str(self.box / "slow")}):
            self.start_by_hand("--scope", "missing", code=slow)
        await self.until(lambda s: (self.box / "slow").exists())
        self.assertEqual((await self.status())["state"], "discovering")
        await self.stop()
        self.assertEqual(scanner_fs._drain_miss_queue_ex(str(self.queue), str(self.music))[0], [(str(self.music / "1.wav"), PCM)])

    async def test_a_scan_right_after_it_was_started(self):
        write_endless(self.music / "1.wav")
        self.assertEqual((await self.post("scan", {"scope": "library", "force": True}))[0], 202)
        self.assertEqual(await self.post("stop"), (200, {"ok": True}))
        got = await self.status()
        self.assertEqual([got["state"], got["active"], got["force"], got["last"]["state"], got["last"]["force"]], ["stopped", False, True, "stopped", True])

    async def test_a_scan_that_does_not_react_is_killed_with_its_decoders(self):
        write_endless(self.music / "1.wav")
        self.start_by_hand()
        await self.until(lambda s: s["current"])
        os.kill(self.pid(), signal.SIGSTOP)
        with mock.patch.object(lufs_api, "STOP_SEC", 0.5):
            got = await self.stop()
        self.assertEqual([got["last"]["measured"], got["last"]["error"]], [0, ""])

    async def test_nothing_else_is_stopped(self):
        """Whatever the state says: it may be an old one, and its number that of another process by now."""
        lock, status = self.box / "run/lock", self.box / "run/status.json"
        stand_in = [sys.executable, "-c", "import time; time.sleep(60)"]
        ours = [*stand_in, "hifi_lufs.scanner", "--job-id", "a"]
        with mock.patch.object(lufs_api, "STOP_SEC", 0.2), lock.open("w") as held, lock.open() as opened, (self.box / "other").open("w") as elsewhere:
            fcntl.flock(held, fcntl.LOCK_EX)
            fcntl.flock(elsewhere, fcntl.LOCK_EX)
            for command, options, job in ((stand_in, {"pass_fds": (held.fileno(),)}, "a"),  # holds the lock and is no scanner
                                          (ours, {}, "a"), (ours, {"pass_fds": (opened.fileno(),)}, "a"), (ours, {"pass_fds": (elsewhere.fileno(),)}, "a"),  # do not hold it
                                          ([*stand_in, "hifi_lufs.scanner", "--job-id", "b"], {"pass_fds": (held.fileno(),)}, "a")):  # another job
                other = subprocess.Popen(command, **options)
                try:
                    status.write_text(json.dumps({"state": "running", "job_id": job, "pid": other.pid, "started_at": 1}))
                    self.assertEqual((await self.post("stop"))[0], 503)
                    self.assertIsNone(other.poll(), command)
                finally:
                    other.kill()
                    other.wait()
            for pid in (os.getpid(), 1, 0, -1, None, "7"):
                self.assertFalse(lufs_api._is_our_scanner(pid, "a"), pid)

    async def test_results_of_music_that_is_gone_are_removed_on_request(self):
        self.assertEqual(await self.post("forget"), (200, {"ok": True, "removed": 0}))  # nothing was measured yet
        self.assertFalse(constants.LUFS_DB_FILE.exists())
        for name in ("a/1", "a/2", "b/1"):
            write_song(self.music / f"{name}.wav")
        self.start_by_hand("--scope", "library")
        await self.until(lambda s: s["state"] == "done" and not s["active"])
        shutil.rmtree(self.music / "b")
        (self.music / "a/2.wav").unlink()
        self.start_by_hand("--scope", "library")
        before = await self.until(lambda s: s["cache"]["missing"])
        await self.until(lambda s: not s["active"])
        self.assertEqual([before["cache"][key] for key in ("tracks", "missing")], [1, 2])
        self.assertEqual(await self.post("forget"), (200, {"ok": True, "removed": 2}))
        after = (await self.status())["cache"]
        self.assertEqual([after[key] for key in ("tracks", "missing")], [1, 0])
        self.assertEqual(self.sql("SELECT path FROM tracks_lufs"), [(str(self.music / "a/1.wav"),)])
        self.assertEqual(await self.post("forget"), (200, {"ok": True, "removed": 0}))

    async def test_no_results_are_removed_during_a_scan(self):
        for known in (False, True):  # the first scan has no results yet
            with (self.box / "run/lock").open("w") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                status, got = await self.post("forget")
            self.assertEqual([status, got["ok"], constants.LUFS_DB_FILE.exists()], [409, False, known])
            constants.LUFS_DB_FILE.parent.mkdir(exist_ok=True)
            store.open_rw(str(constants.LUFS_DB_FILE)).close()
        constants.LUFS_DB_FILE.write_bytes(b"damaged" * 1000)
        self.assertEqual((await self.post("forget"))[0], 503)

    async def test_requests_of_another_site_are_refused(self):
        for what in ("stop", "forget", "schedule"):
            status, got = await self.post(what, {}, headers={"Origin": "http://elsewhere"})
            self.assertEqual([status, got["ok"]], [403, False])

    async def test_the_last_scan_is_known_after_a_restart_of_the_server(self):
        """Also one that ended with the server."""
        (self.music / "b/1.wav").parent.mkdir()
        (self.music / "b/1.wav").write_bytes(b"no music")
        write_song(self.music / "a/1.wav")
        self.start_by_hand("--scope", "missing")
        before = await self.until(lambda s: not s["active"] and s["state"] == "done")
        self.assertEqual([before["last"][key] for key in ("state", "scope", "measured", "failed", "error")], ["done", "missing", 1, 1, ""])
        for got in (before["last"]["started"], before["clock"]):
            self.assertRegex(got, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
            self.assertLess(abs(time.mktime(time.strptime(got, "%Y-%m-%dT%H:%M:%S")) - time.time()), 60)
        (self.box / "run/status.json").unlink()
        lufs_schedule.begin()
        after = await self.status()
        self.assertEqual([after[key] for key in ("state", "last", "failures", "tracks")], ["idle", before["last"], before["failures"], {"measured": 1, "failed": 1}])
        write_endless(self.music / "a/2.wav")
        killed = self.start_by_hand("--scope", "library")
        during = await self.until(lambda s: s["current"])
        self.assertEqual(during["last"], before["last"])
        os.killpg(killed.pid, signal.SIGKILL)
        killed.wait()
        for restarted in (False, True):
            if restarted:
                (self.box / "run/status.json").unlink()
                lufs_schedule.begin()
            got = await self.status()
            self.assertEqual([got["state"], *[got["last"][key] for key in ("state", "scope", "failed", "error")]], ["idle", "failed", "library", 1, "interrupted"])


if __name__ == "__main__":
    unittest.main()
