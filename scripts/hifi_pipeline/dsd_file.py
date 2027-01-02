"""Reading the headers of DSF and DSDIFF. source.rs of dsd-plus goes by the same rules.

Many files were cut short, tagged or written without putting the sizes in their header right. A size counts only as far as the file
bears it out, so that all the audio that is there gets played.
"""

import contextlib
from dataclasses import dataclass
import os
import struct
from typing import BinaryIO


@dataclass
class DsdFile:
    fmt: str
    rate: int
    channels: int
    bits: int  # of a channel
    audio: int  # where the audio begins
    intact: bool  # every size is right, so that other programs can read it as well
    dst: bool = False  # compressed
    names: bytes = b""  # what a DSDIFF file says of its channels
    layout: int = 0  # the same in DSF
    block: int = 0  # so many bytes of a channel in a row in DSF
    order: int = 0  # 1 in DSF if the lowest bit of a byte comes first, otherwise 8


def read_dsd(f: BinaryIO) -> DsdFile | None:
    """None if it is not such a file, or if nothing in it can be played."""
    size = f.seek(0, os.SEEK_END)
    f.seek(0)
    head = f.read(80)
    if head[:4] == b"DSD " and head[28:32] == b"fmt " and len(head) == 80:
        return _read_dsf(f, head, size)
    if head[:4] == b"FRM8" and head[12:16] == b"DSD ":
        return _read_dsdiff(f, 12 + int.from_bytes(head[4:12], "big"), size)
    return None


def _read_dsf(f: BinaryIO, head: bytes, size: int) -> DsdFile | None:
    own, total, tag = struct.unpack_from("<QQQ", head, 4)
    length, version, kind, layout, channels, rate, order, bits, block = struct.unpack_from("<QIIIIIIQI", head, 32)
    if length < 52 or version != 1 or kind or not 1 <= channels <= 6 or not rate or order not in (1, 8) or not block:
        return None
    audio = 28 + length + 12
    if audio > size:
        return None
    f.seek(audio - 12)
    name, told = struct.unpack("<4sQ", f.read(12))
    told -= 12
    end = size
    if audio <= tag < size - 3:  # a tag may follow, and the header says where
        f.seek(tag)
        end = tag if f.read(3) == b"ID3" else size
    group, there = block * channels, end - audio
    blocks = (min(told, there) if told > 0 and told % group == 0 else there) // group
    if name != b"data" or not blocks:
        return None
    intact = own == 28 and max(tag, audio + told) <= total <= size and 0 < bits <= min(told // group, blocks) * block * 8
    if not 0 < bits <= blocks * block * 8:
        filled = 0  # without the zeros that fill up the last block: they are no audio, but as loud as can be
        for begin in range(audio + (blocks - 1) * group, audio + blocks * group, block):
            end = block
            while end > filled:  # from the end on in pieces, as a file may call any size a block
                at = max(filled, end - 65536)
                f.seek(begin + at)
                if sound := len(f.read(end - at).rstrip(b"\0")):
                    filled = at + sound
                end = at
        bits = ((blocks - 1) * block + filled) * 8
    return DsdFile("dsf", rate, channels, bits, audio, intact, layout=layout, block=block, order=order)


def _chunks(f: BinaryIO, at: int, end: int, size: int) -> tuple[list[tuple[bytes, int, int]], bool]:
    """Name, begin and length of each chunk from `at` on, as far as the file goes, and whether one ends at `end`, as it should."""
    chunks, ends = [], False
    while at + 12 <= size and len(chunks) < 4096:
        f.seek(at)
        name, length = struct.unpack(">4sQ", f.read(12))
        at += 12
        if name == b"DSD " and not length and any(b"PROP" in chunk for chunk in chunks):  # the file was never finished
            return [*chunks, (name, at, size - at)], False
        chunks.append((name, at, min(length, size - at)))
        at += length + length % 2
        ends |= at == end <= size
    return chunks, ends


def _read_dsdiff(f: BinaryIO, end: int, size: int) -> DsdFile | None:
    chunks, intact = _chunks(f, 16, end, size)
    sound = [chunk for chunk in chunks if chunk[0] != b"DSD " or chunk[2]]  # an empty one holds none, but other programs look no further
    first = {name: (at, length) for name, at, length in reversed(sound)}
    if b"PROP" not in first or not first.keys() & {b"DSD ", b"DST "}:
        return None
    at, length = first[b"PROP"]
    if b"DSD " in first and first.get(b"DST ", (0,))[0] > max(at, first[b"DSD "][0]):
        del first[b"DST "]  # what follows the audio and its properties does not count
    rate, channels, names, dst = 0, 2, b"", b"DST " in first
    properties, whole = _chunks(f, at + 4, at + length, at + length)
    for name, begin, length in properties:
        f.seek(begin)
        if name == b"FS  " and length == 4:
            rate = int.from_bytes(f.read(4), "big")
        elif name == b"CHNL":
            names = f.read(length)
            channels = int.from_bytes(names[:2], "big")
            if not 1 <= channels <= 64 or len(names) < 2 + 4 * channels:
                return None
        elif name == b"CMPR":
            dst = dst or f.read(4) != b"DSD "
    if not rate:
        return None
    audio, length = first[b"DST " if b"DST " in first else b"DSD "]
    if dst:
        return DsdFile("dff", rate, channels, 0, audio, False, True)
    intact = intact and sound == chunks and whole and bool(names) and at < audio and audio + length + length % 2 <= end and length % channels == 0
    return DsdFile("dff", rate, channels, length // channels * 8, audio, intact, names=names) if length >= channels else None


def needs_new_header(path: str) -> bool:
    """Whether only dsd-plus and the slicers can read it."""
    with contextlib.suppress(OSError), open(path, "rb") as f:
        dsd = read_dsd(f)
        return dsd is not None and not dsd.dst and not dsd.intact
    return False
