"""When the library is scanned for loudness without being asked: the times that the user sets, and the loop that keeps to them."""

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
import math
import re
import sys
import time

from aiohttp import web
from hifi_lufs.progress import INTERRUPTED, read_last, restore_status

from . import constants, lms_state, lufs_api, storage
from .i18n import tr

CHECK_SEC = 2.0
SCAN_FIRST_SEC, SCAN_EVERY_SEC = 120.0, 12 * 3600.0
SCAN_RETRY_SEC = 15 * 60.0  # after one that failed, and twice as long after each further one
SCAN_SETTLE_SEC = 10.0  # LMS reports several scans in a row while music is being copied
SCAN_USE_SEC = 30.0  # how soon it is noticed that a preset has put the loudness to use
CLOCK_BACK_SEC = 12 * 3600.0  # if the clock is set back by less, a turn that it passes once more is not taken again


@dataclass(frozen=True)
class Schedule:
    after_update: bool = True
    repeat: str = "12h"
    time: str = "03:00"
    weekday: int = 0  # Monday
    parallel: int = 2
    saved: float | None = None  # when the user set it

    def shown(self) -> dict:
        return {key: value for key, value in asdict(self).items() if key != "saved"}

    @property
    def never(self) -> bool:
        return not self.after_update and self.repeat == "off"

    def turn_after(self, since: float) -> float:
        """The first time of the clock after that one at which the library is to be scanned. Each day has one, also when the clocks change:
        an hour that is skipped counts as the one after it, and of one that comes twice only the first counts."""
        if self.repeat not in ("day", "week"):
            return math.inf
        hour, minute = map(int, self.time.split(":"))
        day = datetime.fromtimestamp(since).replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
        for _ in range(9):
            if (self.repeat == "day" or day.weekday() == self.weekday) and day.timestamp() > since:
                return day.timestamp()
            day += timedelta(days=1)
        return math.inf


_ALLOWED = {
    "after_update": lambda v: isinstance(v, bool),
    "repeat": lambda v: v in ("12h", "day", "week", "off"),
    "time": lambda v: isinstance(v, str) and re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", v),
    "weekday": lambda v: type(v) is int and 0 <= v <= 6,
    "parallel": lambda v: type(v) is int and v in (1, 2, 4),
}
_SEEN: tuple[tuple, Schedule] | None = None


def _file():
    return constants.CONFIG_DIR / "loudness_scan.json"


def _parse(text: bytes, saved: float) -> Schedule:
    """What the file says, or the default if there is anything wrong with it."""
    try:
        doc = json.loads(text)
    except ValueError:
        return Schedule()
    if not isinstance(doc, dict):
        return Schedule()
    doc = {**Schedule().shown(), **{key: value for key, value in doc.items() if key in _ALLOWED}}
    return Schedule(**doc, saved=saved) if all(allowed(doc[key]) for key, allowed in _ALLOWED.items()) else Schedule()


def schedule() -> Schedule:
    """The one that applies. The file is read again only after it has been replaced."""
    global _SEEN
    try:
        st = _file().stat()
        stamp = (str(_file()), st.st_mtime_ns, st.st_size, st.st_ino)
        if _SEEN is None or _SEEN[0] != stamp:
            _SEEN = (stamp, _parse(_file().read_bytes(), st.st_mtime))
        return _SEEN[1]
    except FileNotFoundError:
        return Schedule()
    except OSError:
        return _SEEN[1] if _SEEN is not None else Schedule()


def _wall() -> float:
    """What the clock of the server says. Its time zone may have been set anew meanwhile."""
    time.tzset()
    return time.time()


def _wanted(cfg: dict) -> bool:
    """Whether a preset that is in use matches the loudness of tracks or albums, or the library was measured before and only new music is missing."""
    used = {cfg.get("default_preset"), *cfg.get("device_bindings", {}).values()}
    matching = (p["effects"].get("loudness_match") or {} for pid, p in cfg["presets"].items() if pid in used)
    counts = lufs_api._load_lufs_db_counts()
    return any(m.get("enabled") and m.get("track_mode", "off") != "off" for m in matching) or counts["tracks"] + counts["missing"] > 0 or "error" in counts


