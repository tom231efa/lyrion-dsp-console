"""How a scan is stopped: by SIGINT, as from the console or a terminal. It ends the decoders, too, and keeps what is measured.

Another signal ends only the process, as before. That is not the wish of the user, so the scan is made up for.
"""

import subprocess
import threading
from typing import Callable


class Stopped(BaseException):
    """The user wants no scan now. Like a keyboard interrupt, it is not an error that somebody could handle on its way."""


class Programs:
    """The decoders that run for a scan. Once they are ended, no other can be started."""

    def __init__(self) -> None:
        self._lock, self._running, self._ended = threading.Lock(), set(), False

    def start(self, command: list[str], **options) -> subprocess.Popen:
        with self._lock:
            if self._ended:
                raise OSError("the scan was stopped")
            program = subprocess.Popen(command, stdin=options.pop("stdin", subprocess.DEVNULL), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
            self._running.add(program)
            return program

    def finished(self, *programs: subprocess.Popen | None) -> None:
        with self._lock:
            self._running.difference_update(programs)

    def end(self) -> None:
        with self._lock:
            self._ended = True
            for program in self._running:
                program.kill()


class Stop:
    """The handler of the signal. While a scan looks for music it ends where it is, as if it had been killed: nothing that it does
    then is lost or left half done by that. While it measures, it is only told, so that no result gets lost."""

    def __init__(self) -> None:
        self.asked, self.programs = False, Programs()
        self.later()

    def __call__(self, *_signal) -> None:
        if not self.asked:
            self.asked = True
            self._react()

    def _raise(self) -> None:
        raise Stopped

    def at_once(self) -> None:
        """From here on a stop ends the scan wherever it is."""
        self._react = self._raise
        if self.asked:
            raise Stopped

    def later(self, tell: Callable[[], None] = lambda: None) -> None:
        """From here on a stop calls `tell`, and somebody has to look at `asked`."""
        self._react = tell
