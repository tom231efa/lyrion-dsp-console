"""Atomic disk persistence, file locking, snapshot rollback, and v4..v15 config migration."""

from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import sys
import time

try:
    import fcntl
except ImportError:  # Windows local test runs
    fcntl = None

from . import constants, presets as preset_defs
from .effect_defaults import fill_effect_defaults, upgrade_brir_v13, upgrade_chamber_v15, upgrade_preset_v14
from .i18n import tr


def is_lms_restart_pending() -> bool:
    if constants.LMS_RESTART_PENDING:
        return True
    try:
        constants.LMS_RESTART_MARKER.stat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def set_lms_restart_pending(flag: bool, strict: bool = False) -> None:
    constants.LMS_RESTART_PENDING = flag
    try:
        if flag:
            atomic_write_text(constants.LMS_RESTART_MARKER, f"{int(time.time())}\n", mode=0o644, strict_dir_fsync=strict)
        else:
            constants.LMS_RESTART_MARKER.unlink(missing_ok=True)
    except OSError:
        if strict:
            raise


def load_player_caps() -> dict:
    try:
        if constants.PLAYER_CAPS_FILE.exists():
            data = json.loads(constants.PLAYER_CAPS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}




def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644, strict_dir_fsync: bool = False) -> None:
    """POSIX atomic write (.tmp + fsync + chmod + os.replace + parent dir fsync + cleanup)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}.{time.time_ns()}")
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        if strict_dir_fsync and exc.errno not in (errno.EINVAL, errno.EBADF, errno.ENOTSUP, errno.EPERM):
            raise


def atomic_write_text(path: Path, text: str, mode: int = 0o644, strict_dir_fsync: bool = False) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode, strict_dir_fsync=strict_dir_fsync)




def _read_bytes_if_present(path: Path) -> tuple[bytes | None, bool]:
    """Read raw bytes directly without Path.exists() stat-EIO swallowing (Python 3.14+).
    Returns (data, True) when present, (None, False) ONLY on FileNotFoundError.
    Propagates EIO/EACCES/IsADirectoryError as OSError.
    """
    try:
        return path.read_bytes(), True
    except FileNotFoundError:
        return None, False


def ensure_peq_file(path_str: str) -> None:
    if not path_str:
        return
    p = Path(path_str)
    p.parent.mkdir(parents=True, exist_ok=True)
    default_peq = (
        "# REW / Equalizer APO filters. Remove the # at the start of a line to use it.\n"
        "# Filter 1: ON PK Fc 63.0 Hz Gain -4.0 dB Q 3.50\n"
        "# Filter 2: ON LS Fc 100.0 Hz Gain 1.5 dB Q 0.71\n"
        "# Filter 3: ON HS Fc 8000.0 Hz Gain -1.0 dB Q 0.71\n"
    ).encode("utf-8")
    try:
        with open(p, "xb") as f:
            f.write(default_peq)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(p, 0o644)
    except FileExistsError:
        return


class ConfigCommitError(OSError):
    """Raised when committing config/catalog migrations fails after or before touching disk."""
    def __init__(self, orig: BaseException, *, written: bool, rollback_ok: bool, config_digest: str = "") -> None:
        super().__init__(str(orig))
        self.orig = orig
        self.written = written
        self.rollback_ok = rollback_ok
        self.config_digest = config_digest


class ConfigConflictError(ValueError):
    """Raised when an external process modifies config files mid-transaction before write."""


@contextmanager
def _config_file_lock():
    """Best-effort inter-process exclusive advisory lock around config transactions on POSIX."""
    if fcntl is None:
        yield
        return
    constants.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = constants.CONFIG_DIR / ".dsp_panel.lock"
    fd = None
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            fd = None
    try:
        yield
    finally:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


def _digest_bytes_state(raw_bytes: bytes | None, existed: bool) -> str:
    h = hashlib.sha256()
    h.update(b"1:" if existed else b"0:")
    if existed and raw_bytes is not None:
        h.update(raw_bytes)
    return h.hexdigest()


def _restore_file_snapshot(
    path: Path,
    old_bytes: bytes | None,
    old_existed: bool,
    expected_written_bytes: bytes | None = None,
) -> bool:
    try:
        cur_bytes, cur_existed = _read_bytes_if_present(path)
        if cur_existed == old_existed and (not old_existed or cur_bytes == old_bytes):
            return True
        if expected_written_bytes is not None:
            # Never clobber an external process that replaced the file after our write
            if not cur_existed or cur_bytes != expected_written_bytes:
                return False
    except OSError:
        if expected_written_bytes is not None:
            return False
    try:
        if old_existed:
            assert old_bytes is not None
            atomic_write_bytes(path, old_bytes, mode=0o644)
            return path.read_bytes() == old_bytes
        path.unlink(missing_ok=True)
        try:
            path.lstat()
            return False
        except FileNotFoundError:
            return True
    except OSError:
        return False


def loads_strict_unique_json(text: str):
    """Parse JSON while strictly rejecting duplicate object keys at any nesting depth."""
    def _pairs_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(tr("JSON object contains a duplicate key: {key} (original file kept unchanged)", key=repr(k)))
            out[k] = v
        return out

    return json.loads(text, object_pairs_hook=_pairs_hook)


def _merge_builtin_options(old_opt: dict | None, d_opt: dict | None) -> dict | None:
    """Losslessly merge built-in effect options while preserving custom keys/labels/choices."""
    if old_opt is None and d_opt is None:
        return None
    if old_opt is None:
        return json.loads(json.dumps(d_opt))
    if d_opt is None:
        return json.loads(json.dumps(old_opt))

    merged = json.loads(json.dumps(old_opt))
    old_key = merged.get("key")
    d_key = d_opt.get("key")
    if isinstance(old_key, str) and old_key.strip() and isinstance(d_key, str) and old_key != d_key:
        return merged

    if "key" not in merged and "key" in d_opt:
        merged["key"] = d_opt["key"]
    if not (isinstance(merged.get("label"), str) and merged["label"].strip()) and "label" in d_opt:
        merged["label"] = d_opt["label"]
    if "default" not in merged and "default" in d_opt:
        merged["default"] = d_opt["default"]
    if "choices" in d_opt:
        if "choices" not in merged:
            merged["choices"] = json.loads(json.dumps(d_opt["choices"]))
        elif isinstance(merged["choices"], list):
            seen_vals = {
                ch["value"] for ch in merged["choices"]
                if isinstance(ch, dict) and isinstance(ch.get("value"), str)
            }
            for d_ch in d_opt["choices"]:
                if d_ch["value"] not in seen_vals:
                    merged["choices"].append(json.loads(json.dumps(d_ch)))
                    seen_vals.add(d_ch["value"])
    return merged


# Labels of choices as shipped before they were corrected, with the version that did so. One the user wrote stays.
_OLD_LABELS = {("crossfeed", "low"): (17, "Chord X-PHD · Low (3 dB)"), ("crossfeed", "mid"): (17, "Chord X-PHD · Mid (6 dB)"),
               ("crossfeed", "high"): (17, "Chord X-PHD · High (9 dB)")}


_OLD_NAMES = {"otl_hd820": (18, "OTL 阻尼 & HD 820 校准")}


def _merge_builtin_effect_entry(old: dict, d_item: dict, version: int) -> dict:
    """Losslessly upgrade an existing built-in entry of a catalog of that version in-place."""
    entry = json.loads(json.dumps(old))
    entry["id"] = d_item["id"]
    since, name = _OLD_NAMES.get(entry["id"], (0, None))
    if not (isinstance(entry.get("name"), str) and entry["name"].strip()) or (version < since and entry["name"] == name):
        entry["name"] = d_item["name"]
    entry["vendor"] = d_item["vendor"]
    entry["official_desc"] = d_item["official_desc"]
    entry["engine"] = d_item["engine"]
    entry["stage"] = d_item["stage"]

    d_cfg = d_item.get("config")
    old_cfg = entry.get("config")
    merged_cfg = json.loads(json.dumps(d_cfg)) if isinstance(d_cfg, dict) else {}
    if isinstance(old_cfg, dict):
        merged_cfg.update(old_cfg)
    entry["config"] = merged_cfg

    merged_opt = _merge_builtin_options(entry.get("options"), d_item.get("options"))
    if merged_opt is not None:
        if version < 16 and entry["id"] == "peq" and merged_opt.get("default") == "linear":  # as shipped up to v15
            merged_opt["default"] = d_item["options"]["default"]
        labels = {ch["value"]: ch["label"] for ch in (d_item.get("options") or {}).get("choices", [])}
        for ch in merged_opt.get("choices") or []:
            since, label = _OLD_LABELS.get((entry["id"], ch["value"]), (0, None))
            if version < since and ch.get("label") == label:
                ch["label"] = labels[ch["value"]]
        entry["options"] = merged_opt
    return entry


def _is_gone(path: str) -> bool:
    """True only if there is no such file, not if it cannot be looked at now."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass
    return False


