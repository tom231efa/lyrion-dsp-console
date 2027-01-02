"""LUFS SQLite cache status inspection, and the API that starts and stops background library scans."""

import asyncio
from datetime import datetime
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid

try:
    import fcntl
except ImportError:
    fcntl = None

from aiohttp import web
from hifi_lufs import progress

from . import constants, lms_state, storage
from .i18n import tr

STOP_SEC = 3.0  # for a scan to stop by itself. One that waits for a share that does not answer has to be killed.
_SCAN_LOCK_FILE = constants.LUFS_SCAN_LOCK_FILE
_SCAN_LAUNCH_LOCK: asyncio.Lock | None = None
_ACTIVE_SCAN_META: dict[str, object] = {}


def _get_scan_launch_lock() -> asyncio.Lock:
    global _SCAN_LAUNCH_LOCK
    if _SCAN_LAUNCH_LOCK is None:
        _SCAN_LAUNCH_LOCK = asyncio.Lock()
    return _SCAN_LAUNCH_LOCK


def _is_scanner_locked() -> bool:
    if fcntl is None:
        return False
    fd = None
    try:
        fd = os.open(str(_SCAN_LOCK_FILE), os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # two that ask at once do not see each other
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except OSError:
            return True
    except OSError:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _load_lufs_db_counts() -> dict:
    try:
        from hifi_lufs.store import count_cached_stats
        return count_cached_stats(str(constants.LUFS_DB_FILE))
    except Exception:
        return {"db_exists": os.path.exists(constants.LUFS_DB_FILE), "tracks": 0, "variants": 0, "albums": 0, "missing": 0,
                "median_lufs": None, "range_lufs": None, "error": True}


def _read_lufs_status_sync() -> dict:
    status_doc = {
        "job_id": "",
        "generation": 0,
        "state": "idle",
        "scope": "",
        "discovered": 0,
        "queued": 0,
        "measured": 0,
        "reused": 0,
        "failed": 0,
        "skipped": 0,
        "started_at": 0,
        "updated_at": 0,
        "last_error_code": "",
        "retry": False,
        "force": False,
        "tracks": {},
        "current": [],
        "eta_sec": None,
    }
    try:
        if constants.LUFS_SCAN_STATUS_FILE.is_file() and not constants.LUFS_SCAN_STATUS_FILE.is_symlink():
            raw = json.loads(constants.LUFS_SCAN_STATUS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                status_doc.update({k: raw[k] for k in status_doc.keys() if k in raw})
    except Exception:
        pass
    running = _is_scanner_locked()
    if status_doc["state"] in ("discovering", "running") and not running:
        status_doc["state"] = "idle"
    if not running:
        status_doc.update(current=[], eta_sec=None)
    elif _ACTIVE_SCAN_META.get("job_id") not in (None, status_doc["job_id"]):  # it has just been started and has said nothing yet
        status_doc.update(job_id=_ACTIVE_SCAN_META["job_id"], state="discovering", tracks={}, current=[], eta_sec=None)
    status_doc["active"] = running
    status_doc["cache"] = _load_lufs_db_counts()
    return status_doc


def _local(epoch: float) -> str:
    """In the time of the server, whose zone may have been set anew."""
    time.tzset()
    return datetime.fromtimestamp(epoch).isoformat(timespec="seconds")


def _read_page_sync() -> dict:
    """The state together with what the page shows beside it."""
    from . import lufs_schedule

    doc, db = _read_lufs_status_sync(), str(constants.LUFS_DB_FILE)
    last, failures = progress.read_last(db), progress.read_failures(db)
    same = last.get("job_id") == doc["job_id"]
    if same and doc["active"]:
        last = last.get("before") or {}
    elif same and last["error"] == progress.INTERRUPTED:  # it could not say what it had done by then
        last.update(**{key: doc["tracks"].get(key, 0) for key in ("measured", "failed")}, seconds=max(0, doc["updated_at"] - doc["started_at"]))
    if doc["eta_sec"] is not None:
        doc["eta_sec"] = max(0, doc["eta_sec"] - max(0, int(time.time()) - doc["updated_at"]))
    shown = ("state", "scope", "force", "seconds", "measured", "failed", "error")
    doc.update(
        clock=_local(time.time()),
        last={**{key: last[key] for key in shown}, "started": _local(last["started_at"])} if last else None,
        failures=failures,
        waiting_for_use=lufs_schedule.waits_for_use(doc["cache"]),
    )
    return doc


async def api_lufs_status(request: web.Request) -> web.Response:
    from . import lufs_schedule

    doc = await asyncio.to_thread(_read_page_sync)
    doc.update(lufs_schedule.describe(doc["waiting_for_use"]))
    return web.json_response(doc, headers={"Cache-Control": "no-store"})


def _refusal(request: web.Request) -> web.Response | None:
    from .api import check_same_origin

    if check_same_origin(request):
        return None
    return web.json_response({"ok": False, "message": tr("Cross-site scan request rejected")}, status=403)


async def read_body(request: web.Request) -> dict | web.Response:
    """What the page sent, or the answer to a request that is not in order."""
    refusal = _refusal(request)
    if refusal is not None:
        return refusal
    try:
        raw = await request.read()
        if len(raw) > 4096:
            return web.json_response({"ok": False, "message": tr("Request body is too large")}, status=413)
        body = storage.loads_strict_unique_json(raw.decode("utf-8")) if raw else {}
    except Exception:
        return web.json_response({"ok": False, "message": tr("Invalid JSON request body")}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "message": tr("Request body must be a JSON object")}, status=400)
    return body


async def api_lufs_scan(request: web.Request) -> web.Response:
    body = await read_body(request)
    if isinstance(body, web.Response):
        return body
    scope = body.get("scope", "library")
    force = body.get("force", False)
    if scope not in ("library", "missing", "misses") or not isinstance(force, bool):
        return web.json_response({"ok": False, "message": tr("scope must be library, missing, or misses, and force must be a boolean")}, status=400)
    return await start_scan(scope, force)


async def start_scan(scope: str, force: bool) -> web.Response:
    from .lufs_schedule import schedule

    scanner_mod = constants.SCRIPTS_DIR / "hifi_lufs" / "scanner.py"
    if not scanner_mod.is_file():
        return web.json_response({"ok": False, "message": tr("Loudness scanner module is not installed")}, status=503)
    roots = lms_state.music_roots()
    if not roots:
        return web.json_response({"ok": False, "message": tr("The server has no music folder to scan")}, status=400)

    async with _get_scan_launch_lock():
        lock_fd: int | None = None
        if fcntl is not None:
            _SCAN_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
            lock_fd = os.open(str(_SCAN_LOCK_FILE), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(lock_fd)
                lock_fd = None
                cur_jid = str(_ACTIVE_SCAN_META.get("job_id") or "")
                cur_proc = _ACTIVE_SCAN_META.get("proc")
                still_alive = (cur_proc is not None and hasattr(cur_proc, "poll") and cur_proc.poll() is None)
                if (
                    still_alive
                    and cur_jid
                    and _ACTIVE_SCAN_META.get("scope") == scope
                    and _ACTIVE_SCAN_META.get("force") is force
                ):
                    return web.json_response(
                        {"ok": True, "job_id": cur_jid, "state": "running", "scope": scope, "queued": False, "reused": True},
                        status=202,
                    )
                if not still_alive:
                    _ACTIVE_SCAN_META.clear()
                return web.json_response({"ok": False, "message": tr("A background loudness scan is already in progress")}, status=409)

        job_id = uuid.uuid4().hex[:16]
        cmd = [
            sys.executable, "-m", "hifi_lufs.scanner",
            *(arg for root in roots for arg in ("--root", str(root))),
            "--scope", scope,
            "--workers", str(schedule().parallel),
            "--db", str(constants.LUFS_DB_FILE),
            "--status", str(constants.LUFS_SCAN_STATUS_FILE),
            "--lock", str(_SCAN_LOCK_FILE),
            "--miss-queue", str(constants.RUN_DIR / "lufs_miss_queue.jsonl"),
            "--job-id", job_id,
        ]
        if lock_fd is not None:
            cmd.extend(["--lock-fd", str(lock_fd)])
        if force:
            cmd.append("--force")

        env = dict(os.environ)
        env["PYTHONPATH"] = str(constants.SCRIPTS_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        try:
            popen_kw: dict = dict(
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,  # what it reports as an error goes to the log of the console
                env=env,
                start_new_session=True,
            )
            if lock_fd is not None:
                os.set_inheritable(lock_fd, True)
                popen_kw["pass_fds"] = (lock_fd,)
            proc = subprocess.Popen(cmd, **popen_kw)
            _ACTIVE_SCAN_META.clear()
            _ACTIVE_SCAN_META.update({"job_id": job_id, "scope": scope, "force": force, "proc": proc})
            threading.Thread(target=proc.wait, daemon=True).start()  # or it stays behind as a zombie until the next scan
        except OSError as exc:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(lock_fd)
                except OSError:
                    pass
            return web.json_response({"ok": False, "message": tr("Failed to start background scan: {error}", error=exc)}, status=503)
        else:
            if lock_fd is not None:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass

    return web.json_response(
        {"ok": True, "job_id": job_id, "state": "discovering", "scope": scope, "queued": True},
        status=202,
    )


def is_changing() -> bool:
    """Whether a scan is being started or stopped at this moment."""
    return _get_scan_launch_lock().locked()


def _is_our_scanner(pid: object, job_id: str) -> bool:
    """Whether this process is the scanner that has this job and holds the lock. Anything else must not be stopped."""
    if not isinstance(pid, int) or pid <= 1:
        return False
    proc = f"/proc/{pid}"
    try:
        with open(f"{proc}/cmdline", "rb") as f:
            command = f.read().decode("utf-8", "replace").split("\0")
        if "hifi_lufs.scanner" not in command or "--job-id" in command and job_id not in command:
            return False
        lock = os.stat(_SCAN_LOCK_FILE)
        for fd in os.listdir(f"{proc}/fd"):
            try:
                st = os.stat(f"{proc}/fd/{fd}")
                if (st.st_dev, st.st_ino) == (lock.st_dev, lock.st_ino):
                    with open(f"{proc}/fdinfo/{fd}", encoding="ascii", errors="replace") as f:
                        if "FLOCK" in f.read():
                            return True
            except OSError:
                pass
    except OSError:
        pass
    return False


def _kill_scanner(pid: int) -> None:
    """Together with its decoders, as FFmpeg goes on when nobody reads from it. While the scanner is halted it starts no others, and
    their numbers cannot pass to other processes."""
    os.kill(pid, signal.SIGSTOP)
    time.sleep(0.05)
    for entry in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{entry}/stat", encoding="utf-8", errors="replace") as f:
                parent = f.read().rpartition(")")[2].split()[1]
            if int(parent) == pid:
                os.kill(int(entry), signal.SIGKILL)
        except OSError:
            pass
    os.kill(pid, signal.SIGKILL)


def _stop_scanner_sync() -> bool:
    """Ends the scan that runs, whoever started it. Returns whether none does any more."""
    status: dict = {}

    def until(done, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while not done():
            if time.monotonic() > end:
                return False
            time.sleep(0.05)
        return True

    def ended() -> bool:
        return not _is_scanner_locked()

    def known() -> bool:
        status.clear()
        status.update(progress.read_status(str(constants.LUFS_SCAN_STATUS_FILE)))
        return ended() or ours()

    def ours() -> bool:
        return _is_our_scanner(status.get("pid"), str(status.get("job_id")))

    if not until(known, STOP_SEC):  # one that has just been started has not said yet which it is
        return False
    if ours():
        try:
            os.kill(status["pid"], signal.SIGINT)
            if not until(ended, STOP_SEC) and ours():
                _kill_scanner(status["pid"])
                if until(ended, STOP_SEC):
                    progress.note_stopped(str(constants.LUFS_SCAN_STATUS_FILE), str(constants.LUFS_DB_FILE))
        except ProcessLookupError:
            pass  # it has just ended by itself
    return ended()


async def api_lufs_stop(request: web.Request) -> web.Response:
    from . import lufs_schedule

    refusal = _refusal(request)
    if refusal is not None:
        return refusal
    async with _get_scan_launch_lock():
        if not _is_scanner_locked():
            return web.json_response({"ok": False, "message": tr("No loudness scan is in progress")}, status=409)
        lufs_schedule.user_stopped()
        try:
            stopped = await asyncio.to_thread(_stop_scanner_sync)
        except OSError as exc:
            print(f"The loudness scan was not stopped: {exc}", file=sys.stderr, flush=True)
            stopped = False
    if not stopped:
        return web.json_response({"ok": False, "message": tr("The loudness scan could not be stopped")}, status=503)
    return web.json_response({"ok": True})


def _forget_missing_sync() -> int | None:
    """None while a scan runs. The lock is shared, which keeps a scan from starting and does not look like one."""
    from hifi_lufs.missing import forget_missing
    from hifi_lufs.store import open_rw

    _SCAN_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(_SCAN_LOCK_FILE), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return None
        if not constants.LUFS_DB_FILE.exists():
            return 0
        conn = open_rw(str(constants.LUFS_DB_FILE))
        try:
            return forget_missing(conn)
        finally:
            conn.close()
    finally:
        os.close(fd)


async def api_lufs_forget(request: web.Request) -> web.Response:
    refusal = _refusal(request)
    if refusal is not None:
        return refusal
    async with _get_scan_launch_lock():
        try:
            removed = await asyncio.to_thread(_forget_missing_sync)
        except Exception as exc:
            return web.json_response({"ok": False, "message": tr("Failed to clear the results: {error}", error=exc)}, status=503)
    if removed is None:
        return web.json_response({"ok": False, "message": tr("Results cannot be cleared during a loudness scan")}, status=409)
    return web.json_response({"ok": True, "removed": removed})
