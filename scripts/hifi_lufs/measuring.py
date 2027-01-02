"""Measures the tracks that a scan has queued, several at the same time, and computes the albums from them."""

from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
import os
import queue
import sqlite3
import time

from .measure import MeasureResult, measure_file_lufs
from .missing import is_under_dir
from .progress import Progress
from .scanner_fs import _BENIGN_OPEN_ERRNOS, _open_safe_regular_under_root_ex
from .stopping import Stop, Stopped
from .store import recompute_album_lufs, unpack_block_energies, upsert_track_lufs

LOOK_SEC = 1.0  # how often to see which tracks are measured
END_SEC = 2.0  # for the decoders of a scan that is stopped. A share that does not answer can hold a track longer.
Task = tuple[str, int, int, int, int, str, str]  # path, size, mtime_ns, dev, ino, method, album


def has_measurement(conn: sqlite3.Connection, rp: str, md: str, sz: int, mt: int, ino: int) -> bool:
    """Whether this very file was measured in this way, with all that its album needs."""
    row = conn.execute(
        "SELECT track_lufs, track_tp_dbtp, raw_rate, ino FROM lufs_variants "
        "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
        (rp, md, sz, mt),
    ).fetchone()
    if not row:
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
    if not brow:
        return False
    if ino > 0 and int(brow[2] or 0) != ino:
        return False
    ev = unpack_block_energies(brow[1])
    return int(brow[0] or 0) == len(ev) and (bool(ev) or row[0] is None)  # of a silent track, there may be none


def _is_retryable(code: str) -> bool:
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


class Albums:
    """The albums that a scan came across, with all tracks of each, and what it may say about them."""

    def __init__(self, conn: sqlite3.Connection, generation: int, members: dict[tuple[str, str], list[tuple]],
                 invalidated: set[str], not_asked_for: set[tuple[str, str]]) -> None:
        self._conn, self._generation = conn, generation
        self.members, self.invalidated, self._not_asked_for = members, invalidated, not_asked_for
        self.failed_for_now: set[tuple[str, str]] = set()  # with a track that may be readable next time

    def settle(self, akey: str, md: str) -> bool:
        """Computes an album from its tracks. One without any keeps its value."""
        members, for_now = self.members[(akey, md)], (akey, md) in self.failed_for_now or (akey, md) in self._not_asked_for
        if not members:
            return False
        _, _, alb_complete = recompute_album_lufs(self._conn, akey, md, members, generation=self._generation, lacking_for_now=for_now)
        return alb_complete or not for_now

    def settle_all(self, root_real: str, failed_pairs: set[tuple[str, str]], resolved_albums: set[str], resolved_dirs: set[str], queue_read: bool) -> bool:
        """Computes every album that was found as a whole, and notes the others for the next scan. Returns whether there are any."""
        reconciled = [pair for pair in self.members if pair[0] not in self.invalidated and self.settle(*pair)]
        if queue_read:
            all_bad_keys = self.invalidated | {ak for ak, _ in self.failed_for_now} | {ak for ak, _ in failed_pairs}
            reconciled += [(ak, "*") for ak in resolved_albums if ak not in all_bad_keys]
            reconciled += [(sub, "**") for sub in resolved_dirs if not any(is_under_dir(bk, sub) for bk in all_bad_keys)]
        bad = bool(self.invalidated or self.failed_for_now or failed_pairs)
        if bad:
            pending = self.failed_for_now | failed_pairs | {pair for pair in self.members if pair[0] in self.invalidated}
            with self._conn:
                for bad_ak in self.invalidated:
                    for (old_md,) in self._conn.execute("SELECT method FROM albums_lufs WHERE album_key=?", (bad_ak,)).fetchall():
                        if isinstance(old_md, str):
                            pending.add((bad_ak, old_md))
                self._conn.executemany("INSERT OR REPLACE INTO lufs_pending_albums(album_key, method, root_path) VALUES (?, ?, ?)",
                                       [(ak, md, root_real) for ak, md in sorted(pending)])
        if reconciled and queue_read:
            with self._conn:
                self._conn.executemany("DELETE FROM lufs_pending_albums WHERE album_key=? AND method=?", reconciled)
        return bad


