"""Joins two DSD streams that were made separately from one continuous signal.

Each conversion has a one-bit modulator of its own. Cut together, two such streams carry a tick, because the error that
one modulator still owed is never paid back. So a conversion keeps the first bits it made of the next track, and the
next one passes from these to its own: at the place where both agree best, the small rest being faded out by flipping
single bits for a few milliseconds.
"""

from heapq import nsmallest
from itertools import accumulate, chain, repeat
import math
from operator import sub
import os

from .join_ticket import LEVEL_BYTES, SPLICE_BYTES, START_BYTES

_SPLICE_BITS = SPLICE_BYTES * 8
_BLOCK = 4096
_AVERAGED = 128
_MAX_STEP = 0.0002  # difference in level between both, averaged like that
_MAX_HISS = 0.03  # the same, when each has hiss of its own
_LOOK = _SPLICE_BITS // 4  # where the change may take place
_NEAR = 512  # bits to each side that show what is only the modulators' own noise


def _channel(blocks: bytes, ch: int) -> bytes:
    return b"".join(blocks[i:i + _BLOCK] for i in range(ch * _BLOCK, len(blocks), 2 * _BLOCK))


def keep_start_of_next(path: str, dsd_rate: int, blocks: bytes, skip_bits: int) -> None:
    """Leave the first bits of the next track, which begin after `skip_bits` in these DSF block pairs, in the claimed
    ticket `path`. Without them the next conversion joins its stream without a transition."""
    if not path or len(blocks) // 2 * 8 - skip_bits < _SPLICE_BITS:
        return
    kept = [int.from_bytes(_channel(blocks, ch), "little") >> skip_bits & (1 << _SPLICE_BITS) - 1 for ch in (0, 1)]
    try:
        with open(path, "r+b") as f:
            if f.seek(0, os.SEEK_END) != LEVEL_BYTES:
                return
            f.write(dsd_rate.to_bytes(4, "little") + b"".join(k.to_bytes(SPLICE_BYTES, "little") for k in kept))
    except OSError:
        pass


def kept_start(path: str, dsd_rate: int) -> bytes:
    """What the previous conversion has kept in its ticket, both channels in a row; empty if there is nothing usable."""
    try:
        with open(path, "rb") as f:
            data = f.read()[LEVEL_BYTES:]
    except OSError:
        return b""
    return data[4:] if len(data) == START_BYTES and int.from_bytes(data[:4], "little") == dsd_rate else b""


def _averaged_peak(summed: list[int]) -> float:
    """Peak of a signal that has been summed up three times, after three moving averages in a row: around the places where
    the change may be, as what follows may already belong to another track."""
    n = _AVERAGED
    places = range(0, _LOOK + _NEAR - 3 * n + 1, 32)
    return max(abs(summed[k + 3 * n] - summed[k] + 3 * (summed[k + n] - summed[k + 2 * n])) for k in places) / n ** 3


def _splice_channel(before: bytes, after: bytes, fades: list[float], max_step: float = _MAX_STEP) -> bytes:
    old, new = (format(int.from_bytes(b, "little"), f"0{_SPLICE_BITS}b")[::-1].encode() for b in (before, after))
    # How far the modulators are apart, in halves: summed up once, twice, and further to average both over a triangle.
    apart = list(accumulate(map(sub, old, new), initial=0))
    drift = list(accumulate(apart, initial=0))
    third = list(accumulate(drift, initial=0))
    if 2 * _averaged_peak(third) > max_step:
        return after  # not the same music, or not at the same level
    fourth = list(accumulate(third[:_LOOK + 2 * _NEAR], initial=0))
    places = []
    for k in range(_NEAR, _LOOK):
        rest = 2 * apart[k] - 2 * (third[k + _NEAR + 1] - 2 * third[k + 1] + third[k - _NEAR + 1]) / _NEAR ** 2
        if -1 <= rest <= 1:
            rest2 = 2 * drift[k] - 2 * (fourth[k + _NEAR + 2] - 2 * fourth[k + 2] + fourth[k - _NEAR + 2]) / _NEAR ** 2
            places.append((10 * abs(rest) + abs(rest2), k, rest, rest2))

    for _, cut, rest, owed in nsmallest(4, places):
        flips, flipped, owed2 = [], 0, 0.0
        for k, bit, fade in zip(range(cut, _SPLICE_BITS), new[cut:], chain(fades, repeat(0.0))):
            want = -rest * fade
            lack = want - 0.4 * owed - 0.04 * owed2 - flipped
            if lack > 1 and bit == 48:  # "0"
                flips.append(k)
                flipped += 2
            elif lack < -1 and bit == 49:
                flips.append(k)
                flipped -= 2
            elif not (fade or flipped):
                out = bytearray(after)
                for at in flips:
                    out[at >> 3] ^= 1 << (at & 7)
                kept = (1 << cut) - 1
                joined = int.from_bytes(out, "little") & ~kept | int.from_bytes(before, "little") & kept
                return joined.to_bytes(SPLICE_BYTES, "little")
            owed += flipped - want
            owed2 += owed
            if not -32 < owed < 32:  # not to be heard up to here; it normally stays below 7
                break
    return after


def splice_start(before: bytes, blocks: bytes, hiss: bool = False) -> bytes:
    """The first two DSF block pairs of a track, led over from what the previous conversion kept. With `hiss` every
    conversion adds random noise of its own."""
    fades = [0.5 + 0.5 * math.cos(math.pi * k / 48000) for k in range(1, 48000)]
    befores = before[:SPLICE_BYTES], before[SPLICE_BYTES:]
    sides = [_splice_channel(b, _channel(blocks, ch), fades, _MAX_HISS if hiss else _MAX_STEP) for ch, b in enumerate(befores)]
    return b"".join(side[i:i + _BLOCK] for i in (0, _BLOCK) for side in sides)