def follow_moved_folder() -> None:
    """The catalogue holds full paths. Once the settings lie in another folder than at the last start, paths into the former
    one lead to the new one, except to files that are only in the former. Everything else in the catalogue stays as it is."""
    note, here = constants.CONFIG_DIR / "folder.txt", str(constants.DATA_DIR)
    with _config_file_lock():
        before = note.read_text(encoding="utf-8") if note.is_file() else ""
        if before == here:
            return
        raw, existed = _read_bytes_if_present(constants.EFFECTS_FILE)
        if before and existed:
            doc, moved = loads_strict_unique_json(raw.decode("utf-8")), False
            effects = doc.get("effects") if isinstance(doc, dict) else None
            for item in effects if isinstance(effects, list) else ():
                config = item.get("config") if isinstance(item, dict) else None
                for key in ("file", "wav", "config_yml") if isinstance(config, dict) else ():
                    path = config.get(key)
                    if isinstance(path, str) and path.startswith(before + "/") and os.path.normpath(path) == path:
                        new = here + path[len(before):]
                        if os.path.isfile(new) or _is_gone(path):
                            config[key], moved = new, True
            if moved:
                atomic_write_text(constants.EFFECTS_FILE, json.dumps(doc, indent=2, ensure_ascii=False) + "\n", mode=0o644)
        atomic_write_text(note, here, mode=0o644)


