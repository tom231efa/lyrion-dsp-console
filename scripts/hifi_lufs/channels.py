"""How many channels the files of the library have. Of more than two, it is the mix that is played and measured."""

import os
import sqlite3

from hifi_pipeline.dsd_file import read_dsd
from hifi_pipeline.probe import _probe_src_channels

from .method import MIXED


def count(path: str) -> int:
    """0 if the file does not tell. Raises OSError if it cannot be read."""
    with open(path, "rb") as f:
        dsd = read_dsd(f)
    return dsd.channels if dsd else _probe_src_channels(path)


def channels_of(conn: sqlite3.Connection, path: str) -> int:
    """0 if that cannot be told. It takes opening the file, so every scan but the first goes by the note in the database."""
    try:
        st = os.stat(path)
        file = path, st.st_size, st.st_mtime_ns, st.st_ino
        noted = conn.execute("SELECT channels FROM lufs_channels WHERE path=? AND size=? AND mtime_ns=? AND ino=?", file).fetchone()
        if noted:
            return noted[0]
        channels = count(path)
    except OSError:
        return 0
    if not channels:
        return 0  # asked again next time
    with conn:
        conn.execute("INSERT OR REPLACE INTO lufs_channels(path, size, mtime_ns, ino, channels) VALUES (?, ?, ?, ?, ?)", (*file, channels))
        if channels > 2:  # Versions before 1.6.0 measured something else, which must not count for an album.
            for table in ("lufs_variants", "lufs_blocks"):
                conn.execute(f"DELETE FROM {table} WHERE path=? AND method NOT LIKE '%{MIXED}'", (path,))
    return channels
