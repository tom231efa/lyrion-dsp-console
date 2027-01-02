"""Strict checks of the settings before they are stored: their structure, each effect, and what does not go together."""

from hifi_pipeline.effect_rules import EFFECTS, ENGINES, RULES, RuleError, conflicts, half_db, holds, read, value

from . import constants
from .filter_styles import title
from .i18n import shipped, told, tr


def _checked(d: dict, val: object, field: str):
    """A value that is no setting of an effect, by a definition like one."""
    try:
        return value(d, val, field)
    except RuleError as exc:
        raise ValueError(told(exc)) from None


def _require_safe_text(val, field: str, max_len: int = 80) -> str:
    if not isinstance(val, str):
        raise ValueError(tr("{field} must be a string", field=field))
    s = val.strip()
    if not s or len(s) > max_len:
        raise ValueError(tr("{field} has an invalid length (1–{limit})", field=field, limit=max_len))
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise ValueError(tr("{field} contains invalid control characters", field=field))
    if any(0xD800 <= ord(c) <= 0xDFFF for c in s):
        raise ValueError(tr("{field} contains invalid Unicode surrogate characters", field=field))
    return s


class DeviceConflictError(ValueError):
    """Raised when device_bindings or device_max_rates contains conflicting duplicate MAC keys."""


def _validate_preset_switch_rules(pid: str, preset_name: str, eff: dict[str, dict], catalog: list[dict] | None = None) -> None:
    """Refuses effects that do not go together, with what the first broken rule says."""
    items = {item["id"]: item for item in constants.DEFAULT_EFFECTS_CATALOG["effects"] + (catalog or [])}
    stages = sorted(fid for fid, item in items.items() if item["engine"] in ("sox", "cmd"))

    def names(ids: list[str]) -> str:
        return tr(", ").join(tr("“{name}”", name=shipped(items[fid].get("name") or fid)) for fid in ids)

    own = {fid for fid, item in items.items() if not item["engine"].startswith("builtin_")}  # whose setting the rules do not know
    known = {fid: {"enabled": st.get("enabled")} if fid in own else st for fid, st in eff.items()}
    for rule, (first, *others) in conflicts(known, stages, "save"):
        rest = [fid for side in others for fid in side]
        style = title((eff.get("wta_upsampler") or {}).get("window", "wta"))
        problem = tr(rule["text"], effects=names(first + rest), first=names(first), others=names(rest), style=style)
        raise ValueError(tr("Preset “{name}” ({preset}): {problem}", name=shipped(preset_name, "preset"), preset=pid, problem=problem))


def _clean_effect(item: dict, st: object, where: str) -> dict:
    """The settings of an effect as they are stored."""
    if not isinstance(st, dict):
        raise RuleError("{field} must be an object", field=where)
    fid, settings = item["id"], EFFECTS.get(item["id"], {}).get("settings", {})
    option = {} if item["engine"].startswith("builtin_") else item.get("options") or {}  # the catalogue can give the others one setting
    own = option.get("key")
    p = read(fid, {key: val for key, val in st.items() if key != own}, where)
    out = {"enabled": st.get("enabled", False)}
    out.update((key, val) for key, val in p.items() if "omit" not in settings[key] or not holds(settings[key]["omit"], p))
    if own:
        choices = [choice["value"] for choice in option.get("choices") or []]
        val = st.get(own, option.get("default", choices[0] if choices else ""))
        if not isinstance(val, str) or (choices and val not in choices):
            raise RuleError("{field} is invalid: {value}", field=f"{where}.{own}", value=repr(val))
        if any(0xD800 <= ord(c) <= 0xDFFF for c in val):
            raise RuleError("{field} contains invalid Unicode surrogate characters", field=f"{where}.{own}")
        out[own] = val
    if fid not in EFFECTS and (unknown := [key for key in st if key not in out]):
        raise RuleError("{field} contains unknown settings: {names}", field=where, names=", ".join(unknown))
    return out


