"""Root-anchored filesystem discovery, DSD header probing, and miss-queue drain helpers for hifi_lufs."""

import errno
import json
import os
import stat
import threading
import time

try:
    import fcntl
except ImportError:
    fcntl = None

from .measure import _probe_dsd_family_and_dst, is_valid_method_tag, probe_binary_state
from .method import decode_method_tag

AUDIO_EXTS = {".flac", ".flc", ".wav", ".aif", ".aiff", ".alac", ".m4a", ".mp4", ".wv", ".dsf", ".dff"}
DSD_EXTS = {".dsf", ".dff"}
_DISCOVER_STATE = threading.local()
_BENIGN_OPEN_ERRNOS = {errno.ELOOP, errno.ENOENT, errno.ENOTDIR}
_NOT_THERE_ERRNOS = {0, errno.ELOOP, errno.ENOTDIR}  # of a file or folder that was just listed, so ENOENT is a fault
_ACTIVE_PROC_LOCK = threading.Lock()
_ACTIVE_PROC_FILES: set[str] = set()


def _close_fd(fd: int | None) -> None:
    if fd is not None and fd >= 0:
        try:
            os.close(fd)
        except OSError:
            pass


def _unlock_close_fd(fd: int | None) -> None:
    if fd is not None and fd >= 0:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            _close_fd(fd)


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


def _atomic_write_json(path: str, data: dict) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{time.time_ns()}"
    raw = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _safe_subdir_under_root(sub_dir: str, root_real: str) -> str:
    """Validate sub_dir is a non-symlink directory inside (or equal to) root_real: 'dir' | 'missing' | 'error'."""
    if not sub_dir or "\x00" in sub_dir or not root_real:
        return "missing"
    cur_fd = -1
    try:
        cand_abs = os.path.normpath(os.path.abspath(sub_dir))
        if os.path.commonpath([root_real, cand_abs]) != root_real:
            return "missing"
        o_nofollow = getattr(os, "O_NOFOLLOW", 0)
        o_dir = getattr(os, "O_DIRECTORY", 0)
        cur_fd = os.open(root_real, os.O_RDONLY | o_dir)
        if cand_abs != root_real:
            rel = os.path.relpath(cand_abs, root_real)
            parts = rel.split(os.sep)
            if not parts or any((not p or p in (".", "..")) for p in parts):
                return "missing"
            for part in parts:
                nxt = os.open(part, os.O_RDONLY | o_dir | o_nofollow, dir_fd=cur_fd)
                _close_fd(cur_fd)
                cur_fd = nxt
        return "dir"
    except OSError as exc:
        return "missing" if int(exc.errno or 0) in _BENIGN_OPEN_ERRNOS else "error"
    except ValueError:
        return "missing"
    finally:
        _close_fd(cur_fd)


def _open_safe_regular_under_root_ex(file_path: str, root_real: str) -> tuple[tuple[str, os.stat_result, int] | None, int]:
    """Root-anchored dir_fd step-by-step O_DIRECTORY|O_NOFOLLOW traversal returning (result, fs_errno).
    Returns err_no == 0 for deterministic policy rejections (out-of-root, unsupported ext, bad path, non-regular)
    so only genuine OS filesystem errors trigger I/O retries/album invalidation.
    """
    if not file_path or "\x00" in file_path or not root_real:
        return None, 0
    ext = os.path.splitext(file_path)[1].lower()
    if ext not in AUDIO_EXTS:
        return None, 0
    cur_fd = -1
    try:
        cand_abs = os.path.normpath(os.path.abspath(file_path))
        if os.path.commonpath([root_real, cand_abs]) != root_real or cand_abs == root_real:
            return None, 0
        rel = os.path.relpath(cand_abs, root_real)
        parts = rel.split(os.sep)
        if not parts or any((not p or p in (".", "..")) for p in parts):
            return None, 0

        o_nofollow = getattr(os, "O_NOFOLLOW", 0)
        o_dir = getattr(os, "O_DIRECTORY", 0)
        cur_fd = os.open(root_real, os.O_RDONLY | o_dir)
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | o_dir | o_nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = nxt
        leaf_fd = os.open(parts[-1], os.O_RDONLY | o_nofollow, dir_fd=cur_fd)
        os.close(cur_fd)
        cur_fd = -1
        try:
            fst = os.fstat(leaf_fd)
            if not stat.S_ISREG(fst.st_mode) or fst.st_size <= 0:
                os.close(leaf_fd)
                return None, 0
            return (cand_abs, fst, leaf_fd), 0
        except Exception:
            os.close(leaf_fd)
            raise
    except OSError as exc:
        _close_fd(cur_fd)
        return None, int(exc.errno or errno.EIO)
    except ValueError:
        _close_fd(cur_fd)
        return None, 0


