"""Texts of the panel. The source is English; other languages come from locale/<language>.json."""

from contextvars import ContextVar
import functools
import html
import json
from pathlib import Path
import re

_LOCALE_DIR = Path(__file__).resolve().parent / "locale"
_LANG: ContextVar[str] = ContextVar("panel_language", default="en")
_SLOT = re.compile(r"\{\{(.+?)\}\}")


@functools.lru_cache(maxsize=None)
def table(lang: str) -> dict[str, str]:
    path = _LOCALE_DIR / f"{lang}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def use(lang: str) -> None:
    """Sets the language for the rest of this request, and for what it starts."""
    _LANG.set(lang)


def current() -> str:
    return _LANG.get()


def tr(text: str, **values) -> str:
    out = table(_LANG.get()).get(text, text)
    return out.format(**values) if values else out


def told(exc) -> str:
    """What the rules of the effects refuse, in the language of the page."""
    return tr(exc.text, **{key: int(v) if isinstance(v, float) and v.is_integer() else v for key, v in exc.values.items()})


def N_(text: str) -> str:
    """Only marks a text for translation; tr looks it up where it is used."""
    return text


@functools.lru_cache(maxsize=1)
def _sources() -> dict[str, str]:
    return {shown: text for path in _LOCALE_DIR.glob("*.json") for text, shown in table(path.stem).items()}


@functools.lru_cache(maxsize=2)
def _built_in(what: str) -> frozenset[str]:
    """The names of the built-in presets, or every text in the built-in effects."""
    from . import constants, presets

    if what == "preset":
        return frozenset(p["name"] for p in presets.DEFAULT_CONFIG["presets"].values())
    found, rest = set(), [constants.DEFAULT_EFFECTS_CATALOG]
    while rest:
        part = rest.pop()
        if isinstance(part, str):
            found.add(part)
        elif isinstance(part, (dict, list, tuple)):
            rest += part.values() if isinstance(part, dict) else part
    return frozenset(found)


def shipped(text: str, what: str = "effect") -> str:
    """The shown form of the name of a preset, or of a text of an effect. Files keep the built-in ones in the language they were
    written in; what the user has named stays as it is."""
    source = _sources().get(text, text)
    return tr(source) if source in _built_in(what) else text


def fill(page: str) -> str:
    """Replaces every {{text}} of a page."""
    return _SLOT.sub(lambda m: html.escape(tr(m.group(1)), quote=True), page)
