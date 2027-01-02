"""Filter styles and DSD modulators that are files, as the pipeline finds them, and what they are called on the page."""

import os
import re

from hifi_pipeline import modulators
from hifi_pipeline.effect_rules import is_name
from hifi_pipeline.filter_styles import file_of, is_style
from hifi_pipeline.menu_files import about

from .i18n import current

_NAME = re.compile(r"(name|short)(\.[a-z]{1,8})?")
_BUILT_IN = {"fluency": "Fluency", "apodizing": "Apodizing", "nos": "NOS"}


def in_own_words(texts: dict[str, str], key: str) -> str:
    return texts.get(f"{key}.{current().partition('_')[0].lower()}") or texts.get(key, "")


def called(window: str, texts: dict[str, str]) -> str:
    """What a style or a modulator is called where there is little room."""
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


def modulator(sidecar: dict, tel: dict | None = None) -> dict[str, str]:
    """Which DSD modulator plays a track, and its name. The pipeline tells of the one that it chose, with the names that the file had
    then. The engine, where it is at work there, tells in its telemetry when it had to take its own, which is a shipped one."""
    chosen, names = sidecar.get("dsd_modulator"), known_names(sidecar.get("modulator_names"))
    plays = (tel or {}).get("modulator")
    if is_name("modulator", plays) and (plays != chosen or tel.get("modulator_error")):
        chosen, names = plays, about(os.path.join(modulators.FILES.shipped_dir, f"{plays}.txt"))
    if not is_name("modulator", chosen):
        return {"dsd_modulator": "", "modulator_name": ""}
    return {"dsd_modulator": chosen, "modulator_name": chosen.upper() if chosen in modulators.SOX_DSD else called(chosen, names)}
