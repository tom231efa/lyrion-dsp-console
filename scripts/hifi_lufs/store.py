"""SQLite WAL LUFS cache store, album EBU R128 re-gating, and bounded non-blocking playback lookup."""

from dataclasses import dataclass
import hashlib
import json
import os
import queue
import sqlite3
import threading
import time

from .method import MIXED
from .schema import (
    DEFAULT_LUFS_DB,
    DEFAULT_MISS_QUEUE,
    DEFAULT_SCAN_STATUS,
    LUFS_SCHEMA_VERSION,
    PathConnection,
    SCHEMA_SQL,
    _brir_std_family,
    _ensure_column,
    _family_rate_cap,
    _rate_family,
    bs1770_gated_lufs,
    compute_album_key,
    count_cached_stats,
    open_rw,
    pack_block_energies,
    resolve_album_method_for_rates,
    resolve_db_path,
    unpack_block_energies,
    upsert_track_lufs,
    valid_lufs_pair,
)

_RO_CONN_CACHE: dict[str, tuple[tuple[int, int], sqlite3.Connection]] = {}
_RO_LOCK = threading.RLock()
_POOL_INIT_LOCK = threading.Lock()
_LOOKUP_QUEUE: queue.SimpleQueue = queue.SimpleQueue()
_LOOKUP_WORKERS_STARTED = False
_LOOKUP_SEM = threading.Semaphore(4)


class _GuardedRoConn(PathConnection):
    """Synchronize C-level callback mutation with active query execution to avoid GIL/sqlite3_mutex deadlock."""

    def set_trace_callback(self, trace_callback):  # type: ignore[override]
        with _RO_LOCK:
            return super().set_trace_callback(trace_callback)

    def set_progress_handler(self, progress_handler, n):  # type: ignore[override]
        with _RO_LOCK:
            return super().set_progress_handler(progress_handler, n)


@dataclass
class LufsLookupResult:
    hit: bool = False
    basis_lufs: float | None = None
    basis_tp_dbtp: float | None = None
    track_lufs: float | None = None
    track_tp_dbtp: float | None = None
    album_lufs: float | None = None
    album_tp_dbtp: float | None = None
    method: str = ""
    reason: str = "miss"


