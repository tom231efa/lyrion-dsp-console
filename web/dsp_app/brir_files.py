"""Unified BRIR WAV validation, listing, saved-preset reference checks, and 10-rate staging publisher."""

import asyncio
import hashlib
import io
import math
import os
from pathlib import Path
import struct
import uuid

from . import constants, storage
from .effective_rules import _is_safe_brir_wav
from .i18n import tr

_MAX_WAV_BYTES = 128 * 1024 * 1024
_MAX_WAV_CHUNKS = 4096
_VALID_BRIR_CHANNELS = {2, 4, 7, 14}
_ALL_BRIR_CHECK_RATES = (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)


def _inspect_wav_stream(f, file_size: int, *, full_data: bool = True) -> dict:
    """Single bounded RIFF/RF64 WAVE inspector shared by memory uploads and on-disk files."""
    if file_size < 44 or file_size > _MAX_WAV_BYTES:
        raise ValueError(tr("Invalid WAV file size (must be between 44 B and 128 MiB)"))
    lead = f.read(12)
    if len(lead) < 12 or lead[:4] not in (b"RIFF", b"RF64") or lead[8:12] != b"WAVE":
        raise ValueError(tr("File is not a valid RIFF/RF64 WAVE file"))
    riff = lead[:4]
    fmt_tag = 0
    channels = 0
    sample_rate = 0
    bits_per_sample = 0
    block_align = 0
    data_size = -1
    data_offset = -1
    ds64_data_size = -1

    for _ in range(_MAX_WAV_CHUNKS):
        pos = f.tell()
        if pos + 8 > file_size:
            break
        ch = f.read(8)
        if len(ch) < 8:
            break
        cid = ch[:4]
        csz = struct.unpack("<I", ch[4:8])[0]
        body_pos = pos + 8
        if cid == b"ds64" and csz >= 24 and body_pos + 24 <= file_size:
            buf = f.read(24)
            ds64_data_size = struct.unpack("<Q", buf[8:16])[0]
            skip = csz - 24
        elif cid == b"fmt " and csz >= 16 and body_pos + 16 <= file_size:
            take = min(csz, 40)
            buf = f.read(take)
            fmt_tag, channels, sample_rate, _br, block_align, bits_per_sample = struct.unpack("<HHIIHH", buf[:16])
            if fmt_tag == 0xFFFE and len(buf) >= 40:
                fmt_tag = struct.unpack("<H", buf[24:26])[0]
            skip = csz - take
        elif cid == b"data":
            data_size = ds64_data_size if (riff == b"RF64" and csz == 0xFFFFFFFF and ds64_data_size >= 0) else csz
            data_offset = body_pos
            break
        else:
            skip = csz
        next_pos = f.tell() + skip + (csz & 1)
        if next_pos <= pos or next_pos > file_size:
            break
        f.seek(next_pos)

    if fmt_tag not in (1, 3):
        raise ValueError(tr("Unsupported WAV encoding (format={format}); only PCM and IEEE Float are supported", format=fmt_tag))
    if channels not in _VALID_BRIR_CHANNELS:
        raise ValueError(tr("BRIR WAV must have 2, 4, 7, or 14 channels (found {channels})", channels=channels))
    if not (44100 <= sample_rate <= 384000):
        raise ValueError(tr("WAV sample rate is outside the supported range of 44100–384000 Hz (found {rate})", rate=sample_rate))
    if block_align <= 0 or bits_per_sample not in (16, 24, 32, 64):
        raise ValueError(tr("Unsupported WAV bit depth ({bits}-bit)", bits=bits_per_sample))
    if data_size <= 0 or data_offset < 0:
        raise ValueError(tr("WAV file is missing an audio data chunk"))
    data_end = data_offset + data_size
    if full_data and file_size < data_end:
        raise ValueError(tr(
            "WAV file data is truncated (declared {declared} B, found {actual} B)",
            declared=data_size, actual=max(0, file_size - data_offset),
        ))
    frames = data_size // block_align
    if frames <= 0:
        raise ValueError(tr("Invalid BRIR impulse length"))
    if frames > (sample_rate * 5) // 2:
        dur_s = frames / float(sample_rate)
        raise ValueError(tr("BRIR impulse duration ({seconds} s) exceeds the 2.5 s engine limit", seconds=f"{dur_s:.2f}"))
    dur_s = frames / float(sample_rate)
    return {
        "channels": channels,
        "samplerate": sample_rate,
        "bits": bits_per_sample,
        "frames": frames,
        "duration_ms": round(dur_s * 1000.0, 1),
        "data_end": data_end,
    }


