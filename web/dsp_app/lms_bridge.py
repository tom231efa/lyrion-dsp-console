"""Lyrion Music Server custom-convert generation, JSON-RPC queries, and seamless live reapply."""

import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time

from aiohttp import ClientError, ClientSession, ClientTimeout
from hifi_pipeline.camilla import room_of
from hifi_pipeline.room_file import why_not

from . import constants, lms_state, storage
from .effective_rules import effective_dsp_signature, preset_output_container
from .i18n import shipped, tr
from .live_sanitize import stream_owner

_LAST_APPLIED_BRIR_SHA: dict[str, tuple[str, str]] = {}
_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
# Status queries answer at once; a seek makes LMS rebuild the transcoding pipeline first. The save lock is held
# meanwhile, so the whole round over all players is limited too.
LMS_STATUS_TIMEOUT_SEC = 3.0
LMS_SEEK_TIMEOUT_SEC = 10.0
LMS_REAPPLY_BUDGET_SEC = 20.0
# LMS file types sent through the DSP. `alcx` is ALAC in an MP4 file whose audio comes before its index.
LOSSLESS_INPUTS = ("flc", "wav", "aif", "alc", "alcx", "wvp", "dsf", "dff")
_SHIPPED_YML = next(e["config"]["config_yml"] for e in constants.DEFAULT_EFFECTS_CATALOG["effects"] if e["id"] == "camilladsp")


def _extract_custom_brir_identity(sig: dict) -> tuple[str, str] | None:
    br = (sig.get("effects") or {}).get("brir")
    if isinstance(br, dict) and br.get("room") == "custom":
        wf = str(br.get("wav_file") or "")
        ws = str(br.get("wav_sha") or "")
        if wf and ws:
            return wf, ws
    return None


def _remember_brir(group_key: str, room: tuple[str, str]) -> None:
    _LAST_APPLIED_BRIR_SHA[group_key] = room
    if len(_LAST_APPLIED_BRIR_SHA) > 128:
        _LAST_APPLIED_BRIR_SHA.pop(next(iter(_LAST_APPLIED_BRIR_SHA)))


def _running_route(group_key: str, live_cap: dict) -> dict:
    """What the conversion that is heard has noted about itself, or nothing if that cannot be read."""
    live = live_cap.get("live_route") if isinstance(live_cap, dict) else None
    stream = str(live.get("stream_id") or "") if isinstance(live, dict) else ""
    mac12 = stream_owner(group_key, live) if stream else ""
    if not mac12 or not _HEX32_RE.fullmatch(stream):
        return {}
    path = constants.PLAYER_CAPS_FILE.parent / f"route_{mac12}_{stream}.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return {}
        route = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return route if isinstance(route, dict) else {}


def _room_of(route: dict) -> tuple[str, str] | None:
    """The imported room that it plays, and the digest of that. Both are empty where it has left the room out."""
    name, digest = (str(route.get(key) or "") for key in ("brir_wav_file", "brir_wav_sha"))
    if name and digest:
        return name, digest
    left_out = route.get("kind") == "hyper" and route.get("brir_wav_file") == "" and route.get("state") in ("running", "finished")
    return ("", "") if left_out else None


def _has_more_channels(route: dict, live_cap: dict) -> bool | None:
    """Whether what is heard has more than two. None if nobody tells."""
    if route:
        return "surround" in route
    live = live_cap.get("live_route")
    channels = live.get("channels") if isinstance(live, dict) else None  # the plug-in knows that of a track without a conversion as well
    return channels > 2 if isinstance(channels, int) and channels > 0 else None


