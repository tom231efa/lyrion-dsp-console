"""Per-stream route sidecar, canonical MAC/ID normalization, LUFS gain math, and non-blocking miss queue."""

import errno
import json
import math
import os
import re
import stat
import threading
import time

try:
    import fcntl
except ImportError:
    fcntl = None

from . import constants

_HEX32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_SAFE_WAV_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,123}\.[Ww][Aa][Vv]\Z")
_STREAM_FILE_RE = re.compile(r"\A(?:route|speed|telemetry_client)_[0-9a-f]{12}_([0-9a-f]{32})\.json\Z")
_TICKET_RE = re.compile(r"\Ajoin_([0-9a-f]{32})(?:\.off|\.claimed|\.done)?\Z")
_TICKET_MAX_AGE_SEC = 86400.0  # normally the plugin removes them; no track lasts a day
_MAX_MISS_QUEUE_BYTES = 4 * 1024 * 1024
_MISS_Q_THREAD_LOCK = threading.Lock()


def is_hex32(val: str) -> bool:
    return isinstance(val, str) and bool(_HEX32_RE.fullmatch(val))


def make_hex32() -> str:
    return os.urandom(16).hex()


def canonical_mac12(raw: str) -> str:
    """Strictly convert colon/dash MAC strings into 12 lowercase hex chars; empty if invalid."""
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if re.fullmatch(r"([0-9a-f]{2}[:\-]){5}[0-9a-f]{2}", s):
        return s.replace(":", "").replace("-", "")
    if re.fullmatch(r"[0-9a-f]{12}", s):
        return s
    return ""


def canonical_mac_colon(raw: str) -> str:
    m12 = canonical_mac12(raw)
    if not m12:
        return ""
    return ":".join(m12[i : i + 2] for i in range(0, 12, 2))


def is_safe_brir_basename(name: str) -> bool:
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or ".." in name:
        return False
    return bool(_SAFE_WAV_RE.fullmatch(name))


def compute_track_gain(
    basis_lufs: float | None,
    basis_tp_dbtp: float | None,
    target_lufs: float,
    headroom_db: float,
    prevent_clipping: bool,
    track_mode: str,
) -> tuple[float, bool, str, bool]:
    """Compute exact target track/album gain.
    Returns (track_gain_db, clip_capped, mode_tag, measurement_valid).
    """
    if track_mode not in ("track", "album"):
        return 0.0, False, "off", False
    if (
        basis_lufs is None
        or basis_tp_dbtp is None
        or not math.isfinite(basis_lufs)
        or not math.isfinite(basis_tp_dbtp)
        or not (-70.0 < basis_lufs <= 12.0)
        or not (-160.0 <= basis_tp_dbtp <= 12.0)
    ):
        return 0.0, False, f"{track_mode}-miss", False

    t_raw = max(-18.0, min(12.0, target_lufs - basis_lufs))
    if prevent_clipping:
        t_max = -0.5 - basis_tp_dbtp - headroom_db
        if t_max < -18.0:
            # Abnormal measurement: refuse clamping up to -18, treat as unavailable
            return 0.0, False, f"{track_mode}-miss", False
        if t_max < t_raw - 1e-12:
            return t_max, True, f"{track_mode}-cap", True
    return t_raw, False, track_mode, True


def _telemetry_dir() -> str:
    raw = os.environ.get("HIFI_TELEMETRY_DIR")
    if raw:
        return raw
    raw_caps = os.environ.get("HIFI_PLAYER_CAPS")
    if raw_caps:
        return os.path.dirname(os.path.abspath(raw_caps))
    return constants.TELEMETRY_DIR


def stream_telemetry_path(mac12: str, stream_id: str, preset_id: str) -> str:
    tdir = _telemetry_dir()
    if mac12 and is_hex32(stream_id):
        return os.path.join(tdir, f"telemetry_client_{mac12}_{stream_id}.json")
    safe_id = "".join(c if c.isalnum() or c in "_-" else "_" for c in (preset_id or "default")) or "default"
    return os.path.join(tdir, f"telemetry_{safe_id}.json")


