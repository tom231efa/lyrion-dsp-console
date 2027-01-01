"""Filter styles that are data: one text file each, see docs/filter-styles.md. The engine makes the filter out of it. What is
known here is where the files are and what they are called. A file that comes or changes counts from the next track on."""

import os
import re

from . import constants

PREFIX = "style:"
SHIPPED_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "filter-styles")
OWN_DIR = constants.DATA_DIR + "/filters/styles"
MAX_BYTES = 262144  # as the engine takes
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def is_style(window: object) -> bool:
    """Whether a setting names such a file, there or not."""
    return isinstance(window, str) and window.startswith(PREFIX) and _ID.fullmatch(window[len(PREFIX):]) is not None


def _readable(path: str) -> bool:
    try:
        return os.path.isfile(path) and os.access(path, os.R_OK) and os.path.getsize(path) <= MAX_BYTES
    except OSError:  # it went away between two looks
        return False


def file_of(window: str) -> str:
    """Its file, or nothing. One of the user's own goes before a shipped one of the same name."""
    if is_style(window):
        for folder in (OWN_DIR, SHIPPED_DIR):
            path = os.path.join(folder, window[len(PREFIX):] + ".txt")
            if _readable(path):
                return path
    return ""


def left_out() -> list[str]:
    """Files of the user's own that are not offered, whatever is in them."""
    try:
        names = [n for n in sorted(os.listdir(OWN_DIR)) if n.endswith(".txt")]
    except OSError:
        return []
    return [os.path.join(OWN_DIR, n) for n in names if not (is_style(PREFIX + n[:-4]) and _readable(os.path.join(OWN_DIR, n)))]


def about(path: str) -> dict[str, str]:
    """The lines of a file that tell of it: name, group and short, each perhaps with a language such as name.zh, its place in the
    menu, and from which rate on it filters tracks that are not upsampled as well."""
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f.read(MAX_BYTES).splitlines():
                key, text = (line.split(None, 1) + ["", ""])[:2]
                if key.partition(".")[0] in ("name", "group", "short", "order", "at-1x") and key not in out:
                    out[key] = "".join(c for c in " ".join(text.split()) if c.isprintable())[:80]
    except OSError:
        pass
    return out


def names_of(path: str) -> dict[str, str]:
    """What the page calls the filter while the track plays, whatever becomes of the file."""
    return dict([(k, v) for k, v in about(path).items() if k.partition(".")[0] in ("name", "short") and len(k) < 16][:24])


def listed() -> list[tuple[str, str, bool]]:
    """(setting, file, whether it is the user's own), in the order in which they are offered: the user's own last."""
    found: dict[str, tuple[str, bool]] = {}
    for folder, own in ((SHIPPED_DIR, False), (OWN_DIR, True)):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            window, path = PREFIX + name.removesuffix(".txt"), os.path.join(folder, name)
            if name.endswith(".txt") and is_style(window) and _readable(path):
                found[window] = (path, own)

    def place(item: tuple[str, tuple[str, bool]]) -> tuple[bool, int, str]:
        order = about(item[1][0]).get("order", "")
        return item[1][1], int(order) if order.isascii() and order.isdigit() else 1000, item[0]

    return [(window, path, own) for window, (path, own) in sorted(found.items(), key=place)]
