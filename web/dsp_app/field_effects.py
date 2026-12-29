"""Sound-field effects (crosstalk cancellation, stereo field, speaker phase, headphone target): schema and rules.

The pipeline (scripts/hifi_pipeline/field_effects.py) and the LMS plugin (FieldEffects.pm) keep the same table;
tests/test_effect_schema.py compares the three.
"""

import math

from .effect_defaults import EFFECT_DEFAULTS
from .i18n import tr

XO_ORDERS = (0, 2, 4, 8)

# effect id -> {key: (low, high) for numbers, tuple of choices for enumerations}
FIELD_RANGES: dict[str, dict[str, tuple]] = {
    "speaker_xtc": {"mode": ("regularized", "race"), "span_deg": (10.0, 70.0), "strength": (0.0, 1.0)},
    "stereo_field": {"width_db": (0.0, 8.0), "centre": (0.0, 1.0)},
    "speaker_phase": {
        "xo1_hz": (40.0, 12000.0), "xo1_order": XO_ORDERS,
        "xo2_hz": (40.0, 12000.0), "xo2_order": XO_ORDERS,
        "box": ("none", "sealed", "vented"), "box_hz": (20.0, 200.0), "box_q": (0.3, 2.0),
    },
    "headphone_target": {
        "model": ("hd820", "hd800s", "ie900"), "target": ("auto", "harman", "diffuse", "chamber"),
        "strength": (0.0, 1.0), "bass_db": (0.0, 6.0),
    },
}
SPEAKER_FIELD_FX = ("speaker_xtc", "stereo_field", "speaker_phase")


def _is_number(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def clean_field_params(fid: str, st: dict, prefix: str) -> dict:
    """Return the validated parameters with defaults filled in; raise ValueError with a readable reason."""
    out: dict = {}
    for key, allowed in FIELD_RANGES[fid].items():
        val, default, name = st.get(key, EFFECT_DEFAULTS[fid][key]), EFFECT_DEFAULTS[fid][key], f"{prefix}.{key}"
        if isinstance(default, float):
            if not _is_number(val):
                raise ValueError(tr("{field} must be a number", field=name))
            try:
                val = float(val)
            except OverflowError:
                raise ValueError(tr("{field} is invalid or out of numeric range", field=name))
            if not math.isfinite(val) or not allowed[0] <= val <= allowed[1]:
                raise ValueError(tr("{field} is out of the valid range [{low}, {high}]", field=name, low=allowed[0], high=allowed[1]))
        elif type(val) is not type(default) or val not in allowed:
            raise ValueError(tr("{field} must be one of: {allowed}", field=name, allowed=", ".join(map(str, allowed))))
        out[key] = val
    if out.get("target") == "chamber" and out["model"] != "hd820":
        raise ValueError(tr("“Dip correction only” in {field} is not supported for the selected headphone model", field=f"{prefix}.target"))
    return out


def drop_inactive_params(fid: str, st: dict) -> None:
    """Remove parameters that cannot change the sound, so editing them does not restart playback."""
    unused: list[str] = []
    if fid == "speaker_phase":
        unused += [f"xo{n}_hz" for n in (1, 2) if st.get(f"xo{n}_order") == 0]
        unused += {"none": ["box_hz", "box_q"], "vented": ["box_q"]}.get(st.get("box"), [])
    elif fid == "headphone_target" and st.get("strength") == 0:
        unused += ["model", "target"]
    for key in unused:
        st.pop(key, None)


def is_noop_field(fid: str, st: dict) -> bool:
    """True when the effect is off or its (valid) parameters do nothing; malformed parameters are never a no-op."""
    if not set(st) <= {"enabled", *FIELD_RANGES[fid]} or not isinstance(st.get("enabled", False), bool):
        return False
    try:
        p = clean_field_params(fid, st, fid)
    except ValueError:
        return False
    if st.get("enabled") is not True:
        return True
    if fid == "speaker_xtc":
        return p["strength"] <= 0.0
    if fid == "stereo_field":
        return p["width_db"] <= 0.0 and p["centre"] <= 0.0
    if fid == "speaker_phase":
        return p["xo1_order"] == 0 and p["xo2_order"] == 0 and p["box"] == "none"
    return p["strength"] <= 0.0 and p["bass_db"] <= 0.0