def _load_effects_catalog_with_snapshot() -> tuple[list[dict], dict | None, bytes | None, bool]:
    """Load and strictly validate effects.json in-memory WITHOUT writing to disk.
    Returns (items, pending_write_data, raw_bytes, existed).
    """
    raw_bytes, existed = _read_bytes_if_present(constants.EFFECTS_FILE)
    if not existed:
        default_copy = json.loads(json.dumps(constants.DEFAULT_EFFECTS_CATALOG))
        return default_copy["effects"], default_copy, None, False

    assert raw_bytes is not None
    try:
        data = loads_strict_unique_json(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(tr("Failed to read or parse effects.json: {error}", error=exc)) from exc
    if not isinstance(data, dict):
        raise ValueError(tr("Top level of effects.json must be a JSON object (original file kept unchanged)"))
    ver = data.get("version", 0)
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 0 or ver > constants.DEFAULT_EFFECTS_CATALOG["version"]:
        raise ValueError(tr("Unsupported effects catalog version: {version} (original file kept unchanged)", version=repr(ver)))
    raw_effects = data.get("effects")
    if not isinstance(raw_effects, list):
        raise ValueError(tr("effects in effects.json must be an array (original file kept unchanged)"))
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_effects):
        if not isinstance(item, dict):
            raise ValueError(tr("{field} must be a JSON object (original file kept unchanged)", field=f"effects[{idx}]"))
        fid = item.get("id")
        if not isinstance(fid, str) or not fid.strip() or not constants.PRESET_ID_RE.match(fid.strip()):
            raise ValueError(tr("{field} is invalid (original file kept unchanged)", field=f"effects[{idx}].id"))
        if fid in seen_ids:
            raise ValueError(tr("Duplicate {field}: {effect} (original file kept unchanged)", field=f"effects[{idx}].id", effect=repr(fid)))
        seen_ids.add(fid)

        eng = item.get("engine")
        if not isinstance(eng, str) or eng not in constants.VALID_EFFECT_ENGINES:
            raise ValueError(tr(
                "Invalid engine for effects[{index}] ({effect}): {engine} (original file kept unchanged)",
                index=idx, effect=fid, engine=repr(eng),
            ))
        if fid in constants.BUILTIN_EFFECT_ENGINES and eng != constants.BUILTIN_EFFECT_ENGINES[fid]:
            raise ValueError(tr(
                "engine for effects[{index}] ({effect}) must be {engine} (original file kept unchanged)",
                index=idx, effect=fid, engine=repr(constants.BUILTIN_EFFECT_ENGINES[fid]),
            ))
        if eng.startswith("builtin_") and fid not in constants.BUILTIN_EFFECT_ENGINES:
            raise ValueError(tr(
                "effects[{index}] ({effect}) cannot bind built-in engine {engine} to a non-standard alias ID (original file kept unchanged)",
                index=idx, effect=fid, engine=repr(eng),
            ))

        for sk in ("name", "vendor", "official_desc", "stage"):
            if sk in item and item[sk] is not None and not isinstance(item[sk], str):
                raise ValueError(tr("{field} must be a string (original file kept unchanged)", field=f"effects[{idx}].{sk}"))
        if "config" in item:
            cfg_obj = item["config"]
            if not isinstance(cfg_obj, dict):
                raise ValueError(tr("{field} must be an object (original file kept unchanged)", field=f"effects[{idx}].config"))
            for ck in ("file", "wav", "config_yml", "args"):
                if ck in cfg_obj and cfg_obj[ck] is not None and not isinstance(cfg_obj[ck], str):
                    raise ValueError(tr("{field} must be a string (original file kept unchanged)", field=f"effects[{idx}].config.{ck}"))
            if "command" in cfg_obj and cfg_obj["command"] is not None:
                cmd_val = cfg_obj["command"]
                if not isinstance(cmd_val, str) and not (
                    isinstance(cmd_val, list) and all(isinstance(x, str) for x in cmd_val)
                ):
                    raise ValueError(tr("{field} must be a string or an array of strings (original file kept unchanged)", field=f"effects[{idx}].config.command"))
        if "options" in item:
            opt_obj = item["options"]
            if not isinstance(opt_obj, dict):
                raise ValueError(tr("{field} must be an object (original file kept unchanged)", field=f"effects[{idx}].options"))
            if "key" in opt_obj:
                if not isinstance(opt_obj["key"], str) or not opt_obj["key"].strip():
                    raise ValueError(tr("{field} must be a non-empty string (original file kept unchanged)", field=f"effects[{idx}].options.key"))
            for ok in ("default", "label"):
                if ok in opt_obj and not isinstance(opt_obj[ok], str):
                    raise ValueError(tr("{field} must be a string (original file kept unchanged)", field=f"effects[{idx}].options.{ok}"))
            if "choices" in opt_obj:
                ch_list = opt_obj["choices"]
                if not isinstance(ch_list, list):
                    raise ValueError(tr("{field} must be an array (original file kept unchanged)", field=f"effects[{idx}].options.choices"))
                for cidx, ch in enumerate(ch_list):
                    if not isinstance(ch, dict) or not isinstance(ch.get("value"), str):
                        raise ValueError(tr(
                            "{field} must contain a string value (original file kept unchanged)",
                            field=f"effects[{idx}].options.choices[{cidx}]",
                        ))
                    if "label" in ch and ch["label"] is not None and not isinstance(ch["label"], str):
                        raise ValueError(tr(
                            "{field} must be a string (original file kept unchanged)",
                            field=f"effects[{idx}].options.choices[{cidx}].label",
                        ))

    if ver < constants.DEFAULT_EFFECTS_CATALOG["version"]:
        extra_top = [k for k in data.keys() if k not in {"version", "effects"}]
        if extra_top:
            raise ValueError(tr("Top level of effects.json contains fields that this version cannot preserve: {fields} (original file kept unchanged)", fields=", ".join(extra_top)))
        builtin_ids = {d["id"] for d in constants.DEFAULT_EFFECTS_CATALOG["effects"]}
        allowed_builtin_keys = {"id", "name", "vendor", "official_desc", "engine", "stage", "config", "options"}
        allowed_opt_keys = {"key", "label", "default", "choices"}
        allowed_choice_keys = {"value", "label"}
        for idx, item in enumerate(raw_effects):
            if item["id"] in builtin_ids:
                extra_item = [k for k in item.keys() if k not in allowed_builtin_keys]
                if extra_item:
                    raise ValueError(tr(
                        "effects[{index}] ({effect}) contains fields that this version cannot preserve: {fields} (original file kept unchanged)",
                        index=idx, effect=item["id"], fields=", ".join(extra_item),
                    ))
                opt_obj = item.get("options")
                if isinstance(opt_obj, dict):
                    extra_opt = [k for k in opt_obj.keys() if k not in allowed_opt_keys]
                    if extra_opt:
                        raise ValueError(tr(
                            "effects[{index}] ({effect}).options contains fields that this version cannot preserve: {fields} (original file kept unchanged)",
                            index=idx, effect=item["id"], fields=", ".join(extra_opt),
                        ))
                    ch_list = opt_obj.get("choices")
                    if isinstance(ch_list, list):
                        for cidx, ch in enumerate(ch_list):
                            if isinstance(ch, dict):
                                extra_ch = [k for k in ch.keys() if k not in allowed_choice_keys]
                                if extra_ch:
                                    raise ValueError(tr(
                                        "effects[{index}] ({effect}).options.choices[{choice}] contains fields that this version cannot preserve: {fields} (original file kept unchanged)",
                                        index=idx, effect=item["id"], choice=cidx, fields=", ".join(extra_ch),
                                    ))
        defaults_by_id = {d["id"]: d for d in constants.DEFAULT_EFFECTS_CATALOG["effects"]}
        merged: list[dict] = []
        seen: set[str] = set()
        for old_item in raw_effects:
            fid = old_item["id"]
            seen.add(fid)
            d_item = defaults_by_id.get(fid)
            if d_item is not None:
                merged.append(_merge_builtin_effect_entry(old_item, d_item, ver))
            else:
                merged.append(json.loads(json.dumps(old_item)))
        for d_item in constants.DEFAULT_EFFECTS_CATALOG["effects"]:
            if d_item["id"] not in seen:
                merged.append(json.loads(json.dumps(d_item)))
        migrated = {"version": constants.DEFAULT_EFFECTS_CATALOG["version"], "effects": merged}
        return merged, migrated, raw_bytes, True

    # The texts of built-in effects are those of this program, whatever the file holds. So a better text needs no new version of
    # the catalogue, which an older DSP Console would refuse to read.
    texts = {d["id"]: {key: d[key] for key in ("vendor", "official_desc")} for d in constants.DEFAULT_EFFECTS_CATALOG["effects"]}
    for item in raw_effects:
        item.update(texts.get(item["id"], {}))
    return raw_effects, None, raw_bytes, True