def waits_for_use(counts: dict) -> bool:
    """Whether nothing is scanned because the user has neither set a schedule nor put the loudness to use."""
    if schedule().saved is not None or counts["tracks"] + counts["missing"] > 0 or "error" in counts:
        return False
    try:
        return not _wanted(storage.ensure_config())
    except Exception:
        return False  # settings that cannot be read are tried again like a scan that failed


class NewMusic:
    """Scans for what was added to the library. If the user has set nothing: soon after the start, after each scan of LMS, and twice a day."""

    def __init__(self) -> None:
        now = time.monotonic()
        self.due, self.seen = now + SCAN_FIRST_SEC, lms_state.library_scanned()
        self.soon = {"start": self.due}  # out of turn: also after an "update" of the library, or as a "retry"
        self.since: float | None = None  # turns of a day or week that come after this time of the clock are still to be taken,
        self.taken: float | None = None  # and up to this one they are not taken again
        self.started, self.failures, self.trouble = False, 0, ""
        self.schedule = schedule()

    def _follow_schedule(self, now: float) -> Schedule:
        """The one that applies now. A new one counts from the moment at which it was set. What is due against the wish of the user is dropped."""
        old, self.schedule = self.schedule, schedule()
        if (old.repeat, old.time, old.weekday) != (self.schedule.repeat, self.schedule.time, self.schedule.weekday):
            self.since = self.taken = None
            if self.schedule.repeat == "12h":
                self.due = now + SCAN_EVERY_SEC
        if not self.schedule.after_update:
            self.soon.pop("update", None)
        if self.schedule.saved is not None:
            self.soon.pop("use", None)
        if self.schedule.never:
            self.soon.clear()
        return self.schedule

    def _missed(self, plan: Schedule) -> bool:
        """Whether there is something to make up for after the start: with fixed times, only what came while the console was not there."""
        if plan.repeat == "12h":
            return True
        wall, last = _wall(), read_last(str(constants.LUFS_DB_FILE))
        settled, saved = (t if t and t <= wall else 0 for t in (last.get("settled"), plan.saved))  # or the clock was wrong
        return (plan.turn_after(max(settled, saved)) <= wall or last.get("error") == INTERRUPTED
                or plan.after_update and isinstance(self.seen, (int, float)) and self.seen > settled)

    def _turn(self, plan: Schedule, wall: float) -> float:
        """The next time of the clock at which it is the turn of a scan, or one that has passed since the last."""
        if self.since is None or self.since > wall:  # at the start, or the clock was set back
            self.since = wall
        taken = self.taken is not None and self.since < self.taken <= wall + CLOCK_BACK_SEC
        return plan.turn_after(self.taken if taken else self.since)

    def _next(self, plan: Schedule, now: float) -> float:
        """When the next scan is to start, on the clock that nobody can set."""
        if plan.never:
            return math.inf
        times = list(self.soon.values())
        if plan.repeat == "12h":
            times.append(self.due)
        elif plan.repeat != "off":
            wall = _wall()
            times.append(now + self._turn(plan, wall) - wall)
        return min(times, default=math.inf)

    def next_start(self) -> str | None:
        """The same for the page, in the time of the server."""
        now = time.monotonic()
        plan = self._follow_schedule(now)
        if "start" in self.soon and not self._missed(plan):
            del self.soon["start"]
        due = self._next(plan, now)
        return None if math.isinf(due) else datetime.fromtimestamp(round(_wall() + max(0.0, due - now))).strftime("%Y-%m-%dT%H:%M")

    def _begin_anew(self, now: float) -> None:
        """Whatever was due is done with the scan that starts now."""
        self.soon.clear()
        self.due = now + SCAN_EVERY_SEC
        if self.schedule.repeat in ("day", "week"):
            wall = _wall()
            if self._turn(self.schedule, wall) <= wall:
                self.taken = wall
            self.since = wall

    def stopped(self) -> None:
        """The user wants no scan now: not a retry either, nor what came due meanwhile."""
        now, due = time.monotonic(), 0.0 if "start" in self.soon else self.due
        self._begin_anew(now)
        self.due = due if due > now else self.due
        self.failures = 0

    def _retry_if(self, failed: bool, now: float) -> None:
        """Such as after a scan of a share that was not mounted yet, or that had files which could not be read."""
        if failed:
            self.soon["retry"] = now + min(SCAN_EVERY_SEC, SCAN_RETRY_SEC * 2 ** min(self.failures, 6))
        self.failures = self.failures + 1 if failed else 0

    async def measure_when_due(self) -> None:
        try:
            await self._look()
        except Exception as exc:  # such as a clock that shows an impossible time; the loop has more to do than this
            if str(exc) != self.trouble:
                print(f"The time of the next loudness scan is not known: {exc}", file=sys.stderr, flush=True)
            self.trouble = str(exc)

    async def _look(self) -> None:
        now, scanned = time.monotonic(), lms_state.library_scanned()
        if scanned != self.seen:
            self.soon["update"], self.seen = min(self.soon.get("update", math.inf), now + SCAN_SETTLE_SEC), scanned
        plan = self._follow_schedule(now)
        # One that runs may have passed the new folder already, so the next one waits for its end.
        if (now < self._next(plan, now) and not self.started) or lufs_api.is_changing() or lufs_api._is_scanner_locked():
            return
        if self.started:  # and has ended by now
            self.started = False
            said = await asyncio.to_thread(lufs_api._read_lufs_status_sync)
            ours = lufs_api._ACTIVE_SCAN_META.get("job_id") in (None, said["job_id"])
            if ours and said["state"] == "stopped":
                self.stopped()
            else:
                self._retry_if(not (ours and said["state"] == "done") or bool(said["retry"]), now)  # or it was killed
            return
        if list(self.soon) == ["start"] and not self._missed(plan):
            self.soon.clear()
            return
        failed = False
        try:
            wanted = plan.saved is not None or await asyncio.to_thread(lambda: _wanted(storage.ensure_config()))
            if self._follow_schedule(time.monotonic()) != plan:  # the user set another one meanwhile, which decides when this looks again
                return
            self._begin_anew(now)
            if wanted:
                status = (await lufs_api.start_scan("missing", False)).status
                if status == 409:
                    self.soon["retry"] = now
                    return
                self.started = status == 202
                failed = not self.started
            else:
                self.soon["use"] = now + SCAN_USE_SEC
        except Exception as exc:
            failed = True
            self._begin_anew(now)
            print(f"The library was not measured: {exc}", file=sys.stderr, flush=True)
        if not self.started:
            self._retry_if(failed, now)


