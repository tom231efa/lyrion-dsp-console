"""Background read-only library LUFS scanner with atomic status reporting and single-instance locking."""

import argparse
import os
import signal
import sys
import time

try:
    import fcntl
except ImportError:
    fcntl = None

from .channels import channels_of
from .measure import DEFAULT_DSD_PLUS, DEFAULT_SOX_DSD
from .measuring import Albums, Measuring, Task, has_measurement
from .method import MIXED
from .missing import is_under_dir as _is_under_dir, note_found, note_missing
from .progress import COUNTS, Progress
from .scanner_fs import (
    _BENIGN_OPEN_ERRNOS,
    _DISCOVER_STATE,
    _ack_proc_files,
    _discover_album_siblings_ex,
    _discover_audio_files,
    _drain_miss_queue_ex,
    _methods_for_file,
    _open_safe_regular_under_root_ex,
    _preserve_proc_files,
    _requeue_miss_items,
    _safe_regular_under_root,
)
from .schema import DEFAULT_LOCK
from .stopping import Stop, Stopped
from .store import (
    DEFAULT_MISS_QUEUE,
    DEFAULT_SCAN_STATUS,
    compute_album_key,
    open_rw,
    resolve_db_path,
)
from .ways import Ways


def run_scan(
    root_dir: str,
    progress: Progress,
    stop: Stop,
    *,
    force: bool = False,
    workers: int = 2,
    dsd_mode: str = "dsd-30k",
    db_path: str | None = None,
    miss_queue_path: str = DEFAULT_MISS_QUEUE,
    dsd_plus_bin: str = DEFAULT_DSD_PLUS,
    sox_dsd_bin: str = DEFAULT_SOX_DSD,
    other_roots: tuple[str, ...] = (),
    last: bool = True,
) -> None:
    """Scans one music folder; `last` if no other is to follow, and `other_roots` are those with scans of their own. Adds to the
    figures of the folders before it. Raises Stopped when the user wants no more."""
    db = resolve_db_path(db_path)
    gen = int(time.time())
    st_doc, scope = progress.doc, progress.doc["scope"]
    before = {k: st_doc[k] for k in COUNTS}
    root_real = os.path.realpath(root_dir)
    progress.folder(root_real)
    stop.at_once()

    # Check root availability BEFORE opening/migrating DB or draining miss queue!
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
        st_doc.update(state="failed", last_error_code="root_unavailable")
        return

    conn = open_rw(db)
    try:
        tasks: list[Task] = []
        task_keys: set[tuple[str, str]] = set()
        reused_keys: set[tuple[str, str]] = set()
        album_members: dict[tuple[str, str], list[tuple]] = {}
        not_asked_for: set[tuple[str, str]] = set()  # other ways in which these albums were measured; new tracks may lack those
        invalidated_albums: set[str] = set()
        pending_failed_pairs: set[tuple[str, str]] = set()
        wildcard_resolved_albums: set[str] = set()
        subtree_resolved_dirs: set[str] = set()
        ways = Ways(lambda rp: _methods_for_file(rp, dsd_mode, dsd_plus_bin, sox_dsd_bin, root_real=root_real, channels_of=lambda p: channels_of(conn, p)),
                    dsd_plus_bin, sox_dsd_bin)

        def _queue_if_needed(rp: str, sz: int, mt: int, dev: int, ino: int, md: str, akey: str) -> None:
            if (rp, md) in task_keys or (rp, md) in reused_keys:
                return
            if not force and has_measurement(conn, rp, md, sz, mt, ino):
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
            closed = {ak for ak in q_io_albums if ak != "*"}
            progress.fail("queue_read_error" if queue_read_failed else "discover_io_error", *closed, count=q_io_errs)
            invalidated_albums.update(closed)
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
                        progress.fail("discover_io_error", rp)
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
                if not ways.fits(crp, md):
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
                    progress.fail("root_unavailable")
                elif sub_io > 0:
                    progress.fail("discover_io_error", *sub_info["unread"], count=sub_io)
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
                            progress.fail(f"probe_error:{type(exc).__name__}", srp)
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
                        progress.fail("discover_io_error", akey, count=sib_io_err)
                        invalidated_albums.add(akey)
                        pending_failed_pairs.add((akey, "*"))
                        continue
                    sibs_by_album[akey] = sibs
                probe_ok = True
                for srp, ssz, smt, sdev, sino in sibs:
                    try:
                        fmethods = ways.every_scan(srp)
                    except Exception as exc:
                        progress.fail(f"probe_error:{type(exc).__name__}", srp)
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
                        progress.fail("discover_io_error", akey, count=sib_io_err)
                        invalidated_albums.add(akey)
                        pending_failed_pairs.add((akey, md))
                        continue
                    sibs_by_album[akey] = sibs
                sibs = sibs_by_album[akey]
                for way in ways.of_album([m[0] for m in sibs], md):
                    album_members[(akey, way)] = sibs
                    for srp, ssz, smt, sdev, sino in sibs:
                        if ways.can_measure(srp, way):
                            _queue_if_needed(srp, ssz, smt, sdev, sino, way, akey)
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
                st_doc.update(state="failed", last_error_code="root_unavailable")
                return

            if io_errors > 0:
                progress.fail("discover_io_error", *d_info["unread"], count=io_errors)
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
                    progress.fail(f"probe_error:{type(exc).__name__}", rp)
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
                    if md.endswith(MIXED):  # Tracks with two channels beside one with more are measured like it, so that all have a value.
                        for rp, sz, mt, fdev, fino in album_members[(akey, md)]:
                            if ways.can_measure(rp, md):
                                _queue_if_needed(rp, sz, mt, fdev, fino, md, akey)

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
                            if ways.can_measure(rp, old_md) and not has_measurement(conn, rp, old_md, sz, mt, fino):
                                _queue_if_needed(rp, sz, mt, fdev, fino, old_md, old_ak)

            extra_albums: set[tuple[str, str]] = set()
            for rp, md in raw_misses:
                opened_x, err_x = _open_safe_regular_under_root_ex(rp, root_real)
                if opened_x is None:
                    if err_x not in (0, *_BENIGN_OPEN_ERRNOS):
                        progress.fail("discover_io_error", rp)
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
                if not ways.fits(crp, md):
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
                        progress.fail("discover_io_error", akey, count=sib_io_err)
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
        albums = Albums(conn, gen, album_members, invalidated_albums, not_asked_for)
        Measuring(conn, root_real, albums, progress, stop, {"dsd_plus_bin": dsd_plus_bin, "sox_dsd_bin": sox_dsd_bin}).run(tasks, workers, last)
        stop.at_once()
        st_doc["retry"] |= albums.settle_all(root_real, pending_failed_pairs, wildcard_resolved_albums, subtree_resolved_dirs, not queue_read_failed)
        stop.later()
        _ack_proc_files(hold_proc.get("files", []), hold_proc.get("locks", {}))
        proc_settled = True
        restore_misses_on_error = False
        st_doc["state"] = "failed" if queue_read_failed else "done"
    except Exception:
        if locals().get("restore_misses_on_error"):
            rm_list = locals().get("raw_misses") or []
            hp = locals().get("hold_proc") or {}
            restored_ok = _requeue_miss_items(miss_queue_path, rm_list) if rm_list else True
            if restored_ok:
                _ack_proc_files(hp.get("files", []), hp.get("locks", {}))
            else:
                _preserve_proc_files(miss_queue_path, hp.get("files", []), hp.get("locks", {}))
            proc_settled = True
        raise
    finally:
        if not locals().get("proc_settled") and locals().get("hold_proc"):
            hp = locals()["hold_proc"]
            _preserve_proc_files(miss_queue_path, hp.get("files", []), hp.get("locks", {}))
        conn.close()


