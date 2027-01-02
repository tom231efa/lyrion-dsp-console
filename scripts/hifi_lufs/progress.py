"""What a scan tells the console: how far it is, which tracks it could not measure, and how it ended.

The state is a small file in memory, which the console reads all the time. The other two stay with the measurements, so that they are
still there after a restart of the server.
"""

from collections import Counter
import json
import os
import sys
import time
import uuid

COUNTS = ("discovered", "queued", "measured", "reused", "failed", "skipped")  # a track counts once for each way in which it is measured
TRACKS = ("queued", "done", "measured", "failed")  # here it counts once, and is measured if nothing failed
MOST_FAILURES = 200  # in the list; the number of all is in the state
_LAST = {"job_id": str, "state": str, "scope": str, "force": bool, "started_at": int, "seconds": int, "measured": int, "failed": int, "error": str, "settled": int}
INTERRUPTED = "interrupted"  # the error of a scan that ended without a word, as with the server
_REASONS = {
    "timeout": ("timeout",),
    "changed": ("file_changed", "unsafe_", "not_a_regular_file"),
    "unreadable": ("worker_io_error", "fd_stat_error", "discover_io_error", "probe_error"),
    "broken": ("pcm_rc_", "dsd_plus_rc_", "dsd_sox_rc_", "ffmpeg_dsd_rc_", "probe_rate_failed"),
}


def reason_of(code: str) -> str:
    """Why a track has no loudness, for the user. Missing decoders are none of these."""
    return next((reason for reason, starts in _REASONS.items() if code.startswith(starts)), "other")


def write_json(path: str, data: dict | list) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{time.time_ns()}"
    raw = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if not isinstance(exc, OSError):
            raise


def _read(path: str, kind: type) -> dict | list:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, kind) else kind()
    except (OSError, ValueError):
        return kind()


def _beside(db_path: str, name: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), name)


def _last_file(db_path: str) -> str:
    return _beside(db_path, "lufs_last_scan.json")


def _failures_file(db_path: str) -> str:
    return _beside(db_path, "lufs_failures.json")


def read_last(db_path: str) -> dict:
    """The last scan that was started, empty if none is known. While it runs it counts as interrupted, and has the one `before` it.
    `settled` is the time up to which nothing has to be made up for: when the last scan that went through the library started, or
    when the user stopped one."""
    last = _read(_last_file(db_path), dict)
    return last if all(isinstance(last.get(key), kind) for key, kind in _LAST.items()) else {}


def read_status(status_path: str) -> dict:
    return _read(status_path, dict)


def read_failures(db_path: str) -> list:
    return _read(_failures_file(db_path), list)


def _result(doc: dict, state: str, seconds: float, settled: int, error: str = "") -> dict:
    return {"job_id": doc["job_id"], "state": state, "scope": doc["scope"], "force": doc["force"], "started_at": doc["started_at"],
            "seconds": round(seconds), "measured": doc["tracks"]["measured"], "failed": doc["tracks"]["failed"], "error": error, "settled": settled}


def note_stopped(status_path: str, db_path: str) -> None:
    """For a scan that did not react and had to be killed."""
    now, doc = int(time.time()), read_status(status_path)
    doc.update(state="stopped", updated_at=now, current=[], eta_sec=None)
    write_json(_last_file(db_path), _result(doc, "stopped", max(0, now - doc["started_at"]), now))
    write_json(status_path, doc)


def restore_status(status_path: str, db_path: str) -> None:
    """After a restart of the server, which has cleared its memory: so many could not be measured, and the list of them is still there."""
    last = read_last(db_path)
    if last and not os.path.lexists(status_path):
        write_json(status_path, {**dict.fromkeys(COUNTS, 0), **{key: last[key] for key in ("job_id", "scope", "force", "started_at")},
                                 "tracks": {"measured": last["measured"], "failed": max(last["failed"], len(read_failures(db_path)))},
                                 "updated_at": last["started_at"], "state": "idle"})