def _open_safe_regular_under_root(file_path: str, root_real: str) -> tuple[str, os.stat_result, int] | None:
    res, _err = _open_safe_regular_under_root_ex(file_path, root_real)
    return res


def _safe_regular_under_root(file_path: str, root_real: str) -> tuple[str, os.stat_result] | None:
    """Strictly validate file_path is a non-symlink regular audio file inside root_real."""
    opened = _open_safe_regular_under_root(file_path, root_real)
    if opened is None:
        return None
    cur, fst, fd = opened
    _close_fd(fd)
    return cur, fst


def _methods_for_file(
    file_path: str,
    dsd_mode: str,
    dsd_plus_bin: str,
    sox_dsd_bin: str,
    *,
    root_real: str = "",
) -> list[str]:
    ext = os.path.splitext(file_path)[1].lower()
    if ext not in DSD_EXTS:
        return ["pcm_v2_native"]
    is_48k, is_dst = False, False
    if root_real:
        opened, err_no = _open_safe_regular_under_root_ex(file_path, root_real)
        if opened is None:
            if err_no not in _NOT_THERE_ERRNOS:
                # Surface DSD open I/O failure instead of silently returning []
                raise OSError(err_no, "dsd_probe_open_failed", file_path)
            return []
        _, _, fd = opened
        try:
            is_48k, is_dst = _probe_dsd_family_and_dst(file_path, source_fd=fd, raise_io=True)
        finally:
            _close_fd(fd)
    else:
        is_48k, is_dst = _probe_dsd_family_and_dst(file_path, raise_io=True)
    dp_st = probe_binary_state(dsd_plus_bin)
    if dp_st == "io_error":
        raise OSError(errno.EIO, "decoder_stat_failed", dsd_plus_bin)
    sx_st = probe_binary_state(sox_dsd_bin)
    if sx_st == "io_error":
        raise OSError(errno.EIO, "decoder_stat_failed", sox_dsd_bin)
    dp_ok = (dp_st == "present")
    sx_ok = (sx_st == "present")
    rates = (192000, 384000) if is_48k else (176400, 352800)
    methods: list[str] = []
    for r in rates:
        m = decode_method_tag(True, is_dst, True, dsd_mode, r, dp_ok, sx_ok)
        if m not in methods:
            methods.append(m)
    return methods


