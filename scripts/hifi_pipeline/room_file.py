"""Whether a room-correction file, or a room of the user's own for headphones, can be used. The engine reads it and says so, for
the pipeline and for the page alike: `read_room` in input_convolver.hpp and `load_wav_parts` in brir_convolver.hpp."""

import os
import stat
import subprocess
import time

from . import constants

_KNOWN: dict[tuple, str | None] = {}  # by file as it was


def _refused(path: str, st: os.stat_result, refusal: int, *question: str) -> str | None:
    """Why the engine refuses the file, nothing if it does not, and None when it gives no answer."""
    key = (path, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, question)
    if key not in _KNOWN:
        settled = time.time() - st.st_ctime > 1  # else it may change once more without a trace
        try:
            done = subprocess.run([constants.HYPER_SINC, *question], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode not in (0, refusal):
            return None
        why = done.stderr.decode("utf-8", "replace").strip()[:200] or "cannot be used" if done.returncode else ""
        if not settled:
            return why
        if len(_KNOWN) > 64:
            _KNOWN.clear()
        _KNOWN[key] = why
    return _KNOWN[key]


def why_not(path: str) -> str:
    """Why the engine leaves a room correction out, or nothing."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return "is not there"
    if not stat.S_ISREG(st.st_mode):
        return "is not a file"
    why = _refused(path, st, 1, "--check-room", path)
    return "cannot be checked" if why is None else why


def _format_of(path: str) -> tuple[int, int]:
    """Channels and sample rate, as the header has them."""
    try:
        with open(path, "rb") as f:
            start = f.read(4096)
    except OSError:
        return 0, 0
    at = start.find(b"fmt ", 12)
    return (int.from_bytes(start[at + 10:at + 12], "little"), int.from_bytes(start[at + 12:at + 16], "little")) if at > 0 else (0, 0)


def why_no_room(folder: str, name: str, speakers: tuple[str, ...] = ()) -> str:
    """Why the engine would end with an error over a room of the user's own, or nothing. `speakers`: the channels that it has to
    play, if they are not left and right."""
    path = os.path.join(folder, name)
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return "is not there"
    if not stat.S_ISREG(st.st_mode):
        return "is not a file"  # nor does the engine follow a link
    rate = _format_of(path)[1]
    rate = rate if 44100 <= rate <= 384000 else 48000  # at its own sample rate the engine reads a room the fastest
    why = _refused(path, st, 2, "--tail", "--in-rate", str(rate), "--ratio", "1", "--brir", "custom,1.0,1.0,30.0", "--brir-dir", folder, "--brir-wav", name,
                   *(["--in-layout", ",".join(speakers)] if speakers else []))
    return (why or "").removeprefix("hyper-sinc error: ")  # without an answer it is tried, as it may well play


def can_play(room: str, speakers: tuple[str, ...]) -> bool:
    """Whether a room of the user's own was measured with a loudspeaker for each of these channels. Only files with so many
    channels have surrounds."""
    return _format_of(room)[0] in (7, 14) and not why_no_room(*os.path.split(room), speakers)
