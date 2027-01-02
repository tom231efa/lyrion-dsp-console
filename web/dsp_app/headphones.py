"""The target curves of headphones for the page. The log says what is wrong with the files that cannot be used."""

import contextlib
import functools
import os
import re

from hifi_pipeline import headphones
from hifi_pipeline.menu_files import about

from .filter_styles import in_own_words
from .filter_styles_api import log_once


def _versions() -> tuple:
    """Another one as soon as a file comes, goes or changes."""
    found = []
    for folder in (headphones.SHIPPED_DIR, headphones.OWN_DIR):
        with contextlib.suppress(OSError), os.scandir(folder) as files:
            for file in files:
                try:
                    st = file.stat()
                    found.append((file.path, st.st_size, st.st_ctime_ns, st.st_mtime_ns, st.st_ino))
                except OSError:
                    found.append((file.path,))
    return tuple(sorted(found))


@functools.lru_cache(maxsize=1)
def _read(versions: tuple) -> list[tuple[str, dict[str, headphones.Curve], list[tuple[str, dict[str, str]]]]]:
    """Each model with its curves, and with what their files are called and tell of it. The user's own have the first word.
    `versions` only says whether to read them again."""
    left_out: list[str] = []
    found = [(model, curves, [(_called(curve.path, target), about(curve.path)) for target, curve in sorted(curves.items(), key=lambda item: not item[1].own)])
             for model, curves in headphones.curves(left_out=left_out).items()]
    for line in left_out:
        log_once(f"headphone file {line}")
    return found


def _called(path: str, target: str) -> str:
    """The name of a file that tells none: "Sennheiser HD 650 ParametricEQ.txt" is one of the Sennheiser HD 650."""
    name = re.sub(r"[ _-]*(ParametricEQ)?\.txt$", "", os.path.basename(path), flags=re.I)
    if target:
        name = re.sub(rf"_{target}\W*$", "", name, flags=re.I)
    return "".join(c for c in name if c.isprintable()).strip()[:80]


def offered() -> list[dict]:
    """The models in the order of the menu, the user's own last."""
    out = []
    for model, curves, files in _read(_versions()):
        def told(key: str) -> str:
            return next(filter(None, (in_own_words(texts, key) for _, texts in files)), "")

        name, order = told("name") or files[0][0] or model, told("order")
        entry = {
            "id": model, "name": name, "short": told("short") or name, "group": told("group"), "own": all(curve.own for curve in curves.values()),
            "curves": {target: [list(band) for band in curves[target].bands] for target in (*headphones.TARGETS, "") if target in curves},
        }
        out.append((entry["own"], int(order) if order.isascii() and order.isdigit() else 1000, name.casefold(), model, entry))
    return [entry for *_, entry in sorted(out, key=lambda item: item[:4])]