def _discover_audio_files(
    root_dir: str,
    max_depth: int = 16,
    max_files: int = 2_000_000,
    *,
    start_dir: str = "",
) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    ident_map: dict[str, tuple[int, int]] = {}
    err_dirs: set[str] = set()
    err_subtrees: set[str] = set()
    info: dict[str, object] = {
        "root_ok": False,
        "truncated": False,
        "io_errors": 0,
        "error_dirs": err_dirs,
        "error_subtrees": err_subtrees,
        "ident_map": ident_map,
    }
    _DISCOVER_STATE.info = info
    root_real = os.path.realpath(root_dir)
    if not os.path.isdir(root_real):
        return out
    info["root_ok"] = True
    walk_root = root_real
    if start_dir:
        sub_st = _safe_subdir_under_root(start_dir, root_real)
        if sub_st == "missing":
            return out
        if sub_st == "error":
            info["io_errors"] = 1
            err_subtrees.add(os.path.normpath(os.path.abspath(start_dir)))
            return out
        walk_root = os.path.normpath(os.path.abspath(start_dir))
    base_depth = root_real.rstrip(os.sep).count(os.sep)
    if walk_root.rstrip(os.sep).count(os.sep) - base_depth > max_depth:
        info["truncated"] = True
        return out

    # Explicit os.scandir traversal (never lets os.walk swallow DirEntry.is_dir OSError!)
    stack: list[str] = [walk_root]
    while stack:
        cur = stack.pop()
        depth = cur.rstrip(os.sep).count(os.sep) - base_depth
        try:
            with os.scandir(cur) as it:
                entries = sorted(list(it), key=lambda e: e.name)
        except OSError as exc:
            closed = exc.errno == errno.EACCES and os.path.basename(cur) == "lost+found"  # only root may read that of a file system
            if int(exc.errno or 0) not in (_BENIGN_OPEN_ERRNOS if cur == walk_root else _NOT_THERE_ERRNOS) and not closed:
                info["io_errors"] = int(info["io_errors"]) + 1  # type: ignore[arg-type]
                err_subtrees.add(os.path.normpath(os.path.abspath(str(getattr(exc, "filename", None) or cur))))
            continue

        sub_dirs: list[str] = []
        file_names: list[str] = []
        for entry in entries:
            name = entry.name
            if name.startswith("."):
                continue
            ep = os.path.join(cur, name)
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError as exc:
                if int(exc.errno or 0) not in _BENIGN_OPEN_ERRNOS:
                    info["io_errors"] = int(info["io_errors"]) + 1  # type: ignore[arg-type]
                    err_subtrees.add(os.path.normpath(ep))
                    if os.path.splitext(name)[1].lower() in AUDIO_EXTS:
                        err_dirs.add(os.path.normpath(cur))
                continue
            (sub_dirs if is_dir else file_names).append(name)

        if depth >= max_depth:
            if sub_dirs:
                info["truncated"] = True
        else:
            safe_dirs: list[str] = []
            for d in sub_dirs:
                dp = os.path.join(cur, d)
                try:
                    if not stat.S_ISLNK(os.lstat(dp).st_mode):
                        safe_dirs.append(dp)
                except OSError as exc:
                    if int(exc.errno or 0) not in _NOT_THERE_ERRNOS:
                        info["io_errors"] = int(info["io_errors"]) + 1  # type: ignore[arg-type]
                        err_subtrees.add(os.path.normpath(dp))
                    continue
            for dp in reversed(safe_dirs):
                stack.append(dp)

        for name in file_names:
            if os.path.splitext(name)[1].lower() not in AUDIO_EXTS:
                continue
            if len(out) >= max_files:
                info["truncated"] = True
                return out
            checked, err_no = _open_safe_regular_under_root_ex(os.path.join(cur, name), root_real)
            if checked is None:
                if err_no not in _NOT_THERE_ERRNOS:
                    info["io_errors"] = int(info["io_errors"]) + 1  # type: ignore[arg-type]
                    err_dirs.add(os.path.normpath(cur))
                continue
            rp, st, fd = checked
            _close_fd(fd)
            ident_map[rp] = (int(st.st_dev), int(st.st_ino))
            out.append((rp, int(st.st_size), int(st.st_mtime_ns)))
    return out


def _discover_album_siblings_ex(album_dir: str, root_real: str, method: str = "") -> tuple[list[tuple[str, int, int, int, int]], int]:
    """List ALL regular non-symlink audio tracks in album_dir with (path, size, mtime_ns, dev, ino) plus I/O error count."""
    out: list[tuple[str, int, int, int, int]] = []
    io_errors = 0
    try:
        if os.path.commonpath([root_real, album_dir]) != root_real:
            return out, 0
        entries = sorted(os.listdir(album_dir))
    except ValueError:
        return out, 0
    except OSError as exc:
        if int(exc.errno or 0) not in _BENIGN_OPEN_ERRNOS:
            io_errors += 1
        return out, io_errors
    for name in entries:
        if name.startswith("."):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in AUDIO_EXTS:
            continue
        checked, err_no = _open_safe_regular_under_root_ex(os.path.join(album_dir, name), root_real)
        if checked is None:
            if err_no not in _NOT_THERE_ERRNOS:
                io_errors += 1
            continue
        rp, st, fd = checked
        _close_fd(fd)
        out.append((rp, int(st.st_size), int(st.st_mtime_ns), int(st.st_dev), int(st.st_ino)))
    return out, io_errors


