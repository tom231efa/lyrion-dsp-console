"""Whether a file of equaliser rules has one that is switched on, as the engine reads it: `load_peq_file` in peq_convolver.hpp,
and `parsePeqSpecs` of the page. tests/test_peq_file.py compares the three."""

import math
import os
import re

_TYPES = rb"(?:PK|PEQ|LS|HS|LSC|HSC|LP|HP|NOTCH|NO)"
_NUMBER = rb"[+-]?(?:\d+\.?\d*|\.\d+)"
_CHANNEL = rb"^Channel\s*:([^#\r]*)"
_RULE = rb"(?:Filter\s+\d+:\s+|^Filter\s*:\s*)(ON|OFF)\s+" + _TYPES + rb"\s+Fc\s+([0-9.]+)\s*Hz\s*(?:Gain\s+([-+0-9.]+)\s*dB)?\s*(?:Q\s+([0-9.]+))?"
_THOUSANDS, _COMMA = rb"(?:Fc|^\w{1,5})\s+[-+]?\d+[.,]\d{3}", rb"(\s[-+]?\d+),(\d+)(?![\d.,])"
_SHORT = rb"\s*" + _TYPES + rb"(?=\s)"  # and then three numbers, perhaps with an exponent
_SHORT_NUMBER = rb"\s*(" + _NUMBER + rb"(?:e[+-]?\d*)?)"


def _is_number(text: bytes) -> bool:
    try:
        return math.isfinite(float(text))
    except ValueError:  # an exponent without digits
        return False


def _with_points(line: bytes) -> bytes:
    """Without decimal commas. In "1,000 Hz" the comma may stand for thousands, and the point in "1.000 Hz" beside other commas: such a line stays as it is."""
    return line if b"," not in line or re.search(_THOUSANDS, line, re.I) else re.sub(_COMMA, rb"\1.\2", line)


def _is_short_rule(line: bytes) -> bool:
    found = re.match(_SHORT, line, re.I)
    for _ in range(3):
        line = line[found.end():] if found else b""
        found = re.match(_SHORT_NUMBER, line, re.I)
        if not found or not _is_number(found[1]):
            return False
    return True


def has_rules(path: str) -> bool:
    """Raises OSError when it cannot be read."""
    with open(path, "rb") as f:
        lines = f.read().split(b"\n")
    heard = True  # the rules after "Channel: ..." are for these channels alone, and there are only two
    for at, line in enumerate(lines):
        line = line.lstrip(b" \t\r")
        if not line or line.startswith(b"#"):
            continue
        rule = line[3:].lstrip(b" \t\r") if at == 0 and line.startswith(b"\xef\xbb\xbf") else line  # a mark of editors on Windows
        if channel := re.search(_CHANNEL, rule, re.I):
            heard = any(name in (b"ALL", b"L", b"R", b"1", b"2") for name in channel[1].upper().split())
        elif found := re.search(_RULE, _with_points(rule), re.I):
            numbers = [re.match(_NUMBER, number) for number in found.groups()[1:] if number is not None]
            if heard and found[1].upper() == b"ON" and all(number and _is_number(number[0]) for number in numbers):
                return True
        elif heard and _is_short_rule(_with_points(line)):
            return True
    return False


def why_not(path: str) -> str:
    """Why the equaliser does nothing with this file, or nothing."""
    try:
        if not os.path.isfile(path):
            return "is not there"
        return "" if has_rules(path) else "has no rule that is switched on"
    except OSError:
        return "cannot be read"
