"""Configuration loading, client preset resolution, rate caps, and CamillaDSP YAML rewriting."""

import json
import os
import sys
import tempfile

from . import constants
from .constants import PipelineInterrupted, defer_signals
from .validators import safe_float, safe_int


def loads_strict_unique_json(text: str):
    """Parse JSON while strictly rejecting duplicate object keys at any nesting depth."""
    def _pairs_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate JSON object key: {k!r}")
            out[k] = v
        return out

    return json.loads(text, object_pairs_hook=_pairs_hook)


def load_effects_catalog() -> list[dict]:
    """Load effects.json and transparently merge any missing built-in effects (e.g. legacy v4 catalog, M6)."""
    if not os.path.exists(constants.EFFECTS_PATH):
        return constants.FALLBACK_EFFECTS
    try:
        with open(constants.EFFECTS_PATH, "r", encoding="utf-8") as f:
            raw_text = f.read()
    except OSError:
        return constants.FALLBACK_EFFECTS
    data = loads_strict_unique_json(raw_text)
    if not isinstance(data, dict):
        raise ValueError("effects.json top-level must be a JSON object")
    items = data.get("effects")
    if isinstance(items, list):
        canonical_engines = {
            fb["id"]: fb["engine"]
            for fb in constants.FALLBACK_EFFECTS
            if isinstance(fb.get("id"), str) and isinstance(fb.get("engine"), str)
        }
        valid_engines = set(canonical_engines.values()) | {"cmd"}
        seen: set[str] = set()
        for it in items:
            if not isinstance(it, dict):
                raise ValueError("effects.json entry must be a JSON object")
            fid = it.get("id")
            eng = it.get("engine")
            if not isinstance(fid, str) or not fid:
                raise ValueError("effects.json entry missing valid id")
            if not isinstance(eng, str) or eng not in valid_engines:
                raise ValueError(f"effects.json entry {fid!r} has invalid engine: {eng!r}")
            if fid in seen:
                raise ValueError(f"effects.json duplicate effect id: {fid!r}")
            seen.add(fid)
            if eng.startswith("builtin_"):
                if canonical_engines.get(fid) != eng:
                    raise ValueError(f"effects.json built-in engine {eng!r} cannot be bound to alias id {fid!r}")
            elif fid in canonical_engines and canonical_engines[fid] != eng:
                raise ValueError(f"effects.json official id {fid!r} must use engine {canonical_engines[fid]!r}")
        merged = list(items)
        for fb in constants.FALLBACK_EFFECTS:
            if fb["id"] not in seen:
                merged.append(dict(fb))
        return merged
    return constants.FALLBACK_EFFECTS




def normalize_preset(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"preset config must be a JSON object, got {type(raw).__name__}")
    if "effects" in raw:
        raw_eff = raw["effects"]
        if not isinstance(raw_eff, dict):
            raise ValueError(f"preset 'effects' must be a JSON object, got {type(raw_eff).__name__}")
        eff = dict(raw_eff)
    else:
        eff = {}
    if "wta_upsampler" not in eff:
        old_mode = raw.get("mode", "bypass")
        eff["wta_upsampler"] = {
            "enabled": old_mode != "bypass",
            "mode": old_mode if old_mode != "bypass" else "pcm192",
            "taps": safe_int(raw.get("taps", 4194304), 4194304, 26368, 33554432),
            "window": raw.get("window", "wta"),
            "shaper": raw.get("shaper", "auto"),
            "beta": safe_float(raw.get("beta", 22.0), 22.0, 0.0, 40.0),
        }
    if "chord_voicing" not in eff:
        old_v = raw.get("voicing", "wta-ref")
        eff["chord_voicing"] = {
            "enabled": old_v != "wta-ref",
            "voicing": old_v if old_v != "wta-ref" else "wta-warm-iir",
        }
    if "extra_sox" in eff and "sox_chain" not in eff:
        eff["sox_chain"] = eff["extra_sox"]

    p = dict(raw)
    p["effects"] = eff
    return p


def norm_client_id(cid: str) -> str:
    return (cid or "").strip().lower().replace(":", "-").replace(".", "-")