def _discover_album_siblings(album_dir: str, root_real: str, method: str = "") -> list[tuple[str, int, int, int, int]]:
    sibs, _err = _discover_album_siblings_ex(album_dir, root_real, method)
    return sibs


def _method_matches_file(file_path: str, method: str) -> bool:
    is_dsd_file = os.path.splitext(file_path)[1].lower() in DSD_EXTS
    is_dsd_method = not method.startswith("pcm_")
    return is_dsd_file == is_dsd_method


def _requeue_miss_items(queue_path: str, items: list[tuple[str, str]]) -> bool:
    """Atomically write restored miss items via _write_all_fd + os.replace; return True iff durably persisted."""
    if not queue_path or not items:
        return True
    now = int(time.time())
    payload = "".join(
        json.dumps({"path": rp, "method": md, "ts": now}, ensure_ascii=False) + "\n"
        for rp, md in items
    ).encode("utf-8")
    tok = f"{os.getpid()}.{time.time_ns()}"
    sp_tmp = f"{queue_path}.sptmp.restore.{tok}"
    sp_dst = f"{queue_path}.spill.restore.{tok}"
    try:
        fd = os.open(sp_tmp, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o644)
        try:
            _write_all_fd(fd, payload)
        finally:
            os.close(fd)
        os.replace(sp_tmp, sp_dst)
        return True
    except OSError:
        try:
            os.unlink(sp_tmp)
        except OSError:
            pass
        return False


def _is_spill_file(nm: str, spill_prefix: str) -> bool:
    return nm.startswith(spill_prefix) and ".proc." not in nm


def _is_proc_file(nm: str, qbase: str, spill_prefix: str) -> bool:
    return nm.startswith(f"{qbase}.proc.") or (nm.startswith(spill_prefix) and ".proc." in nm)


def _safe_listdir_retry(qdir: str) -> list[str] | None:
    for _ in range(2):
        try:
            return sorted(os.listdir(qdir))
        except OSError:
            pass
    return None


def _probe_reg_file_state(path: str) -> str:
    """Explicitly distinguish regular file vs missing vs symlink/other vs I/O error."""
    for _ in range(2):
        try:
            st = os.stat(path, follow_symlinks=False)
            return "regular" if stat.S_ISREG(st.st_mode) else "other"
        except (FileNotFoundError, NotADirectoryError):
            return "missing"
        except OSError:
            pass
    return "error"


def _probe_dir_state(path: str) -> str:
    """Explicitly distinguish directory vs missing vs other vs I/O error."""
    for _ in range(2):
        try:
            st = os.stat(path)
            return "dir" if stat.S_ISDIR(st.st_mode) else "other"
        except (FileNotFoundError, NotADirectoryError):
            return "missing"
        except OSError:
            pass
    return "error"


def _safe_replace_retry(src: str, dst: str) -> int:
    """Return 1 if replaced, 0 if src vanished (ENOENT), -1 on persistent I/O error."""
    for _ in range(2):
        try:
            os.replace(src, dst)
            return 1
        except FileNotFoundError:
            return 0
        except OSError:
            pass
    return -1