def _emit_single_rule(lines: list[str], inf: str, container: str, player_model: str, target: str) -> None:
    lines.append(f"{inf} {container} {player_model} {target}")
    # Raw headerless PCM cannot convey a downsampled rate in LMS strm (Squeezebox.pm always sends
    # $track->samplerate), so omit D capability on pcm rules so LMS routes downsampling to flc/wav/mp3!
    if container == "pcm":
        lines.append("\t# FT:{START=--start=%s}U:{END=--end=%u}")
        lines.append(
            f"\t[hifi-pipeline] --client $CLIENTID$ --player $PLAYER$ --in-fmt {inf} "
            f"--out-fmt pcm --in-bits $SAMPLESIZE$ --in-channels $CHANNELS$ "
            f"--file $FILE$ $START$ $END$"
        )
    else:
        # LMS limits the bitrate of a player through rules that can keep to it.
        limit, bitrate = ("B:{BITRATE=--bitrate=%B}", " $BITRATE$") if container == "mp3" else ("", "")
        lines.append(f"\t# F{limit}T:{{START=--start=%s}}U:{{END=--end=%u}}D:{{RESAMPLE=--max-rate=%d}}")
        lines.append(
            f"\t[hifi-pipeline] --client $CLIENTID$ --player $PLAYER$ --in-fmt {inf} "
            f"--out-fmt {container} --in-bits $SAMPLESIZE$ --in-channels $CHANNELS$ "
            f"--file $FILE$ $START$ $END$ $RESAMPLE${bitrate}"
        )


def emit_container_rules(lines: list[str], container: str, target: str) -> None:
    if container not in ("flc", "wav", "pcm", "dsf", "mp3"):
        container = "flc"
    for inf in LOSSLESS_INPUTS:
        _emit_single_rule(lines, inf, container, "*", target)
    lines.append("")


def build_lms_custom_convert(cfg: dict) -> str:
    lines = [
        "# Auto-generated by DSP Control Center (v5.6 — Zero-Restart Dynamic Routing)",
        "# Per-client presets & effects are resolved dynamically via --client $CLIENTID$.",
        "# Paired with HiFiDSPCaps LMS plugin for exact per-player container & rate routing.",
        "",
    ]
    presets = cfg.get("presets", {})
    bindings = cfg.get("device_bindings", {})
    def_pid = cfg.get("default_preset", "")
    # The plugin asks for the actual container for each song. WAV and FLAC already have universal rules.
    # Only DSF needs extra rules, scoped to the players that can request it.
    dsd_default = def_pid in presets and preset_output_container(presets[def_pid]) == "dsf"
    if not dsd_default:
        for mac, pid in sorted(bindings.items()):
            mac = mac.strip().lower()
            if constants.MAC_RE.fullmatch(mac) and pid in presets and preset_output_container(presets[pid]) == "dsf":
                lines.append(f"# Container override for {mac}: dsf")
                emit_container_rules(lines, "dsf", mac)

    primary = "dsf" if dsd_default else "wav"
    lines.append(f"# Universal dynamic rule (primary container={primary})")
    emit_container_rules(lines, primary, "*")
    lines.append("# Fallback FLAC rules for FLAC-only players")
    emit_container_rules(lines, "flc", "*")
    if dsd_default:
        lines.append("# Fallback WAV rules for wav-only players (full DSP + 0xFFFFFFFF streaming WAV)")
        emit_container_rules(lines, "wav", "*")
    lines.append("# Fallback PCM rules for pcm-only players (native-rate/bitdepth/channel DSP)")
    emit_container_rules(lines, "pcm", "*")
    lines.append("# Fallback MP3 rules for MP3-only players (SLIMP3 / HTTP -> DSP -> 320k MP3)")
    emit_container_rules(lines, "mp3", "*")
    emitted_wildcards = {(inf, out, "*") for inf in LOSSLESS_INPUTS for out in (primary, "flc", "wav", "pcm", "mp3")}

    lines.append("# Disable remaining competing built-in native/transcode rules so DSP is never bypassed")
    for inf, outf, ctype in constants.LMS_BUILTIN_COMPETING_RULES:
        if (inf, outf, ctype) in emitted_wildcards:
            continue
        lines.append(f"{inf} {outf} {ctype} *")
        lines.append("\t[disabled]")
    lines.append("")

    return "\n".join(lines) + "\n"