def _load_effects_catalog() -> tuple[list[dict], dict | None]:
    items, pending_data, _, _ = _load_effects_catalog_with_snapshot()
    return items, pending_data


def _ensure_catalog_peq_files(items: list[dict]) -> None:
    constants.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    constants.FILTERS_DIR.mkdir(parents=True, exist_ok=True)
    for item in items:
        if item.get("engine") == "builtin_peq":
            cfg_obj = item.get("config")
            if isinstance(cfg_obj, dict):
                try:
                    ensure_peq_file(str(cfg_obj.get("file", "") or ""))
                except OSError as exc:  # the card says that the file is not there
                    print(f"No PEQ file: {exc}", file=sys.stderr, flush=True)


def _write_effects_catalog_file(pending_write_data: dict | None) -> bool:
    if pending_write_data is None:
        return False
    constants.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        constants.EFFECTS_FILE,
        json.dumps(pending_write_data, indent=2, ensure_ascii=False) + "\n",
    )
    return True


def _commit_effects_catalog(items: list[dict], pending_write_data: dict | None) -> None:
    _ensure_catalog_peq_files(items)
    _write_effects_catalog_file(pending_write_data)


def ensure_effects_catalog() -> list[dict]:
    items, pending_data = _load_effects_catalog()
    _commit_effects_catalog(items, pending_data)
    return items


