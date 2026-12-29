"""BRIR custom WAV/SOFA management & preview API (re-exports LUFS API for compatibility)."""

import asyncio
from collections import OrderedDict
import json
import math
from pathlib import Path

from aiohttp import web

from . import brir_files, constants, lufs_api, sofa_import, storage, upload_parts
from .brir_files import (
    _ALL_BRIR_CHECK_RATES,
    _MAX_WAV_BYTES,
    _MAX_WAV_CHUNKS,
    _VALID_BRIR_CHANNELS,
    _find_saved_brir_references_sync,
    _inspect_wav_file_sync,
    _inspect_wav_header,
    _list_brir_files_sync,
    stage_validate_and_publish_wav,
)
from .effective_rules import _is_safe_brir_wav
from .i18n import shipped, tr
from .lufs_api import (
    _ACTIVE_SCAN_META,
    _SCAN_LOCK_FILE,
    _get_scan_launch_lock,
    _is_scanner_locked,
    _load_lufs_db_counts,
    _read_lufs_status_sync,
    api_lufs_scan,
    api_lufs_status,
)

_VALID_PREVIEW_RATES = set(_ALL_BRIR_CHECK_RATES)
_PREVIEW_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_PREVIEW_CACHE_MAX = 32
_PREVIEW_INFLIGHT: dict[tuple, asyncio.Task] = {}
_PREVIEW_SEM: asyncio.Semaphore | None = None


def _get_preview_sem() -> asyncio.Semaphore:
    global _PREVIEW_SEM
    if _PREVIEW_SEM is None:
        _PREVIEW_SEM = asyncio.Semaphore(2)
    return _PREVIEW_SEM


def _round_half_up_2(val: float) -> float:
    return math.floor(float(val) * 100.0 + 0.5) / 100.0


async def _run_engine_preview(
    room: str,
    wav_file: str,
    ang: float,
    rate: int,
    *,
    timeout_sec: float = 15.0,
    brir_dir: Path | None = None,
    head: str = "ku100",
) -> tuple[int, dict | None, str]:
    """Run hyper-sinc --brir-preview bounded by global semaphore with guaranteed process kill/reap."""
    if not constants.HYPER_SINC_BIN.is_file():
        return 503, None, tr("The hyper-sinc engine is not installed")
    cmd = [
        str(constants.HYPER_SINC_BIN),
        "--in-rate", str(rate),
        "--ratio", "1",
        "--brir", f"{room},1,1,{ang:.2f}",
        "--brir-dir", str(brir_dir if brir_dir is not None else constants.BRIR_DIR),
        "--cache-dir", str(constants.CACHE_DIR),
        "--brir-preview",
    ]
    if room == "custom":
        cmd.extend(["--brir-wav", wav_file])
    else:
        cmd.extend(["--brir-head", head])

    async with _get_preview_sem():
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            return 504, None, tr("BRIR preview calculation timed out")
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            raise
        except OSError as exc:
            return 500, None, tr("Failed to start preview: {error}", error=exc)

    if proc.returncode != 0:
        err_msg = err_b.decode("utf-8", errors="replace").strip()[:240]
        return 422, None, err_msg or tr("Failed to generate BRIR preview")
    try:
        preview = json.loads(out_b.decode("utf-8"))
    except Exception:
        return 500, None, tr("Failed to parse BRIR preview JSON")
    return 200, preview, ""


async def api_brir_files(request: web.Request) -> web.Response:
    files = await asyncio.to_thread(_list_brir_files_sync)
    return web.json_response({"ok": True, "files": files}, headers={"Cache-Control": "no-store"})