def planned_lms_custom_convert(cfg: dict) -> tuple[str, bool]:
    content = build_lms_custom_convert(cfg)
    content_bytes = content.encode("utf-8")
    old_bytes, existed = storage._read_bytes_if_present(constants.LMS_CUSTOM_CONVERT)
    changed = (not existed) or (content_bytes != old_bytes)
    return content, changed


def generate_lms_custom_convert(cfg: dict) -> tuple[str, bool]:
    content, changed = planned_lms_custom_convert(cfg)
    if changed:
        # Strict WAL marker BEFORE writing custom-convert.conf: if marker write fails,
        # abort before modifying custom-convert.conf so restart state is never lost on crash.
        storage.set_lms_restart_pending(True, strict=True)
        storage.atomic_write_bytes(constants.LMS_CUSTOM_CONVERT, content.encode("utf-8"), mode=0o644)
    return content, changed


def rules_pending(cfg: dict) -> bool:
    """Whether LMS may still convert by other rules than those of the settings."""
    try:
        return storage.is_lms_restart_pending() or planned_lms_custom_convert(cfg)[1]
    except OSError:
        return True


async def _rule_request(sess: ClientSession, action: str, timeout: float) -> dict:
    payload = {"id": 1, "method": "slim.request", "params": ["", ["hifidsp", "rules", action]]}
    try:
        async with sess.post(
            lms_state.rpc_url(), json=payload, headers=lms_state.rpc_headers(), timeout=ClientTimeout(total=timeout)
        ) as resp:
            if resp.status == 200:
                data = await resp.json()
                if isinstance(data, dict) and data.get("error") is None and isinstance(data.get("result"), dict):
                    return data["result"]
    except (ClientError, asyncio.TimeoutError, ValueError):
        pass
    return {}


async def can_reload_rules(sess: ClientSession) -> bool:
    return (await _rule_request(sess, "probe", 0.75)).get("supported") == 1


async def reload_rules(sess: ClientSession, content: str) -> bool:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return (await _rule_request(sess, digest, 2.0)).get("sha256") == digest


async def query_lms_players_strict() -> tuple[list, bool]:
    payload = {"id": 1, "method": "slim.request", "params": ["", ["players", 0, 50]]}
    try:
        async with ClientSession(timeout=ClientTimeout(total=3), headers=lms_state.rpc_headers()) as sess:
            async with sess.post(lms_state.rpc_url(), json=payload) as resp:
                if resp.status != 200:
                    return [], False
                data = await resp.json()
                if not isinstance(data, dict) or ("error" in data and data["error"] is not None):
                    return [], False
                res = data.get("result")
                if not isinstance(res, dict) or "count" not in res:
                    return [], False
                count = res["count"]
                if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                    return [], False
                if count == 0:
                    if "players_loop" in res:
                        pl = res["players_loop"]
                        if not isinstance(pl, list) or len(pl) != 0:
                            return [], False
                    return [], True
                if "players_loop" not in res:
                    return [], False
                players = res["players_loop"]
                if not isinstance(players, list) or len(players) != min(count, 50):
                    return [], False
                for p in players:
                    if not isinstance(p, dict) or not isinstance(p.get("playerid"), str) or not p["playerid"].strip():
                        return [], False
                return players, True
    except Exception:
        return [], False


async def query_lms_players() -> list:
    players, _ = await query_lms_players_strict()
    return players


