"""LUFS SQLite cache status inspection and background library scan launch API."""

import asyncio
import json
import os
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

from . import constants, lms_state, storage
from .i18n import tr

SCAN_FIRST_SEC, SCAN_EVERY_SEC = 120.0, 12 * 3600.0
SCAN_RETRY_SEC = 15 * 60.0  # after one that failed, and twice as long after each further one
SCAN_SETTLE_SEC = 10.0  # LMS reports several scans in a row while music is being copied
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
    scripts_dir = str(constants.SCRIPTS_DIR)
    if scripts_dir not in sys.path and os.path.isdir(scripts_dir):
        sys.path.insert(0, scripts_dir)
    try:
        from hifi_lufs.store import count_cached_stats
        return count_cached_stats(str(constants.LUFS_DB_FILE))
    except Exception:
        return {"db_exists": os.path.exists(constants.LUFS_DB_FILE), "tracks": 0, "variants": 0, "albums": 0, "missing": 0, "error": True}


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
    status_doc["active"] = running
    status_doc["cache"] = _load_lufs_db_counts()
    return status_doc


def _wanted(cfg: dict) -> bool:
    """Whether a preset that is in use matches the loudness of tracks or albums, or the library was measured before and only new music is missing."""
    used = {cfg.get("default_preset"), *cfg.get("device_bindings", {}).values()}
    matching = (p["effects"].get("loudness_match") or {} for pid, p in cfg["presets"].items() if pid in used)
    counts = _load_lufs_db_counts()
    return any(m.get("enabled") and m.get("track_mode", "off") != "off" for m in matching) or counts["tracks"] + counts["missing"] > 0 or "error" in counts


class NewMusic:
    """Measures what was added to the library: soon after the start, after each scan of LMS, and twice a day. In /opt a timer of systemd does."""

    def __init__(self) -> None:
        self.due, self.seen = time.monotonic() + SCAN_FIRST_SEC, lms_state.library_scanned()
        self.started, self.failures = False, 0

    def _retry_if(self, failed: bool, now: float) -> None:
        """Such as after a scan of a share that was not mounted yet, or that had files which could not be read."""
        if failed:
            self.due = min(self.due, now + SCAN_RETRY_SEC * 2 ** min(self.failures, 6))
        self.failures = self.failures + 1 if failed else 0

    async def measure_when_due(self) -> None:
        now, scanned = time.monotonic(), lms_state.library_scanned()
        if scanned != self.seen:
            self.due, self.seen = min(self.due, now + SCAN_SETTLE_SEC), scanned
        # One that runs may have passed the new folder already, so the next one waits for its end.
        if (now < self.due and not self.started) or _is_scanner_locked():
            return
        if self.started:  # and has ended by now
            self.started = False
            said = await asyncio.to_thread(_read_lufs_status_sync)
            ended = said["state"] == "done" and _ACTIVE_SCAN_META.get("job_id") in (None, said["job_id"])  # or it was killed
            self._retry_if(not ended or bool(said["retry"]), now)
            return
        self.due, failed = now + SCAN_EVERY_SEC, False
        try:
            if await asyncio.to_thread(lambda: _wanted(storage.ensure_config())):
                status = (await start_scan("missing", False)).status
                if status == 409:
                    self.due = now
                    return
                self.started = status == 202
                failed = not self.started
        except Exception as exc:
            failed = True
            print(f"The library was not measured: {exc}", file=sys.stderr, flush=True)
        if not self.started:
            self._retry_if(failed, now)


async def api_lufs_status(request: web.Request) -> web.Response:
    status_doc = await asyncio.to_thread(_read_lufs_status_sync)
    return web.json_response(status_doc, headers={"Cache-Control": "no-store"})


async def api_lufs_scan(request: web.Request) -> web.Response:
    from .api import check_same_origin

    if not check_same_origin(request):
        return web.json_response({"ok": False, "message": tr("Cross-site scan request rejected")}, status=403)
    try:
        raw = await request.read()
        if len(raw) > 4096:
            return web.json_response({"ok": False, "message": tr("Request body is too large")}, status=413)
        body = storage.loads_strict_unique_json(raw.decode("utf-8")) if raw else {}
    except Exception:
        return web.json_response({"ok": False, "message": tr("Invalid JSON request body")}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "message": tr("Request body must be a JSON object")}, status=400)

    scope = body.get("scope", "library")
    force = body.get("force", False)
    if scope not in ("library", "missing", "misses") or not isinstance(force, bool):
        return web.json_response({"ok": False, "message": tr("scope must be library, missing, or misses, and force must be a boolean")}, status=400)
    return await start_scan(scope, force)


async def start_scan(scope: str, force: bool) -> web.Response:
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
            "--workers", "2",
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
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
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