def _filter_preset_to_catalog(preset_def: dict, catalog_ids: set[str]) -> dict:
    out = json.loads(json.dumps(preset_def))
    eff = out.get("effects")
    if isinstance(eff, dict):
        out["effects"] = {fid: st for fid, st in eff.items() if fid in catalog_ids}
    return out


def _prepare_config_in_memory(
    catalog: list[dict],
    raw_bytes: bytes | None,
    existed: bool,
    original_catalog: bytes | None = None,
) -> tuple[dict, bool]:
    """Validate and optionally migrate profiles.json completely in-memory (NO disk writes)."""
    catalog_ids = {item["id"] for item in catalog}
    dirty = False
    if not existed:
        cfg = json.loads(json.dumps(preset_defs.DEFAULT_CONFIG))
        cfg["version"] = constants.CURRENT_PROFILE_VERSION
        cfg["presets"] = {
            pid: _filter_preset_to_catalog(pr, catalog_ids)
            for pid, pr in cfg["presets"].items()
        }
        dirty = True
    else:
        assert raw_bytes is not None
        try:
            raw = loads_strict_unique_json(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError(tr("Failed to read or parse profiles.json: {error}", error=exc)) from exc

        if not isinstance(raw, dict):
            raise ValueError(tr("Top level of profiles.json must be a JSON object"))

        ver = raw.get("version")
        if isinstance(ver, bool) or not isinstance(ver, int) or ver not in constants.SUPPORTED_PROFILE_VERSIONS:
            raise ValueError(tr("Unsupported configuration version: {version} (original file kept unchanged)", version=repr(ver)))

        raw_presets = raw.get("presets")
        if not isinstance(raw_presets, dict) or not raw_presets:
            raise ValueError(tr("profiles.json is missing a valid presets object (original file kept unchanged)"))

        for pid, pr in raw_presets.items():
            if not isinstance(pr, dict):
                raise ValueError(tr("{field} must be a JSON object", field=f"presets.{pid}"))
            if "effects" in pr:
                if not isinstance(pr["effects"], dict):
                    raise ValueError(tr("{field} must be a JSON object", field=f"presets.{pid}.effects"))
                missing_in_cat = [fid for fid in pr["effects"].keys() if fid not in catalog_ids]
                if missing_in_cat:
                    raise ValueError(tr(
                        "effects.json is missing effect entries configured in preset {preset}: {effects} (original file kept unchanged)",
                        preset=pid, effects=", ".join(missing_in_cat),
                    ))

        cfg = raw  # parsed from this transaction’s immutable snapshot, with no caller holding the decoded object
        if ver < 13:
            for pr in cfg["presets"].values():
                old_brir = (pr.get("effects") or {}).get("brir")
                if isinstance(old_brir, dict):
                    upgrade_brir_v13(old_brir)
        if ver < 14:
            peq_mode = "linear"
            if original_catalog:
                old = json.loads(original_catalog)
                if old.get("version", 0) < 16:
                    for item in old["effects"]:
                        if item["id"] == "peq":
                            peq_mode = item.get("options", {}).get("default", "linear")
            for pid, pr in cfg["presets"].items():
                upgrade_preset_v14(pid, pr, peq_mode)
        if ver < 15:
            for pr in cfg["presets"].values():
                if isinstance(pr.get("effects"), dict):
                    upgrade_chamber_v15(pr["effects"])
            if "shellac_78" in catalog_ids and len(cfg["presets"]) < 64:  # new with this version
                cfg["presets"].setdefault("shellac_78", _filter_preset_to_catalog(preset_defs.TURNTABLE_SIGNATURE_PRESETS["shellac_78"], catalog_ids))
            cfg["version"] = constants.CURRENT_PROFILE_VERSION
            dirty = True
        if ver == 11:
            for pid, pr in cfg["presets"].items():
                eff = pr.setdefault("effects", {})
                if "declip_restore" in catalog_ids and "declip_restore" not in eff:
                    eff["declip_restore"] = {"enabled": False}
                if "wta_upsampler" in eff and isinstance(eff["wta_upsampler"], dict):
                    eff["wta_upsampler"].setdefault("dsd_modulator", "clans-7")
        elif ver in (4, 5, 6, 7, 8, 9, 10):
            presets = cfg["presets"]
            # Preserve all user presets & deletions: only append newly introduced signature presets for this version jump
            brir_pool = dict(preset_defs.BRIR_SIGNATURE_PRESETS) if "brir" in catalog_ids else {}
            r2r_pool = dict(preset_defs.R2R_SIGNATURE_PRESETS) if "r2r_dac" in catalog_ids else {}
            if ver == 10:
                starter_pool = brir_pool
            elif ver == 9:
                starter_pool = {**r2r_pool, **brir_pool}
            elif ver == 8:
                starter_pool = {**preset_defs.TURNTABLE_SIGNATURE_PRESETS, **r2r_pool, **brir_pool}
            elif ver == 7:
                starter_pool = {
                    **preset_defs.ANALOG_SIGNATURE_PRESETS,
                    **preset_defs.TURNTABLE_SIGNATURE_PRESETS,
                    **r2r_pool,
                    **brir_pool,
                }
            else:
                starter_pool = {
                    **preset_defs.CHORD_SIGNATURE_PRESETS,
                    **preset_defs.BRAND_SIGNATURE_PRESETS,
                    **preset_defs.ANALOG_SIGNATURE_PRESETS,
                    **preset_defs.TURNTABLE_SIGNATURE_PRESETS,
                    **r2r_pool,
                    **brir_pool,
                }
            for pid, preset_def in starter_pool.items():
                if pid not in presets and len(presets) < 64:
                    presets[pid] = _filter_preset_to_catalog(preset_def, catalog_ids)
            for pid, pr in presets.items():
                eff = pr.setdefault("effects", {})
                # Never auto-enable missing effects in sparse user presets
                if "dsd_plus" in catalog_ids and "dsd_plus" not in eff:
                    eff["dsd_plus"] = {"enabled": False, "mode": "dsd-30k"}
                if "deemphasis" in catalog_ids and "deemphasis" not in eff:
                    eff["deemphasis"] = {"enabled": False, "mode": "auto_min"}
                if "quartet_eq" in catalog_ids and "quartet_eq" not in eff:
                    eff["quartet_eq"] = {"enabled": False, "gains": [0.0] * 10, "strict": False, "hf": "off", "lf": "off"}

    if "device_bindings" not in cfg:
        cfg["device_bindings"] = {}
    if "device_max_rates" not in cfg:
        cfg["device_max_rates"] = {}
    if "custom_devices" not in cfg:
        cfg["custom_devices"] = []
    if "default_preset" not in cfg:
        cfg["default_preset"] = next(iter(cfg["presets"]))

    for pid, pr in cfg["presets"].items():
        if "headroom_db" not in pr:
            pr["headroom_db"] = -4.5
        if "effects" not in pr:
            pr["effects"] = {}
        eff = pr["effects"]
        for item in catalog:
            fid = item["id"]
            if fid not in eff:
                eff[fid] = {"enabled": False}
            st = eff[fid]
            if not isinstance(st, dict):
                raise ValueError(tr("{field} must be a JSON object", field=f"presets.{pid}.effects.{fid}"))
            # Fill defaults ONLY for absent keys; NEVER silently overwrite existing malformed fields!
            if "enabled" not in st:
                st["enabled"] = False
            opt = item.get("options")
            if isinstance(opt, dict) and isinstance(opt.get("key"), str) and opt["key"].strip():
                st.setdefault(opt["key"], opt.get("default", ""))
            fill_effect_defaults(fid, st)

    # Strictly validate EVERY loaded/migrated config (including existing v7!) BEFORE touching disk
    from .validation import validate_and_sanitize_config
    cfg = validate_and_sanitize_config(cfg, catalog, preserve_existing=existed)
    return cfg, dirty


def _encode_json_utf8(obj: dict) -> bytes:
    """Serialize JSON and encode as strict UTF-8 in memory (rejects lone surrogates before any disk write)."""
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _ensure_config_and_catalog() -> tuple[dict, list[dict], str]:
    """Validate and UTF-8 encode BOTH effects.json and profiles.json in-memory BEFORE writing any
    migration, re-check snapshots right before write to prevent clobbering concurrent external
    writers, and roll back BOTH files safely (never overwriting external writes) on failure.
    Returns (cfg, catalog, profiles_digest) derived directly from the committed bytes.
    """
    with _config_file_lock():
        catalog, pending_cat_data, old_eff_bytes, old_eff_existed = _load_effects_catalog_with_snapshot()
        raw_bytes, existed = _read_bytes_if_present(constants.PROFILES_FILE)
        cfg, dirty = _prepare_config_in_memory(catalog, raw_bytes, existed, old_eff_bytes)
        # Always verify strict UTF-8 encodability of BOTH cfg (even when dirty=False!) and catalog BEFORE touching disk!
        pending_eff_bytes = _encode_json_utf8(pending_cat_data) if pending_cat_data is not None else None
        encoded_prof_bytes = _encode_json_utf8(cfg)
        pending_prof_bytes = encoded_prof_bytes if dirty else None

        # Initialize missing default PEQ file BEFORE touching effects.json or profiles.json
        _ensure_catalog_peq_files(catalog)

        # Re-check disk snapshots right before committing migrations so a concurrent external writer is never clobbered!
        if pending_eff_bytes is not None or pending_prof_bytes is not None:
            cur_eff_bytes, cur_eff_existed = _read_bytes_if_present(constants.EFFECTS_FILE)
            cur_prof_bytes, cur_prof_existed = _read_bytes_if_present(constants.PROFILES_FILE)
            if (cur_eff_existed != old_eff_existed or (old_eff_existed and cur_eff_bytes != old_eff_bytes) or
                    cur_prof_existed != existed or (existed and cur_prof_bytes != raw_bytes)):
                raise ConfigConflictError(tr("An external process modified the configuration file before migration write; migration aborted (original file unchanged)"))

        effects_written = False
        profiles_written = False
        try:
            if pending_eff_bytes is not None:
                effects_written = True
                constants.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(constants.EFFECTS_FILE, pending_eff_bytes, mode=0o644)
            if pending_prof_bytes is not None:
                profiles_written = True
                atomic_write_bytes(constants.PROFILES_FILE, pending_prof_bytes, mode=0o644)
        except OSError as exc:
            prof_ok = _restore_file_snapshot(constants.PROFILES_FILE, raw_bytes, existed, expected_written_bytes=pending_prof_bytes) if profiles_written else True
            eff_ok = _restore_file_snapshot(constants.EFFECTS_FILE, old_eff_bytes, old_eff_existed, expected_written_bytes=pending_eff_bytes) if effects_written else True
            raise ConfigCommitError(
                exc,
                written=(effects_written or profiles_written),
                rollback_ok=(prof_ok and eff_ok),
                config_digest=_digest_bytes_state(raw_bytes, existed),
            ) from exc

        # Always compute digest from the exact bytes we committed (or read), never re-reading disk!
        if pending_prof_bytes is not None:
            digest = _digest_bytes_state(pending_prof_bytes, True)
        else:
            digest = _digest_bytes_state(raw_bytes, existed)
        return cfg, catalog, digest


def ensure_config() -> dict:
    cfg, _, _ = _ensure_config_and_catalog()
    return cfg


def save_config(cfg: dict) -> bytes:
    data = _encode_json_utf8(cfg)
    atomic_write_bytes(constants.PROFILES_FILE, data, mode=0o644)
    return data
