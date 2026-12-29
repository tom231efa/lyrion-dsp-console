"""Notes which measured music is not in the library at the moment, so that it is not counted.

A share that is not mounted cannot be told from deleted music. So the measurements stay: a file that comes back, even after
years, is not measured again. A track takes about 25 KB.
"""

import os
import sqlite3


def is_under_dir(path: str, parent: str) -> bool:
    try:
        return os.path.commonpath([parent, path]) == parent
    except ValueError:
        return False


def note_missing(conn: sqlite3.Connection, root: str, other_roots: tuple[str, ...], found: set[str],
                 unread_dirs: set[str], unread_trees: set[str], cut_off: bool) -> bool:
    """Notes the measured files below `root` that are not among those `found`, except where files or folders could not be read,
    or everywhere when the list was cut off; and those outside all music folders. Returns whether music was ever measured there."""
    known = [p for (p,) in conn.execute("SELECT path FROM lufs_variants UNION SELECT path FROM tracks_lufs")]
    here = {p for p in known if is_under_dir(p, root)}
    away = [p for p in known if p not in here and not any(is_under_dir(p, other) for other in other_roots)]
    if not cut_off:
        away += [p for p in here - found if os.path.dirname(p) not in unread_dirs and not any(is_under_dir(p, tree) for tree in unread_trees)]
    with conn:
        conn.executemany("INSERT OR IGNORE INTO lufs_missing(path) VALUES (?)", [(p,) for p in away])
        note_found(conn, found)
    return bool(here)


def note_found(conn: sqlite3.Connection, found: set[str]) -> None:
    noted = {p for (p,) in conn.execute("SELECT path FROM lufs_missing")}
    conn.executemany("DELETE FROM lufs_missing WHERE path=?", [(p,) for p in noted & found])
