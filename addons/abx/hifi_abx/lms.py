"""Small JSON-RPC client for Lyrion Music Server."""

import http.client
import json
import time

from . import config


class LmsError(Exception):
    """The server is unreachable or refused a command."""


class Lms:
    def __init__(self, host: str = config.LMS_HOST, port: int = config.LMS_PORT, timeout: float = 6.0) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self._folders, self._folders_until = [], 0.0

    def call(self, player: str, *cmd) -> dict:
        body = json.dumps({"id": 1, "method": "slim.request", "params": [player, list(cmd)]}).encode()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request("POST", "/jsonrpc.js", body, {"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read(32 * 1024 * 1024)
            if resp.status != 200:
                raise LmsError(f"HTTP {resp.status}")
            reply = json.loads(raw)
            if reply.get("error") is not None or not isinstance(reply.get("result"), dict):
                raise LmsError("LMS refused the command")
            result = reply["result"]
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as exc:
            raise LmsError(str(exc) or type(exc).__name__) from exc
        finally:
            conn.close()
        return result

    def players(self) -> list[dict]:
        loop = self.call("", "serverstatus", 0, 99).get("players_loop")
        return [p for p in loop if isinstance(p, dict) and p.get("playerid")] if isinstance(loop, list) else []

    def status(self, player: str) -> dict:
        """Transport state plus the current track, whose fields are merged in under "track"."""
        st = self.call(player, "status", "-", 1, "tags:adlouITr")
        loop = st.get("playlist_loop")
        st["track"] = loop[0] if isinstance(loop, list) and loop and isinstance(loop[0], dict) else {}
        return st

    def path_at(self, player: str, index: int) -> str:
        """URL at a queue position. Unlike queue(), this counts positions exactly as the play commands do."""
        return str(self.call(player, "playlist", "path", index, "?").get("_path") or "")

    def queue_limit(self) -> int:
        """Longest queue the server keeps, beyond which it drops the user's own entries; 0 means no limit."""
        return as_int(self.call("", "pref", "maxPlaylistLength", "?").get("_p2"))

    def language(self) -> str:
        """The language LMS is set to, such as "EN" or "ZH_CN"."""
        return str(self.call("", "pref", "language", "?").get("_p2") or "")

    def music_folders(self) -> list[str]:
        """The folders that LMS looks for music in. It is asked for them once in a while."""
        if config.MUSIC_ROOT:
            return [config.MUSIC_ROOT]
        if time.monotonic() >= self._folders_until:
            dirs, ignored = (self.call("", "pref", name, "?").get("_p2") for name in ("mediadirs", "ignoreInAudioScan"))
            ignored = ignored if isinstance(ignored, list) else []
            self._folders = [d for d in dirs if isinstance(d, str) and d.startswith("/") and d not in ignored] if isinstance(dirs, list) else []
            self._folders_until = time.monotonic() + config.LMS_KEEP_SEC
        return self._folders

    def queue(self, player: str) -> list[str]:
        """URLs in the play queue. LMS leaves out tracks missing from its library, so positions may be off."""
        loop = self.call(player, "status", 0, 100000, "tags:u").get("playlist_loop")
        return [str(t.get("url") or "") for t in loop if isinstance(t, dict)] if isinstance(loop, list) else []


def as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def as_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