_RUNNING: NewMusic | None = None


def begin() -> NewMusic:
    """For the loop that calls `measure_when_due` every other second as long as the console is there."""
    global _RUNNING
    try:
        restore_status(str(constants.LUFS_SCAN_STATUS_FILE), str(constants.LUFS_DB_FILE))
    except OSError:
        pass  # it is only shown
    _RUNNING = NewMusic()
    return _RUNNING


async def follow() -> None:
    """That loop, for a console which the plug-in does not run."""
    music = begin()
    while True:
        await music.measure_when_due()
        await asyncio.sleep(CHECK_SEC)


def user_stopped() -> None:
    if _RUNNING is not None:
        _RUNNING.stopped()


def describe(waiting: bool) -> dict:
    """The schedule and what follows from it, for the page."""
    return {"schedule": schedule().shown(), "next": _RUNNING.next_start() if _RUNNING is not None and not waiting else None, "waiting_for_use": waiting}


async def api_lufs_schedule(request: web.Request) -> web.Response:
    body = await lufs_api.read_body(request)
    if isinstance(body, web.Response):
        return body
    if set(body) != set(_ALLOWED) or not all(allowed(body[key]) for key, allowed in _ALLOWED.items()):
        return web.json_response({"ok": False, "message": tr("Invalid scan schedule")}, status=400)
    try:
        await asyncio.to_thread(storage.atomic_write_text, _file(), json.dumps(body, indent=2) + "\n")
    except OSError as exc:
        return web.json_response({"ok": False, "message": tr("Failed to save the scan schedule: {error}", error=exc)}, status=503)
    return web.json_response({"ok": True, **describe(False)})