async def api_brir_upload(request: web.Request) -> web.Response:
    from .api import check_same_origin

    if not check_same_origin(request):
        return web.json_response({"ok": False, "message": tr("Cross-site upload request rejected")}, status=403)

    raw_filename = ""
    raw_bytes = bytearray()
    explicit_angle = "X-Angle-Deg" in request.headers
    raw_angle = (request.headers.get("X-Angle-Deg", "") or "").strip() if explicit_angle else ""

    ctype = (request.headers.get("Content-Type") or "").lower()
    if ctype.startswith("multipart/"):
        reader = await request.multipart()
        saw_angle = False
        saw_file = False
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "angle_deg":
                if saw_angle:
                    return web.json_response({"ok": False, "message": tr("Duplicate angle_deg parameter")}, status=400)
                saw_angle = True
                explicit_angle = True
                ang_buf = bytearray()
                while True:
                    chunk = await part.read_chunk(8192)
                    if not chunk:
                        break
                    if len(ang_buf) + len(chunk) > 64:
                        return web.json_response({"ok": False, "message": tr("SOFA single-side azimuth parameter is too long")}, status=400)
                    ang_buf.extend(chunk)
                try:
                    raw_angle = ang_buf.decode("utf-8").strip()
                except UnicodeDecodeError:
                    return web.json_response({"ok": False, "message": tr("Invalid encoding for SOFA single-side azimuth")}, status=400)
            elif part.name == "upload_id":  # the file itself was sent before, in parts
                if saw_file:
                    return web.json_response({"ok": False, "message": tr("Only one file can be uploaded at a time")}, status=400)
                saw_file = True
                raw_filename = part.filename or ""
                sent = upload_parts.take((await part.read_chunk(64)).decode("ascii", "replace"))
                if sent is None:
                    return web.json_response({"ok": False, "message": tr("Upload interrupted; try again")}, status=409)
                raw_bytes = sent
            elif part.name == "file":
                if saw_file:
                    return web.json_response({"ok": False, "message": tr("Only one file can be uploaded at a time")}, status=400)
                saw_file = True
                raw_filename = part.filename or ""
                max_bytes = sofa_import._MAX_SOFA_BYTES if raw_filename.lower().endswith(".sofa") else _MAX_WAV_BYTES
                while True:
                    chunk = await part.read_chunk(65536)
                    if not chunk:
                        break
                    if len(raw_bytes) + len(chunk) > max_bytes:
                        lim_mb = max_bytes // (1024 * 1024)
                        message = tr("Uploaded file exceeds the {size} MiB limit", size=lim_mb)
                        return web.json_response({"ok": False, "message": message}, status=413)
                    raw_bytes.extend(chunk)
    else:
        raw_filename = request.headers.get("X-Filename", "") or ""
        max_bytes = sofa_import._MAX_SOFA_BYTES if raw_filename.lower().endswith(".sofa") else _MAX_WAV_BYTES
        async for chunk in request.content.iter_chunked(65536):
            if len(raw_bytes) + len(chunk) > max_bytes:
                lim_mb = max_bytes // (1024 * 1024)
                return web.json_response({"ok": False, "message": tr("Uploaded file exceeds the {size} MiB limit", size=lim_mb)}, status=413)
            raw_bytes.extend(chunk)

    is_sofa = raw_filename.lower().endswith(".sofa")
    max_bytes = sofa_import._MAX_SOFA_BYTES if is_sofa else _MAX_WAV_BYTES
    if len(raw_bytes) > max_bytes:
        return web.json_response({"ok": False, "message": tr("Uploaded file exceeds the {size} MiB limit", size=max_bytes >> 20)}, status=413)
    sofa_meta: dict | None = None
    allow_overwrite = True

    if is_sofa:
        if not sofa_import.is_safe_sofa_name(raw_filename):
            return web.json_response(
                {"ok": False, "message": tr("The filename is not valid. Use letters, digits, dots, underscores and hyphens, starting with a letter or digit and ending in .sofa.")},
                status=400,
            )
        angle_deg = 30.0
        if explicit_angle:
            if not raw_angle:
                return web.json_response({"ok": False, "message": tr("Invalid SOFA single-side azimuth parameter")}, status=400)
            try:
                angle_deg = float(raw_angle)
            except ValueError:
                return web.json_response({"ok": False, "message": tr("Invalid SOFA single-side azimuth parameter")}, status=400)
            if not math.isfinite(angle_deg) or not (15.0 <= angle_deg <= 45.0):
                return web.json_response({"ok": False, "message": tr("SOFA single-side azimuth must be between 15° and 45°")}, status=400)
        try:
            filename, data, sofa_meta = await sofa_import.convert_sofa_bytes_to_brir_wav(
                raw_filename, bytes(raw_bytes), angle_deg=angle_deg
            )
        except ValueError as exc:
            return web.json_response({"ok": False, "message": str(exc)}, status=422)
        allow_overwrite = False
    else:
        if not raw_filename or not _is_safe_brir_wav(raw_filename):
            return web.json_response(
                {"ok": False, "message": tr("The filename is not valid. Use letters, digits, dots, underscores and hyphens, starting with a letter or digit and ending in .wav or .sofa.")},
                status=400,
            )
        filename = raw_filename
        data = bytes(raw_bytes)

    try:
        meta = _inspect_wav_header(data, full_data=True)
    except ValueError as exc:
        return web.json_response({"ok": False, "message": str(exc)}, status=400)
    meta.pop("data_end", None)

    st_code, err_msg, reused = await stage_validate_and_publish_wav(
        filename, data, meta, _run_engine_preview, allow_overwrite=allow_overwrite
    )
    if st_code != 200:
        return web.json_response({"ok": False, "message": err_msg}, status=st_code)

    for k in [k for k in _PREVIEW_CACHE.keys() if k[1] == filename]:
        _PREVIEW_CACHE.pop(k, None)

    files = await asyncio.to_thread(_list_brir_files_sync)
    resp = {
        "ok": True,
        "file": {"name": filename, "size": len(data), **meta},
        "files": files,
    }
    if sofa_meta is not None:
        resp["sofa"] = sofa_meta
        resp["reused"] = reused
    return web.json_response(resp)