def route_sidecar_path(mac12: str, stream_id: str) -> str:
    tdir = _telemetry_dir()
    if mac12 and is_hex32(stream_id):
        return os.path.join(tdir, f"route_{mac12}_{stream_id}.json")
    return ""


def _atomic_write_json_best_effort(path: str, data: dict) -> None:
    if not path:
        return
    tdir = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(tdir) or not os.access(tdir, os.W_OK):
        return
    tmp = f"{path}.tmp.{os.getpid()}.{time.time_ns()}"
    try:
        raw = (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        with open(tmp, "wb") as f:
            f.write(raw)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def write_route_sidecar(mac12: str, stream_id: str, payload: dict) -> str:
    path = route_sidecar_path(mac12, stream_id)
    if not path:
        return ""
    _atomic_write_json_best_effort(path, payload)
    return path


def write_dsd_speed(mac12: str, stream_id: str, speed: float) -> None:
    """How fast the DSD modulator works. It has a file of its own, as it comes from another thread than the state of the route."""
    if route_sidecar_path(mac12, stream_id):
        _atomic_write_json_best_effort(os.path.join(_telemetry_dir(), f"speed_{mac12}_{stream_id}.json"), {"dsd_speed": round(speed, 3)})


def copy_finished_preset_telemetry(stream_tel_path: str, preset_id: str) -> None:
    """Copy completed per-stream telemetry to legacy telemetry_{preset}.json for /api/state compat."""
    if not stream_tel_path or not os.path.isfile(stream_tel_path):
        return
    tdir = _telemetry_dir()
    safe_id = "".join(c if c.isalnum() or c in "_-" else "_" for c in (preset_id or "default")) or "default"
    legacy_path = os.path.join(tdir, f"telemetry_{safe_id}.json")
    if os.path.abspath(stream_tel_path) == os.path.abspath(legacy_path):
        return
    tmp = f"{legacy_path}.tmp.{os.getpid()}.{time.time_ns()}"
    try:
        raw = open(stream_tel_path, "rb").read()
        if len(raw) > 65536:
            return
        with open(tmp, "wb") as f:
            f.write(raw)
        os.chmod(tmp, 0o644)
        os.replace(tmp, legacy_path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _active_caps_stream_ids(tdir: str) -> set[str]:
    active: set[str] = set()
    caps_path = os.environ.get("HIFI_PLAYER_CAPS") or os.path.join(tdir, "player_caps.json")
    try:
        if os.path.isfile(caps_path) and not os.path.islink(caps_path):
            with open(caps_path, "r", encoding="utf-8") as f:
                caps = json.load(f)
            if isinstance(caps, dict):
                for info in caps.values():
                    if not isinstance(info, dict):
                        continue
                    lr = info.get("live_route")
                    if isinstance(lr, dict):
                        sid = lr.get("stream_id")
                        if isinstance(sid, str) and is_hex32(sid):
                            active.add(sid)
    except Exception:
        pass
    return active


def prune_stale_stream_files(max_age_sec: float = 600.0, running_lease_sec: float = 7200.0) -> None:
    """Best-effort cleanup of old finished per-stream route/telemetry files while protecting active streams."""
    tdir = _telemetry_dir()
    if not os.path.isdir(tdir) or not os.access(tdir, os.W_OK):
        return
    now = time.time()
    active_sids = _active_caps_stream_ids(tdir)
    try:
        for name in os.listdir(tdir):
            ticket = _TICKET_RE.fullmatch(name)
            m = ticket or _STREAM_FILE_RE.fullmatch(name)
            if not m:
                continue
            sid = m.group(1)
            if sid in active_sids:
                continue
            fp = os.path.join(tdir, name)
            try:
                lst = os.lstat(fp)
                if os.path.islink(fp) or lst.st_size > 131072:
                    continue
                age = now - lst.st_mtime
                if age <= (_TICKET_MAX_AGE_SEC if ticket else max_age_sec):
                    continue
                is_running = False
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        doc = json.load(f)
                    if isinstance(doc, dict):
                        st_s = doc.get("state") or doc.get("tel_state") or ""
                        if st_s in ("starting", "running"):
                            is_running = True
                except Exception:
                    pass
                if is_running and age <= running_lease_sec:
                    continue
                os.unlink(fp)
            except OSError:
                pass
    except OSError:
        pass


def _write_all_fd(fd: int, data: bytes) -> None:
    """Write every byte of data to fd cleanly (handles partial/short POSIX writes)."""
    off = 0
    total = len(data)
    while off < total:
        chunk = data if off == 0 else data[off:]
        written = os.write(fd, chunk)
        if written <= 0:
            raise OSError(errno.EIO, "short write")
        off += written


def _write_miss_spill(qpath: str, qdir: str, line: bytes) -> bool:
    """Write a lock-free atomic spill file (never waits on queue lock; bounded retries; latency depends on filesystem)."""
    qbase = os.path.basename(qpath)
    spill_prefix = f"{qbase}.spill."
    # Soft spill-count guard: retry transient listdir EIO, and never drop record merely because listdir failed
    for _ in range(2):
        try:
            spill_cnt = sum(1 for nm in os.listdir(qdir) if nm.startswith(spill_prefix))
            if spill_cnt >= 256:
                return False
            break
        except OSError:
            pass
    for _ in range(3):
        tok = f"{os.getpid()}.{time.time_ns()}.{os.urandom(4).hex()}"
        tmp = f"{qpath}.sptmp.{tok}"
        dst = f"{qpath}.spill.{tok}"
        try:
            fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o644)
            try:
                _write_all_fd(fd, line)
            finally:
                os.close(fd)
            os.replace(tmp, dst)
            return True
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return False


def _quarantine_corrupt_main(qpath: str) -> None:
    """Rotate main queue under qlock_fd when neither rollback ftruncate nor newline delimiter could repair partial tail."""
    q_dst = f"{qpath}.spill.quarantine.{os.getpid()}.{time.time_ns()}.{os.urandom(4).hex()}"
    try:
        os.replace(qpath, q_dst)
    except OSError:
        pass


def enqueue_lufs_miss(file_path: str, method: str) -> bool:
    """Non-blocking miss enqueue: appends under instant LOCK_EX|LOCK_NB, else spills atomically with bounded retries."""
    if not file_path or not method:
        return False
    qpath = os.environ.get("HIFI_LUFS_MISS_QUEUE") or os.path.join(_telemetry_dir(), "lufs_miss_queue.jsonl")
    qdir = os.path.dirname(os.path.abspath(qpath))
    line = (json.dumps({"path": file_path, "method": method, "ts": int(time.time())}, ensure_ascii=False) + "\n").encode("utf-8")
    persisted = False
    with _MISS_Q_THREAD_LOCK:
        qlock_fd: int | None = None
        try:
            if fcntl is not None:
                qlock_path = f"{qpath}.lock"
                lock_open_ok = False
                for _ in range(2):
                    try:
                        qlock_fd = os.open(qlock_path, os.O_CREAT | os.O_RDWR, 0o644)
                        lock_open_ok = True
                        break
                    except OSError:
                        qlock_fd = None
                if not lock_open_ok or qlock_fd is None:
                    persisted = _write_miss_spill(qpath, qdir, line)
                    if not persisted:
                        constants.tell(f"failed to persist LUFS miss spill for {file_path}")
                    return persisted
                try:
                    fcntl.flock(qlock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    # Never block playback startup or write unlocked to shared qpath; spill atomically!
                    try:
                        os.close(qlock_fd)
                    except OSError:
                        pass
                    qlock_fd = None
                    persisted = _write_miss_spill(qpath, qdir, line)
                    if not persisted:
                        constants.tell(f"failed to persist LUFS miss spill for {file_path}")
                    return persisted

            spilled = False
            for _attempt in range(2):
                try:
                    qst = os.stat(qpath, follow_symlinks=False)
                    if stat.S_ISLNK(qst.st_mode):
                        return False
                    if qst.st_size >= _MAX_MISS_QUEUE_BYTES:
                        # Spill atomically when main queue hits 4 MiB cap instead of silently dropping new misses!
                        persisted = _write_miss_spill(qpath, qdir, line)
                        spilled = True
                        break
                except FileNotFoundError:
                    pass
                except OSError:
                    persisted = _write_miss_spill(qpath, qdir, line)
                    spilled = True
                    break
                flags = os.O_CREAT | os.O_RDWR | os.O_APPEND | getattr(os, "O_NONBLOCK", 0)
                fd = os.open(qpath, flags, 0o644)
                closed = False
                try:
                    # Must know exact pre-append boundary before writing; never guess 0 and wipe existing queue!
                    start_pos: int | None = None
                    try:
                        start_pos = int(os.lseek(fd, 0, os.SEEK_END))
                    except OSError:
                        try:
                            start_pos = int(os.fstat(fd).st_size)
                        except OSError:
                            start_pos = None
                    if start_pos is None:
                        os.close(fd)
                        closed = True
                        persisted = _write_miss_spill(qpath, qdir, line)
                        spilled = True
                        break
                    # Verify non-empty main queue ends with '\n'; repair or spill instead of concatenating onto corrupt tail!
                    if start_pos > 0:
                        try:
                            tail_b = os.pread(fd, 1, start_pos - 1)
                        except OSError:
                            os.close(fd)
                            closed = True
                            persisted = _write_miss_spill(qpath, qdir, line)
                            spilled = True
                            break
                        if tail_b != b"\n":
                            try:
                                if os.write(fd, b"\n") == 1:
                                    start_pos += 1
                                else:
                                    raise OSError(errno.EIO, "short newline repair")
                            except OSError:
                                os.close(fd)
                                closed = True
                                _quarantine_corrupt_main(qpath)
                                persisted = _write_miss_spill(qpath, qdir, line)
                                spilled = True
                                break
                    try:
                        _write_all_fd(fd, line)
                    except OSError:
                        # Roll back partial bytes to verified start_pos; if ftruncate fails, terminate partial tail with '\n' or quarantine qpath!
                        repaired = False
                        try:
                            os.ftruncate(fd, start_pos)
                            repaired = True
                        except OSError:
                            try:
                                if os.write(fd, b"\n") == 1:
                                    repaired = True
                            except OSError:
                                repaired = False
                        os.close(fd)
                        closed = True
                        if not repaired:
                            _quarantine_corrupt_main(qpath)
                        persisted = _write_miss_spill(qpath, qdir, line)
                        spilled = True
                        break
                    try:
                        fst = os.fstat(fd)
                        pst = os.stat(qpath)
                        if fst.st_dev == pst.st_dev and fst.st_ino == pst.st_ino:
                            persisted = True
                            break
                    except OSError:
                        continue
                except OSError:
                    continue
                finally:
                    if not closed:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
            if not persisted and not spilled:
                persisted = _write_miss_spill(qpath, qdir, line)
        except OSError:
            persisted = _write_miss_spill(qpath, qdir, line)
        finally:
            if qlock_fd is not None:
                # Always close qlock_fd in its own finally so LOCK_UN EIO never leaks a locked FD!
                try:
                    fcntl.flock(qlock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                finally:
                    try:
                        os.close(qlock_fd)
                    except OSError:
                        pass
    if not persisted:
        constants.tell(f"failed to persist LUFS miss queue entry for {file_path}")
    return persisted