class Measuring:
    def __init__(self, conn: sqlite3.Connection, root_real: str, albums: Albums, progress: Progress, stop: Stop, decoders: dict[str, str]) -> None:
        self._conn, self._root, self._albums, self._progress, self._stop, self._decoders = conn, root_real, albums, progress, stop, decoders

    def _measure(self, item: Task) -> tuple[Task, MeasureResult | None, str]:
        rp, sz, mt, _, _, md, akey = item
        if self._stop.asked:
            return item, None, "stopped"
        opened, err_w = _open_safe_regular_under_root_ex(rp, self._root)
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
                source_fd=src_fd,
                expected_ident=(int(st_before.st_dev), int(st_before.st_ino), sz, mt),
                programs=self._stop.programs,
                **self._decoders,
            )
            try:
                st_fd_after = os.fstat(src_fd)
            except OSError:
                return item, None, "worker_io_error"
            chk_after_open, err_after = _open_safe_regular_under_root_ex(rp, self._root)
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

    def _work(self, item: Task) -> tuple[Task, MeasureResult | None, str]:
        self._progress.started(item, item[0])
        try:
            return self._measure(item)
        finally:
            self._progress.finished(item)

    def _keep(self, done: Future) -> None:
        """Stores what was measured. An album can be used as soon as its last track is there."""
        (rp, sz, mt, dev, ino, md, akey), mres, err_code = done.result()
        if mres is not None and mres.ok:
            upsert_track_lufs(
                self._conn, rp, sz, mt, md,
                mres.track_lufs, mres.track_tp_dbtp, akey,
                block_energies=mres.block_energies,
                duration_frames=mres.duration_frames,
                raw_rate=mres.raw_rate,
                dev=dev,
                ino=ino,
            )
        elif self._stop.asked:
            return  # it is measured next time, and nothing is known against it
        else:
            if _is_retryable(err_code):
                # Retryable worker I/O/race failure keeps album pending for next healthy misses scan!
                self._albums.failed_for_now.add((akey, md))
            elif not has_measurement(self._conn, rp, md, sz, mt, ino):  # or it was measured before
                upsert_track_lufs(self._conn, rp, sz, mt, md, None, None, akey, dev=dev, ino=ino)
            self._progress.fail(err_code, rp)
        self._progress.took(rp, sz, mres is not None and mres.ok)
        self._open[(akey, md)] -= 1
        if not self._open[(akey, md)] and (akey, md) in self._albums.members and akey not in self._albums.invalidated:
            self._albums.settle(akey, md)

    def run(self, tasks: list[Task], workers: int, all_queued: bool) -> None:
        """Raises Stopped if the user stops the scan, after it has stored what was done by then."""
        workers = max(1, min(4, int(workers)))
        self._open = Counter((t[6], t[5]) for t in tasks)
        done: queue.SimpleQueue = queue.SimpleQueue()
        self._stop.later(tell=lambda: done.put(None))  # which a handler of a signal may do at any moment
        self._progress.measuring([t[:2] for t in tasks], workers, all_queued)
        pool, left = ThreadPoolExecutor(max_workers=workers), len(tasks)
        try:
            for task in tasks:
                pool.submit(self._work, task).add_done_callback(done.put)
            while left and not self._stop.asked:
                try:
                    result = done.get(timeout=LOOK_SEC)
                except queue.Empty:
                    result = None  # but another track may have begun
                if result is not None:
                    left -= 1
                    self._keep(result)
                self._progress.tell()
            if left:
                self._end(pool, done, left)
        except BaseException:
            self._stop.programs.end()  # nobody is left to store what they measure
            pool.shutdown(cancel_futures=True)
            raise
        pool.shutdown(wait=False)
        if left:
            raise Stopped

    def _end(self, pool: ThreadPoolExecutor, done: queue.SimpleQueue, left: int) -> None:
        self._stop.programs.end()
        pool.shutdown(wait=False, cancel_futures=True)
        until = time.monotonic() + END_SEC
        while left:
            try:
                result = done.get(timeout=max(0.0, until - time.monotonic()))
            except queue.Empty:
                return
            if result is not None:
                left -= 1
                if not result.cancelled():
                    self._keep(result)
