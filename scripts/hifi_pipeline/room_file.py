"""Whether a room-correction file can be used. The engine reads it and says so, for the pipeline and for the page alike:
`read_room` in input_convolver.hpp."""

import os
import stat
import subprocess
import time

from . import constants

_KNOWN: dict[tuple, str] = {}  # by file as it was


def why_not(path: str) -> str:
    """Why the engine leaves the file out, or nothing."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return "is not there"
    if not stat.S_ISREG(st.st_mode):
        return "is not a file"
    key = (path, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if key not in _KNOWN:
        settled = time.time() - st.st_ctime > 1  # else it may change once more without a trace
        try:
            done = subprocess.run([constants.HYPER_SINC, "--check-room", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return "cannot be checked"
        if done.returncode not in (0, 1):
            return "cannot be checked"
        why = done.stderr.decode("utf-8", "replace").strip()[:200] or "cannot be used" if done.returncode else ""
        if not settled:
            return why
        if len(_KNOWN) > 64:
            _KNOWN.clear()
        _KNOWN[key] = why
    return _KNOWN[key]
