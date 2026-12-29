"""Tickets of conversions that are to run into the next track.

A track that runs into the next one leaves its room decay to that one, so both conversions must agree, although the
queue can change until the end. The plugin makes a file for each such conversion; its name tells how things stand:

    join_<stream id>    the queue may still change
    ....off             the plugin has taken it away, because something else follows
    ....claimed         the track has been decoded to its end; the start of the next one is on its way to the engine
    ....done            the track ends a moment early and without its decay; the next conversion has to play both

Whoever renames it first decides. Inside is how loud the track is played, because its measured loudness or the settings
can change until the next conversion plays its end. With DSD output the first bits of the next track follow (dsd_splice).
"""

import math
import os
import struct

from .route_context import _telemetry_dir, is_hex32

LEVEL_BYTES = 8
SPLICE_BYTES = 8192  # per channel, two DSF blocks
START_BYTES = 4 + 2 * SPLICE_BYTES  # of the next track, after its DSD rate


def ticket_path(stream_id: str) -> str:
    return os.path.join(_telemetry_dir(), f"join_{stream_id}") if is_hex32(stream_id) else ""


def done_path(stream_id: str) -> str:
    path = ticket_path(stream_id)
    return path and path + ".done"


def write_level(ticket: str, level_db: float) -> bool:
    """Note how loud the track of this ticket is played, whatever has become of the ticket by now."""
    for state in ("", ".off", "", ".done"):
        try:
            with open(ticket + state, "r+b") as f:
                f.write(struct.pack("<d", level_db))
            return True
        except OSError:
            pass
    return False


def level_of(stream_id: str) -> float | None:
    """How loud the previous conversion has played its track; None if that is not known."""
    try:
        with open(done_path(stream_id), "rb") as f:
            if os.fstat(f.fileno()).st_size not in (LEVEL_BYTES, LEVEL_BYTES + START_BYTES):
                return None  # also what a conversion of an older version has left
            level_db, = struct.unpack("<d", f.read(LEVEL_BYTES))
    except (OSError, struct.error):
        return None
    return level_db if math.isfinite(level_db) else None


def is_known(ticket: str) -> bool:
    return any(map(os.path.exists, (ticket, ticket + ".off")))


def claim_now(ticket: str) -> bool:
    try:
        os.rename(ticket, ticket + ".done")
        return True
    except OSError:
        return False


def give_back(ticket: str) -> None:
    """The track has not been played to its end after all."""
    for state in (".claimed", ".done"):
        try:
            os.rename(ticket + state, ticket + ".off")
        except OSError:
            pass
