"""CamillaDSP, which the user installs, as room correction. It plays an impulse in each channel with the configuration of the
user ahead of the track. What comes out is a filter, which the engine applies like a measured one."""

from array import array
import contextlib
import glob
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading

from . import constants
from .room_file import why_not

_PACKAGES = "python/lib/python3*/site-packages"
_BLOCK = 8192  # frames
_LEVEL = 2.0**-10  # of the impulse, which no limiter minds
_REST = 2.0**-26  # all that is cut off behind a filter: less than half of the last of 24 bits, whatever plays
_KEPT = 16  # filters in the cache, for some configurations and rates
_RATE = "$samplerate$"  # which stands for it in a configuration
_RATES = range(8000, 1536001)  # others are mistakes, and a damaged header can ask for more than there is memory
_LONGEST = 60  # seconds of a filter file; the rest is music


class _Unusable(Exception):
    """With the reason."""


class _Refused(_Unusable):
    """At this sample rate, though maybe not at another."""


def _yaml():
    try:
        import yaml
    except ImportError:  # the plugin starts the pipeline without the packages that come with it
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        sys.path += [place for place in glob.glob(os.path.join(glob.escape(root), _PACKAGES)) if place not in sys.path]
        import yaml
    return yaml


def _header(path: str) -> tuple[int, float]:
    """The sample rate that a WAVE file tells, and its length in seconds at most, or zeros."""
    with open(path, "rb") as f:
        f.seek(12)
        while len(chunk := f.read(8)) == 8:
            size = int.from_bytes(chunk[4:], "little")
            if chunk[:4] == b"fmt ":
                about = f.read(16)
                rate, frame = int.from_bytes(about[4:8], "little"), int.from_bytes(about[12:14], "little")
                return rate, os.path.getsize(path) / (rate * frame) if rate in _RATES and frame else 0.0
            f.seek(size + size % 2, 1)
    return 0, 0.0


def _plan(wanted: dict, folder: str, rate: int, made_for: int) -> tuple[dict, int, list[str], float]:
    """What CamillaDSP has to play for tracks of this rate, the rate to run it at, the files that it reads, and the seconds that the
    longest of them lasts. The engine brings the result to the rate of the track, so a filter that was made for one rate keeps it,
    whatever plays."""
    def here(name):  # a string, unless YAML takes it for something else, such as a date
        return name.replace(_RATE, str(rate)).replace("$channels$", "2") if isinstance(name, str) else name

    steps, names = [], {}  # which filters play, and whether each stands for one of several rates
    for step in wanted.get("pipeline") or []:
        if step.get("bypassed"):
            continue
        if step["type"] == "Processor":
            raise _Unusable("has a processor, such as a compressor, which is no filter")
        if step["type"] == "Filter":
            names.update((here(name), _RATE in str(name)) for name in step.get("names") or [])
            steps.append({**step, "names": [here(name) for name in step.get("names") or []]})
        else:
            steps.append({**step, "name": here(step["name"])})
    filters, files, rates, longest, times = {}, [], set(), 0.0, []
    for name, one in (wanted.get("filters") or {}).items():
        if name not in names:
            continue
        kind, how = one.get("type"), dict(one.get("parameters") or {})
        path = how.get("filename")
        own = rate if names[name] or _RATE in str(path) else made_for  # where the filter itself does not tell it
        if path:
            how["filename"] = path = os.path.join(folder, here(path))  # CamillaDSP looks for it beside the configuration
            if not (os.path.isfile(path) and os.access(path, os.R_OK)):
                raise _Refused(f"needs {path}")
            files.append(path)
            if how.get("type") == "Wav":
                told, seconds = _header(path)
                if seconds > _LONGEST:
                    raise _Unusable(f"needs {path}, which is too long for a filter")
                if "cut short" in why_not(path):
                    raise _Unusable(f"needs {path}, which is cut short")
                own, longest = told or made_for, max(longest, seconds)
        if path or kind == "DiffEq" or how.get("type") in ("Free", "Values"):
            rates.add(own)
        for what in [key.removesuffix("_unit") if key != "unit" else "delay" for key, value in how.items() if value == "samples"]:
            if type(how.get(what)) in (int, float):  # else CamillaDSP says what is wrong with it
                times.append((how, what, own))
        if kind in ("Dither", "Limiter", "Volume"):  # the engine has its own of the first two, and a fader takes a while to get there
            kind, how = "Gain", {"gain": min(0.0, float(how.get("limit") or 0)), "inverted": False, "mute": False}
        filters[name] = {**one, "type": kind, "parameters": how}
    if len(rates) > 1:
        raise _Refused("has filters for different sample rates")
    rate = rates.pop() if rates else rate
    if rate not in _RATES:
        raise _Refused(f"has filters for a sample rate of {rate} Hz")
    for how, what, own in times:  # the same at every rate; in milliseconds, they would not be whole numbers any more
        how[what] = how[what] * rate / own
    return {**wanted, "pipeline": steps, "filters": filters}, rate, files, longest


