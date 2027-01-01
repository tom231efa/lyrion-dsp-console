"""Live per-player telemetry & output route API (/api/live) with strict generation & freshness guards."""

import asyncio
import os
from pathlib import Path
import time

from aiohttp import ClientSession, ClientTimeout, web

from . import constants, filter_styles, lms_bridge, lms_state, lufs_api, storage
from .i18n import shipped
from .live_sanitize import (
    _HEX32_RE,
    _SAFE_ID_RE,
    _VALID_HYPER_OUT_FMTS,
    _VALID_IN_FMTS,
    _VALID_NATIVE_KINDS,
    _VALID_OUT_FMTS,
    _VALID_SCAN_STATES,
    _VALID_SIDECAR_KINDS,
    _VALID_UNREPORTED_EFFECTS,
    _extract_track_info,
    _lookup_preset_name,
    _mac12,
    _resolve_preset_id,
    _safe_int,
    _safe_nonneg_int,
    _safe_num,
    _safe_strict_int,
    _sanitize_fmt,
    _sanitize_str,
    _sanitize_telemetry,
    _tracks_verified_same,
    _validate_and_sanitize_telemetry,
)

_VALID_MP3_WIRE_RATES = {8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000}
_VALID_PCM_WIRE_BITS = {8, 16, 24, 32}
_VALID_DSD_48K_RATES = {3072000, 6144000, 12288000, 24576000}
_VALID_DSD_44K_RATES = {2822400, 5644800, 11289600, 22579200}

_LIVE_SEQ = 0
_MAX_SIDECAR_BYTES = 65536
_LAST_TEL_SEQ: dict[tuple[str, str], int] = {}
_LIVE_INFLIGHT: asyncio.Task | None = None
# Several open pages share one snapshot instead of querying LMS once each.
LIVE_REUSE_SEC = 0.8
_LIVE_RECENT: tuple[float, dict] | None = None


