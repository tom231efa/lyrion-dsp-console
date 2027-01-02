"""SQLite WAL schema, migration, BS.1770-4 block gating, and rate-family helpers for hifi_lufs."""

from collections.abc import Iterable
import math
import os
from pathlib import Path
import sqlite3
import struct
import time

_RUN_DIR = os.environ.get("HIFI_DSP_RUN") or "/mnt/hifi-dsp"
DEFAULT_LUFS_DB = (os.environ.get("HIFI_DSP_CACHE") or "/var/cache/hyper-sinc") + "/lufs_cache.sqlite"
DEFAULT_MISS_QUEUE = _RUN_DIR + "/lufs_miss_queue.jsonl"
DEFAULT_SCAN_STATUS = _RUN_DIR + "/lufs_scan_status.json"
DEFAULT_LOCK = _RUN_DIR + "/lufs_scanner.lock"
LUFS_SCHEMA_VERSION = 6
_VALIDATED_BRIR_RATES = (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tracks_lufs (
  path TEXT PRIMARY KEY,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  track_lufs REAL,
  track_tp_dbtp REAL,
  album_key TEXT,
  method TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS tracks_album_method ON tracks_lufs(album_key, method);

CREATE TABLE IF NOT EXISTS lufs_variants (
  path TEXT NOT NULL,
  method TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  track_lufs REAL,
  track_tp_dbtp REAL,
  album_key TEXT,
  updated_at INTEGER NOT NULL,
  raw_rate INTEGER NOT NULL DEFAULT 0,
  dev INTEGER NOT NULL DEFAULT 0,
  ino INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (path, method)
);
CREATE INDEX IF NOT EXISTS variants_album_method ON lufs_variants(album_key, method);

CREATE TABLE IF NOT EXISTS lufs_blocks (
  path TEXT NOT NULL,
  method TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  duration_frames INTEGER NOT NULL,
  block_energy_f64le BLOB NOT NULL,
  dev INTEGER NOT NULL DEFAULT 0,
  ino INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (path, method)
);

CREATE TABLE IF NOT EXISTS albums_lufs (
  album_key TEXT NOT NULL,
  method TEXT NOT NULL,
  generation INTEGER NOT NULL,
  member_count INTEGER NOT NULL,
  manifest TEXT NOT NULL,
  album_lufs REAL,
  album_tp_dbtp REAL,
  complete INTEGER NOT NULL,
  max_member_rate INTEGER NOT NULL DEFAULT 0,
  max_44k_rate INTEGER NOT NULL DEFAULT 0,
  max_48k_rate INTEGER NOT NULL DEFAULT 0,
  member_rates TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (album_key, method)
);

-- Measured files that are not in the library at the moment.
CREATE TABLE IF NOT EXISTS lufs_missing (path TEXT PRIMARY KEY);

-- Measured since the loudness of their album was computed: it says nothing about them.
CREATE TABLE IF NOT EXISTS lufs_not_in_album (
  path TEXT NOT NULL,
  method TEXT NOT NULL,
  PRIMARY KEY (path, method)
);


-- Of each file, also of those that have not been measured.
CREATE TABLE IF NOT EXISTS lufs_channels (
  path TEXT PRIMARY KEY,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  ino INTEGER NOT NULL,
  channels INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS lufs_pending_albums (
  album_key TEXT NOT NULL,
  method TEXT NOT NULL,
  root_path TEXT NOT NULL,
  PRIMARY KEY (album_key, method)
);
"""


_BYTES = "bytes:"  # starts a path that is not UTF-8. All others start with a slash.


def _stored(value: object) -> object:
    if isinstance(value, str) and not value.isascii():
        try:
            value.encode()
        except UnicodeEncodeError:
            return _BYTES + value.encode("utf-8", "surrogateescape").decode("latin-1")
    return value


def _named(raw: bytes) -> str:
    text = raw.decode()
    return text.removeprefix(_BYTES).encode("latin-1").decode("utf-8", "surrogateescape") if text.startswith(_BYTES) else text


class PathConnection(sqlite3.Connection):
    """A file name need not be UTF-8, but text in SQLite must be. So a path that is not is stored with a character for each of its
    bytes, and a mark before them."""

    def __init__(self, *args, **options) -> None:
        super().__init__(*args, **options)
        self.text_factory = _named

    def execute(self, sql: str, values: Iterable = ()) -> sqlite3.Cursor:
        return super().execute(sql, tuple(map(_stored, values)))

    def executemany(self, sql: str, rows: Iterable[Iterable]) -> sqlite3.Cursor:
        return super().executemany(sql, (tuple(map(_stored, row)) for row in rows))


def resolve_db_path(db_path: str | None = None) -> str:
    return db_path or os.environ.get("HIFI_LUFS_DB") or DEFAULT_LUFS_DB


def compute_album_key(file_path: str) -> str:
    try:
        parent = str(Path(file_path).resolve().parent)
    except OSError:
        parent = os.path.dirname(os.path.abspath(file_path))
    return parent


def _rate_family(rate: int) -> str:
    if rate <= 0:
        return ""
    if rate % 48000 == 0:
        return "48k"
    if rate % 44100 == 0:
        return "44k"
    return f"other_{rate}"


def _family_rate_cap(is_441: bool, max_rate: int) -> int:
    if max_rate <= 0:
        return 705600 if is_441 else 768000
    ladder = (705600, 352800, 176400, 88200, 44100) if is_441 else (768000, 384000, 192000, 96000, 48000)
    for r in ladder:
        if r <= max_rate:
            return r
    return max_rate


def _nearest_validated_brir_rate(raw_rate: int, cur_rate: int, rate_cap: int) -> int:
    ladder = (44100, 88200, 176400, 352800) if (raw_rate % 11025 == 0) else (48000, 96000, 192000, 384000)
    hi = [r for r in ladder if r >= cur_rate and r <= rate_cap]
    if hi:
        return hi[0]
    lo = [r for r in ladder if r <= rate_cap]
    return lo[-1] if lo else 0


def _brir_std_family(rate: int) -> str:
    if rate <= 0:
        return ""
    return "44k" if (rate % 11025 == 0) else "48k"


def _effective_member_method(raw_rate: int, player_max_rate: int, require_std: bool) -> tuple[str, int]:
    is_441 = (raw_rate % 44100 == 0)
    cap = _family_rate_cap(is_441, player_max_rate) if player_max_rate > 0 else 768000
    dec = min(raw_rate, cap) if player_max_rate > 0 else raw_rate
    if require_std and dec not in _VALIDATED_BRIR_RATES:
        std_r = _nearest_validated_brir_rate(raw_rate, dec, cap)
        if std_r > 0:
            dec = std_r
    return (f"pcm_v2_ar{dec}" if dec != raw_rate else "pcm_v2_native"), dec


def resolve_album_method_for_rates(rates: list[int], player_max_rate: int, require_std: bool) -> str | None:
    """Return the SINGLE canonical PCM album LUFS method for ALL members under (player_max_rate, require_std), or None."""
    if not rates or any(r <= 0 for r in rates):
        return None
    per_member = [_effective_member_method(r, player_max_rate, require_std) for r in rates]
    methods = {m for m, _ in per_member}
    if methods == {"pcm_v2_native"}:
        return "pcm_v2_native"
    if len({_brir_std_family(r) for r in rates}) > 1:
        return None
    decs = {d for _, d in per_member}
    if len(decs) == 1:
        return f"pcm_v2_ar{next(iter(decs))}"
    return None


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def _note_tracks_outside_albums(conn: sqlite3.Connection) -> None:
    """The version before did not note which tracks were measured since their album was computed. But an album that has more
    measured tracks than it was computed from gives them away. Any of them may be the one, until the album is computed again."""
    albums = conn.execute(
        "SELECT v.album_key, v.method FROM lufs_variants v LEFT JOIN lufs_not_in_album n ON n.path=v.path AND n.method=v.method "
        "GROUP BY v.album_key, v.method HAVING COUNT(*) - COUNT(n.path) > "
        "(SELECT member_count FROM albums_lufs a WHERE a.album_key=v.album_key AND a.method=v.method AND a.complete=1)"
    ).fetchall()
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO lufs_not_in_album(path, method) SELECT path, method FROM lufs_variants WHERE album_key=? AND method=?", albums
        )


def open_rw(db_path: str | None = None, timeout: float = 5.0) -> sqlite3.Connection:
    path = resolve_db_path(db_path)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=timeout, factory=PathConnection)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    conn.executescript(SCHEMA_SQL)
    _ensure_column(conn, "lufs_variants", "raw_rate", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "lufs_variants", "dev", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "lufs_variants", "ino", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "lufs_blocks", "dev", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "lufs_blocks", "ino", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "albums_lufs", "max_member_rate", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "albums_lufs", "max_44k_rate", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "albums_lufs", "max_48k_rate", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "albums_lufs", "member_rates", "TEXT NOT NULL DEFAULT ''")
    cur_ver = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
    if cur_ver < LUFS_SCHEMA_VERSION:
        if cur_ver < 3:
            conn.execute("DELETE FROM lufs_blocks")
        conn.execute(
            "UPDATE albums_lufs SET complete=0, album_lufs=NULL, album_tp_dbtp=NULL, "
            "max_member_rate=0, max_44k_rate=0, max_48k_rate=0, member_rates=''"
        )
        conn.execute(f"PRAGMA user_version={LUFS_SCHEMA_VERSION}")
    conn.commit()
    _note_tracks_outside_albums(conn)
    try:
        os.chmod(path, 0o644)
    except OSError:
        pass
    return conn


def valid_lufs_pair(lufs: object, tp: object) -> bool:
    if isinstance(lufs, bool) or isinstance(tp, bool):
        return False
    if not isinstance(lufs, (int, float)) or not isinstance(tp, (int, float)):
        return False
    fl = float(lufs)
    ft = float(tp)
    return (
        math.isfinite(fl) and math.isfinite(ft)
        and -70.0 < fl <= 12.0
        and -160.0 <= ft <= 12.0
    )


def pack_block_energies(energies: list[float]) -> bytes:
    clean = [float(e) for e in energies if math.isfinite(e) and e >= 0.0]
    if not clean:
        return b""
    return struct.pack(f"<{len(clean)}d", *clean)


def unpack_block_energies(blob: bytes | memoryview | None) -> list[float]:
    if not blob:
        return []
    raw = bytes(blob)
    if len(raw) == 0 or (len(raw) % 8) != 0:
        return []
    n = len(raw) // 8
    vals = struct.unpack(f"<{n}d", raw)
    out: list[float] = []
    for v in vals:
        if not math.isfinite(v) or v < 0.0:
            return []
        out.append(v)
    return out


def bs1770_gated_lufs(energies: list[float]) -> float | None:
    """Exact ITU-R BS.1770-4 two-stage gating over 400 ms block mean-square energies."""
    abs_thresh = 10.0 ** ((-70.0 + 0.691) / 10.0)
    above_abs = [e for e in energies if math.isfinite(e) and e > abs_thresh]
    if not above_abs:
        return None
    mean_abs = sum(above_abs) / len(above_abs)
    rel_thresh = max(abs_thresh, 0.1 * mean_abs)
    above_rel = [e for e in above_abs if e > rel_thresh]
    if not above_rel:
        return None
    mean_rel = sum(above_rel) / len(above_rel)
    if not (mean_rel > 0.0 and math.isfinite(mean_rel)):
        return None
    val = -0.691 + 10.0 * math.log10(mean_rel)
    return val if (-70.0 < val <= 12.0) else None


def upsert_track_lufs(
    conn: sqlite3.Connection,
    path: str,
    size: int,
    mtime_ns: int,
    method: str,
    track_lufs: float | None,
    track_tp_dbtp: float | None,
    album_key: str,
    block_energies: list[float] | None = None,
    duration_frames: int = 0,
    raw_rate: int = 0,
    dev: int = 0,
    ino: int = 0,
) -> None:
    now = int(time.time())
    if not valid_lufs_pair(track_lufs, track_tp_dbtp):
        track_lufs = None
        track_tp_dbtp = None
    rr = int(raw_rate) if (isinstance(raw_rate, int) and raw_rate > 0) else 0
    d_i = int(dev) if (isinstance(dev, int) and dev > 0) else 0
    n_i = int(ino) if (isinstance(ino, int) and ino > 0) else 0
    # The album keeps its value until the scan computes it again from all of its tracks. It is not used for this one before that.
    with conn:
        conn.execute("DELETE FROM lufs_missing WHERE path=?", (path,))
        if not conn.execute(
            "SELECT 1 FROM lufs_variants WHERE path=? AND method=? AND size=? AND mtime_ns=? AND (ino=? OR ?=0)",
            (path, method, int(size), int(mtime_ns), n_i, n_i),
        ).fetchone():
            conn.execute("INSERT OR IGNORE INTO lufs_not_in_album(path, method) VALUES (?, ?)", (path, method))
        if n_i > 0:
            conn.execute(
                "DELETE FROM lufs_variants WHERE path=? AND (size!=? OR mtime_ns!=? OR ino!=?)",
                (path, int(size), int(mtime_ns), n_i),
            )
            conn.execute(
                "DELETE FROM lufs_blocks WHERE path=? AND (size!=? OR mtime_ns!=? OR ino!=?)",
                (path, int(size), int(mtime_ns), n_i),
            )
        else:
            conn.execute(
                "DELETE FROM lufs_variants WHERE path=? AND (size!=? OR mtime_ns!=?)",
                (path, int(size), int(mtime_ns)),
            )
            conn.execute(
                "DELETE FROM lufs_blocks WHERE path=? AND (size!=? OR mtime_ns!=?)",
                (path, int(size), int(mtime_ns)),
            )

        conn.execute(
            """
            INSERT INTO lufs_variants(path, method, size, mtime_ns, track_lufs, track_tp_dbtp, album_key, updated_at, raw_rate, dev, ino)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path, method) DO UPDATE SET
              size=excluded.size,
              mtime_ns=excluded.mtime_ns,
              track_lufs=excluded.track_lufs,
              track_tp_dbtp=excluded.track_tp_dbtp,
              album_key=excluded.album_key,
              updated_at=excluded.updated_at,
              raw_rate=CASE WHEN excluded.raw_rate > 0 THEN excluded.raw_rate ELSE lufs_variants.raw_rate END,
              dev=CASE WHEN excluded.dev > 0 THEN excluded.dev ELSE lufs_variants.dev END,
              ino=CASE WHEN excluded.ino > 0 THEN excluded.ino ELSE lufs_variants.ino END
            """,
            (path, method, int(size), int(mtime_ns), track_lufs, track_tp_dbtp, album_key, now, rr, d_i, n_i),
        )
        conn.execute(
            """
            INSERT INTO tracks_lufs(path, size, mtime_ns, track_lufs, track_tp_dbtp, album_key, method, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
              size=excluded.size,
              mtime_ns=excluded.mtime_ns,
              track_lufs=excluded.track_lufs,
              track_tp_dbtp=excluded.track_tp_dbtp,
              album_key=excluded.album_key,
              method=excluded.method,
              updated_at=excluded.updated_at
            """,
            (path, int(size), int(mtime_ns), track_lufs, track_tp_dbtp, album_key, method, now),
        )
        if block_energies is not None:
            blob = pack_block_energies(block_energies)
            conn.execute(
                """
                INSERT INTO lufs_blocks(path, method, size, mtime_ns, duration_frames, block_energy_f64le, dev, ino)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path, method) DO UPDATE SET
                  size=excluded.size,
                  mtime_ns=excluded.mtime_ns,
                  duration_frames=excluded.duration_frames,
                  block_energy_f64le=excluded.block_energy_f64le,
                  dev=CASE WHEN excluded.dev > 0 THEN excluded.dev ELSE lufs_blocks.dev END,
                  ino=CASE WHEN excluded.ino > 0 THEN excluded.ino ELSE lufs_blocks.ino END
                """,
                (path, method, int(size), int(mtime_ns), int(duration_frames), sqlite3.Binary(blob), d_i, n_i),
            )
        else:
            conn.execute("DELETE FROM lufs_blocks WHERE path=? AND method=?", (path, method))


# Of those in lufs_variants v. A silent track has no loudness, but its blocks are noted.
MEASURED = "(track_lufs IS NOT NULL OR EXISTS (SELECT 1 FROM lufs_blocks b WHERE b.path=v.path AND b.method=v.method))"


def count_cached_stats(db_path: str | None = None) -> dict:
    """The measured tracks and albums that are in the library now, for the console. Raises an error when they cannot be read."""
    path = resolve_db_path(db_path)
    try:
        os.stat(path)
    except FileNotFoundError:
        return {"db_exists": False, "tracks": 0, "variants": 0, "albums": 0, "missing": 0, "median_lufs": None, "range_lufs": None}
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.2)
    try:
        conn.execute("BEGIN")
        # A database that no scan of this version has opened yet has no notes about missing files.
        noted = conn.execute("SELECT 1 FROM sqlite_master WHERE name='lufs_missing'").fetchone()
        here = "path NOT IN (SELECT path FROM lufs_missing)" if noted else "1"
        t_all, t_cnt, v_cnt = conn.execute(
            f"SELECT COUNT(DISTINCT path), COUNT(DISTINCT CASE WHEN {here} THEN path END), COALESCE(SUM({here}), 0) "
            f"FROM lufs_variants v WHERE {MEASURED}"
        ).fetchone()
        albums = "SELECT COUNT(DISTINCT a.album_key) FROM lufs_variants v JOIN albums_lufs a ON a.album_key=v.album_key AND a.method=v.method "
        if noted:  # those of which a track is there that uses the value
            albums += "LEFT JOIN lufs_not_in_album n ON n.path=v.path AND n.method=v.method "
        albums += "WHERE a.complete=1 AND a.album_lufs IS NOT NULL AND v.track_lufs IS NOT NULL"
        if noted:
            albums += f" AND n.path IS NULL AND v.{here}"
        a_cnt = conn.execute(albums).fetchone()[0]
        # Measured in two ways, a track is about as loud in both.
        loudness = sorted(v for (v,) in conn.execute(f"SELECT AVG(track_lufs) FROM lufs_variants WHERE track_lufs IS NOT NULL AND {here} GROUP BY path"))
        middle = loudness[(len(loudness) - 1) // 2:len(loudness) // 2 + 1]
        return {"db_exists": True, "tracks": t_cnt, "variants": v_cnt, "albums": a_cnt, "missing": t_all - t_cnt,
                "median_lufs": round(sum(middle) / len(middle), 1) if middle else None,
                "range_lufs": [round(loudness[0], 1), round(loudness[-1], 1)] if loudness else None}
    finally:
        conn.close()