def _heard(config, frames: int) -> array:
    """What comes out of both channels for an impulse in the left one, and `frames` later for one in the right one.
    `config` writes the configuration for a sample format."""
    with tempfile.TemporaryDirectory(prefix="camilladsp_") as box:
        text, sound, out = (os.path.join(box, name) for name in ("config.yml", "in", "out"))
        with open(sound, "wb") as f:
            for channel in (0, 1):
                f.seek(channel * (frames * 16 + 8))
                f.write(struct.pack("<d", _LEVEL))
            f.truncate(frames * 32)
        for word in ("F64_LE", "FLOAT64LE"):  # the name of 64-bit samples since version 4, and before
            with open(text, "w", encoding="utf-8") as f:
                f.write(config(word))
            with open(sound, "rb") as feed, open(out, "wb") as heard:  # files, since it puts zeros in place of what a pipe delays
                tried = subprocess.run([constants.CAMILLADSP, "-l", "error", text], stdin=feed, stdout=heard, stderr=subprocess.PIPE, timeout=20)
            if os.path.getsize(out) == frames * 32:
                got = array("d", [0.0]) * (frames * 4)
                with open(out, "rb") as f:
                    f.readinto(got)
                return got
            said = re.sub(r"(?m)^.*ERROR\S* (\[\S+\] )?(<\S+> )?", "", tried.stderr.decode("utf-8", "replace"))
            lines = [line for line in said.splitlines() if line.strip()] or ["no reason given"]
            why = lines[1 if "panicked at" in lines[0] and lines[1:] else -1][:200]
            if f"unknown variant `{word}`" not in why:
                break
    raise _Refused(f"is refused by CamillaDSP ({why})")


def _end_of(response: array) -> int:
    """Where nothing follows that could be heard, or 0 for silence."""
    rest = 0.0
    for end in range(len(response), 0, -_BLOCK):
        block = sum(map(abs, response[end - _BLOCK:end]))
        if rest + block <= _REST * _LEVEL:
            rest += block
            continue
        for last in range(end, end - _BLOCK, -1):
            rest += abs(response[last - 1])
            if rest > _REST * _LEVEL:
                return last
    return 0


def _filter_of(config, rate: int, longest: float) -> array:
    """The responses of both channels, as the frames of a stereo file."""
    for seconds in (*(short for short in (1, 4, 8) if longest <= short * 3 / 4), 16):
        frames = -(-seconds * rate // _BLOCK) * _BLOCK
        heard = _heard(config, frames)
        own = heard[:frames * 2:2], heard[frames * 2 + 1::2]
        ends = [_end_of(one) for one in own]
        if min(ends) and max(ends) <= frames * 3 // 4:  # else there may be more to come
            break
    if not max(ends):
        raise _Unusable("makes no sound")
    if max(ends) > frames * 3 // 4:
        raise _Unusable("rings for more than twelve seconds")
    loudest, across = (max(max(map(abs, one)) for one in both) for both in (own, (heard[1:frames * 2:2], heard[frames * 2::2])))
    if across > loudest * 1e-6:
        raise _Unusable("mixes the channels")
    made = array("d", bytes(max(ends) * 16))
    for channel, one in enumerate(own):
        made[channel::2] = array("d", [value / _LEVEL for value in one[:max(ends)]])
    return made


def wave_of(made: array, rate: int) -> bytes:
    """A WAVE file of a filter for both channels."""
    sound = made.tobytes()
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(sound), b"WAVE", b"fmt ", 16, 3, 2, rate, rate * 16, 16, 64, b"data", len(sound)) + sound


