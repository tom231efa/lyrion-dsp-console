"""Plays clips on a real player by borrowing one slot in its queue, and puts everything back afterwards.

The queue itself is never replaced: a clip is inserted after the current track and removed again. What is needed to
undo that is on disk before the first change, so another process can finish the job if this one dies.
"""

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import time

from . import config
from .lms import Lms, LmsError, as_float, as_int

REPEAT_ONE = 1
PENDING_MAX_AGE_SEC = 7 * 86400
SPACER_HEARD_SEC = 0.3
SPACER_LIMIT_SEC = 4.0


@dataclass
class Origin:
    """Where the player was before the test touched it."""

    player: str
    url: str
    position: float
    mode: str
    repeat: int


def read_origin(lms: Lms, player: str) -> Origin:
    st = lms.status(player)
    if is_synced(st) or not as_int(st.get("power"), 1):
        raise LmsError("player is no longer available for testing")
    return Origin(
        player=player,
        url=str(st["track"].get("url") or ""),
        position=max(0.0, as_float(st.get("time"))),
        mode=str(st.get("mode") or "stop"),
        repeat=as_int(st.get("playlist repeat")),
    )


def origin_file(player: str) -> Path:
    return config.STATE_ROOT / f"restore-{''.join(c for c in player.lower() if c.isalnum())}.json"