def _read_bounded_json(path: Path) -> tuple[dict | None, float | None]:
    """Read a small regular non-symlink JSON object with strict O_NOFOLLOW, size cap & duplicate-key rejection."""
    try:
        if path.is_symlink():
            return None, None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(path), flags)
        try:
            st = os.fstat(fd)
            if not os.path.isfile(path) or st.st_size <= 0 or st.st_size > _MAX_SIDECAR_BYTES:
                return None, None
            raw = os.read(fd, _MAX_SIDECAR_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) <= 0 or len(raw) > _MAX_SIDECAR_BYTES:
            return None, None
        data = storage.loads_strict_unique_json(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None, None
        return data, st.st_mtime
    except Exception:
        return None, None


def _read_sidecar(path: Path) -> tuple[dict | None, float | None]:
    """What the pipeline tells about a route, together with the speed of the DSD modulator, which has a file of its own."""
    sidecar, mtime = _read_bounded_json(path)
    if sidecar and sidecar.get("dsd_out_rate"):
        sidecar["dsd_speed"] = (_read_bounded_json(path.with_name(path.name.replace("route_", "speed_")))[0] or {}).get("dsd_speed")
    return sidecar, mtime


async def _rpc_call(sess: ClientSession, target: str, cmd: list, timeout_sec: float = 0.7) -> dict | None:
    payload = {"id": 1, "method": "slim.request", "params": [target, cmd]}
    try:
        async with sess.post(
            lms_state.rpc_url(), json=payload, headers=lms_state.rpc_headers(), timeout=ClientTimeout(total=timeout_sec)
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            if not isinstance(data, dict) or data.get("error") is not None:
                return None
            res = data.get("result")
            return res if isinstance(res, dict) else None
    except Exception:
        return None


def _load_scanner_summary() -> dict:
    doc, _ = _read_bounded_json(constants.LUFS_SCAN_STATUS_FILE)
    summary: dict[str, object] = {
        "state": "idle",
        "discovered": 0,
        "queued": 0,
        "measured": 0,
        "reused": 0,
        "failed": 0,
        "updated_at": 0,
    }
    if isinstance(doc, dict):
        st_s = doc.get("state")
        if isinstance(st_s, str) and st_s in _VALID_SCAN_STATES:
            summary["state"] = st_s
        for k in ("discovered", "queued", "measured", "reused", "failed", "updated_at"):
            iv = _safe_strict_int(doc.get(k))
            if iv is not None and iv >= 0:
                summary[k] = iv
    # A scanner that was killed leaves its last state behind.
    if summary["state"] in ("discovering", "running") and not lufs_api._is_scanner_locked():
        summary["state"] = "idle"
    return summary


def _sidecar_version_tuple(sc: dict | None) -> tuple:
    if not isinstance(sc, dict):
        return ()
    return (
        sc.get("schema"),
        sc.get("state"),
        sc.get("kind"),
        sc.get("route_id"),
        sc.get("stream_id"),
        sc.get("updated_mono_ms"),
    )


def _merge_live_telemetry(
    mac: str,
    mode: str,
    track: dict,
    cap_entry: dict,
    rt_cfg: dict | None,
    now_wall_ms: int,
    now_mono_ms: int,
    *,
    prefetched: dict | None = None,
) -> tuple[dict | None, dict | None, bool, int | None, str]:
    """Validate route + sidecar + telemetry strictly. Returns (route, telemetry, fresh, age_ms, reason)."""
    if mode not in ("play", "pause"):
        return None, None, False, None, "stopped"
    if not track["id"] and not track["url_sha"]:
        return None, None, False, None, "missing_track"

    lr = cap_entry.get("live_route")
    if not isinstance(lr, dict):
        return None, None, False, None, "no_live_route"

    epoch = lr.get("epoch")
    if not isinstance(epoch, str) or not _SAFE_ID_RE.fullmatch(epoch):
        return None, None, False, None, "missing_epoch"

    if "generation" not in lr:
        return None, None, False, None, "invalid_generation"
    gen = _safe_strict_int(lr.get("generation"))
    if gen is None or gen < 0:
        return None, None, False, None, "invalid_generation"

    lr_tid = str(lr.get("track_id") or "")
    lr_sha = str(lr.get("track_url_sha") or "")
    if track["id"] and lr_tid and track["id"] != lr_tid:
        return None, None, False, None, "track_mismatch"
    if track["url_sha"] and lr_sha and track["url_sha"] != lr_sha:
        return None, None, False, None, "url_mismatch"
    has_common_id = bool(
        (track["id"] and lr_tid and track["id"] == lr_tid)
        or (track["url_sha"] and lr_sha and track["url_sha"] == lr_sha)
    )
    if not has_common_id:
        return None, None, False, None, "unverified_track"

    kind = str(lr.get("kind") or "")
    fmt = _sanitize_fmt(lr.get("format"), _VALID_OUT_FMTS) or ""
    in_type = _sanitize_fmt(lr.get("in_type"), _VALID_IN_FMTS) or track["type"] or ""
    pid = lr.get("preset_id")
    pid_s = pid if (isinstance(pid, str) and _SAFE_ID_RE.fullmatch(pid)) else ""
    route_id = str(lr.get("route_id") or "")
    stream_id = str(lr.get("stream_id") or "")
    is_native_dsd = bool(lr.get("native_dsd") in (True, 1))

    if kind in _VALID_NATIVE_KINDS or (not kind and is_native_dsd):
        nat_kind = kind or ("native_dsf" if fmt == "dsf" else ("native_dff" if fmt == "dff" else "native_flac"))
        # Preserve unknown bit depth (0) when native PCM/FLAC samplesize is absent
        out_bits = 1 if nat_kind in ("native_dsf", "native_dff") else (track["samplesize"] or 0)
        lr_sr = _safe_nonneg_int(lr.get("samplerate"), 0) or 0
        route_info = {
            "kind": nat_kind,
            "format": fmt or in_type,
            "in_type": in_type,
            "source_rate": track["samplerate"] or lr_sr,
            "out_rate": track["samplerate"] or lr_sr,
            "dsd_out_rate": (track["samplerate"] or lr_sr) if nat_kind in ("native_dsf", "native_dff") else 0,
            "out_bits": out_bits,
            "native_passthrough": True,
            "preset_id": pid_s,
            "generation": gen,
            "stream_short": stream_id[:8] if _HEX32_RE.fullmatch(stream_id) else "",
        }
        if mode == "pause":
            return route_info, None, False, None, "paused"
        return route_info, None, True, 0, "native_passthrough"

    if kind != "hyper":
        return None, None, False, None, "kind_mismatch"
    if not fmt or fmt not in _VALID_HYPER_OUT_FMTS:
        return None, None, False, None, "invalid_route_format"
    if not pid_s:
        return None, None, False, None, "missing_preset_id"

    mac12 = _mac12(mac)
    tel_dir = constants.PLAYER_CAPS_FILE.parent
    if not mac12 or not _HEX32_RE.fullmatch(stream_id) or not _HEX32_RE.fullmatch(route_id):
        return None, None, False, None, "pending_stream_id"

    sc_path = tel_dir / f"route_{mac12}_{stream_id}.json"
    sc_changed = False
    if prefetched is not None and (mac12, stream_id) in prefetched:
        sidecar, _sc_mtime, pf_tel, pf_tel_mtime, sc_changed = prefetched[(mac12, stream_id)]
    else:
        sidecar, _sc_mtime = _read_sidecar(sc_path)
        pf_tel, pf_tel_mtime = None, None
    if not sidecar:
        return (
            {
                "kind": "hyper",
                "format": fmt,
                "in_type": in_type,
                "source_rate": track["samplerate"],
                "out_rate": 0,
                "dsd_out_rate": 0,
                "out_bits": 0,
                "native_passthrough": False,
                "preset_id": pid_s,
                "generation": gen,
                "stream_short": stream_id[:8],
            },
            None,
            False,
            None,
            "awaiting_sidecar",
        )

    if sc_changed:
        return None, None, False, None, "switching"

    sc_schema = sidecar.get("schema")
    if isinstance(sc_schema, bool) or sc_schema != 1:
        return None, None, False, None, "sidecar_bad_schema"
    if sidecar.get("stream_id") != stream_id or sidecar.get("client_mac12") != mac12:
        return None, None, False, None, "sidecar_identity_mismatch"
    if sidecar.get("route_id") != route_id:
        return None, None, False, None, "sidecar_route_mismatch"
    sc_pid = sidecar.get("preset_id")
    if not isinstance(sc_pid, str) or not _SAFE_ID_RE.fullmatch(sc_pid) or sc_pid != pid_s:
        return None, None, False, None, "sidecar_preset_mismatch"

    sc_kind = sidecar.get("kind")
    if not isinstance(sc_kind, str) or sc_kind not in _VALID_SIDECAR_KINDS:
        return None, None, False, None, "sidecar_invalid_kind"
    allowed_out_fmts = _VALID_HYPER_OUT_FMTS if sc_kind == "hyper" else _VALID_OUT_FMTS
    sc_out_fmt = _sanitize_fmt(sidecar.get("out_fmt"), allowed_out_fmts)
    sc_in_fmt = _sanitize_fmt(sidecar.get("in_fmt"), _VALID_IN_FMTS)
    if sc_out_fmt is None or sc_in_fmt is None:
        return None, None, False, None, "sidecar_invalid_format"
    if sc_kind == "hyper" and fmt and sc_out_fmt != fmt:
        return None, None, False, None, "sidecar_format_mismatch"

    sc_raw_rate = _safe_nonneg_int(sidecar.get("raw_rate"), track["samplerate"])
    sc_dec_rate = _safe_nonneg_int(sidecar.get("dec_rate"), 0)
    sc_out_rate = _safe_nonneg_int(sidecar.get("out_rate"), 0)
    sc_eng_rate = _safe_nonneg_int(sidecar.get("engine_out_rate"), 0)
    sc_eng_bits = _safe_nonneg_int(sidecar.get("engine_out_bits"), 0)
    sc_dsd_rate = _safe_nonneg_int(sidecar.get("dsd_out_rate"), 0)
    sc_out_bits = _safe_nonneg_int(sidecar.get("out_bits"), 0)
    sc_ratio = _safe_nonneg_int(sidecar.get("ratio"), 1)
    if None in (sc_raw_rate, sc_dec_rate, sc_out_rate, sc_eng_rate, sc_eng_bits, sc_dsd_rate, sc_out_bits, sc_ratio):
        return None, None, False, None, "sidecar_invalid_rate"

    sc_state = str(sidecar.get("state") or "")
    if sc_kind == "hyper" and sc_state in ("running", "finished"):
        if sidecar.get("dec_rate") is None or sc_dec_rate < 8000 or sc_dec_rate > 768000:
            return None, None, False, None, "sidecar_invalid_rate"
        if sidecar.get("ratio") is None or sc_ratio not in (1, 2, 4, 8, 16):
            return None, None, False, None, "sidecar_invalid_rate"
        if sc_dec_rate * sc_ratio > 768000:
            return None, None, False, None, "sidecar_invalid_rate"
        if sidecar.get("engine_out_rate") is None or sc_eng_rate < 8000 or sc_eng_rate > 768000 or sc_eng_rate != sc_dec_rate * sc_ratio:
            return None, None, False, None, "sidecar_invalid_rate"
        if sidecar.get("engine_out_bits") is None or sc_eng_bits not in (24, 32):
            return None, None, False, None, "bits_mismatch"
        if sidecar.get("out_rate") is None:
            return None, None, False, None, "sidecar_invalid_rate"
        if sidecar.get("out_bits") is None:
            return None, None, False, None, "bits_mismatch"
        if sc_out_fmt == "dsf":
            sc_is_dsd_in = (sc_in_fmt in ("dsf", "dff")) or (sc_raw_rate >= 2822400)
            if sc_raw_rate > 0:
                sc_is_441 = (sc_raw_rate in (11025, 22050) or sc_raw_rate % 44100 == 0) if not sc_is_dsd_in else (sc_raw_rate % 48000 != 0)
                expected_dsd = _VALID_DSD_44K_RATES if sc_is_441 else _VALID_DSD_48K_RATES
            else:
                expected_dsd = _VALID_DSD_48K_RATES if (sc_eng_rate % 48000 == 0) else _VALID_DSD_44K_RATES
            if sc_eng_bits != 24:
                return None, None, False, None, "bits_mismatch"
            if sc_dsd_rate not in expected_dsd or sc_out_rate != sc_eng_rate or sc_out_bits != 1:
                return None, None, False, None, "sidecar_invalid_rate"
        else:
            if sc_dsd_rate != 0:
                return None, None, False, None, "sidecar_invalid_rate"
            if sc_out_fmt == "mp3":
                if sc_eng_bits != 24:
                    return None, None, False, None, "bits_mismatch"
                if sc_ratio != 1 or sc_eng_rate > 48000 or sc_out_rate not in _VALID_MP3_WIRE_RATES or sc_out_bits != 0:
                    return None, None, False, None, "sidecar_invalid_rate"
            elif sc_out_fmt == "pcm":
                if sc_ratio != 1 or sc_out_rate != sc_eng_rate:
                    return None, None, False, None, "rate_mismatch"
                if sc_out_bits not in _VALID_PCM_WIRE_BITS:
                    return None, None, False, None, "bits_mismatch"
            elif sc_out_fmt == "flc":
                if sc_out_rate != sc_eng_rate or sc_out_rate > 384000:
                    return None, None, False, None, "sidecar_invalid_rate"
                if sc_eng_bits != 24 or sc_out_bits != 24:
                    return None, None, False, None, "bits_mismatch"
            else:
                if sc_out_rate != sc_eng_rate:
                    return None, None, False, None, "rate_mismatch"
                if sc_out_bits not in (24, 32):
                    return None, None, False, None, "bits_mismatch"
    sc_native = sc_kind in ("pipe_copy_dsf", "pipe_copy_flac")

    sc_dsd_mod, sc_dsd_speed = "", None
    if sc_kind == "hyper" and sc_out_fmt == "dsf":
        sc_dsd_speed = _safe_num(sidecar.get("dsd_speed"))
        raw_mod = sidecar.get("dsd_modulator")
        if isinstance(raw_mod, str) and raw_mod in constants.VALID_DSD_MODULATORS:
            sc_dsd_mod = raw_mod
    sc_declip_on = (sidecar.get("declip_active") is True) if sc_kind == "hyper" else False
    raw_dbyp = sidecar.get("declip_bypass_reason")
    sc_declip_byp = raw_dbyp if (
        isinstance(raw_dbyp, str)
        and raw_dbyp in ("", "dsd_input", "multichannel_pcm", "unknown_channels", "non_stereo_source", "high_sample_rate", "external_pre_stage")
    ) else ""

    raw_more = sidecar.get("unreported_effects")
    known_more = isinstance(raw_more, list) and all(isinstance(x, str) and x in _VALID_UNREPORTED_EFFECTS for x in raw_more)

    route_info = {
        "kind": sc_kind,
        "format": sc_out_fmt,
        "in_type": sc_in_fmt,
        "source_rate": sc_raw_rate or track["samplerate"],
        "dec_rate": sc_dec_rate,
        "out_rate": sc_out_rate,
        "dsd_out_rate": sc_dsd_rate,
        "out_bits": sc_out_bits,
        "ratio": sc_ratio or 1,
        "native_passthrough": sc_native,
        "preset_id": sc_pid,
        "generation": gen,
        "stream_short": stream_id[:8],
        "decode_method": _sanitize_str(sidecar.get("loudness_method"), 64) or "",
        "dsd_modulator": sc_dsd_mod,
        "dsd_speed": sc_dsd_speed if sc_dsd_speed and 0 < sc_dsd_speed < 1e6 else None,
        "declip_active": sc_declip_on,
        "declip_bypass_reason": sc_declip_byp,
        "unreported_effects": raw_more if known_more else None,
        "filter_names": filter_styles.known_names(sidecar.get("filter_names")),
    }

    if sc_state in ("error", "interrupted") or sc_kind == "error":
        return route_info, None, False, None, "stream_error"
    if sc_state not in ("running", "finished") or sc_kind == "starting":
        return route_info, None, False, None, "starting"
    if sc_native or sc_kind != "hyper":
        if mode == "pause":
            return route_info, None, False, None, "paused"
        return route_info, None, True, 0, ("pipe_passthrough" if sc_native else sc_kind)

    tel_path = tel_dir / f"telemetry_client_{mac12}_{stream_id}.json"
    if prefetched is not None and (mac12, stream_id) in prefetched:
        tel, tel_mtime = pf_tel, pf_tel_mtime
    else:
        tel, tel_mtime = _read_bounded_json(tel_path)
    if not tel:
        return route_info, None, False, None, "awaiting_telemetry"

    if tel.get("stream_id") != stream_id or tel.get("client_mac") != mac12:
        return route_info, None, False, None, "telemetry_identity_mismatch"
    if tel.get("route_id") != route_id:
        return route_info, None, False, None, "telemetry_route_mismatch"
    if tel.get("preset_id") != sc_pid:
        return route_info, None, False, None, "telemetry_preset_mismatch"

    tel_state = str(tel.get("tel_state") or "")
    if tel_state not in ("running", "final"):
        return route_info, None, False, None, "stream_error"
    if sc_state == "finished" and tel_state != "final":
        return route_info, None, False, None, "state_mismatch"

    tel_seq = _safe_strict_int(tel.get("tel_seq"))
    if tel_seq is None or tel_seq < 0:
        return route_info, None, False, None, "missing_seq"
    seq_key = (mac12, stream_id)
    prev_seq = _LAST_TEL_SEQ.get(seq_key)
    if prev_seq is not None and tel_seq < prev_seq:
        return route_info, None, False, None, "seq_regression"

    tel_mono = _safe_strict_int(tel.get("tel_mono_ms"))
    if tel_mono is None:
        tel_mono = _safe_strict_int(tel.get("ts_mono_ms"))
    if tel_mono is None or tel_mono <= 0:
        return route_info, None, False, None, "missing_timestamp"

    started_mono = _safe_strict_int(sidecar.get("started_mono_ms"))
    if started_mono is None or started_mono <= 0:
        return route_info, None, False, None, "sidecar_missing_timestamp"
    if tel_mono < started_mono - 1000:
        return route_info, None, False, None, "telemetry_before_start"

    mtime_age = int((time.time() - tel_mtime) * 1000) if tel_mtime is not None else None
    if mtime_age is None or mtime_age < -2000:
        return route_info, None, False, None, "clock_skew"
    mono_age = now_mono_ms - tel_mono
    if mono_age < -2000:
        return route_info, None, False, None, "clock_skew"

    age_ms = max(0, mono_age, mtime_age)
    # The last report stands for the rest of the track, which the player may hear minutes later. Before it the engine is silent
    # while it hands over the end that its filters still held, up to 15 s of music, and while a paused player takes nothing.
    if tel_state == "running" and mode == "play" and age_ms > 20000:
        return route_info, None, False, age_ms, "stale"

    # Cross-check engine/wire rates, ratio, and bit depth consistency between sidecar and telemetry
    tel_out_rate = _safe_strict_int(tel.get("out_rate"))
    if tel_out_rate is None or tel_out_rate < 8000 or tel_out_rate > 768000:
        return route_info, None, False, None, "telemetry_invalid_rate"
    if sc_out_fmt in ("wav", "flc", "pcm") and sc_out_rate and sc_out_rate > 0 and tel_out_rate != sc_out_rate:
        return route_info, None, False, None, "rate_mismatch"
    if sc_eng_rate and sc_eng_rate > 0 and tel_out_rate != sc_eng_rate:
        return route_info, None, False, None, "rate_mismatch"
    tel_in_rate = _safe_strict_int(tel.get("in_rate"))
    if tel_in_rate is None or tel_in_rate < 8000 or tel_in_rate > 768000 or tel_in_rate != sc_dec_rate:
        return route_info, None, False, None, "rate_mismatch"
    tel_ratio = _safe_strict_int(tel.get("ratio"))
    if tel_ratio not in (1, 2, 4, 8, 16) or tel_ratio != sc_ratio or tel_in_rate * tel_ratio != tel_out_rate:
        return route_info, None, False, None, "rate_mismatch"
    tel_out_bits = _safe_strict_int(tel.get("out_bits"))
    if tel_out_bits not in (24, 32) or tel_out_bits != sc_eng_bits:
        return route_info, None, False, None, "bits_mismatch"
    if sc_out_fmt in ("wav", "flc") and tel_out_bits != sc_out_bits:
        return route_info, None, False, None, "bits_mismatch"

    # Validate & sanitize ALL telemetry fields BEFORE committing monotonic tel_seq
    clean_tel, san_err = _validate_and_sanitize_telemetry(tel, sidecar)
    if clean_tel is None:
        return route_info, None, False, None, san_err

    _LAST_TEL_SEQ[seq_key] = tel_seq
    if len(_LAST_TEL_SEQ) > 256:
        _LAST_TEL_SEQ.pop(next(iter(_LAST_TEL_SEQ)))

    reason = "paused" if mode == "pause" else ("buffered_final" if tel_state == "final" else "live")
    return route_info, clean_tel, True, age_ms, reason


def _lr_switch_tuple(lr: object) -> tuple:
    if not isinstance(lr, dict):
        return ()
    return (
        lr.get("epoch"),
        lr.get("generation"),
        lr.get("route_id"),
        lr.get("stream_id"),
    )


def _read_live_disk_bundle(caps_a: dict, tel_dir: Path) -> tuple[dict, dict, dict, str, dict | None, bool | None]:
    """Read sidecars (bracketed before/after telemetry), caps_b, scanner summary & profiles off the event loop."""
    prefetched: dict[tuple[str, str], tuple[dict | None, float | None, dict | None, float | None, bool]] = {}
    for cmac, cinfo in caps_a.items():
        if not isinstance(cmac, str) or not isinstance(cinfo, dict):
            continue
        lr = cinfo.get("live_route")
        if not isinstance(lr, dict):
            continue
        m12 = _mac12(cmac)
        sid = str(lr.get("stream_id") or "")
        if not m12 or not _HEX32_RE.fullmatch(sid) or (m12, sid) in prefetched:
            continue
        sc_p = tel_dir / f"route_{m12}_{sid}.json"
        sc1, sc1_m = _read_sidecar(sc_p)
        tl, tl_m = _read_bounded_json(tel_dir / f"telemetry_client_{m12}_{sid}.json")
        sc_changed = False
        if sc1 is not None:
            sc2, _sc2_m = _read_bounded_json(sc_p)
            if _sidecar_version_tuple(sc1) != _sidecar_version_tuple(sc2):
                sc_changed = True
        prefetched[(m12, sid)] = (sc1, sc1_m, tl, tl_m, sc_changed)

    caps_b = storage.load_player_caps()
    scanner = _load_scanner_summary()
    rt_cfg: dict | None = None
    rules_pending: bool | None = None
    config_rev = ""
    try:
        raw_b, existed = storage._read_bytes_if_present(constants.PROFILES_FILE)
        if existed and raw_b is not None:
            config_rev = storage._digest_bytes_state(raw_b, existed)[:16]  # begins the `config_digest` of /api/state
            parsed = storage.loads_strict_unique_json(raw_b.decode("utf-8"))
            if isinstance(parsed, dict):
                rt_cfg = parsed
                rules_pending = lms_bridge.rules_pending(parsed)
    except Exception:
        pass
    return prefetched, caps_b, scanner, config_rev, rt_cfg, rules_pending


def _sync_members_set(cap: object) -> set[str]:
    if not isinstance(cap, dict):
        return set()
    sm = cap.get("sync_members")
    if not isinstance(sm, list):
        return set()
    return {str(x).strip().lower() for x in sm if isinstance(x, str) and str(x).strip()}


async def _collect_live_snapshot(sess: ClientSession) -> dict:
    global _LIVE_SEQ
    _LIVE_SEQ += 1
    seq = _LIVE_SEQ
    now_wall_ms = int(time.time() * 1000)
    now_mono_ms = int(time.monotonic() * 1000)

    caps_a = await asyncio.to_thread(storage.load_player_caps)

    partial = False
    pl_res = await _rpc_call(sess, "", ["players", 0, 50], timeout_sec=0.7)
    raw_players = (pl_res.get("players_loop") or []) if isinstance(pl_res, dict) else []
    if pl_res is None:
        partial = True

    sem = asyncio.Semaphore(4)

    async def _query_one(pl: dict) -> tuple[dict, dict | None]:
        pid = str(pl.get("playerid") or "")
        if not pid or not pl.get("connected"):
            return pl, None
        async with sem:
            st = await _rpc_call(sess, pid, ["status", "-", 1, "tags:rToualcK"], timeout_sec=0.7)
            return pl, st

    results = await asyncio.gather(*(_query_one(p) for p in raw_players if isinstance(p, dict)))

    tel_dir = constants.PLAYER_CAPS_FILE.parent
    prefetched, caps_b, scanner_sum, config_rev, rt_cfg, rules_pending = await asyncio.to_thread(
        _read_live_disk_bundle, caps_a, tel_dir
    )

    track_by_mac: dict[str, dict] = {}
    mode_by_mac: dict[str, str] = {}
    for pl, st in results:
        m = str(pl.get("playerid") or "").strip().lower()
        if not m:
            continue
        conn = bool(pl.get("connected"))
        if conn and st is None:
            partial = True
        mode_by_mac[m] = "offline" if not conn else ("unknown" if st is None else str(st.get("mode") or "stop").lower())
        if isinstance(st, dict):
            track_by_mac[m] = _extract_track_info(st)

    raw_dev_rates = rt_cfg.get("device_max_rates") if isinstance(rt_cfg, dict) else None
    dev_rates = raw_dev_rates if isinstance(raw_dev_rates, dict) else {}
    dev_rates_lc = {
        k.strip().lower(): int(v)
        for k, v in dev_rates.items()
        if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v > 0
    }

    # Pass 1: Evaluate all non-slave players (masters & standalone) with per-player error isolation
    eval_by_mac: dict[str, tuple[dict | None, dict | None, bool, int | None, str, str, str]] = {}
    for pl, st in results:
        mac = str(pl.get("playerid") or "").strip().lower()
        if not mac:
            continue
        sync_master = str((st or {}).get("sync_master") or "").strip().lower()
        if sync_master and sync_master != mac:
            continue
        cfg_pid, cfg_pname = _resolve_preset_id(rt_cfg, mac)
        try:
            mode = mode_by_mac.get(mac, "offline")
            track = track_by_mac.get(mac) or _extract_track_info({})
            cap_a = caps_a.get(mac) if isinstance(caps_a.get(mac), dict) else {}
            cap_b = caps_b.get(mac) if isinstance(caps_b.get(mac), dict) else {}
            switched = _lr_switch_tuple(cap_a.get("live_route")) != _lr_switch_tuple(cap_b.get("live_route"))

            if mode == "unknown":
                route_info, tel_info, fresh, age_ms, reason = None, None, False, None, "status_unavailable"
            elif switched:
                route_info, tel_info, fresh, age_ms, reason = None, None, False, None, "switching"
            else:
                route_info, tel_info, fresh, age_ms, reason = _merge_live_telemetry(
                    mac, mode, track, cap_b, rt_cfg, now_wall_ms, now_mono_ms, prefetched=prefetched
                )
            run_pid = (route_info or {}).get("preset_id") or ""
            if run_pid:
                eff_pid = run_pid
                eff_pname = _lookup_preset_name(rt_cfg, run_pid)
            else:
                eff_pid, eff_pname = cfg_pid, cfg_pname
            eval_by_mac[mac] = (route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname)
        except Exception:
            eval_by_mac[mac] = (None, None, False, None, "eval_error", cfg_pid, cfg_pname)

    # Pass 2: Build output list; sync slaves inherit ONLY when BOTH master and slave are playing & synced in caps_a & caps_b
    players_out: list[dict] = []
    for pl, st in results:
        mac = str(pl.get("playerid") or "").strip().lower()
        if not mac:
            continue
        connected = bool(pl.get("connected"))
        mode = mode_by_mac.get(mac, "offline")
        cap_a = caps_a.get(mac) if isinstance(caps_a.get(mac), dict) else {}
        cap_b = caps_b.get(mac) if isinstance(caps_b.get(mac), dict) else {}
        sync_master = str((st or {}).get("sync_master") or "").strip().lower()
        track = track_by_mac.get(mac) or _extract_track_info({})

        if sync_master and sync_master != mac:
            cfg_pid, cfg_pname = _resolve_preset_id(rt_cfg, sync_master)
            m_mode = mode_by_mac.get(sync_master, "offline")
            m_members_a = _sync_members_set(caps_a.get(sync_master))
            s_members_a = _sync_members_set(cap_a)
            m_members_b = _sync_members_set(caps_b.get(sync_master))
            s_members_b = _sync_members_set(cap_b)
            synced_stable = (
                mac in m_members_a and sync_master in s_members_a
                and mac in m_members_b and sync_master in s_members_b
            )
            m_track = track_by_mac.get(sync_master) or _extract_track_info({})
            m_eval = eval_by_mac.get(sync_master)
            same_track, track_err = _tracks_verified_same(m_track, track)

            if mode == "unknown":
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, "status_unavailable", cfg_pid, cfg_pname
                )
            elif mode == "pause":
                unprocessed = m_eval is not None and m_eval[4] == "no_live_route"
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, "no_live_route" if unprocessed else "paused", cfg_pid, cfg_pname
                )
            elif mode != "play":
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, "stopped", cfg_pid, cfg_pname
                )
            elif m_mode != "play":
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, "master_not_playing", cfg_pid, cfg_pname
                )
            elif not synced_stable:
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, "sync_detached", cfg_pid, cfg_pname
                )
            elif not track["id"] and not track["url_sha"]:
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, "missing_track", cfg_pid, cfg_pname
                )
            elif m_eval is None or not m_eval[2] or m_eval[0] is None:
                m_reason = m_eval[4] if m_eval is not None else "master_unverified"
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, m_reason, cfg_pid, cfg_pname
                )
            elif not same_track:
                route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = (
                    None, None, False, None, track_err, cfg_pid, cfg_pname
                )
            else:
                m_route, m_tel, m_fresh, m_age, m_reason, m_pid, m_pname = m_eval
                route_info = dict(m_route)
                route_info["shared_from"] = sync_master
                tel_info = dict(m_tel) if isinstance(m_tel, dict) else None
                fresh, age_ms, reason, eff_pid, eff_pname = m_fresh, m_age, m_reason, m_pid, m_pname
        else:
            route_info, tel_info, fresh, age_ms, reason, eff_pid, eff_pname = eval_by_mac[mac]

        hw_max = _safe_nonneg_int(cap_b.get("max_rate"), 0) or 0
        grp_max = _safe_nonneg_int(cap_b.get("group_max_rate"), 0) or hw_max
        man_cap = dev_rates_lc.get(mac, 0)
        eff_cap_candidates = [x for x in (hw_max, grp_max, man_cap) if x > 0]
        eff_max_rate = min(eff_cap_candidates) if eff_cap_candidates else 0

        vol_raw = (st or {}).get("mixer volume")
        volume = _safe_int(vol_raw)
        if volume is None:
            volume = _safe_int(cap_b.get("volume"))

        players_out.append({
            "id": mac,
            "name": str(pl.get("name") or mac),
            "model": str(pl.get("model") or cap_b.get("model") or ""),
            "ip": str(pl.get("ip") or ""),
            "connected": connected,
            "mode": mode,
            "sync_master": sync_master or None,
            "preset_id": eff_pid,
            "preset_name": shipped(eff_pname, "preset"),
            "max_rate": hw_max,
            "group_max_rate": grp_max,
            "effective_max_rate": eff_max_rate,
            "time": _safe_num((st or {}).get("time")),
            "duration": _safe_num((st or {}).get("duration")),
            "volume": volume,
            "track": {
                "id": track["id"],
                "index": track["index"],
                "title": track["title"],
                "artist": track["artist"],
                "album": track["album"],
                "cover": track["cover"],
                "type": track["type"],
                "samplerate": track["samplerate"],
                "samplesize": track["samplesize"],
                "channels": track["channels"],
            },
            "route": route_info,
            "fresh": fresh,
            "age_ms": age_ms,
            "freshness_reason": reason,
            "telemetry": filter_styles.with_title(tel_info, route_info),
        })

    return {
        "schema": 1,
        "seq": seq,
        "server_ms": now_wall_ms,
        "config_revision": config_rev,
        "restart_pending": rules_pending,
        "partial": partial,
        "players": players_out,
        "player_caps": {
            m: {k: v for k, v in cap.items() if k not in ("live_route", "formats")}
            for m, cap in caps_b.items() if isinstance(cap, dict)
        },
        "scanner": scanner_sum,
    }


async def api_live(request: web.Request) -> web.Response:
    global _LIVE_INFLIGHT, _LIVE_RECENT
    if _LIVE_RECENT is not None and time.monotonic() - _LIVE_RECENT[0] < LIVE_REUSE_SEC:
        return web.json_response(_LIVE_RECENT[1], headers={"Cache-Control": "no-store"})
    sess: ClientSession | None = request.app.get("http_client")
    owns_sess = sess is None
    if owns_sess:
        sess = ClientSession(timeout=ClientTimeout(total=1.2))
    try:
        assert sess is not None
        task = _LIVE_INFLIGHT
        owner = False
        if task is None or task.done():
            owner = True
            task = asyncio.create_task(_collect_live_snapshot(sess))
            _LIVE_INFLIGHT = task
        try:
            payload = await asyncio.shield(task)
            if owner:
                _LIVE_RECENT = (time.monotonic(), payload)
        finally:
            if owner and _LIVE_INFLIGHT is task:
                _LIVE_INFLIGHT = None
    finally:
        if owns_sess and sess is not None:
            await sess.close()

    return web.json_response(payload, headers={"Cache-Control": "no-store"})
