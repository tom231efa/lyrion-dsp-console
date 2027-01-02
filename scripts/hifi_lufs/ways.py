"""In which ways the tracks of an album can be measured. Each scan takes the usual one. Players with a limit ask for others."""

from typing import Callable

from .measure import is_valid_method_tag, probe_binary_state
from .method import MIXED
from .scanner_fs import _method_matches_file


def _rate(method: str) -> int:
    return int(method.removesuffix(MIXED).rsplit("_", 1)[1])


def _same_clock(method: str, other: str) -> bool:
    return (_rate(method) % 11025 == 0) == (_rate(other) % 11025 == 0)


def _fits(path: str, method: str) -> bool:
    return is_valid_method_tag(method) and _method_matches_file(path, method)


class Ways:
    def __init__(self, methods_for: Callable[[str], list[str]], dsd_plus_bin: str, sox_dsd_bin: str) -> None:
        self._methods_for, self._dsd_plus, self._sox_dsd = methods_for, dsd_plus_bin, sox_dsd_bin
        self._usual: dict[str, str | None] = {}

    def every_scan(self, path: str) -> list[str]:
        """How every scan measures a track. Nothing if it is gone. Raises OSError if it cannot be read."""
        self._usual[path] = None
        methods = self._methods_for(path)
        self._usual[path] = methods[0] if methods else ""
        return methods

    def _usual_of(self, path: str) -> str | None:
        """Empty if the track is gone, None if it cannot be read now."""
        if path not in self._usual:
            try:
                self.every_scan(path)
            except Exception:
                pass  # each caller reports what cannot be read
        return self._usual[path]

    def fits(self, path: str, method: str) -> bool:
        """Of more than two channels only the mix is measured, while two are the same as their mix."""
        return _fits(path, method) and (method.endswith(MIXED) or not (self._usual_of(path) or "").endswith(MIXED))

    def of_album(self, paths: list[str], method: str) -> list[str]:
        """In which ways an album is measured once a track of it is played in this one. Beside music with more than two channels, only
        the mix gives all tracks a value."""
        mix = method + MIXED
        if method.endswith(MIXED) or not any(not self.fits(path, method) and self.can_measure(path, mix) for path in paths):
            return [method]
        return [method, mix]

    def is_played(self, path: str, method: str) -> bool:
        """Whether there can be a player that gets this track in this way. Below 48 kHz the rate is that of the player."""
        usual = self._usual_of(path)
        if not _fits(path, method) or usual and usual.endswith(MIXED) != method.endswith(MIXED):
            return False
        return method.startswith("pcm_") or _rate(method) < 48000 or usual is None or usual != "" and _same_clock(method, usual)

    def can_measure(self, path: str, method: str) -> bool:
        """Whether a track can be measured in a way that others of its album were. DSD+ only makes multiples of the clock of a file."""
        if not self.fits(path, method) or method.startswith("pcm_"):
            return self.fits(path, method)
        usual = self._usual_of(path)
        if not usual or method.startswith("dsd_ffmpeg"):
            return usual != ""
        if usual.startswith("dsd_ffmpeg"):
            return False  # it is compressed, or there is no other decoder
        if method.startswith("dsd_plus"):
            return _same_clock(method, usual) and probe_binary_state(self._dsd_plus) == "present"
        return probe_binary_state(self._dsd_plus if usual.endswith(MIXED) else self._sox_dsd) == "present"