def recompute_album_lufs(
    conn: sqlite3.Connection,
    album_key: str,
    method: str,
    member_stats: list[tuple],
    generation: int = 1,
    lacking_for_now: bool = False,
) -> tuple[float | None, float | None, bool]:
    """Re-gate album loudness strictly via BS.1770-4 momentary blocks across ALL member tracks. One that is silent adds nothing to it.
    If one lacks its measurement only for now, the value stays for the tracks that it was computed from. Otherwise none of them has
    one, so that all are played alike."""
    ordered = sorted(member_stats, key=lambda x: x[0])
    manifest_src = json.dumps(ordered, separators=(",", ":"), ensure_ascii=False)
    manifest_sha = hashlib.sha256(manifest_src.encode("utf-8", "surrogateescape")).hexdigest()[:32]

    all_energies: list[float] = []
    tps: list[float] = []
    member_rates: list[int] = []
    max_44k_rate = 0
    max_48k_rate = 0
    complete = True

    is_pcm_method = method.startswith("pcm_")
    cap_rate = 0
    if method.startswith("pcm_v2_ar"):
        try:
            cap_rate = int(method.removesuffix(MIXED)[len("pcm_v2_ar") :])
        except ValueError:
            cap_rate = 0

    for item in ordered:
        path, size, mtime_ns = item[0], int(item[1]), int(item[2])
        exp_ino = int(item[4]) if len(item) >= 5 else 0
        row = conn.execute(
            "SELECT track_lufs, track_tp_dbtp, raw_rate, ino FROM lufs_variants "
            "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
            (path, method, size, mtime_ns),
        ).fetchone()
        brow = conn.execute(
            "SELECT duration_frames, block_energy_f64le, ino FROM lufs_blocks "
            "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
            (path, method, size, mtime_ns),
        ).fetchone()
        silent = bool(row and row[0] is None and brow)
        if not row or not (silent or valid_lufs_pair(row[0], row[1])):
            complete = False
            # Record verified-identity rate from any other method so incomplete native rows still reflect member rates
            if exp_ino > 0:
                r_any = conn.execute(
                    "SELECT MAX(raw_rate) FROM lufs_variants WHERE path=? AND size=? AND mtime_ns=? AND ino=?",
                    (path, size, mtime_ns, exp_ino),
                ).fetchone()
            else:
                r_any = conn.execute(
                    "SELECT MAX(raw_rate) FROM lufs_variants WHERE path=? AND size=? AND mtime_ns=?",
                    (path, size, mtime_ns),
                ).fetchone()
            rr_any = int(r_any[0] or 0) if r_any else 0
            if rr_any > 0:
                member_rates.append(rr_any)
                rf_any = _rate_family(rr_any)
                if rf_any == "44k":
                    max_44k_rate = max(max_44k_rate, rr_any)
                elif rf_any == "48k":
                    max_48k_rate = max(max_48k_rate, rr_any)
            continue
        if exp_ino > 0 and int(row[3] or 0) != exp_ino:
            complete = False
            continue
        rr = int(row[2] or 0)
        if rr > 0:
            member_rates.append(rr)
            rfam = _rate_family(rr)
            if rfam == "44k":
                max_44k_rate = max(max_44k_rate, rr)
            elif rfam == "48k":
                max_48k_rate = max(max_48k_rate, rr)
        elif is_pcm_method:
            # PCM variant must carry its own verified raw_rate > 0 (never borrow across methods)
            complete = False

        if not silent:
            tps.append(float(row[1]))
        if not brow:
            complete = False
            continue
        if exp_ino > 0 and int(brow[2] or 0) != exp_ino:
            complete = False
            continue
        ev = unpack_block_energies(brow[1])
        if not (ev or silent) or int(brow[0] or 0) != len(ev):
            complete = False
            continue
        all_energies.extend(ev)

    # Capped PCM album (pcm_v2_ar{R}) requires all members to share ONE original standardizable family
    # (matching resolve_album_method_for_rates; permits e.g. 48k/96k capped to 44.1k DAC while rejecting 44.1k+96k mixed albums)
    mixed = cap_rate > 0 and len({_brir_std_family(r) for r in member_rates if r > 0}) > 1
    if mixed:
        complete = False

    max_member_rate = max(member_rates) if member_rates else 0
    rates_json = json.dumps(sorted(set(member_rates)), separators=(",", ":")) if (member_rates and len(member_rates) == len(ordered)) else ""
    album_lufs: float | None = None
    album_tp: float | None = max(tps) if (complete and tps) else None
    if complete and all_energies and album_tp is not None:
        album_lufs = bs1770_gated_lufs(all_energies)
        if not valid_lufs_pair(album_lufs, album_tp):
            complete = False
            album_lufs = None
            album_tp = None
    else:
        complete = False
        album_lufs = None
        album_tp = None

    if not complete and lacking_for_now and not mixed and conn.execute(
        "SELECT 1 FROM albums_lufs WHERE album_key=? AND method=? AND complete=1", (album_key, method)
    ).fetchone():
        return None, None, False

    with conn:
        conn.execute(
            """
            INSERT INTO albums_lufs(
              album_key, method, generation, member_count, manifest,
              album_lufs, album_tp_dbtp, complete, max_member_rate, max_44k_rate, max_48k_rate, member_rates
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(album_key, method) DO UPDATE SET
              generation=excluded.generation,
              member_count=excluded.member_count,
              manifest=excluded.manifest,
              album_lufs=excluded.album_lufs,
              album_tp_dbtp=excluded.album_tp_dbtp,
              complete=excluded.complete,
              max_member_rate=excluded.max_member_rate,
              max_44k_rate=excluded.max_44k_rate,
              max_48k_rate=excluded.max_48k_rate,
              member_rates=excluded.member_rates
            """,
            (
                album_key,
                method,
                int(generation),
                len(ordered),
                manifest_sha,
                album_lufs,
                album_tp,
                1 if complete else 0,
                int(max_member_rate),
                int(max_44k_rate),
                int(max_48k_rate),
                rates_json,
            ),
        )
        if complete:
            conn.execute(
                "INSERT OR IGNORE INTO lufs_not_in_album(path, method) SELECT path, method FROM lufs_variants WHERE album_key=? AND method=?",
                (album_key, method),
            )
            conn.executemany("DELETE FROM lufs_not_in_album WHERE path=? AND method=?", [(m[0], method) for m in ordered])
    return album_lufs, album_tp, complete