def summarize_effect_status(item: dict) -> dict:
    eng = item.get("engine", "")
    cfg = item.get("config") or {}
    out = dict(item)
    out["name"] = out.get("name") or item.get("id", "")
    for key in ("name", "vendor", "official_desc"):
        if isinstance(out.get(key), str):
            out[key] = shipped(out[key])
    opt = out.pop("options", None)
    if isinstance(opt, dict) and opt.get("key"):  # what is chosen from a list without one could not be saved
        out["options"] = opt = dict(opt)
        if isinstance(opt.get("label"), str):
            opt["label"] = shipped(opt["label"])
        if isinstance(opt.get("choices"), list):
            opt["choices"] = [
                {**ch, "label": shipped(ch["label"])} if isinstance(ch, dict) and isinstance(ch.get("label"), str) else ch
                for ch in opt["choices"]
            ]
    key, configured = "", True
    if eng == "builtin_peq":
        key, hint = "file", str(cfg.get("file") or "")
        configured = os.path.isfile(hint) and os.access(hint, os.R_OK)
    elif eng == "builtin_fir":
        key, hint = "wav", str(cfg.get("wav") or "")
        configured = bool(hint) and not why_not(hint)
    elif eng == "camilladsp":
        key, hint = "config_yml", str(cfg.get("config_yml") or "")
        configured = bool(room_of(hint)[0])
        if not configured and hint == _SHIPPED_YML and not os.path.exists(hint):
            hint = ""  # nobody has filled it in
    elif eng == "sox":
        key, hint = "args", str(cfg.get("args") or "").strip()
        configured = bool(hint)
    elif eng == "cmd":
        c = cfg.get("command") or ""
        hint = " ".join(c) if isinstance(c, list) else str(c)
        configured = bool(c)
    else:
        hint = ""
    if key and not hint:
        hint = tr("Set {key} of {effect} in {file}", key=f"config.{key}", effect=item.get("id", ""), file=constants.EFFECTS_FILE)
    elif not configured:
        hint = ""  # a file that is not there or cannot be used is not shown
    out["configured"] = configured
    out["config_hint"] = hint
    return out




async def _fetch_player_status(sess: ClientSession, player_id: str) -> tuple[dict | None, bool]:
    st_req = {"id": 1, "method": "slim.request", "params": [player_id, ["status", "-", 1, "tags:uo"]]}
    async with sess.post(lms_state.rpc_url(), json=st_req) as resp:
        if resp.status != 200:
            return None, False
        st_data = await resp.json()
    if not isinstance(st_data, dict) or ("error" in st_data and st_data["error"] is not None):
        return None, False
    res = st_data.get("result")
    if not isinstance(res, dict):
        return None, False
    return res, True


def _is_truthy_can_seek(val) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return math.isfinite(float(val)) and float(val) != 0.0
    if isinstance(val, str):
        return val.strip().lower() not in ("", "0", "0.0", "false", "no", "off", "none")
    return False


def _status_track(res: dict) -> dict:
    loop = res.get("playlist_loop")
    return loop[0] if isinstance(loop, list) and loop and isinstance(loop[0], dict) else {}


def _status_track_identity(res: dict) -> tuple[str, str, str]:
    item = _status_track(res)
    return (
        str(item.get("id") or ""),
        str(item.get("url") or ""),
        str(res.get("playlist_cur_index") if res.get("playlist_cur_index") is not None else ""),
    )