def _try_claim_proc_file(pf: str, proc_locks: dict[str, int | None]) -> str:
    """Claim a .proc. file exclusively across threads and processes; return 'claimed', 'skip', or 'error'."""
    with _ACTIVE_PROC_LOCK:
        if pf in _ACTIVE_PROC_FILES:
            return "skip"
        _ACTIVE_PROC_FILES.add(pf)
    lfd: int | None = None
    if fcntl is not None:
        opened = False
        vanished = False
        for _ in range(2):
            try:
                lfd = os.open(pf, os.O_RDONLY)
                opened = True
                break
            except FileNotFoundError:
                vanished = True
                break
            except OSError:
                lfd = None
        if not opened or lfd is None:
            with _ACTIVE_PROC_LOCK:
                _ACTIVE_PROC_FILES.discard(pf)
            # Never claim without an exclusive flock when fcntl is available!
            return "skip" if vanished else "error"
        locked = False
        busy = False
        for _ in range(2):
            try:
                fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                    busy = True
                    break
        if not locked:
            _close_fd(lfd)
            with _ACTIVE_PROC_LOCK:
                _ACTIVE_PROC_FILES.discard(pf)
            return "skip" if busy else "error"
        # Verify locked fd still refers to live directory entry pf (prevents post-unlink/rename race)
        verified = False
        gone = False
        for _ in range(2):
            try:
                fst = os.fstat(lfd)
                pst = os.stat(pf, follow_symlinks=False)
                if fst.st_dev == pst.st_dev and fst.st_ino == pst.st_ino and stat.S_ISREG(pst.st_mode):
                    verified = True
                else:
                    gone = True
                break
            except FileNotFoundError:
                gone = True
                break
            except OSError:
                pass
        if not verified:
            _unlock_close_fd(lfd)
            with _ACTIVE_PROC_LOCK:
                _ACTIVE_PROC_FILES.discard(pf)
            return "skip" if gone else "error"
    proc_locks[pf] = lfd
    return "claimed"


def _release_proc_lock_fd(proc_locks: dict[str, int | None], pf: str) -> None:
    _unlock_close_fd(proc_locks.pop(pf, None))


def _ack_proc_files(proc_files: list[str], proc_locks: dict[str, int | None]) -> None:
    """Unlink each settled .proc. file WHILE still holding its exclusive flock, then release lock."""
    for pf in proc_files:
        try:
            for _ in range(2):
                try:
                    os.unlink(pf)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    pass
        finally:
            _release_proc_lock_fd(proc_locks, pf)
            with _ACTIVE_PROC_LOCK:
                _ACTIVE_PROC_FILES.discard(pf)


def _preserve_proc_files(queue_path: str, proc_files: list[str], proc_locks: dict[str, int | None]) -> None:
    """Rename each preserved .proc. file to .spill.retry.* WHILE holding its exclusive flock, then release lock."""
    for idx, pf in enumerate(proc_files):
        retry_sp = f"{queue_path}.spill.retry.{os.getpid()}.{time.time_ns()}.{idx}"
        try:
            _safe_replace_retry(pf, retry_sp)
        finally:
            _release_proc_lock_fd(proc_locks, pf)
            with _ACTIVE_PROC_LOCK:
                _ACTIVE_PROC_FILES.discard(pf)