async def api_brir_delete(request: web.Request) -> web.Response:
    from .api import check_same_origin

    if not check_same_origin(request):
        return web.json_response({"ok": False, "message": tr("Cross-site delete request rejected")}, status=403)
    name = request.match_info.get("name", "")
    if not _is_safe_brir_wav(name):
        return web.json_response({"ok": False, "message": tr("Invalid BRIR filename")}, status=400)

    async with constants.SAVE_LOCK:
        with storage._config_file_lock():
            try:
                refs = _find_saved_brir_references_sync(name)
            except ValueError as exc:
                return web.json_response({"ok": False, "message": str(exc)}, status=409)
            if refs:
                users = tr(", ").join(shipped(name, "preset") for name in refs)
                return web.json_response(
                    {"ok": False, "message": tr("This file is used by saved presets ({presets}). Choose another room or disable BRIR there first.", presets=users)},
                    status=409,
                )
            target = constants.BRIR_DIR / name
            if not target.exists() or target.is_symlink() or not target.is_file():
                return web.json_response({"ok": False, "message": tr("BRIR file not found")}, status=404)
            try:
                target.unlink()
            except OSError as exc:
                return web.json_response({"ok": False, "message": tr("Delete failed: {error}", error=exc)}, status=500)

    for k in [k for k in _PREVIEW_CACHE.keys() if k[1] == name]:
        _PREVIEW_CACHE.pop(k, None)
    files = await asyncio.to_thread(_list_brir_files_sync)
    return web.json_response({"ok": True, "files": files})