def _open_ro_conn_direct(path: str) -> sqlite3.Connection:
    uri = f"file:{path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=0.0, check_same_thread=False, factory=_GuardedRoConn)
    conn.execute("PRAGMA busy_timeout=0")
    conn.execute("PRAGMA query_only=ON")
    return conn


def close_cached_ro_conns() -> None:
    with _RO_LOCK:
        for _, conn in list(_RO_CONN_CACHE.values()):
            try:
                conn.close()
            except Exception:
                pass
        _RO_CONN_CACHE.clear()


def _select_track_row(
    conn: sqlite3.Connection,
    norm_path: str,
    file_path: str,
    method: str,
    size: int,
    mtime_ns: int,
    dev: int,
    ino: int,
    deadline: float,
) -> tuple[tuple | None, str]:
    def _fetch(p: str) -> tuple[tuple | None, bool]:
        try:
            r = conn.execute(
                "SELECT track_lufs, track_tp_dbtp, album_key, ino FROM lufs_variants "
                "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
                (p, method, size, mtime_ns),
            ).fetchone()
            if r is not None:
                if ino > 0 and int(r[3] or 0) != ino:  # dev is another one after each mount of a share
                    return None, True
                return (r[0], r[1], r[2]), False
        except sqlite3.OperationalError as exc:
            if "no such" not in str(exc):  # locked or out of time, not an older schema
                raise
            if dev > 0 and ino > 0:
                return None, True
            r = conn.execute(
                "SELECT track_lufs, track_tp_dbtp, album_key FROM lufs_variants "
                "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
                (p, method, size, mtime_ns),
            ).fetchone()
            if r is not None:
                return (r[0], r[1], r[2]), False
        return None, False

    row, ident_conflict = _fetch(norm_path)
    out_path = norm_path
    if ident_conflict:
        return None, out_path
    if row is None and time.monotonic() < deadline:
        # Fast-path: if parent dir is already an album_key in albums_lufs (or path exists in lufs_variants),
        # norm_path is already canonical (scanner rejects symlinks via O_NOFOLLOW), avoiding 8-syscall realpath!
        parent_dir = os.path.dirname(norm_path)
        skip_realpath = bool(
            parent_dir
            and conn.execute("SELECT 1 FROM albums_lufs WHERE album_key=? LIMIT 1", (parent_dir,)).fetchone() is not None
        ) or (
            conn.execute("SELECT 1 FROM lufs_variants WHERE path=? LIMIT 1", (norm_path,)).fetchone() is not None
        )
        if not skip_realpath and time.monotonic() < deadline:
            real_p = os.path.realpath(file_path)
            if real_p != norm_path:
                out_path = real_p
                row, ident_conflict = _fetch(real_p)
                if ident_conflict:
                    return None, out_path
    # Never bypass (dev, ino) verification via legacy tracks_lufs table when caller supplies file identity!
    if row is None and not (dev > 0 and ino > 0) and time.monotonic() < deadline:
        row = conn.execute(
            "SELECT track_lufs, track_tp_dbtp, album_key FROM tracks_lufs "
            "WHERE path=? AND method=? AND size=? AND mtime_ns=?",
            (out_path, method, size, mtime_ns),
        ).fetchone()
    return row, out_path


def _fetch_album_row(conn: sqlite3.Connection, akey: str, method: str) -> tuple | None:
    try:
        r6 = conn.execute(
            "SELECT album_lufs, album_tp_dbtp, complete, max_member_rate, max_44k_rate, max_48k_rate, member_rates "
            "FROM albums_lufs WHERE album_key=? AND method=?",
            (akey, method),
        ).fetchone()
        return (*r6, False) if r6 else None
    except sqlite3.OperationalError as exc:
        if "no such" not in str(exc):
            raise
        try:
            r5 = conn.execute(
                "SELECT album_lufs, album_tp_dbtp, complete, max_member_rate, max_44k_rate, max_48k_rate "
                "FROM albums_lufs WHERE album_key=? AND method=?",
                (akey, method),
            ).fetchone()
            return (*r5, "", True) if r5 else None
        except sqlite3.OperationalError:
            r3 = conn.execute(
                "SELECT album_lufs, album_tp_dbtp, complete FROM albums_lufs WHERE album_key=? AND method=?",
                (akey, method),
            ).fetchone()
            return (r3[0], r3[1], r3[2], 0, 0, 0, "", True) if r3 else None


