"""What the LMS plug-in tells the panel about its server: address, sign-in, language, music folders and scans."""

import base64
import json
from pathlib import Path

from . import constants

_SEEN: tuple[tuple[int, int, int], dict] | None = None


def _read() -> dict:
    """The current file, parsed again only after the plug-in has replaced it. Without one, all defaults apply."""
    global _SEEN
    try:
        st = constants.LMS_STATE_FILE.stat()
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        if _SEEN is None or _SEEN[0] != stamp:
            data = json.loads(constants.LMS_STATE_FILE.read_text(encoding="utf-8"))
            _SEEN = (stamp, data if isinstance(data, dict) else {})
        return _SEEN[1]
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return _SEEN[1] if _SEEN is not None else {}


def language() -> str:
    """The language of the panel: Chinese only for a server set to Simplified Chinese."""
    return "zh_CN" if _read().get("language") == "ZH_CN" else "en"


def rpc_url() -> str:
    url, port, addr = constants.LMS_URL, _read().get("http_port"), _read().get("http_addr")
    if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536:
        url = url.replace(":9000/", f":{port}/")
    if isinstance(addr, str) and addr:  # LMS listens on this address only
        url = url.replace("127.0.0.1", addr)
    return url


def rpc_headers() -> dict[str, str]:
    """LMS lets its own scanner sign in with the stored form of the password; the panel does the same."""
    user, secret = _read().get("username"), _read().get("password")
    if not (isinstance(user, str) and isinstance(secret, str) and secret):
        return {}
    token = base64.b64encode(f"{user}:{secret}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}", "X-Scanner": "1"}


def library_scanned() -> object:
    """When LMS last finished a scan of its library. None before that, and from an older plug-in."""
    return _read().get("library_scanned")


def music_roots() -> list[Path]:
    """The folders that LMS scans for music; none when it has none. Without word from LMS, the usual one."""
    dirs = _read().get("music_dirs")
    if not isinstance(dirs, list):
        return [constants.MUSIC_ROOT]
    return [Path(d) for d in dirs if isinstance(d, str) and d.startswith("/")]
