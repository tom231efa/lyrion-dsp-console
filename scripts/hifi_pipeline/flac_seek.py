"""Finds a sample in a FLAC file, so that FFmpeg can begin at the frame that holds it.

FFmpeg's own search ends without a single sample where the file is quiet for long, has large frames or is almost over.
"""

import re

from .probe import flac_start
from .validators import _flac_crc8

_CHUNK = 1 << 16
_LONGEST_HEADER = 16


def _frame_number(data: bytes, at: int) -> int:
    """Number of the frame whose header begins there; -1 if none does."""
    first = data[at + 4]
    more = 0 if first < 0x80 else 7 - (~first & 0xFF).bit_length()
    if first >= 0x80 and not 1 <= more <= 5:
        return -1
    number = first & (0x7F >> (more + 1 if more else 0))
    for byte in data[at + 5:at + 5 + more]:
        if byte >> 6 != 2:
            return -1
        number = number << 6 | byte & 0x3F
    size, rate = data[at + 2] >> 4, data[at + 2] & 15
    end = at + 5 + more + {6: 1, 7: 2}.get(size, 0) + {12: 1, 13: 2, 14: 2}.get(rate, 0)
    return number if end < len(data) and _flac_crc8(data[at:end]) == data[end] else -1


def is_flac(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return flac_start(f, f.read(16)) >= 0
    except OSError:
        return False


def find_frame(path: str, sample: int) -> tuple[int, int, int] | None:
    """Where the frame with this sample begins in the file, its first sample, and how much of the start of the file is
    needed as well: with more than two channels, only that may tell which ones they are. None if the frame cannot be
    found, as in a file with frames of various sizes."""
    try:
        with open(path, "rb") as f:
            at = flac_start(f, f.read(16))
            if at < 0:
                return None
            f.seek(at)
            block = f.read(4)
            info = f.read(34)
            size = int.from_bytes(info[:2], "big")
            total = int.from_bytes(info[13:18], "big") & (1 << 36) - 1 or 1 << 36  # not known if written to a pipe
            if len(info) < 34 or block[0] & 0x7F or info[:2] != info[2:4] or not size or not sample < total:
                return None
            while not block[0] & 0x80:
                f.seek(at + 4 + int.from_bytes(block[1:], "big"))
                at = f.tell()
                block = f.read(4)
                if len(block) < 4:
                    return None
            low = at + 4 + int.from_bytes(block[1:], "big")
            header = low if info[12] & 12 else 0
            f.seek(low)
            head = f.read(_LONGEST_HEADER)
            if len(head) < _LONGEST_HEADER or head[:2] != b"\xff\xf8" or not head[2] & 15 or not head[3] & 14 or _frame_number(head, 0):
                return None  # the last two: a decoder that has not seen the start of the file could not tell the format
            # Rate and sample size are the same in all frames.
            third, fourth = (bytes(b for b in range(256) if b & mask == byte & mask) for mask, byte in ((15, head[2]), (15, head[3])))
            # The fixed bytes first and not just looked ahead for: then the search skips all others quickly.
            sync = re.compile(b"\xff\xf8(?=[" + re.escape(third) + b"][" + re.escape(fourth) + b"])", re.DOTALL)

            def frames(begin: int, end: int, above: int, below: int):
                """Frames that begin in this part of the file, with numbers between these."""
                while begin < end:
                    f.seek(begin)
                    data = f.read(min(_CHUNK, end - begin) + _LONGEST_HEADER) + bytes(_LONGEST_HEADER)
                    for found in sync.finditer(data, 0, min(_CHUNK, end - begin) + 3):
                        number = _frame_number(data, found.start())
                        if above < number < below:
                            yield begin + found.start(), number
                    begin += _CHUNK

            wanted, high = sample // size, f.seek(0, 2)
            number, beyond = 0, -(-total // size)
            while number < wanted and high - low > 2 * _CHUNK:
                middle = (low + high) // 2
                place, seen = next(frames(middle, high, number, beyond), (0, beyond))
                if seen <= wanted:
                    low, number = place, seen
                else:
                    high, beyond = middle, seen
            if number < wanted:
                low = next((place for place, seen in frames(low, high, number, beyond) if seen == wanted), 0)
            return (low, wanted * size, header) if low else None
    except OSError:
        return None