def _is_in_album(conn: sqlite3.Connection, path: str, method: str, album_key: str) -> bool:
    """Whether the loudness of the album was computed with this track, too. One that was measured since is not in it yet."""
    try:
        since = {p for (p,) in conn.execute(
            "SELECT v.path FROM lufs_variants v CROSS JOIN lufs_not_in_album n ON n.path=v.path AND n.method=v.method WHERE v.album_key=? AND v.method=?",
            (album_key, method),
        )}
    except sqlite3.OperationalError as exc:
        if "no such" not in str(exc):
            raise
        since = set()  # no scan of this version has opened the database yet
    # The version before did not note them. See schema._note_tracks_outside_albums.
    return path not in since and conn.execute(
        "SELECT (SELECT COUNT(*) FROM lufs_variants WHERE album_key=? AND method=?) - ? <= member_count FROM albums_lufs WHERE album_key=? AND method=?",
        (album_key, method, len(since), album_key, method),
    ).fetchone() == (1,)


def _parse_member_rates(arow: tuple) -> list[int]:
    raw_rates = arow[6] if len(arow) > 6 else ""
    if isinstance(raw_rates, str) and raw_rates.startswith("["):
        try:
            parsed = json.loads(raw_rates)
            if isinstance(parsed, list) and parsed and all(isinstance(x, int) and x > 0 for x in parsed):
                return parsed
        except Exception:
            pass
    return []


def _desired_pcm_album_method(
    arow: tuple, pcm_rate_cap: int, player_max_rate: int, require_standard_rates: bool, suffix: str
) -> tuple[str | None, str]:
    """Resolve the single canonical PCM album method across all members."""
    is_legacy = bool(len(arow) > 7 and arow[7])
    rates = _parse_member_rates(arow)
    eff_cap = player_max_rate if player_max_rate > 0 else pcm_rate_cap
    if rates:
        tgt = resolve_album_method_for_rates(rates, eff_cap, require_standard_rates)
        return (tgt + suffix, "") if tgt is not None else (None, "album_rate_strategy_mixed")
    # Pre-v6 or unmigrated complete PCM album rows must defer hit & allow enqueue!
    if is_legacy or int(arow[2] or 0) == 1:
        return None, "album_schema_upgrade_needed"
    return None, "album_incomplete"


