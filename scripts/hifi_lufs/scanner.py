"""Background read-only library LUFS scanner with atomic status reporting and single-instance locking."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import sys
import time
import uuid

try:
    import fcntl
except ImportError:
    fcntl = None

from .measure import DEFAULT_DSD_PLUS, DEFAULT_SOX_DSD, measure_file_lufs
from .missing import is_under_dir as _is_under_dir, note_found, note_missing
from .scanner_fs import (
    AUDIO_EXTS,
    DSD_EXTS,
    _BENIGN_OPEN_ERRNOS,
    _DISCOVER_STATE,
    _ack_proc_files,
    _atomic_write_json,
    _discover_album_siblings,
    _discover_album_siblings_ex,
    _discover_audio_files,
    _drain_miss_queue,
    _drain_miss_queue_ex,
    _method_matches_file,
    _methods_for_file,
    _open_safe_regular_under_root,
    _open_safe_regular_under_root_ex,
    _preserve_proc_files,
    _probe_dsd_family_and_dst,
    _requeue_miss_items,
    _safe_regular_under_root,
)
from .schema import DEFAULT_LOCK
from .store import (
    DEFAULT_MISS_QUEUE,
    DEFAULT_SCAN_STATUS,
    compute_album_key,
    open_rw,
    recompute_album_lufs,
    resolve_db_path,
    unpack_block_energies,
    upsert_track_lufs,
)
from .ways import Ways


_COUNTS = ("discovered", "queued", "measured", "reused", "failed", "skipped")


def run_scan(
    root_dir: str,
    *,
    scope: str = "library",
    force: bool = False,
    workers: int = 2,
    dsd_mode: str = "dsd-30k",
    db_path: str | None = None,
    status_path: str = DEFAULT_SCAN_STATUS,
    miss_queue_path: str = DEFAULT_MISS_QUEUE,
    dsd_plus_bin: str = DEFAULT_DSD_PLUS,
    sox_dsd_bin: str = DEFAULT_SOX_DSD,
    job_id: str | None = None,
    other_roots: tuple[str, ...] = (),
    counts: dict | None = None,
) -> dict:
    """Scans one music folder. `counts` are the figures of the folders before it, `other_roots` those with scans of their own."""
    db = resolve_db_path(db_path)
    jid = job_id or uuid.uuid4().hex[:16]
    started = int(time.time())
    gen = started
    st_doc = {
        "job_id": jid,
        "generation": gen,
        "state": "discovering",
        "scope": scope,
        "discovered": 0,
        "queued": 0,
        "measured": 0,
        "reused": 0,
        "failed": 0,
        "skipped": 0,
        "started_at": started,
        "updated_at": started,
        "last_error_code": "",
        "retry": bool((counts or {}).get("retry")),  # whether something could not be read that may be readable later
    }
    before = {k: int((counts or {}).get(k, 0)) for k in _COUNTS}
    st_doc.update(before, started_at=(counts or st_doc)["started_at"])
    _atomic_write_json(status_path, st_doc)

    # Check root availability BEFORE opening/migrating DB or draining miss queue!
    root_real = os.path.realpath(root_dir)
    root_accessible = False
    if os.path.isdir(root_real):
        try:
            os.listdir(root_real)
            root_accessible = True
        except OSError:
            root_accessible = False
    if not root_accessible:
        if scope != "misses" and os.path.exists(db):
            conn = open_rw(db)
            try:
                note_missing(conn, root_real, other_roots, set(), set(), set(), False)
            finally:
                conn.close()
        st_doc["state"] = "failed"
        st_doc["last_error_code"] = "root_unavailable"
        st_doc["updated_at"] = int(time.time())
        _atomic_write_json(status_path, st_doc)
        return st_doc

    conn = open_rw(db)
    try:
        tasks: list[tuple[str, int, int, int, int, str, str]] = []
        task_keys: set[tuple[str, str]] = set()
        reused_keys: set[tuple[str, str]] = set()
        album_members: dict[tuple[str, str], list[tuple]] = {}
        not_asked_for: set[tuple[str, str]] = set()  # other ways in which these albums were measured; new tracks may lack those
        invalidated_albums: set[str] = set()
        pending_failed_pairs: set[tuple[str, str]] = set()
        wildcard_resolved_albums: set[str] = set()
        subtree_resolved_dirs: set[str] = set()
        ways = Ways(lambda rp: _methods_for_file(rp, dsd_mode, dsd_plus_bin, sox_dsd_bin, root_real=root_real), dsd_plus_bin, sox_dsd_bin)

        def _has_valid_cache_with_blocks(rp: str, md: str, sz: int, mt: int, ino: int) -> bool:
            row = conn.execute(
                "SELECT track_lufs, track_tp_dbtp, raw_rate, ino FROM lufs_variants "
                "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
                (rp, md, sz, mt),
            ).fetchone()
            if not (row and row[0] is not None and row[1] is not None):
                return False
            # PCM cache rows from pre-v4 must have known raw_rate > 0 before reuse
            if md.startswith("pcm_") and int(row[2] or 0) <= 0:
                return False
            # Detect same-size + same-mtime file replacement via ino (dev is another one after each mount of a share)
            if ino > 0 and int(row[3] or 0) != ino:
                return False
            brow = conn.execute(
                "SELECT duration_frames, block_energy_f64le, ino FROM lufs_blocks "
                "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
                (rp, md, sz, mt),
            ).fetchone()
            if not (brow and brow[1]):
                return False
            if ino > 0 and int(brow[2] or 0) != ino:
                return False
            ev = unpack_block_energies(brow[1])
            return bool(ev) and int(brow[0] or 0) == len(ev)

        def _queue_if_needed(rp: str, sz: int, mt: int, dev: int, ino: int, md: str, akey: str) -> None:
            if (rp, md) in task_keys or (rp, md) in reused_keys:
                return
            if not force and _has_valid_cache_with_blocks(rp, md, sz, mt, ino):
                reused_keys.add((rp, md))
                st_doc["reused"] += 1
                return
            task_keys.add((rp, md))
            tasks.append((rp, sz, mt, dev, ino, md, akey))

        # Always drain validated playback miss queue
        hold_proc: dict = {}
        proc_settled = False
        raw_misses, rejected_misses, q_io_errs, q_io_albums = _drain_miss_queue_ex(
            miss_queue_path, root_real, hold_out=hold_proc, other_roots=other_roots
        )
        st_doc["skipped"] += rejected_misses
        queue_read_failed = ("*" in q_io_albums)
        if q_io_errs > 0:
            st_doc["failed"] += q_io_errs
            st_doc["last_error_code"] = "queue_read_error" if queue_read_failed else "discover_io_error"
            invalidated_albums.update(ak for ak in q_io_albums if ak != "*")
        restore_misses_on_error = True

        if scope == "misses":
            affected_albums: set[tuple[str, str]] = set()
            wildcard_pending_albums: set[str] = set()
            subtree_pending_dirs: set[str] = set()
            # Recover invalidated albums ('*', concrete methods) & unvisited subtrees ('**')
            for pend_ak, pend_md in conn.execute("SELECT album_key, method FROM lufs_pending_albums").fetchall():
                if not isinstance(pend_ak, str) or not isinstance(pend_md, str):
                    continue
                if _is_under_dir(pend_ak, root_real):
                    if pend_md == "**":
                        subtree_pending_dirs.add(pend_ak)
                    elif pend_md == "*":
                        wildcard_pending_albums.add(pend_ak)
                    else:
                        affected_albums.add((pend_ak, pend_md))
            for rp, md in raw_misses:
                opened_m, err_m = _open_safe_regular_under_root_ex(rp, root_real)
                if opened_m is None:
                    if err_m not in (0, *_BENIGN_OPEN_ERRNOS):
                        st_doc["failed"] += 1
                        st_doc["last_error_code"] = "discover_io_error"
                        ak_err = compute_album_key(rp)
                        invalidated_albums.add(ak_err)
                        pending_failed_pairs.add((ak_err, md))
                    else:
                        st_doc["skipped"] += 1
                    continue
                crp, fst, mfd = opened_m
                try:
                    os.close(mfd)
                except OSError:
                    pass
                if not _method_matches_file(crp, md):
                    st_doc["skipped"] += 1
                    continue
                akey = compute_album_key(crp)
                affected_albums.add((akey, md))
                _queue_if_needed(crp, int(fst.st_size), int(fst.st_mtime_ns), int(fst.st_dev), int(fst.st_ino), md, akey)
            sibs_by_album: dict[str, list[tuple]] = {}
            for sub_dir in sorted(subtree_pending_dirs):
                sub_files = _discover_audio_files(root_dir, start_dir=sub_dir)
                sub_info = getattr(_DISCOVER_STATE, "info", None) or {}
                sub_root_ok = bool(sub_info.get("root_ok", False))
                sub_trunc = bool(sub_info.get("truncated", False))
                sub_io = int(sub_info.get("io_errors", 0) or 0)
                sub_err_dirs = set(sub_info.get("error_dirs") or ())
                sub_err_trees = set(sub_info.get("error_subtrees") or ())
                sub_ident = sub_info.get("ident_map") if isinstance(sub_info.get("ident_map"), dict) else {}
                # Never treat root_ok=False (e.g. stat(root) EIO after preflight) as an empty completed subtree!
                sub_ok = sub_root_ok and (not sub_trunc) and (sub_io == 0)
                if not sub_root_ok:
                    st_doc["failed"] += 1
                    st_doc["last_error_code"] = "root_unavailable"
                elif sub_io > 0:
                    st_doc["failed"] += sub_io
                    st_doc["last_error_code"] = "discover_io_error"
                elif sub_trunc:
                    st_doc["last_error_code"] = "discover_truncated"
                sub_members: dict[str, list[tuple]] = {}
                for srp, ssz, smt in sub_files:
                    sak = compute_album_key(srp)
                    sdev, sino = sub_ident.get(srp, (0, 0))
                    sub_members.setdefault(sak, []).append((srp, ssz, smt, sdev, sino))
                for sak, smems in sorted(sub_members.items()):
                    if sub_trunc or sak in sub_err_dirs or any(_is_under_dir(sak, edt) for edt in sub_err_trees):
                        invalidated_albums.add(sak)
                        sub_ok = False
                        continue
                    sibs_by_album[sak] = smems
                    probe_ok = True
                    for srp, ssz, smt, sdev, sino in smems:
                        try:
                            fmethods = ways.every_scan(srp)
                        except Exception as exc:
                            st_doc["failed"] += 1
                            st_doc["last_error_code"] = f"probe_error:{type(exc).__name__}"[:64]
                            invalidated_albums.add(sak)
                            pending_failed_pairs.add((sak, "*"))
                            probe_ok = False
                            sub_ok = False
                            break
                        for fmd in fmethods:
                            affected_albums.add((sak, fmd))
                            _queue_if_needed(srp, ssz, smt, sdev, sino, fmd, sak)
                    if probe_ok:
                        wildcard_resolved_albums.add(sak)
                for old_ak, old_md in conn.execute("SELECT album_key, method FROM albums_lufs").fetchall():
                    if not isinstance(old_ak, str) or not isinstance(old_md, str) or not _is_under_dir(old_ak, sub_dir):
                        continue
                    if not sub_ok or old_ak in invalidated_albums or old_ak in sub_err_dirs or any(_is_under_dir(old_ak, edt) for edt in sub_err_trees):
                        invalidated_albums.add(old_ak)
                        pending_failed_pairs.add((old_ak, old_md))
                    else:
                        sibs_by_album.setdefault(old_ak, sub_members.get(old_ak, []))
                        affected_albums.add((old_ak, old_md))
                if sub_ok:
                    subtree_resolved_dirs.add(sub_dir)
                else:
                    pending_failed_pairs.add((sub_dir, "**"))
                    for ed in sub_err_dirs:
                        invalidated_albums.add(ed)
                        pending_failed_pairs.add((ed, "*"))
                    for edt in sub_err_trees:
                        invalidated_albums.add(edt)
                        pending_failed_pairs.add((edt, "**"))
            for akey in sorted(wildcard_pending_albums):
                if akey in invalidated_albums:
                    pending_failed_pairs.add((akey, "*"))
                    continue
                if akey in sibs_by_album:
                    sibs = sibs_by_album[akey]
                else:
                    sibs, sib_io_err = _discover_album_siblings_ex(akey, root_real)
                    if sib_io_err > 0:
                        st_doc["failed"] += sib_io_err
                        st_doc["last_error_code"] = "discover_io_error"
                        invalidated_albums.add(akey)
                        pending_failed_pairs.add((akey, "*"))
                        continue
                    sibs_by_album[akey] = sibs
                probe_ok = True
                for srp, ssz, smt, sdev, sino in sibs:
                    try:
                        fmethods = ways.every_scan(srp)
                    except Exception as exc:
                        st_doc["failed"] += 1
                        st_doc["last_error_code"] = f"probe_error:{type(exc).__name__}"[:64]
                        invalidated_albums.add(akey)
                        pending_failed_pairs.add((akey, "*"))
                        probe_ok = False
                        break
                    for fmd in fmethods:
                        affected_albums.add((akey, fmd))
                        _queue_if_needed(srp, ssz, smt, sdev, sino, fmd, akey)
                if probe_ok:
                    wildcard_resolved_albums.add(akey)
            for akey, md in sorted(affected_albums):
                if akey in invalidated_albums:
                    pending_failed_pairs.add((akey, md))
                    continue
                if akey not in sibs_by_album:
                    sibs, sib_io_err = _discover_album_siblings_ex(akey, root_real)
                    if sib_io_err > 0:
                        st_doc["failed"] += sib_io_err
                        st_doc["last_error_code"] = "discover_io_error"
                        invalidated_albums.add(akey)
                        pending_failed_pairs.add((akey, md))
                        continue
                    sibs_by_album[akey] = sibs
                sibs = sibs_by_album[akey]
                album_members[(akey, md)] = sibs
                for srp, ssz, smt, sdev, sino in sibs:
                    if ways.can_measure(srp, md):
                        _queue_if_needed(srp, ssz, smt, sdev, sino, md, akey)
            with conn:
                note_found(conn, {m[0] for sibs in sibs_by_album.values() for m in sibs})
            # Also reconcile any pre-existing album methods for touched albums against full sibling list
            for akey, sibs in sibs_by_album.items():
                if akey in invalidated_albums:
                    continue
                for (old_md,) in conn.execute("SELECT method FROM albums_lufs WHERE album_key=?", (akey,)).fetchall():
                    if isinstance(old_md, str) and (akey, old_md) not in album_members:
                        album_members[(akey, old_md)] = sibs
                        if all(ways.can_measure(m[0], old_md) for m in sibs):
                            not_asked_for.add((akey, old_md))
            st_doc["discovered"] = before["discovered"] + len(tasks) + st_doc["reused"] - before["reused"]
        else:
            files = _discover_audio_files(root_dir)
            d_info = getattr(_DISCOVER_STATE, "info", None) or {}
            root_ok = bool(d_info.get("root_ok", os.path.isdir(root_real)))
            truncated = bool(d_info.get("truncated", False))
            io_errors = int(d_info.get("io_errors", 0) or 0)
            error_dirs = set(d_info.get("error_dirs") or ())
            error_subtrees = set(d_info.get("error_subtrees") or ())
            ident_map = d_info.get("ident_map") if isinstance(d_info.get("ident_map"), dict) else {}

            complete_enum = (not truncated) and (io_errors == 0)

            # Absent/unmounted root directory must fail safely without wiping cache tables! One is empty that had music.
            had_music = root_ok and note_missing(conn, root_real, other_roots, {f[0] for f in files}, error_dirs, error_subtrees, truncated)
            if not root_ok or (had_music and complete_enum and not files):
                restored_ok = _requeue_miss_items(miss_queue_path, raw_misses) if raw_misses else True
                if restored_ok:
                    _ack_proc_files(hold_proc.get("files", []), hold_proc.get("locks", {}))
                else:
                    _preserve_proc_files(miss_queue_path, hold_proc.get("files", []), hold_proc.get("locks", {}))
                proc_settled = True
                restore_misses_on_error = False
                st_doc["state"] = "failed"
                st_doc["last_error_code"] = "root_unavailable"
                st_doc["updated_at"] = int(time.time())
                _atomic_write_json(status_path, st_doc)
                return st_doc

            if io_errors > 0:
                st_doc["failed"] += io_errors
                st_doc["last_error_code"] = "discover_io_error"
            elif truncated:
                st_doc["last_error_code"] = "discover_truncated"

            st_doc["discovered"] = before["discovered"] + len(files)
            all_dir_members: dict[str, list[tuple]] = {}
            dir_methods: set[tuple[str, str]] = set()
            for rp, sz, mt in files:
                akey = compute_album_key(rp)
                fdev, fino = ident_map.get(rp, (0, 0))
                if fdev == 0 and fino == 0:
                    chk_id = _safe_regular_under_root(rp, root_real)
                    if chk_id is not None:
                        fdev, fino = int(chk_id[1].st_dev), int(chk_id[1].st_ino)
                all_dir_members.setdefault(akey, []).append((rp, sz, mt, fdev, fino))
                try:
                    file_methods = ways.every_scan(rp)
                except Exception as exc:
                    st_doc["failed"] += 1
                    st_doc["last_error_code"] = f"probe_error:{type(exc).__name__}"[:64]
                    error_dirs.add(akey)
                    invalidated_albums.add(akey)
                    pending_failed_pairs.add((akey, "*"))
                    continue
                for md in file_methods:
                    dir_methods.add((akey, md))
                    _queue_if_needed(rp, sz, mt, fdev, fino, md, akey)

            # Only recompute albums when enumeration is complete; persist errored dirs/subtrees!
            for akey, md in sorted(dir_methods):
                if truncated or akey in error_dirs or any(_is_under_dir(akey, st_d) for st_d in error_subtrees):
                    invalidated_albums.add(akey)
                    pending_failed_pairs.add((akey, md))
                else:
                    album_members[(akey, md)] = all_dir_members.get(akey, [])
                    wildcard_resolved_albums.add(akey)

            if complete_enum:
                for p_ak, p_md in conn.execute("SELECT album_key, method FROM lufs_pending_albums").fetchall():
                    if not isinstance(p_ak, str) or not isinstance(p_md, str) or not _is_under_dir(p_ak, root_real):
                        continue
                    if p_md == "**":
                        subtree_resolved_dirs.add(p_ak)
                    elif p_md == "*":
                        wildcard_resolved_albums.add(p_ak)
            else:
                # Incomplete enumeration: leave all affected albums & descendants of error_subtrees as they are!
                for (old_ak,) in conn.execute("SELECT DISTINCT album_key FROM albums_lufs").fetchall():
                    if not isinstance(old_ak, str) or not _is_under_dir(old_ak, root_real):
                        continue
                    if truncated or old_ak in error_dirs or any(_is_under_dir(old_ak, st_d) for st_d in error_subtrees):
                        invalidated_albums.add(old_ak)
                for ed in error_dirs:
                    invalidated_albums.add(ed)
                    pending_failed_pairs.add((ed, "*"))
                for st_d in error_subtrees:
                    invalidated_albums.add(st_d)
                    pending_failed_pairs.add((st_d, "**"))
            for old_ak, old_md in conn.execute(
                "SELECT album_key, method FROM albums_lufs UNION SELECT album_key, method FROM lufs_pending_albums WHERE method NOT IN ('*', '**')"
            ).fetchall():
                if not isinstance(old_ak, str) or not isinstance(old_md, str):
                    continue
                if not _is_under_dir(old_ak, root_real):
                    continue
                if (old_ak, old_md) not in album_members:
                    album_members[(old_ak, old_md)] = all_dir_members.get(old_ak, [])
                    # Used by a player with a limit or another setting for DSD. Only its misses ask for that, so new tracks are measured
                    # in the same way here.
                    if old_ak not in invalidated_albums and any(ways.is_played(m[0], old_md) for m in album_members[(old_ak, old_md)]):
                        for rp, sz, mt, fdev, fino in album_members[(old_ak, old_md)]:
                            if ways.can_measure(rp, old_md) and not _has_valid_cache_with_blocks(rp, old_md, sz, mt, fino):
                                _queue_if_needed(rp, sz, mt, fdev, fino, old_md, old_ak)

            extra_albums: set[tuple[str, str]] = set()
            for rp, md in raw_misses:
                opened_x, err_x = _open_safe_regular_under_root_ex(rp, root_real)
                if opened_x is None:
                    if err_x not in (0, *_BENIGN_OPEN_ERRNOS):
                        st_doc["failed"] += 1
                        st_doc["last_error_code"] = "discover_io_error"
                        ak_err = compute_album_key(rp)
                        invalidated_albums.add(ak_err)
                        pending_failed_pairs.add((ak_err, md))
                    else:
                        st_doc["skipped"] += 1
                    continue
                crp, fst, xfd = opened_x
                try:
                    os.close(xfd)
                except OSError:
                    pass
                if not _method_matches_file(crp, md):
                    st_doc["skipped"] += 1
                    continue
                akey = compute_album_key(crp)
                extra_albums.add((akey, md))
                _queue_if_needed(crp, int(fst.st_size), int(fst.st_mtime_ns), int(fst.st_dev), int(fst.st_ino), md, akey)
            for akey, md in sorted(extra_albums):
                if (
                    truncated
                    or akey in error_dirs
                    or akey in invalidated_albums
                    or any(_is_under_dir(akey, st_d) for st_d in error_subtrees)
                ):
                    invalidated_albums.add(akey)
                    pending_failed_pairs.add((akey, md))
                    continue
                sibs = all_dir_members.get(akey)
                if sibs is None:
                    sibs, sib_io_err = _discover_album_siblings_ex(akey, root_real)
                    if sib_io_err > 0:
                        st_doc["failed"] += sib_io_err
                        st_doc["last_error_code"] = "discover_io_error"
                        invalidated_albums.add(akey)
                        pending_failed_pairs.add((akey, md))
                        continue
                album_members[(akey, md)] = sibs
                for item in sibs:
                    srp, ssz, smt = item[0], int(item[1]), int(item[2])
                    sdev = int(item[3]) if len(item) >= 5 else 0
                    sino = int(item[4]) if len(item) >= 5 else 0
                    if ways.can_measure(srp, md):
                        _queue_if_needed(srp, ssz, smt, sdev, sino, md, akey)

        st_doc["queued"] = before["queued"] + len(tasks)
        st_doc["state"] = "running"
        st_doc["updated_at"] = int(time.time())
        _atomic_write_json(status_path, st_doc)

        def _is_retryable_worker_error(code: str) -> bool:
            if code in (
                "worker_io_error",
                "file_changed",
                "file_changed_during_scan",
                "unsafe_or_missing",
                "unsafe_after_scan",
                "fd_stat_error",
                "probe_rate_failed",
                "timeout",
                "dsd_plus_stat_error",
                "sox_dsd_stat_error",
            ):
                return True
            if code.startswith(("ffmpeg_exec:", "dsd_plus_exec:", "dsd_sox_exec:", "ffmpeg_dsd_exec:")):
                return True
            return code.startswith("unavailable(") and "TP=None" in code

        def _worker(item: tuple[str, int, int, int, int, str, str]):
            rp, sz, mt, dev, ino, md, akey = item
            opened, err_w = _open_safe_regular_under_root_ex(rp, root_real)
            if opened is None:
                if err_w not in (0, *_BENIGN_OPEN_ERRNOS):
                    return item, None, "worker_io_error"
                return item, None, "unsafe_or_missing"
            _, st_before, src_fd = opened
            try:
                if int(st_before.st_size) != sz or int(st_before.st_mtime_ns) != mt:
                    return item, None, "file_changed"
                mres = measure_file_lufs(
                    rp, md,
                    dsd_plus_bin=dsd_plus_bin,
                    sox_dsd_bin=sox_dsd_bin,
                    source_fd=src_fd,
                    expected_ident=(int(st_before.st_dev), int(st_before.st_ino), sz, mt),
                )
                try:
                    st_fd_after = os.fstat(src_fd)
                except OSError:
                    return item, None, "worker_io_error"
                chk_after_open, err_after = _open_safe_regular_under_root_ex(rp, root_real)
                if chk_after_open is None:
                    if err_after not in (0, *_BENIGN_OPEN_ERRNOS):
                        return item, None, "worker_io_error"
                    return item, None, "unsafe_after_scan"
                _, st_after, afd = chk_after_open
                try:
                    os.close(afd)
                except OSError:
                    pass
                if (
                    int(st_fd_after.st_size) != sz
                    or int(st_fd_after.st_mtime_ns) != mt
                    or int(st_after.st_size) != sz
                    or int(st_after.st_mtime_ns) != mt
                    or int(st_after.st_dev) != int(st_before.st_dev)
                    or int(st_after.st_ino) != int(st_before.st_ino)
                ):
                    return item, None, "file_changed_during_scan"
                return (
                    (rp, sz, mt, int(st_before.st_dev), int(st_before.st_ino), md, akey),
                    mres,
                    "" if mres.ok else (mres.error or "measure_failed"),
                )
            finally:
                try:
                    os.close(src_fd)
                except OSError:
                    pass

        def _settle_album(akey: str, md: str) -> bool:
            """Computes an album from its tracks. One without any keeps its value."""
            members, for_now = album_members[(akey, md)], (akey, md) in retryable_failed_albums or (akey, md) in not_asked_for
            if not members:
                return False
            _, _, alb_complete = recompute_album_lufs(conn, akey, md, members, generation=gen, lacking_for_now=for_now)
            return alb_complete or not for_now

        max_w = max(1, min(4, int(workers)))
        last_flush = time.monotonic()
        retryable_failed_albums: set[tuple[str, str]] = set()
        open_tasks = Counter((t[6], t[5]) for t in tasks)
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_worker, t) for t in tasks]
            for fut in as_completed(futs):
                (rp, sz, mt, dev, ino, md, akey), mres, err_code = fut.result()
                if mres is not None and mres.ok:
                    upsert_track_lufs(
                        conn, rp, sz, mt, md,
                        mres.track_lufs, mres.track_tp_dbtp, akey,
                        block_energies=mres.block_energies,
                        duration_frames=mres.duration_frames,
                        raw_rate=mres.raw_rate,
                        dev=dev,
                        ino=ino,
                    )
                    st_doc["measured"] += 1
                else:
                    if _is_retryable_worker_error(err_code):
                        # Retryable worker I/O/race failure keeps album pending for next healthy misses scan!
                        retryable_failed_albums.add((akey, md))
                    elif not _has_valid_cache_with_blocks(rp, md, sz, mt, ino):  # or it was measured before
                        upsert_track_lufs(conn, rp, sz, mt, md, None, None, akey, dev=dev, ino=ino)
                    st_doc["failed"] += 1
                    st_doc["last_error_code"] = err_code[:64]
                open_tasks[(akey, md)] -= 1
                if not open_tasks[(akey, md)] and (akey, md) in album_members and akey not in invalidated_albums:
                    _settle_album(akey, md)  # an album can be used as soon as its last track is measured
                now_m = time.monotonic()
                if now_m - last_flush >= 1.0:
                    st_doc["updated_at"] = int(time.time())
                    _atomic_write_json(status_path, st_doc)
                    last_flush = now_m

        # Recompute complete albums and persist invalidated recovery scope
        reconciled_pairs: list[tuple[str, str]] = []
        for akey, md in album_members:
            if akey not in invalidated_albums and _settle_album(akey, md):
                reconciled_pairs.append((akey, md))
        if not queue_read_failed:
            failed_album_keys = {ak for ak, _ in retryable_failed_albums} | {ak for ak, _ in pending_failed_pairs}
            all_bad_keys = invalidated_albums | failed_album_keys
            for w_ak in wildcard_resolved_albums:
                if w_ak not in all_bad_keys:
                    reconciled_pairs.append((w_ak, "*"))
            for s_dir in subtree_resolved_dirs:
                if not any(_is_under_dir(bk, s_dir) for bk in all_bad_keys):
                    reconciled_pairs.append((s_dir, "**"))
        if invalidated_albums or retryable_failed_albums or pending_failed_pairs:
            pending_pairs: set[tuple[str, str]] = set(retryable_failed_albums) | set(pending_failed_pairs)
            for (ak_m, md_m) in album_members.keys():
                if ak_m in invalidated_albums:
                    pending_pairs.add((ak_m, md_m))
            with conn:
                for bad_ak in invalidated_albums:
                    for (old_md,) in conn.execute("SELECT method FROM albums_lufs WHERE album_key=?", (bad_ak,)).fetchall():
                        if isinstance(old_md, str):
                            pending_pairs.add((bad_ak, old_md))
                for p_ak, p_md in sorted(pending_pairs):
                    conn.execute(
                        "INSERT OR REPLACE INTO lufs_pending_albums(album_key, method, root_path) VALUES (?, ?, ?)",
                        (p_ak, p_md, root_real),
                    )
        if reconciled_pairs and not queue_read_failed:
            with conn:
                for r_ak, r_md in reconciled_pairs:
                    conn.execute(
                        "DELETE FROM lufs_pending_albums WHERE album_key=? AND method=?",
                        (r_ak, r_md),
                    )

        _ack_proc_files(hold_proc.get("files", []), hold_proc.get("locks", {}))
        proc_settled = True
        restore_misses_on_error = False
        st_doc["state"] = "failed" if queue_read_failed else "done"
        st_doc["retry"] |= bool(invalidated_albums or retryable_failed_albums or pending_failed_pairs)
        st_doc["updated_at"] = int(time.time())
        _atomic_write_json(status_path, st_doc)
        return st_doc
    except Exception as exc:
        if locals().get("restore_misses_on_error"):
            rm_list = locals().get("raw_misses") or []
            hp = locals().get("hold_proc") or {}
            restored_ok = _requeue_miss_items(miss_queue_path, rm_list) if rm_list else True
            if restored_ok:
                _ack_proc_files(hp.get("files", []), hp.get("locks", {}))
            else:
                _preserve_proc_files(miss_queue_path, hp.get("files", []), hp.get("locks", {}))
            proc_settled = True
        st_doc["state"] = "failed"
        st_doc["last_error_code"] = str(exc)[:120]
        st_doc["updated_at"] = int(time.time())
        _atomic_write_json(status_path, st_doc)
        raise
    finally:
        if not locals().get("proc_settled") and locals().get("hold_proc"):
            hp = locals()["hold_proc"]
            _preserve_proc_files(miss_queue_path, hp.get("files", []), hp.get("locks", {}))
        conn.close()


def scan_folders(roots: list[str], *, status_path: str = DEFAULT_SCAN_STATUS, job_id: str | None = None, **options) -> dict:
    """Scans the music folders one after the other and reports them as one job."""
    reals = list(dict.fromkeys(os.path.realpath(r) for r in roots))
    reals = [r for r in reals if not any(r != o and _is_under_dir(r, o) for o in reals)]
    jid = job_id or uuid.uuid4().hex[:16]
    doc: dict = {}
    error = ""
    for root in reals:
        doc = run_scan(root, status_path=status_path, job_id=jid, counts=doc or None,
                       other_roots=tuple(r for r in reals if r != root), **options)
        if doc["state"] == "failed":
            error = error or doc["last_error_code"] or "failed"
    if error and doc["state"] != "failed":
        doc.update(state="failed", last_error_code=error)
        _atomic_write_json(status_path, doc)
    return doc


def main() -> int:
    ap = argparse.ArgumentParser(description="Hi-Fi DSP LUFS library scanner")
    ap.add_argument("--root", action="append", help="music folder; may be given more than once (default /music)")
    ap.add_argument("--scope", default="library", choices=("library", "missing", "misses"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--dsd-mode", default="dsd-30k", choices=("dsd-30k", "dsd-50k"))
    ap.add_argument("--db", default="")
    ap.add_argument("--status", default=DEFAULT_SCAN_STATUS)
    ap.add_argument("--miss-queue", default=DEFAULT_MISS_QUEUE)
    ap.add_argument("--lock", default=DEFAULT_LOCK)
    ap.add_argument("--lock-fd", type=int, default=-1)
    ap.add_argument("--job-id", default="")
    args = ap.parse_args()

    try:
        os.nice(10)
        # For whatever plays meanwhile: only time that nothing else wants. The decoders inherit it.
        os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
    except (AttributeError, OSError):
        pass

    lock_fd = None
    if args.lock_fd >= 0:
        lock_fd = args.lock_fd
    elif fcntl is not None and args.lock:
        os.makedirs(os.path.dirname(os.path.abspath(args.lock)), exist_ok=True)
        lock_fd = os.open(args.lock, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock_fd)
            sys.stderr.write("hifi_lufs.scanner: another scan is already running\n")
            return 3

    try:
        st_doc = scan_folders(
            args.root or ["/music"],
            scope=args.scope,
            force=args.force,
            workers=args.workers,
            dsd_mode=args.dsd_mode,
            db_path=args.db or None,
            status_path=args.status,
            miss_queue_path=args.miss_queue,
            job_id=args.job_id or None,
        )
        return 0 if st_doc.get("state") == "done" else 1
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass


if __name__ == "__main__":
    raise SystemExit(main())