async def api_brir_preview(request: web.Request) -> web.Response:
    from .api import check_same_origin

    if not check_same_origin(request):
        return web.json_response({"ok": False, "message": tr("Cross-site preview request rejected")}, status=403)
    ctype = (request.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "application/json":
        return web.json_response({"ok": False, "message": tr("Content-Type must be application/json")}, status=415)
    try:
        raw = await request.read()
        if len(raw) > 4096:
            return web.json_response({"ok": False, "message": tr("Request body is too large")}, status=413)
        body = storage.loads_strict_unique_json(raw.decode("utf-8"))
    except Exception:
        return web.json_response({"ok": False, "message": tr("Invalid JSON request body")}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "message": tr("Request body must be a JSON object")}, status=400)
    extra_keys = [k for k in body.keys() if k not in {"room", "head", "wav_file", "angle_deg", "rate"}]
    if extra_keys:
        message = tr("Unsupported parameter fields: {fields}", fields=", ".join(extra_keys))
        return web.json_response({"ok": False, "message": message}, status=400)

    room = body.get("room", "reference_room")
    head = body.get("head", "ku100")
    wav_file = body.get("wav_file", "")
    angle = body.get("angle_deg", 30.0)
    rate = body.get("rate", 176400)

    if not isinstance(room, str) or room not in constants.VALID_BRIR_ROOMS:
        return web.json_response({"ok": False, "message": tr("Invalid BRIR room type")}, status=400)
    if not isinstance(head, str) or head not in constants.VALID_BRIR_HEADS:
        return web.json_response({"ok": False, "message": tr("Invalid BRIR head model")}, status=400)
    if not isinstance(wav_file, str) or (wav_file and not _is_safe_brir_wav(wav_file)):
        return web.json_response({"ok": False, "message": tr("Invalid BRIR WAV filename")}, status=400)
    if isinstance(angle, bool) or not isinstance(angle, (int, float)):
        return web.json_response({"ok": False, "message": tr("angle_deg must be a valid number")}, status=400)
    try:
        ang = float(angle)
    except (TypeError, ValueError, OverflowError):
        return web.json_response({"ok": False, "message": tr("angle_deg is invalid or out of numeric range")}, status=400)
    if not math.isfinite(ang) or ang < 15.0 or ang > 45.0:
        return web.json_response({"ok": False, "message": tr("angle_deg is out of range [15, 45]")}, status=400)
    if isinstance(rate, bool) or not isinstance(rate, int) or rate not in _VALID_PREVIEW_RATES:
        return web.json_response({"ok": False, "message": tr("rate must be a standard sample rate (44100–768000 Hz)")}, status=400)

    wav_stat = (0, 0)
    if room == "custom":
        if not wav_file:
            return web.json_response({"ok": False, "message": tr("Custom room mode requires a WAV file")}, status=400)
        wp = constants.BRIR_DIR / wav_file
        if not wp.is_file() or wp.is_symlink():
            return web.json_response({"ok": False, "message": tr("The specified BRIR WAV file does not exist")}, status=404)
        wst = wp.stat()
        wav_stat = (int(wst.st_size), int(wst.st_mtime_ns))

    ang_q = 30.0 if room == "custom" else _round_half_up_2(ang)
    ckey = (room, wav_file if room == "custom" else head, wav_stat, ang_q, rate)
    if ckey in _PREVIEW_CACHE:
        _PREVIEW_CACHE.move_to_end(ckey)
        return web.json_response({"ok": True, "cached": True, "preview": _PREVIEW_CACHE[ckey]})

    task = _PREVIEW_INFLIGHT.get(ckey)
    owner = False
    if task is None:
        owner = True
        task = asyncio.create_task(_run_engine_preview(room, wav_file, ang_q, rate, timeout_sec=15.0, head=head))
        _PREVIEW_INFLIGHT[ckey] = task

    try:
        st_code, preview, err_msg = await asyncio.shield(task) if not owner else await task
    finally:
        if owner and _PREVIEW_INFLIGHT.get(ckey) is task:
            _PREVIEW_INFLIGHT.pop(ckey, None)

    if st_code != 200 or preview is None:
        return web.json_response({"ok": False, "message": err_msg}, status=st_code)

    _PREVIEW_CACHE[ckey] = preview
    while len(_PREVIEW_CACHE) > _PREVIEW_CACHE_MAX:
        _PREVIEW_CACHE.popitem(last=False)
    return web.json_response({"ok": True, "cached": False, "preview": preview})