def _query_way(
    conn: sqlite3.Connection,
    file_path: str,
    size: int,
    mtime_ns: int,
    method: str,
    track_mode: str,
    deadline: float,
    pcm_rate_cap: int = 0,
    player_max_rate: int = 0,
    dev: int = 0,
    ino: int = 0,
    require_standard_rates: bool = False,
) -> LufsLookupResult:
    res = LufsLookupResult(method=method)
    suffix = MIXED if method.endswith(MIXED) else ""

    def _check_deadline() -> int:
        return 1 if time.monotonic() >= deadline else 0

    conn.set_progress_handler(_check_deadline, 64)
    try:
        conn.execute("BEGIN")  # a scan may replace the album and its list of tracks between two of the queries
        cand_path = os.path.normpath(file_path) if os.path.isabs(file_path) else os.path.abspath(file_path)
        eff_method = method
        row, norm_path = _select_track_row(conn, cand_path, file_path, eff_method, int(size), int(mtime_ns), dev, ino, deadline)
        row_valid = (row is not None) and valid_lufs_pair(row[0], row[1])

        # If pcm_v2_native track row is absent OR failed (NULL), try verified complete capped album!
        pre_arow: tuple | None = None
        if (
            not row_valid
            and track_mode == "album"
            and method == "pcm_v2_native" + suffix
            and (pcm_rate_cap > 0 or player_max_rate > 0 or require_standard_rates)
            and time.monotonic() < deadline
        ):
            akey_cand = (str(row[2]) if (row is not None and row[2]) else "") or os.path.dirname(norm_path)
            cand_methods: list[str] = []
            if pcm_rate_cap > 0:
                cand_methods.append(f"pcm_v2_ar{int(pcm_rate_cap)}{suffix}")
            if require_standard_rates:
                for (cm,) in conn.execute(
                    "SELECT method FROM albums_lufs WHERE album_key=? AND complete=1 AND method LIKE 'pcm_v2_ar%'",
                    (akey_cand,),
                ).fetchall():
                    if isinstance(cm, str) and cm not in cand_methods and cm.endswith(MIXED) == bool(suffix):
                        cand_methods.append(cm)
            for cap_method in cand_methods:
                if time.monotonic() >= deadline:
                    break
                arow_cap = _fetch_album_row(conn, akey_cand, cap_method)
                if arow_cap is not None and int(arow_cap[2] or 0) == 1:
                    tgt_m, _ = _desired_pcm_album_method(arow_cap, pcm_rate_cap, player_max_rate, require_standard_rates, suffix)
                    if tgt_m == cap_method:
                        row_cap, norm_path = _select_track_row(
                            conn, norm_path, file_path, cap_method, int(size), int(mtime_ns), dev, ino, deadline
                        )
                        if row_cap is not None and valid_lufs_pair(row_cap[0], row_cap[1]):
                            eff_method = cap_method
                            res.method = eff_method
                            row = row_cap
                            row_valid = True
                            pre_arow = arow_cap
                            break

        if time.monotonic() >= deadline and not row_valid:
            res.reason = "budget_exceeded"
            return res
        if row is None:
            res.reason = "track_miss"
            return res
        if not row_valid:
            res.reason = "track_unavailable"
            return res

        t_lufs, t_tp, album_key = row[0], row[1], row[2]
        res.track_lufs = float(t_lufs)
        res.track_tp_dbtp = float(t_tp)

        if track_mode == "track":
            if time.monotonic() >= deadline:
                res.reason = "budget_exceeded"
                return res
            res.hit = True
            res.basis_lufs = res.track_lufs
            res.basis_tp_dbtp = res.track_tp_dbtp
            res.reason = "track_hit"
            return res

        if time.monotonic() >= deadline:
            res.reason = "budget_exceeded"
            return res

        akey = str(album_key or "") or os.path.dirname(norm_path)
        arow = pre_arow if (pre_arow is not None and akey == os.path.dirname(norm_path)) else _fetch_album_row(conn, akey, eff_method)

        if eff_method.startswith("pcm_"):
            # Unconditionally enforce v6 member_rates presence on ALL PCM album lookups (including uncapped/out_fmt=pcm)
            if arow is not None:
                is_legacy = bool(len(arow) > 7 and arow[7])
                if is_legacy or (int(arow[2] or 0) == 1 and not _parse_member_rates(arow)):
                    res.reason = "album_schema_upgrade_needed"
                    return res
            has_cap_ctx = (pcm_rate_cap > 0 or player_max_rate > 0 or require_standard_rates)
            if arow is not None and has_cap_ctx:
                tgt_m, mix_reason = _desired_pcm_album_method(arow, pcm_rate_cap, player_max_rate, require_standard_rates, suffix)
                if tgt_m is None:
                    res.reason = mix_reason
                    return res
                if eff_method.startswith("pcm_v2_ar"):
                    if tgt_m != eff_method:
                        res.reason = "album_rate_strategy_mixed"
                        return res
                elif tgt_m != eff_method:
                    eff_method = tgt_m
                    res.method = eff_method
                    if time.monotonic() >= deadline:
                        res.reason = "budget_exceeded"
                        return res
                    arow = _fetch_album_row(conn, akey, eff_method)
            if (arow is None or int(arow[2] or 0) != 1) and eff_method == "pcm_v2_native" + suffix and pcm_rate_cap > 0 and time.monotonic() < deadline:
                cap_method = f"pcm_v2_ar{int(pcm_rate_cap)}{suffix}"
                arow_cap = _fetch_album_row(conn, akey, cap_method)
                if arow_cap is not None and int(arow_cap[2] or 0) == 1:
                    tgt_m2, _ = _desired_pcm_album_method(arow_cap, pcm_rate_cap, player_max_rate, require_standard_rates, suffix)
                    if tgt_m2 == cap_method:
                        row_cap2, _ = _select_track_row(
                            conn, norm_path, file_path, cap_method, int(size), int(mtime_ns), dev, ino, deadline
                        )
                        if row_cap2 is not None and valid_lufs_pair(row_cap2[0], row_cap2[1]):
                            eff_method = cap_method
                            res.method = eff_method
                            arow = arow_cap

        if time.monotonic() >= deadline:
            res.reason = "budget_exceeded"
            return res
        if arow is None or int(arow[2] or 0) != 1 or not valid_lufs_pair(arow[0], arow[1]) or not _is_in_album(conn, norm_path, eff_method, akey):
            res.reason = "album_incomplete"
            return res
        if eff_method != method:  # the album is measured in another way than the track that was looked up
            row, _ = _select_track_row(conn, norm_path, file_path, eff_method, int(size), int(mtime_ns), dev, ino, deadline)
            if row is None or not valid_lufs_pair(row[0], row[1]):
                res.reason = "album_incomplete"
                return res

        res.album_lufs = float(arow[0])
        res.album_tp_dbtp = float(arow[1])
        res.basis_lufs = res.album_lufs
        res.basis_tp_dbtp = res.album_tp_dbtp
        res.hit = True
        res.reason = "album_hit"
        return res
    finally:
        try:
            conn.set_progress_handler(None, 0)
            conn.rollback()
        except Exception:
            pass


