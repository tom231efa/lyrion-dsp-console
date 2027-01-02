"""The container that a preset puts out, and what of the settings is heard, which decides whether a change reaches what plays.
What plays began with the files as they were then. So an effect never counts as silent because of what its file holds now:
switching it off and on again has to bring in a file that changed (docs/effects.md)."""

import hashlib
from pathlib import Path

from hifi_pipeline import headphones
from hifi_pipeline.effect_rules import ENGINES, RULES, heard, idle, read
from hifi_pipeline.surround import levels_of, most_of
from hifi_pipeline.validators import safe_int

from . import constants, storage
from .filter_styles import file_of, is_style


def _file_sha256_short(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > 128 * 1024 * 1024:
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                blk = f.read(65536)
                if not blk:
                    break
                h.update(blk)
        return h.hexdigest()[:16]
    except OSError:
        return None


def preset_output_container(p: dict) -> str:
    up = (p.get("effects") or {}).get("wta_upsampler") or {}
    if not up.get("enabled"):
        return "flc"
    mode = up.get("mode", "pcm192")
    if mode == "pcm768":
        return "wav"
    if mode in ("dsd256", "dsd512"):
        return "dsf"
    return "flc"


def _built_in(fid: str) -> bool:
    return ENGINES.get(fid, "").startswith("builtin_")


def _headphone_curve(p: dict, rooms: tuple[bool, ...]) -> dict:
    """The correction. A shipped curve counts by its filters, whichever setting chose it, one of the user's own by model and
    target. `rooms`: whether a measured room is in front of it, or both where that is not known."""
    curves: list = []
    if p["strength"] > 0 and p["target"] == "chamber":
        curves.append("chamber")
    elif p["strength"] > 0:
        found = headphones.curves(p["model"]).get(p["model"], {})
        if not found or any(curve.own for curve in found.values()):
            curves += [p["model"], p["target"]]
        else:
            for room in rooms:
                if (curve := headphones.chosen(found, p["target"], room)) and curve.bands not in curves:
                    curves.append(curve.bands)
    return {"curves": curves, "strength": p["strength"], "bass_db": p["bass_db"]}


def _heard_effects(effects: dict[str, dict], measured_room: bool | None) -> dict[str, dict]:
    """The effects that do something, each with its settings as they count."""
    active = {}
    for fid, st in effects.items():
        if st.get("enabled") is True:
            if not _built_in(fid):  # the catalogue can give it a setting that the rules do not know
                active[fid] = st
            elif not idle(fid, p := read(fid, st)):
                active[fid] = p
    gone = ""
    if up := active.get("wta_upsampler"):
        if "r2r_dac" in active:  # it has its own filter, or none
            up["window"] = "nos"
        if is_style(up["window"]) and not file_of(up["window"]):
            gone, up["window"] = up["window"], "wta"  # which plays without the file
        if up["window"] == "wta" and up["taps"] > 1048576:
            up["window"] = "p20"  # what the automatic choice takes above 1M taps
        if up["window"] == "gauss":
            up["window"] = "gauss150"
    if voicing := active.get("chord_voicing"):  # one curve under two names
        voicing["voicing"] = {"lab-orange": "wta-warm-iir", "lab-red": "hugo2-warm-iir"}.get(voicing["voicing"], voicing["voicing"])
    if (mojo := active.get("mojo2_uhd_dsp")) and mojo["fit"] == 1 and mojo["g20"] == mojo["g125"] == 0:
        mojo["fit"] = 0  # differs in the two low shelves only
    active = {fid: heard(fid, p) if _built_in(fid) else p for fid, p in active.items()}
    if gone:
        active["wta_upsampler"]["gone"] = gone
    own_room = active.get("brir", {}).get("room") == "custom"
    if own_room:
        active["brir"]["wav_sha"] = _file_sha256_short(constants.BRIR_DIR / active["brir"]["wav_file"])
    if "headphone_target" in active:
        rooms = (False,) if not own_room else (False, True) if measured_room is None else (measured_room,)  # some rates bypass even a configured room
        target = active["headphone_target"] = _headphone_curve(active["headphone_target"], rooms)
        if target["strength"] <= 0 and target["bass_db"] <= 0:
            del active["headphone_target"]
    return active


def effective_dsp_signature(
    cfg: dict, mac: str, group_members: list[str] | None = None, *, measured_room: bool | None = None, surround: bool | None = None
) -> dict:
    """Return canonical active-only DSP settings & sync-group effective max_rate for a MAC. `surround`: whether the track has more
    than two channels, or None where that is not known."""
    presets = cfg.get("presets") or {}
    bindings = cfg.get("device_bindings") or {}
    rates = cfg.get("device_max_rates") or {}
    m = (mac or "").strip().lower()
    pid = None
    for bmac, bpid in bindings.items():
        if bmac.strip().lower() == m and bpid in presets:
            pid = bpid
            break
    if pid is None:
        pid = cfg.get("default_preset", "")
    pr = presets.get(pid) or {}
    active_effects = _heard_effects(pr.get("effects") or {}, measured_room)

    members = {m}
    if group_members:
        for gm in group_members:
            g = (gm or "").strip().lower()
            if g:
                members.add(g)

    live_caps = storage.load_player_caps()
    caps_by_mac = {
        cmac.strip().lower(): cinfo
        for cmac, cinfo in live_caps.items()
        if isinstance(cmac, str) and isinstance(cinfo, dict)
    }
    changed = True
    while changed:
        changed = False
        for cm, cinfo in caps_by_mac.items():
            sm = cinfo.get("sync_members")
            if not isinstance(sm, list):
                continue
            sm_low = {str(x).strip().lower() for x in sm if isinstance(x, str) and str(x).strip()}
            if cm not in sm_low:  # switched off: it is told who plays without it
                continue
            if cm in members or (members & sm_low):
                before = len(members)
                members.add(cm)
                members.update(sm_low)
                if len(members) != before:
                    changed = True

    member_rates: list[int] = []
    for rmac, rval in rates.items():
        if rmac.strip().lower() in members and isinstance(rval, int) and not isinstance(rval, bool):
            member_rates.append(rval)
    for cm, cinfo in caps_by_mac.items():
        if cm in members:
            for rk in ("group_max_rate", "max_rate"):
                hw_r = cinfo.get(rk)
                if isinstance(hw_r, int) and not isinstance(hw_r, bool) and hw_r > 0:
                    member_rates.append(hw_r)
            model_key = str(cinfo.get("model") or "").strip().lower()
            if model_key in constants.LEGACY_MODEL_MAX_RATES:
                member_rates.append(constants.LEGACY_MODEL_MAX_RATES[model_key])
    group_max_rate = min(member_rates) if member_rates else None
    takes = min((safe_int(cinfo.get(key), 2, 2, 64) for cm, cinfo in caps_by_mac.items() if cm in members for key in ("channels", "group_channels")), default=2)

    headroom = pr.get("headroom_db", 0.0)
    own = {key: pr.get(key, d["default"]) for key, d in RULES["preset"].items()}
    return {
        "headroom_db": 0.0 if abs(headroom) <= 1e-9 else headroom,
        "headroom_auto": pr.get("headroom_auto") is True and abs(headroom + 4.5) <= 1e-9,
        "dsd_zero_headroom": abs(headroom) <= 1e-6,
        "effects": active_effects,
        "group_max_rate": group_max_rate,
        "surround": [] if surround is False else [own["channels"] == "stereo", most_of(own, takes), *levels_of(own)],
    }
