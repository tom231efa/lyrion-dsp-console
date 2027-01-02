"""Target curves of headphones: text files as AutoEq writes them (ParametricEQ.txt), see docs/headphones.md. One that comes or
changes counts from the next track on. One that cannot be used is as good as not there; the log of the console says why."""

from collections import namedtuple
import os
import re

from . import constants

SHIPPED_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "headphones")
OWN_DIR = constants.DATA_DIR + "/filters/headphones"
TARGETS = ("harman", "diffuse")
MAX_BYTES, MAX_BANDS, MAX_RINGING = 16384, 32, 2.0  # seconds to -100 dB
# With a decimal comma as well, as Equalizer APO has it, but not "20,000 Hz", nor "10.000 Hz" beside a decimal comma.
_BAND = r"Filter(?: *\d+)?: +ON +(PK|LSC?|HSC?) +Fc +(?!\d+\.\d{3} *Hz.*\d,\d)([\d.]+(?:,\d\d?)?) *Hz +Gain +([-+]?[\d.,]+) *dB(?: +Q +([\d.,]+))?"
_TOLD = r"\s*(#.*|Preamp:.*|Filter(?: *\d+)?: +OFF\b.*|(name|short|group|order)(\.[a-z]{1,8})?\s.*)?"


# Made this way, and with patterns that wait for their first use, as every track waits for this module.
class Band(namedtuple("Band", "kind hz db q")):  # L: low shelf, P: peak, H: high shelf
    __slots__ = ()

    def rings(self) -> float:
        """Seconds until the section has died away by 100 dB, at the strength where that takes longest: below 1 a cut rings as
        long as a boost. The engine makes its filter as long as it needs (decay() in field_fir.hpp)."""
        return 1.84 * 10.0 ** (abs(self.db) / (40.0 if self.kind == "P" else 80.0)) * max(2.0 * self.q, 1.0 / self.q) / self.hz


Curve = namedtuple("Curve", "path own bands")  # own: not one of the shipped


def bands_of(path: str) -> list[Band]:
    """The sections in the order of the file. Raises ValueError or OSError with what is wrong."""
    if not os.path.isfile(path):  # a link to a device could be read for ever
        raise ValueError("it is not a file")
    if os.path.getsize(path) > MAX_BYTES:
        raise ValueError("it is too large")
    bands = []
    with open(path, encoding="utf-8-sig") as f:
        for at, line in enumerate(f.read().splitlines(), 1):
            if re.fullmatch(_TOLD, line):
                continue
            found = re.fullmatch(_BAND, line.strip())
            if not found:
                raise ValueError(f"line {at} is not a filter")
            kind, *numbers = found.groups("0.7")
            band = Band(kind[0], *(float(number.replace(",", ".")) for number in numbers))
            if not (10 <= band.hz <= 22050 and -24 <= band.db <= 24 and 0.01 <= band.q <= 10):
                raise ValueError(f"line {at} is out of range (10 to 22050 Hz, -24 to 24 dB, Q 0.01 to 10)")
            if band.rings() > MAX_RINGING:
                raise ValueError(f"the filter in line {at} rings for too long")
            bands.append(band)
    if not 0 < len(bands) <= MAX_BANDS:
        raise ValueError(f"it needs 1 to {MAX_BANDS} filters")
    return bands


def named(file: str) -> tuple[str, str]:
    """Model and target out of the name of a file: "hd820_harman.txt", or "Sennheiser HD 650 ParametricEQ.txt" without a target."""
    name = re.sub(r"[^a-z0-9_]+", "-", re.sub(r"[ _-]*(parametriceq)?\.txt$", "", file.lower())).strip("-_")
    model, _, target = name.rpartition("_")
    return (model[:64], target) if model and target in TARGETS else (name[:64], "")


def curves(only: str = "", left_out: list[str] | None = None) -> dict[str, dict[str, Curve]]:
    """{model: {target: curve}}, of one model or of all. The user's own goes before a shipped one of the same name; a file
    without a target stands under "". `left_out` gets a line for each file that is not used."""
    found: dict[str, dict[str, Curve]] = {}
    for folder, own in ((SHIPPED_DIR, False), (OWN_DIR, True)):
        try:
            files = [file for file in sorted(os.listdir(folder)) if file.lower().endswith(".txt")]
        except FileNotFoundError:
            continue
        except OSError as exc:
            if left_out is not None:
                left_out.append(f"{folder}: {exc.strerror}")
            continue
        for file in files:
            model, target = named(file)
            if only and model != only:
                continue
            path = os.path.join(folder, file)
            try:
                if not model:
                    raise ValueError("its name has no letters or digits")
                curve, before = Curve(path, own, bands_of(path)), found.setdefault(model, {}).get(target)
                if before and before.own and left_out is not None:
                    left_out.append(f"{before.path}: {file} stands for the same headphone and is used instead")
                if own and not target:  # it is for every target, and the shipped ones would go before it
                    found[model] = {t: c for t, c in found[model].items() if c.own}
                found[model][target] = curve
            except (OSError, ValueError) as exc:
                if left_out is not None:
                    left_out.append(f"{path}: {exc}")
    return found


def chosen(targets: dict[str, Curve], target: str, measured_room: bool) -> Curve | None:
    """What plays for a target. "auto" aims at diffuse field behind a measured room, which brings its own bass rise and treble
    fall, and at the Harman curve otherwise; a file without a target stands for every one."""
    wanted = [target, ""]
    if target == "auto":
        wanted = ["diffuse", "", "harman"] if measured_room else ["harman", "", "diffuse"]
    return next((targets[t] for t in wanted if t in targets), None)
