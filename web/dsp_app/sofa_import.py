"""Parent-side isolated AES69 .sofa -> 4-ch float32 BRIR WAV conversion & safe filename builder."""

import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import struct
import sys
import tempfile

import numpy as np

from .effective_rules import _is_safe_brir_wav
from .i18n import tr

_MAX_SOFA_BYTES = 64 * 1024 * 1024
_MAX_WORKER_STDOUT = 8192
_MAX_RAW_F32_BYTES = 16 * 1024 * 1024
_WORKER_TIMEOUT_SEC = 20.0
_SOFA_SEM: asyncio.Semaphore | None = None
_SAFE_SOFA_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.[Ss][Oo][Ff][Aa]\Z")
_SLOT_RE = re.compile(r"\{(?!text\})([a-z_]+)\}")  # `text` is an argument of tr itself
_PLAIN_TEMPLATE_RE = re.compile(rf"[^{{}}]*(?:{_SLOT_RE.pattern}[^{{}}]*)*")
_WORKER_SCRIPT = Path(__file__).resolve().parent / "sofa_worker.py"


def _get_sofa_sem() -> asyncio.Semaphore:
    global _SOFA_SEM
    if _SOFA_SEM is None:
        _SOFA_SEM = asyncio.Semaphore(2)
    return _SOFA_SEM


def is_safe_sofa_name(name: str) -> bool:
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or ".." in name:
        return False
    return bool(_SAFE_SOFA_RE.fullmatch(name))


def _build_ieee_float32_wav(raw_f32: bytes, sample_rate: int, channels: int = 4) -> bytes:
    """Wrap verified 4-channel float32 samples in a strict minimal 44-byte RIFF IEEE-float WAV."""
    block_align = channels * 4
    if len(raw_f32) == 0 or (len(raw_f32) % block_align) != 0:
        raise ValueError(tr("SOFA output sample bytes are misaligned"))
    byte_rate = sample_rate * block_align
    data_sz = len(raw_f32)
    riff_sz = 36 + data_sz
    hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", riff_sz, b"WAVE",
        b"fmt ", 16, 3, channels, sample_rate, byte_rate, block_align, 32,
        b"data", data_sz,
    )
    return hdr + raw_f32


def _make_derived_wav_name(sofa_name: str, angle_deg: float, wav_bytes: bytes) -> str:
    stem = sofa_name[:-5]  # strip .sofa
    clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "hrtf"
    if not clean_stem[0].isalnum():
        clean_stem = "s_" + clean_stem
    ang_tag = f"a{int(round(angle_deg))}"
    digest8 = hashlib.sha256(wav_bytes).hexdigest()[:8]
    suffix = f"_{ang_tag}_{digest8}.wav"
    max_stem = 128 - len(suffix)
    out = clean_stem[:max_stem] + suffix
    if not _is_safe_brir_wav(out):
        out = f"sofa_{ang_tag}_{digest8}.wav"
    return out


def _worker_error(info: dict) -> str:
    """The worker's error in the language of the panel. The worker has read an untrusted file, so its text is filled in
    only if it has nothing but plain {name} slots, each with a string or a number; otherwise it is shown as it came."""
    text, values = str(info.get("error") or ""), info.get("values")
    names = set(_SLOT_RE.findall(text))
    if (
        isinstance(values, dict)
        and names
        and _PLAIN_TEMPLATE_RE.fullmatch(text)
        and all(type(values.get(n)) in (str, int, float) for n in names)
    ):
        return tr(text, **{n: values[n] for n in names})
    return tr(text)