def validate_and_sanitize_config(
    raw_cfg: object,
    catalog: list[dict],
    preserve_existing: bool = False,
    enforce_mutex: bool = False,
    check_files: bool = False,
    normalize_quartet_gains: bool = False,
) -> dict:
    """Strict schema validation & sanitization for /api/save payloads and disk configs."""
    if not isinstance(raw_cfg, dict):
        raise ValueError(tr("config must be a JSON object"))

    if preserve_existing:
        allowed_top = {"version", "default_preset", "device_bindings", "device_max_rates", "custom_devices", "presets"}
        extra_top = [k for k in raw_cfg.keys() if k not in allowed_top]
        if extra_top:
            raise ValueError(tr("Top level of configuration file contains fields that this version cannot preserve: {fields} (original file kept unchanged)", fields=", ".join(extra_top)))

    if "version" in raw_cfg:
        ver = raw_cfg["version"]
        if isinstance(ver, bool) or not isinstance(ver, int) or ver not in constants.SUPPORTED_PROFILE_VERSIONS:
            raise ValueError(tr("Unsupported configuration version: {version}", version=repr(ver)))

    raw_presets = raw_cfg.get("presets")
    if not isinstance(raw_presets, dict) or not raw_presets or len(raw_presets) > 64:
        raise ValueError(tr("presets must be a non-empty object (maximum 64 presets)"))

    catalog_by_id: dict[str, dict] = {}
    for item in catalog:
        if not isinstance(item, dict):
            raise ValueError(tr("Effects catalog entries must be objects"))
        cid = item.get("id")
        ceng = item.get("engine")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(tr("Effects catalog contains an invalid entry ID: {effect}", effect=repr(cid)))
        if not isinstance(ceng, str) or ceng not in constants.VALID_EFFECT_ENGINES:
            raise ValueError(tr("Effects catalog entry {effect} has an invalid engine: {engine}", effect=repr(cid), engine=repr(ceng)))
        if cid in catalog_by_id:
            raise ValueError(tr("Effects catalog contains a duplicate ID: {effect}", effect=repr(cid)))
        if ceng.startswith("builtin_") and ENGINES.get(cid) != ceng:
            raise ValueError(tr("Effects catalog contains an invalid built-in engine alias: {effect} -> {engine}", effect=repr(cid), engine=repr(ceng)))
        if cid in ENGINES and ceng != ENGINES[cid]:
            raise ValueError(tr("Built-in effect {effect} must use engine {engine}", effect=repr(cid), engine=repr(ENGINES[cid])))
        catalog_by_id[cid] = item
    clean_presets: dict[str, dict] = {}

    for pid, pr in raw_presets.items():
        if not isinstance(pid, str) or not constants.PRESET_ID_RE.match(pid):
            raise ValueError(tr("Invalid preset ID: {preset}", preset=repr(pid)))
        if not isinstance(pr, dict):
            raise ValueError(tr("Preset {preset} must be an object", preset=pid))
        if preserve_existing:
            extra_pr = [k for k in pr.keys() if k not in {"name", "effects", *RULES["preset"]}]
            if extra_pr:
                raise ValueError(tr(
                    "{field} contains fields that this version cannot preserve: {fields} (original file kept unchanged)",
                    field=f"presets.{pid}", fields=", ".join(extra_pr),
                ))

        name = _require_safe_text(pr.get("name"), f"presets.{pid}.name", 80)
        own = {key: _checked(d, pr.get(key, d["default"]), f"presets.{pid}.{key}") for key, d in RULES["preset"].items()}
        headroom_db, headroom_auto = own.pop("headroom_db"), own.pop("headroom_auto")
        raw_eff = pr.get("effects")
        if not isinstance(raw_eff, dict):
            raise ValueError(tr("{field} must be an object", field=f"presets.{pid}.effects"))
        unknown_eff = [fid for fid in raw_eff.keys() if fid not in catalog_by_id]
        if unknown_eff:
            raise ValueError(tr(
                "{field} contains entries not defined in the effects catalog: {effects}",
                field=f"presets.{pid}.effects", effects=", ".join(unknown_eff),
            ))

        clean_eff: dict[str, dict] = {}
        for fid, item in catalog_by_id.items():
            try:
                clean_eff[fid] = _clean_effect(item, raw_eff.get(fid, {}), f"presets.{pid}.{fid}")
            except RuleError as exc:
                raise ValueError(told(exc)) from None
        if (normalize_quartet_gains or not preserve_existing) and (quartet := clean_eff.get("quartet_eq")):
            quartet["gains"] = [half_db(x) for x in quartet["gains"]]
        room = clean_eff.get("brir") or {}
        if check_files and room.get("enabled") and room["mix"] > 0 and room["room"] == "custom":
            file = constants.BRIR_DIR / room["wav_file"]
            if file.is_symlink() or not file.is_file():
                raise ValueError(tr(
                    "Custom WAV file specified in {field} does not exist or is unreadable: {file}",
                    field=f"presets.{pid}.brir", file=room["wav_file"],
                ))

        if enforce_mutex:
            _validate_preset_switch_rules(pid, name, clean_eff, catalog)

        clean_pr: dict = {
            "name": name,
            "headroom_db": headroom_db,
            "effects": clean_eff,
        }
        if headroom_auto and abs(headroom_db - (-4.5)) <= 1e-9:
            clean_pr["headroom_auto"] = True
        elif pr.get("headroom_auto") is False and headroom_db == 0:
            clean_pr["headroom_auto"] = False  # the user's own choice, which the page keeps to when something calls for headroom again
        clean_pr.update((key, val) for key, val in own.items() if val != RULES["preset"][key]["default"])
        clean_presets[pid] = clean_pr

    default_preset = raw_cfg.get("default_preset")
    if not isinstance(default_preset, str) or default_preset not in clean_presets:
        raise ValueError(tr("default_preset must refer to an existing preset"))

    if "device_bindings" in raw_cfg:
        raw_bindings = raw_cfg["device_bindings"]
        if not isinstance(raw_bindings, dict) or len(raw_bindings) > 256:
            raise ValueError(tr("device_bindings must be an object (maximum 256 entries)"))
    else:
        raw_bindings = {}
    clean_bindings: dict[str, str] = {}
    for mac, pid in raw_bindings.items():
        if not isinstance(mac, str) or not constants.MAC_RE.match(mac.strip()):
            raise ValueError(tr("Invalid player MAC address: {mac}", mac=repr(mac)))
        if not isinstance(pid, str) or pid not in clean_presets:
            raise ValueError(tr("Player {mac} is bound to a nonexistent preset: {preset}", mac=mac, preset=repr(pid)))
        norm_mac = mac.strip().lower()
        if norm_mac in clean_bindings and clean_bindings[norm_mac] != pid:
            raise DeviceConflictError(tr(
                "device_bindings contains conflicting duplicate bindings for player {mac} ({first} and {preset}) (original file kept unchanged)",
                mac=norm_mac, first=repr(clean_bindings[norm_mac]), preset=repr(pid),
            ))
        clean_bindings[norm_mac] = pid

    if "device_max_rates" in raw_cfg:
        raw_rates = raw_cfg["device_max_rates"]
        if not isinstance(raw_rates, dict) or len(raw_rates) > 256:
            raise ValueError(tr("device_max_rates must be an object (maximum 256 entries)"))
    else:
        raw_rates = {}
    clean_rates: dict[str, int] = {}
    for mac, rval in raw_rates.items():
        if not isinstance(mac, str) or not constants.MAC_RE.match(mac.strip()):
            raise ValueError(tr("Invalid player MAC address: {mac}", mac=repr(mac)))
        r = _checked({"whole": [44100, 768000]}, rval, f"device_max_rates.{mac}")
        norm_mac = mac.strip().lower()
        if norm_mac in clean_rates and clean_rates[norm_mac] != r:
            raise DeviceConflictError(tr(
                "device_max_rates contains conflicting duplicate rate limits for player {mac} ({first} and {second}) (original file kept unchanged)",
                mac=norm_mac, first=clean_rates[norm_mac], second=r,
            ))
        clean_rates[norm_mac] = r

    if "custom_devices" in raw_cfg:
        raw_custom = raw_cfg["custom_devices"]
        if not isinstance(raw_custom, list) or len(raw_custom) > 128:
            raise ValueError(tr("custom_devices must be an array (maximum 128 entries)"))
    else:
        raw_custom = []
    clean_custom: list[dict] = []
    for idx, d in enumerate(raw_custom):
        if not isinstance(d, dict):
            raise ValueError(tr("{field} must be an object", field=f"custom_devices[{idx}]"))
        if preserve_existing:
            extra_dev = [k for k in d.keys() if k not in {"mac", "name"}]
            if extra_dev:
                raise ValueError(tr(
                    "{field} contains fields that this version cannot preserve: {fields} (original file kept unchanged)",
                    field=f"custom_devices[{idx}]", fields=", ".join(extra_dev),
                ))
        mac = d.get("mac", "")
        if not isinstance(mac, str) or not constants.MAC_RE.match(mac.strip()):
            raise ValueError(tr("{field} has an invalid MAC address: {mac}", field=f"custom_devices[{idx}].mac", mac=repr(mac)))
        dname = _require_safe_text(d.get("name", mac), f"custom_devices[{idx}].name", 80)
        clean_custom.append({"mac": mac.strip().lower(), "name": dname})

    return {
        "version": constants.CURRENT_PROFILE_VERSION,
        "default_preset": default_preset,
        "device_bindings": clean_bindings,
        "device_max_rates": clean_rates,
        "custom_devices": clean_custom,
        "presets": clean_presets,
    }
