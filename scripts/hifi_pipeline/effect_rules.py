"""The rules of the effects, out of effect_rules.json: which settings there are, when an effect does nothing, and what does not go
together. The console uses this module as well; EffectRules.pm of the plug-in and effect_rules.js of the page read the same file."""

from collections.abc import Callable
import json
import math
import operator
import os
import re

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "effect_rules.json"), encoding="utf-8") as _f:
    RULES = json.load(_f)
EFFECTS: dict[str, dict] = RULES["effects"]
ENGINES = {fid: effect["engine"] for fid, effect in EFFECTS.items()}
_NAMES = {kind: re.compile(pattern) for kind, pattern in RULES["names"].items()}
_COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "~": lambda a, b: abs(a - b) <= 1e-6}


class RuleError(ValueError):
    """What is wrong, as a text that the console can translate, and what goes into it."""

    def __init__(self, text: str, **values):
        super().__init__(text.format(**values))
        self.text, self.values = text, values


def is_name(kind: str, value: object) -> bool:
    return isinstance(value, str) and _NAMES[kind].fullmatch(value) is not None


def holds(sentence: str, p: dict) -> bool:
    """A condition such as "mix <= 1e-9 and mode = nos,os or box != none"; "and" binds closer. A list counts with its largest magnitude."""
    return any(all(_test(p, *test.split()) for test in part.split(" and ")) for part in sentence.split(" or "))


def _test(p: dict, left: str, op: str, right: str, *more: str) -> bool:
    v = p[left]
    if isinstance(v, list):
        v = max(map(abs, v))
    if op in ("=", "!="):
        if isinstance(v, bool):
            v = str(v).lower()
        return (op == "=") == any(w == v if isinstance(v, str) else float(w) == v for w in right.split(","))
    limit = p[right] if right in p else float(right)
    for sign, term in zip(more[::2], more[1::2]):
        limit += -float(term) if sign == "-" else float(term)
    return _COMPARE[op](v, limit)


def _number(v: object, field: str, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise RuleError("{field} must be a number", field=field)
    try:
        x = float(v)
    except OverflowError:
        x = math.inf
    if not lo <= x <= hi:  # nor when it is not a number
        raise RuleError("{field} is out of the valid range [{low}, {high}]", field=field, low=float(lo), high=float(hi))
    return x


def value(d: dict, v: object, field: str) -> object:
    """The value of a setting, if its definition allows it."""
    if "count" in d:
        if not isinstance(v, list) or len(v) != d["count"]:
            raise RuleError("{field} must contain {count} numbers", field=field, count=d["count"])
        return [_number(x, f"{field}[{i}]", *d["range"]) for i, x in enumerate(v)]
    if "range" in d:
        return _number(v, field, *d["range"])
    if "whole" in d:
        if type(v) is not int:
            raise RuleError("{field} must be an integer", field=field)
        return int(_number(v, field, *d["whole"]))
    if "one_of" in d or "or_name" in d:
        if not (any(type(v) is type(c) and v == c for c in d.get("one_of", ())) or ("or_name" in d and is_name(d["or_name"], v))):
            raise RuleError("{field} is invalid: {value}", field=field, value=repr(v))
    elif not isinstance(v, bool):
        raise RuleError("{field} must be a boolean", field=field)
    return v


def read(fid: str, st: object, where: str = "") -> dict:
    """Every setting of an effect, with the usual value where there is none. Raises RuleError when one is not allowed."""
    where = where or fid
    if not isinstance(st, dict):
        raise RuleError("{field} must be an object", field=where)
    if not isinstance(st.get("enabled", False), bool):
        raise RuleError("{field} must be a boolean", field=f"{where}.enabled")
    if fid not in EFFECTS:  # the user's own
        return {}
    settings = EFFECTS[fid]["settings"]
    if unknown := [k for k in st if k != "enabled" and k not in settings]:
        raise RuleError("{field} contains unknown settings: {names}", field=where, names=", ".join(map(str, unknown)))
    p = {key: value(d, st.get(key, d["default"]), f"{where}.{key}") for key, d in settings.items()}
    for key, d in settings.items():
        if p[key] in d.get("only", ()) and not holds(d["only"][p[key]], p):
            raise RuleError("{field} is invalid: {value}", field=f"{where}.{key}", value=repr(p[key]))
        if p[key] == "" and "needed" in d and st.get("enabled") and holds(d["needed"], p):
            raise RuleError("{field} is required here", field=f"{where}.{key}")
    return p


def idle(fid: str, p: dict) -> bool:
    """Whether an effect does nothing with these settings."""
    return "idle" in EFFECTS.get(fid, {}) and holds(EFFECTS[fid]["idle"], p)


def half_db(x: float) -> float:
    """To steps of 0.5 dB, halves away from zero, as std::round in the engine."""
    whole, rest = divmod(abs(x) * 2.0, 1.0)
    return math.copysign((whole + (rest >= 0.5)) * 0.5, x) or 0.0


def heard(fid: str, st: dict) -> dict:
    """The settings as they count: what cannot be heard has its usual value, so that changing it is no other sound."""
    p = read(fid, st)
    if fid == "quartet_eq":
        p["gains"] = [half_db(x) for x in p["gains"]]
    elif fid == "pultec_eqp1a":
        p.update({k: 0.0 for k in ("lf_boost", "lf_atten", "hf_boost", "hf_atten") if p[k] <= 5e-6})
    elif fid == "otl_hd820":  # no headphone comes near ten times its rated impedance, and it would ring for many seconds
        p["peak_ohms"] = min(max(p["peak_ohms"], p["load_ohms"]), 10.0 * p["load_ohms"])
    elif fid == "brir":
        p["angle_deg"] = math.floor(p["angle_deg"] * 100 + 0.5) / 100  # as the engine does
    return {key: p[key] if "when" not in d or holds(d["when"], p) else value(d, d["default"], key) for key, d in EFFECTS[fid]["settings"].items()}


def conflicts(effects: dict[str, dict], stages: list[str], at: str):
    """The combinations that are refused, as (rule, the effects on each side): at "save" by the console, at "play" by the pipeline.
    `stages`: the programs ahead of the engine, which the catalogue names."""
    groups = {**RULES["groups"], "stages": stages}

    def on(fid: str) -> bool:
        return (effects.get(fid) or {}).get("enabled") is True

    for rule in RULES["conflicts"]:
        if rule.get("at", at) != at:
            continue
        counts: Callable[[str], bool] = on if rule.get("at") == "save" else lambda fid: on(fid) and not idle(fid, read(fid, effects[fid]))
        sides = [[fid for name in side for fid in groups.get(name, [name]) if counts(fid)] for side in rule["sides"]]
        used = [side for side in sides if side]
        if "needs" in rule:
            hit = bool(used) and not on(rule["needs"])
        else:
            hit = len(used) > 1 and ("if" not in rule or holds(rule["if"], {f"{fid}.{k}": v for side in used for fid in side for k, v in read(fid, effects[fid]).items()}))
        if hit:
            yield rule, used