def _inspect_wav_header(data: bytes, *, full_data: bool = True) -> dict:
    return _inspect_wav_stream(io.BytesIO(data), len(data), full_data=full_data)


def _inspect_wav_file_sync(path: Path) -> dict:
    st = path.stat()
    with open(path, "rb") as f:
        meta = _inspect_wav_stream(f, int(st.st_size), full_data=True)
    meta.pop("data_end", None)
    return meta


def _list_brir_files_sync() -> list[dict]:
    bdir = constants.BRIR_DIR
    if not bdir.is_dir():
        return []
    out: list[dict] = []
    for fp in sorted(bdir.iterdir(), key=lambda p: p.name.lower()):
        if not fp.is_file() or fp.is_symlink() or not _is_safe_brir_wav(fp.name):
            continue
        try:
            st = fp.stat()
            if st.st_size <= 0 or st.st_size > _MAX_WAV_BYTES:
                continue
            meta = _inspect_wav_file_sync(fp)
            out.append({"name": fp.name, "size": int(st.st_size), **meta})
        except Exception:
            continue
    return out


def _find_saved_brir_references_sync(wav_name: str) -> list[str]:
    """Return list of saved preset names/IDs that actively reference wav_name (must hold SAVE_LOCK + file lock)."""
    raw_bytes, existed = storage._read_bytes_if_present(constants.PROFILES_FILE)
    if not existed or raw_bytes is None:
        return []
    try:
        data = storage.loads_strict_unique_json(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(tr("Failed to parse configuration file (deleting BRIR files is disabled in recovery mode): {error}", error=exc)) from exc
    if not isinstance(data, dict) or not isinstance(data.get("presets"), dict):
        raise ValueError(tr("Invalid configuration file structure (deleting BRIR files is disabled in recovery mode)"))
    presets = data["presets"]
    refs: list[str] = []
    for pid, pr in presets.items():
        if not isinstance(pr, dict):
            raise ValueError(tr("Preset “{preset}” has a damaged structure (deleting BRIR files is disabled in recovery mode)", preset=pid))
        if "effects" not in pr:
            continue
        eff = pr["effects"]
        if not isinstance(eff, dict):
            raise ValueError(tr("Preset “{preset}” has a damaged effects structure (deleting BRIR files is disabled in recovery mode)", preset=pid))
        if "brir" not in eff:
            continue
        br = eff["brir"]
        if not isinstance(br, dict):
            raise ValueError(tr("Preset “{preset}” has a damaged BRIR configuration (deleting BRIR files is disabled in recovery mode)", preset=pid))
        if "enabled" in br and not isinstance(br["enabled"], bool):
            raise ValueError(tr("Preset “{preset}” has an invalid BRIR enabled field (deleting BRIR files is disabled in recovery mode)", preset=pid))
        if "room" in br and (not isinstance(br["room"], str) or br["room"] not in constants.VALID_BRIR_ROOMS):
            raise ValueError(tr("Preset “{preset}” has an invalid BRIR room field (deleting BRIR files is disabled in recovery mode)", preset=pid))
        if "wav_file" in br and not isinstance(br["wav_file"], str):
            raise ValueError(tr("Preset “{preset}” has an invalid BRIR wav_file field (deleting BRIR files is disabled in recovery mode)", preset=pid))
        if "mix" in br:
            mv = br["mix"]
            if isinstance(mv, bool) or not isinstance(mv, (int, float)):
                raise ValueError(tr("Preset “{preset}” has an invalid BRIR mix field (deleting BRIR files is disabled in recovery mode)", preset=pid))
            try:
                mix_f = float(mv)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(tr("Preset “{preset}” has a numeric overflow in BRIR mix (deleting BRIR files is disabled in recovery mode)", preset=pid)) from exc
            if not math.isfinite(mix_f) or mix_f < 0.0 or mix_f > 1.0:
                raise ValueError(tr("Preset “{preset}” has an out-of-range BRIR mix value (deleting BRIR files is disabled in recovery mode)", preset=pid))
        else:
            mix_f = 1.0
        if br.get("enabled") is True and br.get("room", "reference_room") == "custom" and mix_f > 0.0 and br.get("wav_file") == wav_name:
            refs.append(str(pr.get("name") or pid))
    return refs


def _sha256_file_sync(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(65536)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


async def stage_validate_and_publish_wav(
    filename: str,
    data: bytes,
    meta: dict,
    run_preview_fn,
    *,
    allow_overwrite: bool = True,
) -> tuple[int, str, bool]:
    """Validate WAV across all 10 reachable engine rates in private .staging dir, then atomically publish.
    Returns (http_status, error_message, reused_existing).
    """
    if not constants.HYPER_SINC_BIN.is_file():
        return 503, tr("The hyper-sinc engine is not installed; refusing to publish an unverified BRIR file"), False

    constants.BRIR_DIR.mkdir(parents=True, exist_ok=True)
    dest = constants.BRIR_DIR / filename
    if dest.is_symlink():
        return 400, tr("Refusing to write to a symbolic link target"), False

    stage_dir = constants.BRIR_DIR / ".staging"
    stage_dir.mkdir(mode=0o700, exist_ok=True)
    stage_name = f"stage{uuid.uuid4().hex[:16]}.wav"
    stage_path = stage_dir / stage_name
    reused = False
    try:
        await asyncio.to_thread(storage.atomic_write_bytes, stage_path, data, 0o600)
        primary_rate = int(meta["samplerate"])
        if primary_rate not in _ALL_BRIR_CHECK_RATES:
            primary_rate = 48000 if (primary_rate % 48000 == 0) else 44100
        check_rates: list[int] = [primary_rate]
        for r_cand in _ALL_BRIR_CHECK_RATES:
            if r_cand not in check_rates:
                check_rates.append(r_cand)
        for chk_r in check_rates:
            st_code, _prev, err_msg = await run_preview_fn(
                "custom", stage_name, 30.0, chk_r, timeout_sec=15.0, brir_dir=stage_dir
            )
            if st_code != 200:
                message = tr("BRIR impulse failed verification at {rate} Hz (original file unchanged): {error}", rate=chk_r, error=err_msg)
                return (422 if st_code == 422 else st_code), message, False

        async with constants.SAVE_LOCK:
            with storage._config_file_lock():
                if dest.is_symlink():
                    return 400, tr("Refusing to write to a symbolic link target"), False
                os.chmod(stage_path, 0o644)
                if allow_overwrite:
                    os.replace(stage_path, dest)
                else:
                    try:
                        os.link(stage_path, dest)
                    except FileExistsError:
                        # Non-overwriting publish: idempotent reuse iff exact same content, else 409 conflict
                        if dest.is_file() and not dest.is_symlink():
                            if hashlib.sha256(data).hexdigest() == _sha256_file_sync(dest):
                                reused = True
                            else:
                                return 409, tr("Target file {file} already exists with different content (original file kept)", file=filename), False
                        else:
                            return 409, tr("Target path {file} cannot be overwritten", file=filename), False
                    else:
                        stage_path.unlink(missing_ok=True)
        return 200, "", reused
    except OSError as exc:
        return 500, tr("Failed to save BRIR file: {error}", error=exc), False
    finally:
        try:
            stage_path.unlink(missing_ok=True)
        except OSError:
            pass
