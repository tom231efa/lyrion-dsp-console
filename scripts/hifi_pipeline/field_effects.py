"""Sound-field effects: parameter schema, no-op rules, conflicts and hyper-sinc options.

The panel (web/dsp_app/field_effects.py) and the LMS plugin (FieldEffects.pm) keep the same table;
tests/test_effect_schema.py compares the three.
"""

from .validators import check_allowed_keys, fmt_exact_float, strict_enum, strict_float, strict_int_choice

XO_ORDERS = (0, 2, 4, 8)

# engine -> (effect id, {key: (default, low, high) for numbers, (default, (choices...)) for enumerations})
FIELD_EFFECTS: dict[str, tuple[str, dict[str, tuple]]] = {
    "builtin_xtc": ("speaker_xtc", {
        "mode": ("regularized", ("regularized", "race")),
        "span_deg": (30.0, 10.0, 70.0),
        "strength": (0.6, 0.0, 1.0),
    }),
    "builtin_stereo_field": ("stereo_field", {
        "width_db": (4.0, 0.0, 8.0),
        "centre": (0.0, 0.0, 1.0),
    }),
    "builtin_speaker_phase": ("speaker_phase", {
        "xo1_hz": (2500.0, 40.0, 12000.0),
        "xo1_order": (4, XO_ORDERS),
        "xo2_hz": (300.0, 40.0, 12000.0),
        "xo2_order": (0, XO_ORDERS),
        "box": ("none", ("none", "sealed", "vented")),
        "box_hz": (45.0, 20.0, 200.0),
        "box_q": (0.707, 0.3, 2.0),
    }),
    "builtin_headphone_target": ("headphone_target", {
        "model": ("hd820", ("hd820", "hd800s", "ie900")),
        "target": ("auto", ("auto", "harman", "diffuse", "chamber")),
        "strength": (1.0, 0.0, 1.0),
        "bass_db": (0.0, 0.0, 6.0),
    }),
}


def read_field_params(eng: str, st: dict) -> dict:
    """Return every parameter with defaults filled in; raise ValueError on anything malformed."""
    fid, schema = FIELD_EFFECTS[eng]
    check_allowed_keys(st, {"enabled", *schema}, fid)
    out: dict = {}
    for key, spec in schema.items():
        if len(spec) == 3:
            out[key] = strict_float(st, key, *spec, fid)
        elif isinstance(spec[0], int):
            out[key] = strict_int_choice(st, key, spec[0], spec[1], fid)
        else:
            out[key] = strict_enum(st, key, spec[0], spec[1], fid)
    if out.get("target") == "chamber" and out["model"] != "hd820":
        raise ValueError("headphone_target chamber exists for hd820 only")
    return out


def is_field_noop(eng: str, p: dict) -> bool:
    if eng == "builtin_xtc":
        return p["strength"] <= 0.0
    if eng == "builtin_stereo_field":
        return p["width_db"] <= 0.0 and p["centre"] <= 0.0
    if eng == "builtin_speaker_phase":
        return p["xo1_order"] == 0 and p["xo2_order"] == 0 and p["box"] == "none"
    return p["strength"] <= 0.0 and p["bass_db"] <= 0.0


def check_field_conflicts(active: dict[str, dict], *, headphone_fx: bool, speaker_fx: bool) -> None:
    """`active` holds the effective sound-field effects; the flags describe the effects around them."""
    speaker = [FIELD_EFFECTS[e][0] for e in ("builtin_xtc", "builtin_stereo_field", "builtin_speaker_phase") if e in active]
    if "builtin_xtc" in active and "builtin_stereo_field" in active:
        raise ValueError("speaker_xtc cannot be combined with stereo_field")
    target = active.get("builtin_headphone_target")
    if speaker and (headphone_fx or target):
        raise ValueError(f"{', '.join(speaker)} cannot be combined with headphone effects")
    if target and speaker_fx:
        raise ValueError("headphone_target cannot be combined with speaker room_fir or linkwitz_transform")


def take_chamber(active: dict[str, dict]) -> float:
    """Percentage of the HD 820 chamber correction, which the engine applies next to the output impedance; what is left of
    the headphone target stays in `active`."""
    target = active.get("builtin_headphone_target")
    if not target or target["target"] != "chamber":
        return 0.0
    pct = round(100.0 * target["strength"], 9)
    target["strength"] = 0.0
    if target["bass_db"] <= 0.0:
        del active["builtin_headphone_target"]
    return pct


def field_cli(active: dict[str, dict], *, measured_room: bool) -> list[str]:
    """hyper-sinc options for the active effects. `measured_room`: an imported BRIR is in use."""
    num = fmt_exact_float
    out: list[str] = []
    if p := active.get("builtin_xtc"):
        out += ["--xtc", f"{p['mode']},{num(p['span_deg'])},{num(p['strength'])}"]
    if p := active.get("builtin_stereo_field"):
        out += ["--stereo-field", f"{num(p['width_db'])},{num(p['centre'])}"]
    if p := active.get("builtin_speaker_phase"):
        xo = [f"{num(p[f'xo{i}_hz'])}:{p[f'xo{i}_order']}" for i in (1, 2) if p[f"xo{i}_order"]]
        if xo:
            out += ["--xo-phase", ",".join(xo)]
        if p["box"] != "none":
            q = p["box_q"] if p["box"] == "sealed" else FIELD_EFFECTS["builtin_speaker_phase"][1]["box_q"][0]  # else unused
            out += ["--box-phase", f"{p['box']},{num(p['box_hz'])},{num(q)}"]
    if p := active.get("builtin_headphone_target"):
        # A measured room brings its own bass rise and treble fall, which is what the Harman curve imitates, so
        # "auto" aims at diffuse field there. The synthetic rooms are tonally neutral and still need that curve.
        target = p["target"] if p["target"] != "auto" else ("diffuse" if measured_room else "harman")
        preset = f"{p['model']}_{target}" if p["strength"] > 0.0 else "none"
        out += ["--headphone-eq", f"{preset},{num(p['strength'])},{num(p['bass_db'])}"]
    return out