def _query_on_conn(conn: sqlite3.Connection, file_path: str, size: int, mtime_ns: int, method: str, track_mode: str, *rest) -> LufsLookupResult:
    """Beside tracks with more than two channels, one with two has the value of the album that is computed from mixes. If there is
    none yet, the result names that way, so that the next scan measures in it, and not in one that the others cannot be measured in."""
    res = _query_way(conn, file_path, size, mtime_ns, method, track_mode, *rest)
    if res.hit or track_mode != "album" or method.endswith(MIXED):
        return res
    beside_mixes = conn.execute("SELECT 1 FROM albums_lufs WHERE album_key=? AND method LIKE ? LIMIT 1", (os.path.dirname(os.path.realpath(file_path)), "%" + MIXED))
    return _query_way(conn, file_path, size, mtime_ns, method + MIXED, track_mode, *rest) if beside_mixes.fetchone() else res


def _lookup_worker_loop() -> None:
    while True:
        job = _LOOKUP_QUEUE.get()
        fn, done_ev, box = job
        try:
            box["res"] = fn()
        except Exception:
            pass
        finally:
            done_ev.set()
            _LOOKUP_SEM.release()


def _ensure_lookup_pool() -> None:
    global _LOOKUP_WORKERS_STARTED
    if _LOOKUP_WORKERS_STARTED:
        return
    with _POOL_INIT_LOCK:
        if _LOOKUP_WORKERS_STARTED:
            return
        for _ in range(4):
            th = threading.Thread(target=_lookup_worker_loop, daemon=True)
            th.start()
        _LOOKUP_WORKERS_STARTED = True


def _do_full_lookup(
    path: str,
    file_path: str,
    size: int,
    mtime_ns: int,
    method: str,
    track_mode: str,
    deadline: float,
    pcm_rate_cap: int,
    player_max_rate: int,
    dev: int,
    ino: int,
    require_standard_rates: bool = False,
) -> LufsLookupResult:
    res = LufsLookupResult(method=method)
    try:
        st = os.stat(path)
    except OSError:
        res.reason = "db_missing"
        return res
    if time.monotonic() >= deadline:
        res.reason = "budget_exceeded"
        return res
    ident = (int(st.st_dev), int(st.st_ino))

    rem = deadline - time.monotonic()
    if rem <= 0.0 or not _RO_LOCK.acquire(timeout=rem):
        res.reason = "budget_exceeded"
        return res
    try:
        if time.monotonic() >= deadline:
            res.reason = "budget_exceeded"
            return res
        cached = _RO_CONN_CACHE.get(path)
        conn: sqlite3.Connection | None = None
        if cached is not None:
            if cached[0] == ident:
                conn = cached[1]
            else:
                try:
                    cached[1].close()
                except Exception:
                    pass
                _RO_CONN_CACHE.pop(path, None)
        if conn is not None:
            try:
                return _query_on_conn(
                    conn, file_path, size, mtime_ns, method, track_mode, deadline,
                    pcm_rate_cap, player_max_rate, dev, ino, require_standard_rates,
                )
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                res.reason = (
                    "budget_exceeded"
                    if ("interrupt" in msg or "locked" in msg or "busy" in msg)
                    else f"db_error:{type(exc).__name__}"
                )
                return res
            except sqlite3.Error as exc:
                res.reason = f"db_error:{type(exc).__name__}"
                return res
    finally:
        _RO_LOCK.release()

    if time.monotonic() >= deadline:
        res.reason = "budget_exceeded"
        return res

    new_conn: sqlite3.Connection | None = None
    try:
        new_conn = _open_ro_conn_direct(path)
        if time.monotonic() < deadline:
            out = _query_on_conn(
                new_conn, file_path, size, mtime_ns, method, track_mode, deadline,
                pcm_rate_cap, player_max_rate, dev, ino, require_standard_rates,
            )
        else:
            out = LufsLookupResult(method=method, reason="budget_exceeded")
        if _RO_LOCK.acquire(timeout=0.05):
            try:
                if path not in _RO_CONN_CACHE:
                    _RO_CONN_CACHE[path] = (ident, new_conn)
                    new_conn = None
            finally:
                _RO_LOCK.release()
        return out
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        res.reason = (
            "budget_exceeded"
            if ("interrupt" in msg or "locked" in msg or "busy" in msg)
            else f"db_error:{type(exc).__name__}"
        )
        return res
    except sqlite3.Error as exc:
        res.reason = f"db_error:{type(exc).__name__}"
        return res
    finally:
        if new_conn is not None:
            try:
                new_conn.close()
            except Exception:
                pass


