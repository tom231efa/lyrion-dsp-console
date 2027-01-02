"""Menu entries that are data: one text file each, some shipped and some the user's own. What is in them only the engine knows.
Here is where they are and what they are called. A file that comes or changes counts from the next track on."""

import os
import re

from . import constants

MAX_BYTES = 262144  # as the engine takes
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def _readable(path: str) -> bool:
    try:
        return os.path.isfile(path) and os.access(path, os.R_OK) and os.path.getsize(path) <= MAX_BYTES
    except OSError:  # it went away between two looks
        return False


class MenuFiles:
    """The files of one menu. A setting names one by `prefix` and the name of the file; `taken` are names that mean something else."""

    def __init__(self, shipped: str, own: str, prefix: str = "", taken: tuple[str, ...] = ()):
        self.shipped_dir = os.path.join(_ROOT, shipped)
        self.own_dir = f"{constants.DATA_DIR}/filters/{own}"
        self.prefix, self.taken = prefix, taken

    def is_one(self, setting: object) -> bool:
        """Whether a setting names such a file, there or not."""
        return (isinstance(setting, str) and setting.startswith(self.prefix) and setting not in self.taken
                and _ID.fullmatch(setting[len(self.prefix):]) is not None)

    def file_of(self, setting: str) -> str:
        """Its file, or nothing. One of the user's own goes before a shipped one of the same name."""
        if self.is_one(setting):
            for folder in (self.own_dir, self.shipped_dir):
                path = os.path.join(folder, setting[len(self.prefix):] + ".txt")
                if _readable(path):
                    return path
        return ""

    def _files(self, folder: str) -> list[tuple[str, str, bool]]:
        """(setting, file, whether it can be offered) for each text file."""
        try:
            names = [n for n in sorted(os.listdir(folder)) if n.endswith(".txt")]
        except OSError:
            return []
        files = [(self.prefix + n[:-4], os.path.join(folder, n)) for n in names]
        return [(setting, path, self.is_one(setting) and _readable(path)) for setting, path in files]

    def left_out(self) -> list[str]:
        """Files of the user's own that are not offered, whatever is in them."""
        return [path for _, path, good in self._files(self.own_dir) if not good]

    def listed(self) -> list[tuple[str, str, bool]]:
        """(setting, file, whether it is the user's own), in the order in which they are offered: the user's own last."""
        found = {setting: (path, own) for folder, own in ((self.shipped_dir, False), (self.own_dir, True))
                 for setting, path, good in self._files(folder) if good}

        def place(item: tuple[str, tuple[str, bool]]) -> tuple[bool, int, str]:
            order = about(item[1][0]).get("order", "")
            return item[1][1], int(order) if order.isascii() and order.isdigit() else 1000, item[0]

        return [(setting, path, own) for setting, (path, own) in sorted(found.items(), key=place)]


def about(path: str) -> dict[str, str]:
    """The lines of a file that tell of it: name, group and short, each perhaps with a language such as name.zh, its place in the
    menu, and from which rate on a filter works on tracks that are not upsampled as well."""
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f.read(MAX_BYTES).splitlines():
                key, text = (line.split(None, 1) + ["", ""])[:2]
                if key.partition(".")[0] in ("name", "group", "short", "order", "at-1x") and key not in out:
                    out[key] = "".join(c for c in " ".join(text.split()) if c.isprintable())[:80]
    except OSError:
        pass
    return out


def names_of(path: str) -> dict[str, str]:
    """What the page calls it while the track plays, whatever becomes of the file."""
    return dict([(k, v) for k, v in about(path).items() if k.partition(".")[0] in ("name", "short") and len(k) < 16][:24])