def _drain_miss_queue_ex(
    queue_path: str,
    root_real: str,
    max_items: int = 4096,
    *,
    hold_out: dict | None = None,
    other_roots: tuple[str, ...] = (),
) -> tuple[list[tuple[str, str]], int, int, set[str]]:
    """Drain main miss queue + atomic spill + orphaned .proc. files; distinguish empty vs busy/stat/flock/rotate/read errors."""
    if not queue_path:
        return [], 0, 0, set()
    qdir = os.path.dirname(os.path.abspath(queue_path))
    qbase = os.path.basename(queue_path)
    spill_prefix = f"{qbase}.spill."
    main_st = _probe_reg_file_state(queue_path)
    if main_st == "error":
        return [], 0, 1, {"*"}
    has_main = (main_st == "regular")
    has_pending_dir_files = False
    dir_st = _probe_dir_state(qdir)
    if dir_st == "error":
        return [], 0, 1, {"*"}
    if dir_st == "dir":
        entries0 = _safe_listdir_retry(qdir)
        if entries0 is None:
            # Never confuse listdir EIO with an empty queue!
            return [], 0, 1, {"*"}
        for nm in entries0:
            if _is_spill_file(nm, spill_prefix) or _is_proc_file(nm, qbase, spill_prefix):
                cand_p = os.path.join(qdir, nm)
                cand_st = _probe_reg_file_state(cand_p)
                if cand_st == "error":
                    return [], 0, 1, {"*"}
                if cand_st == "regular":
                    if _is_proc_file(nm, qbase, spill_prefix):
                        with _ACTIVE_PROC_LOCK:
                            if cand_p in _ACTIVE_PROC_FILES:
                                continue
                    has_pending_dir_files = True
                    break
    if not has_main and not has_pending_dir_files:
        return [], 0, 0, set()

    qlock_fd: int | None = None
    if fcntl is not None:
        qlock_path = f"{queue_path}.lock"
        try:
            qlock_fd = os.open(qlock_path, os.O_CREAT | os.O_RDWR, 0o644)
            acquired = False
            for _ in range(5):
                try:
                    fcntl.flock(qlock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    time.sleep(0.001)
            if not acquired:
                os.close(qlock_fd)
                # Queue non-empty but lock stayed held -> report incomplete drain instead of false empty!
                return [], 0, 1, {"*"}
        except OSError:
            _close_fd(qlock_fd)
            qlock_fd = None
            return [], 0, 1, {"*"}

    proc_files: list[str] = []
    proc_locks: dict[str, int | None] = {}
    io_errors = 0
    io_error_albums: set[str] = set()
    try:
        main_st1 = _probe_reg_file_state(queue_path)
        if main_st1 == "error":
            io_errors += 1
            io_error_albums.add("*")
        elif main_st1 == "regular":
            tmp = f"{queue_path}.proc.{os.getpid()}.{time.time_ns()}"
            rc_rep = _safe_replace_retry(queue_path, tmp)
            if rc_rep == 1:
                cst = _try_claim_proc_file(tmp, proc_locks)
                if cst == "claimed":
                    proc_files.append(tmp)
                elif cst == "error":
                    io_errors += 1
                    io_error_albums.add("*")
            elif rc_rep < 0:
                io_errors += 1
                io_error_albums.add("*")
        dir_st1 = _probe_dir_state(qdir)
        if dir_st1 == "error":
            io_errors += 1
            io_error_albums.add("*")
        elif dir_st1 == "dir":
            entries1 = _safe_listdir_retry(qdir)
            if entries1 is None:
                io_errors += 1
                io_error_albums.add("*")
            else:
                fresh_set = set(proc_files)
                for idx, nm in enumerate(entries1):
                    full_p = os.path.join(qdir, nm)
                    if full_p in fresh_set:
                        continue
                    if _is_spill_file(nm, spill_prefix):
                        sp_st = _probe_reg_file_state(full_p)
                        if sp_st == "error":
                            io_errors += 1
                            io_error_albums.add("*")
                        elif sp_st == "regular":
                            tmp_sp = f"{full_p}.proc.{os.getpid()}.{time.time_ns()}.{idx}"
                            rc_sp = _safe_replace_retry(full_p, tmp_sp)
                            if rc_sp == 1:
                                cst = _try_claim_proc_file(tmp_sp, proc_locks)
                                if cst == "claimed":
                                    proc_files.append(tmp_sp)
                                    fresh_set.add(tmp_sp)
                                elif cst == "error":
                                    io_errors += 1
                                    io_error_albums.add("*")
                            elif rc_sp < 0:
                                io_errors += 1
                                io_error_albums.add("*")
                    elif _is_proc_file(nm, qbase, spill_prefix):
                        pr_st = _probe_reg_file_state(full_p)
                        if pr_st == "error":
                            io_errors += 1
                            io_error_albums.add("*")
                        elif pr_st == "regular":
                            cst = _try_claim_proc_file(full_p, proc_locks)
                            if cst == "claimed":
                                proc_files.append(full_p)
                                fresh_set.add(full_p)
                            elif cst == "error":
                                io_errors += 1
                                io_error_albums.add("*")
    finally:
        if qlock_fd is not None:
            # Always close qlock_fd in its own finally so LOCK_UN EIO never leaks a locked FD!
            _unlock_close_fd(qlock_fd)
            qlock_fd = None

    if not proc_files:
        return [], 0, io_errors, io_error_albums

    items: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    overflow_lines: list[str] = []
    retry_lines: list[str] = []
    read_failed_files: set[str] = set()
    rejected = 0
    try:
        for pf_idx, pf in enumerate(proc_files):
            raw_lines: list[str] | None = None
            for _rd_try in range(2):
                try:
                    with open(pf, "r", encoding="utf-8", errors="replace") as f:
                        raw_lines = f.readlines()
                    break
                except OSError:
                    raw_lines = None
            if raw_lines is None:
                # Persistent read failure -> preserve file for retry AND report I/O failure!
                read_failed_files.add(pf)
                io_errors += 1
                io_error_albums.add("*")
                _preserve_proc_files(queue_path, [pf], proc_locks)
                continue
            for raw_line in raw_lines:
                if len(items) >= max_items:
                    if raw_line.strip() and len(overflow_lines) < 65536:
                        overflow_lines.append(raw_line if raw_line.endswith("\n") else (raw_line + "\n"))
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if not isinstance(obj, dict):
                        rejected += 1
                        continue
                    fp = obj.get("path")
                    md = obj.get("method")
                    if not isinstance(fp, str) or not isinstance(md, str) or not is_valid_method_tag(md):
                        rejected += 1
                        continue
                except (json.JSONDecodeError, ValueError, TypeError):
                    rejected += 1
                    continue
                opened, err_no = _open_safe_regular_under_root_ex(fp, root_real)
                if opened is None:
                    if err_no not in (0, *_BENIGN_OPEN_ERRNOS):
                        # Keep EIO-blocked entry for retry, report failure & invalidate its album!
                        io_errors += 1
                        try:
                            io_error_albums.add(os.path.dirname(os.path.normpath(os.path.abspath(fp))))
                        except Exception:
                            pass
                        if len(retry_lines) < 65536:
                            retry_lines.append(raw_line if raw_line.endswith("\n") else (raw_line + "\n"))
                    elif len(retry_lines) < 65536 and any(os.path.realpath(fp).startswith(r + os.sep) for r in other_roots):
                        retry_lines.append(raw_line if raw_line.endswith("\n") else (raw_line + "\n"))  # for the scan of that folder
                    else:
                        rejected += 1
                    continue
                rp, _st, fd = opened
                _close_fd(fd)
                if not _method_matches_file(rp, md):
                    rejected += 1
                    continue
                key = (rp, md)
                if key not in seen:
                    seen.add(key)
                    items.append(key)
    finally:
        # Durably write & replace requeue/overflow BEFORE unlinking proc_files; if that fails, preserve!
        remaining_procs = [pf for pf in proc_files if pf not in read_failed_files]
        requeue_payload = overflow_lines + retry_lines
        requeue_ok = True
        if requeue_payload:
            sp_tmp = f"{queue_path}.sptmp.{os.getpid()}.{time.time_ns()}"
            sp_dst = f"{queue_path}.spill.requeue.{os.getpid()}.{time.time_ns()}"
            try:
                fd = os.open(sp_tmp, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o644)
                try:
                    _write_all_fd(fd, "".join(requeue_payload).encode("utf-8"))
                finally:
                    os.close(fd)
                os.replace(sp_tmp, sp_dst)
            except OSError:
                requeue_ok = False
                io_errors += 1
                io_error_albums.add("*")
                try:
                    os.unlink(sp_tmp)
                except OSError:
                    pass
        if not requeue_ok:
            _preserve_proc_files(queue_path, remaining_procs, proc_locks)
        elif hold_out is not None:
            hold_out["files"] = remaining_procs
            hold_out["locks"] = proc_locks
        else:
            _ack_proc_files(remaining_procs, proc_locks)
    return items, rejected, io_errors, io_error_albums


def _drain_miss_queue(queue_path: str, root_real: str, max_items: int = 4096) -> tuple[list[tuple[str, str]], int]:
    items, rejected, _io_errs, _io_albums = _drain_miss_queue_ex(queue_path, root_real, max_items=max_items)
    return items, rejected