def save_origin(path: Path, origin: Origin) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(asdict(origin), f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_origin(path: Path) -> Origin | None:
    try:
        return Origin(**json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError):
        path.unlink(missing_ok=True)
        return None


def pending() -> list[Origin]:
    """Players a finished or crashed test has not been cleaned up on yet."""
    found = []
    for path in sorted(config.STATE_ROOT.glob("restore-*.json")):
        try:
            age = time.time() - path.stat().st_mtime
        except FileNotFoundError:  # just handed back by another thread
            continue
        origin = load_origin(path)
        if origin and age > PENDING_MAX_AGE_SEC:
            path.unlink(missing_ok=True)
        elif origin:
            found.append(origin)
    return found


def is_synced(status: dict) -> bool:
    return bool(status.get("sync_master") or status.get("sync_slaves"))


class Transport:
    def __init__(self, lms: Lms) -> None:
        self.lms = lms
        self.prefix = f"tmp://{config.PLAY_DIR}/"
        self.origin: Origin | None = None
        self.playing = False

    def is_clip(self, url: str) -> bool:
        return url.startswith(self.prefix)

    def url_for(self, name: str) -> str:
        return self.prefix + name

    def begin(self, player: str) -> None:
        origin = read_origin(self.lms, player)
        if self.origin and self.is_clip(origin.url):
            return  # an earlier attempt got further than its reply
        if not origin.url or self.is_clip(origin.url):
            raise LmsError("nothing to return to")
        if self.origin:
            origin.repeat = self.origin.repeat  # by now the player may already have our own setting
        save_origin(origin_file(player), origin)
        self.origin = origin

    def play(self, name: str, spacer: str = "") -> None:
        """Jump to a clip. With a spacer the player goes through that file first, so every jump starts from the same place."""
        if spacer:
            self._jump(spacer)
            self._wait_until_heard(self.url_for(spacer))
        self._jump(name)
        self.playing = True

    def _jump(self, name: str) -> None:
        """Insert a file after the current item, move to it, then drop what was inserted before it."""
        player, url = self.origin.player, self.url_for(name)
        st = self._status()
        current = str(st["track"].get("url") or "")
        if is_synced(st) or not as_int(st.get("power"), 1) or (current != self.origin.url and not self.is_clip(current)):
            raise LmsError("player taken over")
        limit = self.lms.queue_limit()
        if limit and as_int(st.get("playlist_tracks")) + 1 > limit:
            raise LmsError("the queue is full")
        self.lms.call(player, "playlist", "insert", url, "ABX")
        index = as_int(st.get("playlist_cur_index")) + 1
        if self.lms.path_at(player, index) != url:
            raise LmsError("clip was not queued")
        self.lms.call(player, "playlist", "repeat", REPEAT_ONE)
        self.lms.call(player, "playlist", "index", index)
        while index > 0 and self.is_clip(self.lms.path_at(player, index - 1)):
            index -= 1
            self.lms.call(player, "playlist", "delete", index)

    def _wait_until_heard(self, spacer_url: str) -> None:
        deadline = time.monotonic() + SPACER_LIMIT_SEC
        while time.monotonic() < deadline:
            st = self._status()
            # Until the player has answered, LMS still reports the time of what played before.
            current = str(st["track"].get("url") or "")
            if is_synced(st) or not self.is_clip(current):
                raise LmsError("player taken over")
            if (current == spacer_url and st["mode"] == "play" and not st.get("waitingToPlay")
                    and as_float(st.get("time")) >= SPACER_HEARD_SEC):
                return
            time.sleep(0.1)
        raise LmsError("player did not start the silent transition")

    def on_clip(self) -> bool:
        """Whether the player is still only ours; a different track or a sync group means someone is using it."""
        st = self._status()
        return self.is_clip(str(st["track"].get("url") or "")) and not is_synced(st)

    def _status(self) -> dict:
        st = self.lms.status(self.origin.player)
        if "mode" not in st:
            raise LmsError("player is not available")
        return st

    def restore(self, resume: bool) -> None:
        """Return to the original track if the player is still on a clip, and remove every trace from the queue."""
        origin = self.origin
        if origin is None:
            return
        player = origin.player
        st = self._status()
        if is_synced(st):
            raise LmsError("restore deferred until the player leaves its sync group")
        switched_off = not as_int(st.get("power"), 1)
        if self.is_clip(str(st["track"].get("url") or "")):
            self._leave_clip(st, resume and origin.mode == "play" and not switched_off)
        self._drop_clips()
        # Only undo our own setting; a repeat mode picked during the test stays.
        if origin.repeat != REPEAT_ONE and as_int(st.get("playlist repeat")) == REPEAT_ONE:
            self.lms.call(player, "playlist", "repeat", origin.repeat)
        if switched_off:  # LMS switches a player on whenever its position in the queue changes
            self.lms.call(player, "power", 0)
        origin_file(player).unlink(missing_ok=True)
        self.origin, self.playing = None, False

    def _leave_clip(self, st: dict, resume: bool) -> None:
        origin, player = self.origin, self.origin.player
        before = as_int(st.get("playlist_cur_index")) - 1
        target = self._locate(origin.url, before)
        if target is None:
            resume = False
            target = before if before >= 0 else None
        if resume:
            self.lms.call(player, "playlist", "index", target, 0, 0, {"timeOffset": round(origin.position, 2)})
            return
        self.lms.call(player, "stop")
        if target is not None:
            self.lms.call(player, "playlist", "index", target, 0, 1)

    def _locate(self, url: str, guess: int) -> int | None:
        """Exact position of an entry, trying the likely place first; the queue may have been shuffled or edited."""
        player = self.origin.player
        if guess >= 0 and self.lms.path_at(player, guess) == url:
            return guess
        listed = self.lms.queue(player)
        if url not in listed:
            return None
        first = listed.index(url)
        unlisted = max(0, as_int(self._status().get("playlist_tracks")) - len(listed))
        return next((i for i in range(first, first + unlisted + 1) if self.lms.path_at(player, i) == url), None)

    def _drop_clips(self) -> None:
        """Delete by position: LMS saves the queue to disk after that, but not after "deleteitem"."""
        player = self.origin.player
        for url in [u for u in self.lms.queue(player) if self.is_clip(u)]:
            index = self._locate(url, -1)
            if index is not None:
                self.lms.call(player, "playlist", "delete", index)


def recover(lms: Lms) -> bool:
    """Clean up after tests that never ended properly. Players stay stopped: nobody is waiting for sound."""
    waiting = pending()
    if not waiting:
        return True
    try:
        online = {str(p["playerid"]).lower() for p in lms.players() if as_int(p.get("connected"))}
    except LmsError:
        return False
    done = True
    for origin in waiting:
        if origin.player.lower() not in online:
            done = False
            continue
        transport = Transport(lms)
        transport.origin = origin
        try:
            transport.restore(resume=False)
        except LmsError:
            done = False
    return done