async def seamless_reapply_playing_players(old_cfg: dict | None, new_cfg: dict) -> tuple[int, int]:
    """
    Re-seek ONLY currently playing, seekable players whose sync-group master's effective
    enabled DSP signature actually changed (or all playing seekable masters when recovering
    from an invalid prior profiles.json where old_cfg is None).
    Each sync group is isolated so one group timeout/failure never aborts subsequent groups,
    and track identity + strict can_seek are verified before seeking.
    Returns: (reapplied_count, failed_count)
    """
    players, players_ok = await query_lms_players_strict()
    if not players_ok:
        return 0, 1

    reapplied = 0
    failed = 0
    processed_groups: set[str] = set()
    deadline = time.monotonic() + LMS_REAPPLY_BUDGET_SEC

    async with ClientSession(timeout=ClientTimeout(total=LMS_STATUS_TIMEOUT_SEC), headers=lms_state.rpc_headers()) as sess:
        for pl in players:
            if not pl.get("connected") or not pl.get("isplaying"):
                continue
            pid = pl.get("playerid")
            if not pid:
                continue
            if time.monotonic() > deadline:
                failed += 1
                continue

            try:
                res, ok = await _fetch_player_status(sess, pid)
                if not ok or res is None:
                    failed += 1
                    continue

                sync_master = str(res.get("sync_master") or "").strip()
                target_pid = sync_master or pid
                group_key = target_pid.lower()
                if group_key in processed_groups:
                    continue
                processed_groups.add(group_key)

                # If we queried a sync slave first, fetch the master's own authoritative status/time
                master_res = res
                if target_pid.lower() != pid.lower():
                    master_res, m_ok = await _fetch_player_status(sess, target_pid)
                    if not m_ok or master_res is None:
                        failed += 1
                        continue

                # The DSP never handles lossy tracks. Seeking one would only interrupt playback.
                source = _status_track(master_res).get("type")
                if source and source not in LOSSLESS_INPUTS:
                    continue

                # Gather all active sync-group members so a slave's device_max_rates change triggers seek
                group_members = [target_pid, pid]
                slaves_raw = str(master_res.get("sync_slaves") or "")
                for sm in slaves_raw.split(","):
                    if sm.strip():
                        group_members.append(sm.strip())
                live_cap = storage.load_player_caps().get(group_key) or {}
                for sm in (live_cap.get("sync_members") or []):
                    if isinstance(sm, str) and sm.strip():
                        group_members.append(sm.strip())

                route = _running_route(group_key, live_cap)
                live_brir = _room_of(route)
                measured_room = bool(live_brir[0]) if live_brir is not None else None
                surround = _has_more_channels(route, live_cap)

                def signature(cfg):
                    return effective_dsp_signature(cfg, target_pid, group_members, measured_room=measured_room, surround=surround)

                new_sig = signature(new_cfg)
                new_brir = _extract_custom_brir_identity(new_sig)
                sig_unchanged = (
                    old_cfg is not None
                    and signature(old_cfg) == new_sig
                )
                if sig_unchanged:
                    # Detect same-name custom BRIR WAV content replacement against last applied or live sidecar SHA
                    wav_replaced = False
                    if new_brir is not None:
                        prev_brir = _LAST_APPLIED_BRIR_SHA.get(group_key)
                        if prev_brir is not None and prev_brir[0] == new_brir[0] and prev_brir[1] != new_brir[1]:
                            wav_replaced = True
                        elif live_brir is not None and live_brir[0] == new_brir[0] and live_brir[1] != new_brir[1]:
                            wav_replaced = True
                    if not wav_replaced:
                        if new_brir is not None and group_key not in _LAST_APPLIED_BRIR_SHA:
                            _remember_brir(group_key, new_brir)
                        continue

                if master_res.get("mode") != "play":
                    continue
                if not _is_truthy_can_seek(master_res.get("can_seek")):
                    continue

                cur_time = master_res.get("time")
                if cur_time is None or isinstance(cur_time, bool):
                    continue
                try:
                    t_float = float(cur_time)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(t_float):
                    continue

                # Guard against mid-query track switch when master differed from initially queried slave
                if target_pid.lower() != pid.lower():
                    orig_id = _status_track_identity(res)
                    mast_id = _status_track_identity(master_res)
                    if any(orig_id) and any(mast_id) and orig_id != mast_id:
                        continue

                seek_val = max(0.0, round(t_float, 2))
                seek_req = {"id": 2, "method": "slim.request", "params": [target_pid, ["time", seek_val]]}
                async with sess.post(lms_state.rpc_url(), json=seek_req, timeout=ClientTimeout(total=LMS_SEEK_TIMEOUT_SEC)) as resp:
                    if resp.status != 200:
                        failed += 1
                        continue
                    seek_data = await resp.json()
                if not isinstance(seek_data, dict) or ("error" in seek_data and seek_data["error"] is not None):
                    failed += 1
                    continue
                if seek_data.get("result") is None:
                    failed += 1
                    continue
                if new_brir is not None:
                    _remember_brir(group_key, new_brir)
                else:
                    _LAST_APPLIED_BRIR_SHA.pop(group_key, None)
                reapplied += 1
            except Exception as exc:
                failed += 1
                print(f"[dsp_panel] reapply failed for player {pid}: {type(exc).__name__}: {exc}", file=sys.stderr)
    return reapplied, failed