async def convert_sofa_bytes_to_brir_wav(
    sofa_name: str,
    sofa_bytes: bytes,
    angle_deg: float = 30.0,
) -> tuple[str, bytes, dict]:
    """Run isolated sofa_worker subprocess and return (derived_wav_name, wav_bytes, sofa_meta)."""
    if not is_safe_sofa_name(sofa_name):
        raise ValueError(tr("The filename is not valid. Use letters, digits, dots, underscores and hyphens, starting with a letter or digit and ending in .sofa."))
    if len(sofa_bytes) <= 0 or len(sofa_bytes) > _MAX_SOFA_BYTES:
        raise ValueError(tr("Invalid SOFA file size (maximum 64 MiB)"))
    if not math.isfinite(angle_deg) or not (15.0 <= angle_deg <= 45.0):
        raise ValueError(tr("SOFA single-side azimuth must be between 15° and 45°"))

    async with _get_sofa_sem():
        with tempfile.TemporaryDirectory(prefix="hifi_sofa_") as tdir:
            os.chmod(tdir, 0o700)
            in_path = os.path.join(tdir, "input.sofa")
            out_path = os.path.join(tdir, "output.f32")
            with open(in_path, "wb") as f:
                f.write(sofa_bytes)
                f.flush()
            os.chmod(in_path, 0o400)

            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "OMP_NUM_THREADS": "1",
                "OPENBLAS_NUM_THREADS": "1",
                "HIFI_DSP_LIB": os.environ.get("HIFI_DSP_LIB", ""),
            }
            proc: asyncio.subprocess.Process | None = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-I", str(_WORKER_SCRIPT),
                    in_path, out_path, f"{angle_deg:.2f}",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    start_new_session=True,
                )
                assert proc.stdout is not None and proc.stderr is not None

                async def _read_bounded(stream: asyncio.StreamReader, limit: int) -> bytes:
                    data = await stream.read(limit + 1)
                    return data[:limit]

                out_b, _err_b, _ = await asyncio.wait_for(
                    asyncio.gather(
                        _read_bounded(proc.stdout, _MAX_WORKER_STDOUT),
                        _read_bounded(proc.stderr, 2048),
                        proc.wait(),
                    ),
                    timeout=_WORKER_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError as exc:
                if proc is not None and proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    try:
                        await proc.wait()
                    except Exception:
                        pass
                raise ValueError(tr("SOFA file parsing timed out (isolated worker terminated)")) from exc
            except asyncio.CancelledError:
                if proc is not None and proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    try:
                        await proc.wait()
                    except Exception:
                        pass
                raise

            try:
                info = json.loads(out_b.decode("utf-8", errors="replace").strip() or "{}")
            except Exception as exc:
                raise ValueError(tr("Isolated SOFA parser exited abnormally (exit code {code})", code=proc.returncode)) from exc

            if proc.returncode != 0 or not isinstance(info, dict) or not info.get("ok"):
                raise ValueError(_worker_error(info) or tr("SOFA parsing failed (exit code {code})", code=proc.returncode))

            sr = int(info.get("samplerate", 0))
            frames = int(info.get("frames", 0))
            if not (44100 <= sr <= 384000) or frames <= 0 or frames > (sr * 5) // 2:
                raise ValueError(tr("SOFA parser returned an invalid sample rate or length"))
            expected_bytes = frames * 16
            if expected_bytes > _MAX_RAW_F32_BYTES or not os.path.isfile(out_path) or os.path.islink(out_path):
                raise ValueError(tr("SOFA output buffer is invalid or exceeds the size limit"))
            raw_f32 = Path(out_path).read_bytes()
            if len(raw_f32) != expected_bytes:
                raise ValueError(tr("SOFA output sample length does not match the declared length"))
            arr = np.frombuffer(raw_f32, dtype="<f4").reshape(frames, 4)
            if not np.all(np.isfinite(arr)) or float(np.max(np.abs(arr))) > 16.0:
                raise ValueError(tr("SOFA output samples contain invalid or out-of-range amplitudes"))

            wav_bytes = _build_ieee_float32_wav(raw_f32, sr, channels=4)
            derived_name = _make_derived_wav_name(sofa_name, angle_deg, wav_bytes)
            return derived_name, wav_bytes, info