def lookup_fast(
    file_path: str,
    size: int,
    mtime_ns: int,
    method: str,
    track_mode: str,
    db_path: str | None = None,
    timeout_sec: float = 1.0,
    pcm_rate_cap: int = 0,
    player_max_rate: int = 0,
    dev: int = 0,
    ino: int = 0,
    require_standard_rates: bool = False,
) -> LufsLookupResult:
    """Strict non-blocking read-only SQLite lookup with unified wall-time budget across stat, connect & query.

    The budget only caps a slow disk. A hit takes about 1-2 ms, and giving up would play the track without its gain.
    """
    res = LufsLookupResult(method=method)
    if track_mode not in ("track", "album"):
        res.reason = "off"
        return res
    path = resolve_db_path(db_path)
    _ensure_lookup_pool()
    deadline = time.monotonic() + max(0.0005, float(timeout_sec))
    rem_sem = deadline - time.monotonic()
    if rem_sem <= 0.0 or not _LOOKUP_SEM.acquire(timeout=rem_sem):
        res.reason = "budget_exceeded"
        return res

    done = threading.Event()
    box: dict[str, object] = {}
    _LOOKUP_QUEUE.put((
        lambda: _do_full_lookup(
            path, file_path, size, mtime_ns, method, track_mode, deadline,
            pcm_rate_cap, player_max_rate, dev, ino, require_standard_rates,
        ),
        done,
        box,
    ))
    wait_rem = max(0.0, deadline - time.monotonic())
    if done.wait(timeout=wait_rem) and "res" in box:
        out = box["res"]
        assert isinstance(out, LufsLookupResult)
        if out.hit and time.monotonic() >= deadline:
            # Preserve verified track pair alongside switched album method on post-hit deadline expiry
            has_track = valid_lufs_pair(out.track_lufs, out.track_tp_dbtp)
            return LufsLookupResult(
                track_lufs=out.track_lufs if has_track else None,
                track_tp_dbtp=out.track_tp_dbtp if has_track else None,
                method=(out.method or method) if has_track else method,
                reason="budget_exceeded",
            )
        return out
    return LufsLookupResult(method=method, reason="budget_exceeded")


__all__ = [
    "DEFAULT_LUFS_DB",
    "DEFAULT_MISS_QUEUE",
    "DEFAULT_SCAN_STATUS",
    "LUFS_SCHEMA_VERSION",
    "SCHEMA_SQL",
    "LufsLookupResult",
    "_RO_CONN_CACHE",
    "_ensure_column",
    "_family_rate_cap",
    "_rate_family",
    "bs1770_gated_lufs",
    "close_cached_ro_conns",
    "compute_album_key",
    "count_cached_stats",
    "lookup_fast",
    "open_rw",
    "pack_block_energies",
    "recompute_album_lufs",
    "resolve_db_path",
    "unpack_block_energies",
    "upsert_track_lufs",
    "valid_lufs_pair",
]