class Progress:
    """Of one scan, which can go through several music folders. `doc` is its state as the console sees it."""

    def __init__(self, status_path: str, db_path: str, scope: str, force: bool, job_id: str | None) -> None:
        now = int(time.time())
        self.doc = {
            "job_id": job_id or uuid.uuid4().hex[:16],
            "generation": now,
            "state": "discovering",
            "scope": scope,
            "force": force,
            **dict.fromkeys(COUNTS, 0),
            "tracks": dict.fromkeys(TRACKS, 0),
            "started_at": now,
            "updated_at": now,
            "last_error_code": "",
            "retry": False,  # whether something could not be read that may be readable later
            "current": [],
            "eta_sec": None,
            "pid": os.getpid(),
        }
        self._status, self._db, self._root, self._began = status_path, db_path, "", time.monotonic()
        self._failed: set[str] = set()
        self._failures: dict[str, tuple[str, str]] = {}
        self._running: dict[object, str] = {}
        self._ways: Counter = Counter()  # in which each track is still to be measured
        self._noted, self._written = 0, 0.0
        self._counted: tuple | None = None
        self._parallel, self._left, self._all_queued = 1, 0, False
        self._measured, self._since, self._until = [0, 0], 0.0, 0.0  # tracks and bytes, and the time that they took
        before = read_last(db_path)
        before.pop("before", None)
        self._settled: int = before.get("settled", 0)
        write_json(_last_file(db_path), {**_result(self.doc, "failed", 0, self._settled, INTERRUPTED), "before": before or None})
        try:
            os.unlink(_failures_file(db_path))
        except OSError:
            pass

    def _name(self, path: str) -> str:
        """As the page shows it. A name on the disk can be something that is no text."""
        name = os.path.relpath(path, self._root)
        return os.fsencode(os.path.basename(path) if name == "." else name).decode("utf-8", "replace")

    def folder(self, root: str) -> None:
        self._root = root
        self.doc.update(state="discovering", last_error_code="")
        self.write()

    def fail(self, code: str, *paths: str, count: int = 1) -> None:
        """Counts what could not be read or measured. The log has the details of those in the list."""
        self.doc["failed"] += count
        self.doc["last_error_code"] = code[:64]
        for path in paths:
            if path not in self._failed and len(self._failures) < MOST_FAILURES:
                name = self._name(path)
                self._failures[path] = name, reason_of(code)
                try:
                    print(f"Loudness scan: {name}: {code}", file=sys.stderr, flush=True)
                except (OSError, ValueError):
                    pass
            self._failed.add(path)
        self.doc["tracks"]["failed"] = len(self._failed)

    def measuring(self, files: list[tuple[str, int]], parallel: int, all_queued: bool) -> None:
        """From here on, these files of so many bytes are measured. The time left is known only once no other folder is to follow."""
        self._parallel, self._left, self._all_queued = parallel, sum(size for _, size in files), all_queued
        self._measured, self._since = [0, 0], time.monotonic()
        self._ways = Counter(path for path, _ in files)
        self.doc["tracks"]["queued"] += len(self._ways)
        self.doc["state"] = "running"
        self.write()

    def started(self, key: object, path: str) -> None:
        self._running[key] = self._name(path)

    def finished(self, key: object) -> None:
        self._running.pop(key, None)

    def took(self, path: str, size: int, measured: bool) -> None:
        self._left -= size
        self._ways[path] -= 1
        if not self._ways[path]:
            self.doc["tracks"]["done"] += 1
            self.doc["tracks"]["measured"] += path not in self._failed
        if measured:
            self.doc["measured"] += 1
            self._measured = [self._measured[0] + 1, self._measured[1] + size]
            self._until = time.monotonic()

    def _eta(self) -> int | None:
        """At the speed so far. The first tracks say little about that, as those beside them are not done yet."""
        tracks, size = self._measured
        if not self._all_queued or self.doc["state"] != "running" or tracks <= 2 * self._parallel or not size:
            return None
        took = max(self._until - self._since, 0.001)
        return max(0, round(self._left * took / size - (time.monotonic() - self._until)))

    def _current(self) -> list[str]:
        return list(dict.fromkeys(list(self._running.values())))

    def tell(self) -> None:
        """Writes the state while tracks are measured: once a second at most, and only if it is another one."""
        if time.monotonic() - self._written >= 1.0 and (self.doc["measured"], self.doc["failed"], self._current()) != self._counted:
            self.write()

    def write(self) -> None:
        current = self._current()
        self._written, self._counted = time.monotonic(), (self.doc["measured"], self.doc["failed"], current)
        self.doc.update(current=current, eta_sec=self._eta(), updated_at=int(time.time()))
        write_json(self._status, self.doc)
        if len(self._failures) != self._noted:
            self._noted = len(self._failures)
            write_json(_failures_file(self._db), [{"path": name, "reason": reason} for name, reason in sorted(self._failures.values())])

    def end(self, state: str, error: str = "") -> None:
        if error:
            self.doc["last_error_code"] = error
        self.doc["state"] = state
        self._running.clear()
        if state == "stopped":
            self._settled = int(time.time())
        elif state == "done" and self.doc["scope"] != "misses":
            self._settled = self.doc["started_at"]
        write_json(_last_file(self._db), _result(self.doc, state, time.monotonic() - self._began, self._settled, self.doc["last_error_code"] if state == "failed" else ""))
        self.write()
