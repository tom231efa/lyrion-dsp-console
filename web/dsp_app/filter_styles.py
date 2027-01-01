"""Filter styles that are files, as the pipeline finds them, and what they are called on the page."""

import re

from hifi_pipeline.filter_styles import about, file_of, is_style, left_out, listed  # noqa: F401

from .i18n import current

_NAME = re.compile(r"(name|short)(\.[a-z]{1,8})?")
_BUILT_IN = {"fluency": "Fluency", "apodizing": "Apodizing", "nos": "NOS"}


def in_own_words(texts: dict[str, str], key: str) -> str:
    return texts.get(f"{key}.{current().partition('_')[0].lower()}") or texts.get(key, "")


def called(window: str, texts: dict[str, str]) -> str:
    """What a style is called where there is little room."""
    return in_own_words(texts, "short") or in_own_words(texts, "name") or window.removeprefix("style:")


def title(window: str) -> str:
    return called(window, about(file_of(window))) if is_style(window) else _BUILT_IN.get(window, window)


def known_names(told: object) -> dict[str, str]:
    """What the pipeline read in the file when the track began, if it is as it should be."""
    if not isinstance(told, dict) or len(told) > 24:
        return {}
    return {k: v for k, v in told.items() if _NAME.fullmatch(k) and isinstance(v, str) and len(v) <= 80 and v.isprintable()}


def with_title(tel: dict | None, route: dict | None) -> dict | None:
    """The telemetry of a track, with the name of its filter where only the file had it."""
    window = (tel or {}).get("window")
    return {**tel, "window_name": called(window, (route or {}).get("filter_names") or {})} if is_style(window) else tel