def load_profiles_data() -> dict:
    if not os.path.exists(constants.CONFIG_PATH):
        return {}
    try:
        with open(constants.CONFIG_PATH, "r", encoding="utf-8") as f:
            raw_text = f.read()
    except OSError:
        return {}
    data = loads_strict_unique_json(raw_text)
    if not isinstance(data, dict):
        raise ValueError("profiles.json top-level must be a JSON object")
    return data


def resolve_preset_for_client(client_id: str, explicit_preset: str, data: dict) -> tuple[str, dict]:
    alias = {"wiim": "pcm_192k", "wiim_192k": "pcm_192k", "thinclient": "pcm_768k", "dac_768k": "pcm_768k"}
    presets = data.get("presets") or data.get("profiles") or {}
    if client_id and isinstance(presets, dict):
        target_norm = norm_client_id(client_id)
        bindings = data.get("device_bindings") or {}
        if isinstance(bindings, dict):
            matched_pids: list[str] = []
            for mac, pid in bindings.items():
                if isinstance(mac, str) and norm_client_id(mac) == target_norm and isinstance(pid, str) and pid in presets:
                    if pid not in matched_pids:
                        matched_pids.append(pid)
            if len(matched_pids) > 1:
                raise ValueError(
                    f"conflicting duplicate device_bindings for client '{client_id}': {sorted(matched_pids)}"
                )
            if len(matched_pids) == 1:
                pid = matched_pids[0]
                return pid, normalize_preset(presets[pid])
    if explicit_preset and isinstance(presets, dict):
        if explicit_preset in presets:
            return explicit_preset, normalize_preset(presets[explicit_preset])
        mapped = alias.get(explicit_preset, explicit_preset)
        if mapped in presets:
            return mapped, normalize_preset(presets[mapped])
    def_id = data.get("default_preset", "")
    if isinstance(presets, dict) and def_id in presets:
        return def_id, normalize_preset(presets[def_id])
    fb_id = alias.get(explicit_preset, explicit_preset) if explicit_preset else "pcm_192k"
    if fb_id not in constants.FALLBACK_PRESETS:
        fb_id = "pcm_192k"
    return fb_id, normalize_preset(constants.FALLBACK_PRESETS[fb_id])


def load_player_caps() -> dict:
    raw_caps = os.environ.get("HIFI_PLAYER_CAPS", constants.PLAYER_CAPS_PATH)
    caps_path = os.path.abspath(raw_caps) if raw_caps else ""
    if caps_path and os.path.exists(caps_path):
        try:
            with open(caps_path, "r", encoding="utf-8") as f:
                caps = json.load(f)
            if isinstance(caps, dict):
                return caps
        except Exception:
            pass
    return {}


def sync_group(client_id: str) -> tuple[set[str], dict[str, dict]]:
    """The player and those in sync with it, and what is known of all players, by normalized id."""
    target_norm = norm_client_id(client_id)
    member_norms: set[str] = {target_norm} if target_norm else set()
    caps_by_norm: dict[str, dict] = {}

    if target_norm:
        caps = load_player_caps()
        for mac, info in caps.items():
            if isinstance(info, dict):
                caps_by_norm[norm_client_id(mac)] = info
        # Full transitive bidirectional sync-group closure (order-independent)
        changed = True
        while changed:
            changed = False
            for cmac, cinfo in caps_by_norm.items():
                sm = cinfo.get("sync_members")
                if not isinstance(sm, list):
                    continue
                sm_norms = {norm_client_id(str(mm)) for mm in sm if norm_client_id(str(mm))}
                if not sm_norms:
                    continue
                if cmac in member_norms or (member_norms & sm_norms):
                    before = len(member_norms)
                    member_norms.add(cmac)
                    member_norms.update(sm_norms)
                    if len(member_norms) != before:
                        changed = True
    return member_norms, caps_by_norm