def scan_folders(roots: list[str], *, status_path: str = DEFAULT_SCAN_STATUS, job_id: str | None = None, scope: str = "library",
                 force: bool = False, db_path: str | None = None, stop: Stop | None = None, **options) -> dict:
    """Scans the music folders one after the other and reports them as one job."""
    reals = list(dict.fromkeys(os.path.realpath(r) for r in roots))
    reals = [r for r in reals if not any(r != o and _is_under_dir(r, o) for o in reals)]
    stop, progress = stop or Stop(), Progress(status_path, resolve_db_path(db_path), scope, force, job_id)
    doc, error = progress.doc, ""
    try:
        for root in reals:
            run_scan(root, progress, stop, force=force, db_path=db_path, last=root == reals[-1],
                     other_roots=tuple(r for r in reals if r != root), **options)
            if doc["state"] == "failed":
                error = error or doc["last_error_code"] or "failed"
        progress.end("failed" if error else "done", "" if doc["state"] == "failed" else error)
    except Stopped:
        progress.end("stopped")
    except Exception as exc:
        progress.end("failed", str(exc)[:120])
        raise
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

    stop = Stop()
    signal.signal(signal.SIGINT, stop)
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
            stop=stop,
        )
        return 0 if st_doc.get("state") in ("done", "stopped") else 1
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
        if stop.asked:  # a track on a share that does not answer could hold the end of the process
            os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