def keep(path: str, content: bytes) -> None:
    """Write a file to the cache, and clear the oldest of its kind."""
    os.makedirs(constants.CACHE_DIR, exist_ok=True)
    with open(f"{path}.{os.getpid()}.{threading.get_ident()}", "wb") as f:
        f.write(content)
    os.replace(f.name, path)
    with contextlib.suppress(OSError):  # another player may clear them as well
        others = glob.glob(os.path.join(glob.escape(constants.CACHE_DIR), os.path.basename(path).partition("_")[0] + "_*"))
        for old in sorted(others, key=os.path.getmtime)[:-_KEPT]:
            os.unlink(old)


def is_whole(path: str) -> bool:
    """Whether that filter is in the cache, and not only the beginning of it, as after a power failure."""
    with contextlib.suppress(OSError), open(path, "rb") as f:
        start = f.read(8)
        return start[:4] == b"RIFF" and int.from_bytes(start[4:], "little") + 8 == os.path.getsize(path)
    return False


def _made(yaml, plan: dict, rate: int, files: list[str], longest: float) -> str:
    def config(word: str) -> str:
        # Nothing of its devices is kept: what suits a sound card, such as resampling or a pause in silence, is no filter.
        ends = {end: {"type": kind, "channels": 2, "format": word} for end, kind in (("capture", "Stdin"), ("playback", "Stdout"))}
        return yaml.safe_dump({**plan, "devices": {"samplerate": rate, "chunksize": _BLOCK, **ends}}, sort_keys=False)

    state = [config(""), *((about.st_dev, about.st_ino, about.st_size, about.st_mtime_ns, about.st_ctime_ns) for about in map(os.stat, [constants.CAMILLADSP, *files]))]
    kept = os.path.join(constants.CACHE_DIR, f"camilladsp_{hashlib.sha256(repr(state).encode()).hexdigest()[:32]}.wav")
    if is_whole(kept):
        with contextlib.suppress(OSError):
            os.utime(kept)  # it is in use
    else:
        keep(kept, wave_of(_filter_of(config, rate, longest), rate))
    return kept


def room_of(path: str, track_rate: int = 0) -> tuple[str, str]:
    """The room-correction file that does what the configuration does, for tracks of that rate, and otherwise why there is none."""
    if not os.path.isfile(path):
        return "", "is not there"
    if not os.path.isfile(constants.CAMILLADSP):
        return "", f"needs CamillaDSP as {constants.CAMILLADSP}"
    try:
        yaml = _yaml()
        with open(path, encoding="utf-8") as f:
            wanted = yaml.safe_load(f)
        made_for = (wanted.get("devices") or {}).get("samplerate")
        if not isinstance(made_for, int) or made_for <= 0:  # such as the word for the rate of the track
            made_for = track_rate or 44100
        # It may have no file for the rate of the track, or a frequency that such a track has no room for.
        tried, why = [], ""
        for rate in dict.fromkeys((track_rate or made_for, made_for, 44100, 48000)):
            try:
                plan = _plan(wanted, os.path.dirname(os.path.realpath(path)), rate, made_for)
                if plan not in tried:
                    tried.append(plan)
                    return _made(yaml, *plan), ""
            except _Refused as exc:
                why = str(exc) if rate == made_for or not why else why
        return "", why
    except _Unusable as exc:
        return "", str(exc)
    except Exception as exc:
        return "", f"cannot be used ({type(exc).__name__})"