def resolve_player_max_rate(client_id: str, player_model: str, cli_max_rate: int, data: dict) -> int:
    """
    Determine authoritative player & sync-group maxSupportedSamplerate ceiling (Hz).
    NEVER allows a manual device_max_rates entry to relax a known hardware/model ceiling,
    and propagates manual device_max_rates & model limits from all active sync_members!
    """
    limits: list[int] = []
    if cli_max_rate >= 8000:
        limits.append(cli_max_rate)

    # Always enforce known legacy model hardware ceiling (cannot be relaxed by manual override)
    if player_model:
        m = player_model.strip().lower()
        if m in constants.LEGACY_MODEL_MAX_RATES:
            limits.append(constants.LEGACY_MODEL_MAX_RATES[m])

    member_norms, caps_by_norm = sync_group(client_id)

    # Apply hardware model limits, group_max_rate, max_rate AND manual device_max_rates across ALL sync-group members
    # Use conservative minimum across any duplicate case/whitespace MAC entries (order-independent, matching Plugin.pm).
    dev_rates = data.get("device_max_rates") or {}
    dev_rates_norm: dict[str, int] = {}
    if isinstance(dev_rates, dict):
        for mac, rval in dev_rates.items():
            if not isinstance(mac, str):
                continue
            norm = norm_client_id(mac)
            rate = safe_int(rval, 0, 0, 768000)
            if rate >= 8000:
                dev_rates_norm[norm] = min(rate, dev_rates_norm.get(norm, rate))

    for mn in member_norms:
        r_manual = dev_rates_norm.get(mn, 0)
        if r_manual >= 8000:
            limits.append(r_manual)
        minfo = caps_by_norm.get(mn)
        if minfo:
            g_rate = safe_int(minfo.get("group_max_rate", 0), 0, 0, 768000)
            if g_rate >= 8000:
                limits.append(g_rate)
            m_rate = safe_int(minfo.get("max_rate", 0), 0, 0, 768000)
            if m_rate >= 8000:
                limits.append(m_rate)
            m_model = str(minfo.get("model") or "").strip().lower()
            if m_model in constants.LEGACY_MODEL_MAX_RATES:
                limits.append(constants.LEGACY_MODEL_MAX_RATES[m_model])

    return min(limits) if limits else 0


def family_rate_cap(is_441: bool, limit_hz: int) -> int:
    """Return the highest standard power-of-2 family rate (44.1k or 48k) <= limit_hz."""
    base = 44100 if is_441 else 48000
    rates = [base * m for m in (1, 2, 4, 8, 16)]
    allowed = [r for r in rates if r <= limit_hz]
    return allowed[-1] if allowed else min(base, limit_hz)


def mode_rate_cap(is_441: bool, mode: str) -> int:
    if mode == "pcm192":
        return 176400 if is_441 else 192000
    if mode in ("pcm384", "dsd256"):
        return 352800 if is_441 else 384000
    if mode in ("pcm768", "dsd512"):
        return 705600 if is_441 else 768000
    return 176400 if is_441 else 192000


def choose_target_and_ratio(in_rate: int, mode: str, max_cap: int = 0) -> tuple[int, int]:
    is_441 = (in_rate in (11025, 22050) or in_rate % 44100 == 0)
    if mode == "bypass":
        return in_rate, 1

    cap = mode_rate_cap(is_441, mode)
    if max_cap > 0:
        cap = min(cap, max_cap)

    if in_rate >= cap:
        return in_rate, 1

    ratio = cap // in_rate
    p2 = 1
    while p2 * 2 <= ratio and p2 * 2 <= 16:
        p2 *= 2
    return in_rate * p2, p2


def build_camilla_stdin_yml(src_yml: str, samplerate: int, temp_files: list[str]) -> str | None:
    if not src_yml or not os.path.exists(src_yml):
        return None
    tmp_name = None
    registered = False
    try:
        import yaml
        with open(src_yml, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        if not isinstance(cfg, dict):
            return None
        dev = cfg.setdefault("devices", {})
        dev["samplerate"] = int(samplerate)
        dev["chunksize"] = int(dev.get("chunksize", 4096))
        dev["capture"] = {"type": "Stdin", "channels": 2, "format": "S32_LE"}
        dev["playback"] = {"type": "Stdout", "channels": 2, "format": "S32_LE"}
        with defer_signals():
            tf = tempfile.NamedTemporaryFile("w", prefix="cdsp_pipe_", suffix=".yml", dir=constants.TELEMETRY_DIR, delete=False)
            tmp_name = tf.name
            temp_files.append(tmp_name)
            registered = True
        try:
            yaml.safe_dump(cfg, tf, sort_keys=False)
            tf.flush()
        finally:
            tf.close()
        return tmp_name
    except BaseException:
        if tmp_name and not registered:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        if isinstance(sys.exc_info()[1], PipelineInterrupted):
            raise
        if tmp_name and registered:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            if tmp_name in temp_files:
                temp_files.remove(tmp_name)
        return None
