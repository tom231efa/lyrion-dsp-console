"""Texts of the page and of its messages. The source is English; locale/zh_CN.json holds the Chinese."""

import functools
import html
import json
from pathlib import Path
import re
import threading
import time

from . import config
from .lms import Lms, LmsError

LOCALE = Path(__file__).parent / "locale"
HTML_LANG = {"en": "en", "zh_CN": "zh-CN"}
_SLOT = re.compile(r"\{\{(.+?)\}\}")

# Names of the presets that come with the DSP console. The profiles file keeps them in the language they were written in.
PRESETS = frozenset({
    "DAVE · 164k reference",
    "Meridian · Apodizing (no pre-ringing)",
    "HD 820 · flagship 300B warm",
    "HD 820 · Pultec + Neve mastering",
    "Linn LP12 · clean vinyl",
    "Garrard 301 · SPU classic vinyl",
    "Shellac record · 1910 horn gramophone",
    "TDA1541A · NOS classic tone",
    "HD 820 · monitor soundstage BRIR",
    "Clean upsampling · 768k",
    "Bit-perfect",
    "Warm headphones",
})


@functools.lru_cache(maxsize=None)
def table(lang: str) -> dict[str, str]:
    path = LOCALE / f"{lang}.json"
    return json.loads(path.read_text(encoding="utf-8")) if lang in HTML_LANG and path.is_file() else {}


class Text:
    """A text for the user. It is kept as it is, and put into a language only when it is sent."""

    def __init__(self, source: str, **values) -> None:
        self.source, self.values = source, values

    def show(self, lang: str) -> str:
        out = table(lang).get(self.source, self.source)
        return out.format(**self.values) if self.values else out


@functools.lru_cache(maxsize=1)
def _stored_names() -> dict[str, str]:
    return {table(lang).get(name, name): name for lang in HTML_LANG for name in PRESETS}


def preset_name(name: str) -> Text | str:
    """A built-in name, whichever language it is stored in, follows the page. What the user typed stays as it is."""
    source = _stored_names().get(name)
    return Text(source) if source else name


def page(source: str, lang: str) -> str:
    """Fills the page before it is sent, with the table its script looks things up in."""
    texts = table(lang)
    out = _SLOT.sub(lambda m: html.escape(texts.get(m[1], m[1])), source)
    # Inside a script element only "<" could end the data early.
    out = out.replace("@TEXTS@", json.dumps(texts, ensure_ascii=False).replace("<", "\\u003c"))
    out = out.replace("@CONSOLE@", config.CONSOLE).replace("@PORT@", str(config.CONSOLE_PORT))
    return out.replace("@LANG@", HTML_LANG.get(lang, "en"))


class Language:
    """The language LMS is set to. The last answer is kept for a while, and beyond that when LMS does not reply."""

    def __init__(self, lms: Lms) -> None:
        self.lms = lms
        self._lock = threading.Lock()
        self._last, self._until = "", 0.0

    def now(self, fresh: bool = False) -> str:
        """"zh_CN" or "en"; empty, which shows as English, until LMS has answered once."""
        with self._lock:
            if fresh or time.monotonic() >= self._until:
                try:
                    self._last = "zh_CN" if self.lms.language() == "ZH_CN" else "en"
                except LmsError:
                    pass
                self._until = time.monotonic() + config.LMS_KEEP_SEC
            return self._last
