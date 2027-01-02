"""Music with more than two channels: which channel is which, and what the engine gets of them.

They are mixed to two channels ("mix") or played by loudspeakers in the room for headphones ("room"). Channels have the
names of FLAC and FFmpeg.
"""

import math

from .dsd_file import DsdFile, read_dsd
from .effect_resolver import ResolvedEffects
from .probe import probe_layout
from .room_file import can_play

ORDER = ("FL", "FR", "FC", "LFE", "BL", "BR", "BC", "SL", "SR")  # also that of dsd-plus

# The weights are those of ITU-R BS.775 for five channels. A centre behind the listener has its power on both sides of them. Of the
# subwoofer each side gets half, which add up again at such low notes. A name that the file does not have counts as silence. Wide and
# height channels are no part of such a layout, but would be lost otherwise.
_Q = 0.7071067811865476
STANDARD = (1.0, 1.0, 1.0)  # what the centre, the surrounds and the subwoofer are multiplied by


def _front(is_dsd: bool) -> float:
    """What the channels in front are multiplied by, and the others with them: all of it is 7.7 dB lower, so that left, centre and
    surround never add up to more than full scale. That is the usual measure, and what real recordings need: with less, the limiter
    at the end would hold some of them back for most of the time. DSD is recorded 6 dB below full scale already."""
    return (2 if is_dsd else 1) / (1 + 2 * _Q)


def louder_than_mix(is_dsd: bool) -> float:
    """In decibels: all channels by themselves. Only the mix is measured."""
    return -20 * math.log10(_front(is_dsd))


def levels_of(preset: dict) -> tuple[float, ...]:
    """Those that the preset asks for. They go down to -12 dB, and below that a channel is off."""
    return tuple(0.0 if preset[key] < -12 else 10 ** (preset[key] / 20) for key in ("center_db", "surround_db", "lfe_db"))


def most_of(preset: dict, player: int) -> int:
    """How many channels are to go out at most, to a player that takes so many."""
    return min(player, {"stereo": 2, "5.1": 6}.get(preset["channels"], player))


def _parts(levels: tuple[float, ...]) -> dict[str, float]:
    """What the left channel of two has of those on its side, {} being L, and of those in the middle. The right one has the same."""
    centre, surround, behind, lfe = levels[0] * _Q, levels[1] * _Q, levels[1] * 0.5, levels[2] * 0.5
    return {"F{}": 1.0, "FC": centre, "S{}": surround, "B{}": surround, "BC": behind, "LFE": lfe, "F{}C": 1.0, "TF{}": surround, "TB{}": surround}


def mix(levels: tuple[float, ...] = STANDARD, is_dsd: bool = False) -> str:
    """The filters that make two channels of all. In double precision, as the sum may be above full scale nevertheless."""
    front = _front(is_dsd)
    sides = (f"c{n}=" + "+".join(f"{front * part}*{name.format(side)}" for name, part in _parts(levels).items()) for n, side in enumerate("LR"))
    return "aformat=sample_fmts=dblp,pan=stereo|" + "|".join(sides)


# What FFmpeg calls the layouts of these channels.
_LAYOUTS = {name: tuple(channels.split()) for name, channels in {
    "2.1": "FL FR LFE", "3.0": "FL FR FC", "3.0(back)": "FL FR BC", "3.1": "FL FR FC LFE", "4.0": "FL FR FC BC", "4.1": "FL FR FC LFE BC",
    "quad": "FL FR BL BR", "quad(side)": "FL FR SL SR", "5.0": "FL FR FC BL BR", "5.0(side)": "FL FR FC SL SR",
    "5.1": "FL FR FC LFE BL BR", "5.1(side)": "FL FR FC LFE SL SR", "6.0": "FL FR FC BC SL SR", "hexagonal": "FL FR FC BL BR BC",
    "6.1": "FL FR FC LFE BC SL SR", "6.1(back)": "FL FR FC LFE BL BR BC", "7.0": "FL FR FC BL BR SL SR", "7.1": "FL FR FC LFE BL BR SL SR",
    "octagonal": "FL FR FC BL BR BC SL SR",
}.items()}
_UNTOLD = {3: "2.1", 4: "4.0", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}  # what FFmpeg takes so many channels for
_UNTOLD_DSD = {3: "3.0", 4: "quad", 5: "5.0", 6: "5.1"}  # and dsd-plus. More of them are only ever mixed.
_DSDIFF = {b"SLFT": "FL", b"MLFT": "FL", b"SRGT": "FR", b"MRGT": "FR", b"C   ": "FC", b"LFE ": "LFE", b"LS  ": "BL", b"RS  ": "BR"}


def _of_dsd(dsd: DsdFile) -> tuple[str, ...]:
    """The channels in the order in which dsd-plus puts them out."""
    told = [_DSDIFF.get(dsd.names[at:at + 4], "") for at in range(2, 2 + 4 * dsd.channels, 4)] if dsd.names else []
    if {"FL", "FR"} <= set(told) and "" not in told and len(set(told)) == len(told):
        return tuple(name for name in ORDER if name in told)
    return _LAYOUTS["3.1" if (dsd.layout, dsd.channels) == (5, 4) else _UNTOLD_DSD[dsd.channels]]


def layout_of(path: str, fmt: str, channels: int) -> tuple[str, ...]:
    """The names of more than two channels. None if there are others among them than those of ORDER."""
    if channels <= 2:
        return ()
    if fmt in ("dsf", "dff"):
        with open(path, "rb") as f:
            dsd = read_dsd(f)
        return _of_dsd(dsd) if dsd and 2 < dsd.channels <= 6 else ()
    return _LAYOUTS.get(probe_layout(path) or _UNTOLD.get(channels, ""), ())


def _speakers(layout: tuple[str, ...]) -> tuple[str, ...]:
    """The same channels for the room, where an only pair of surrounds has the same name whatever the file calls it. None if the
    room has no place for them."""
    if "BL" not in layout:
        layout = tuple({"SL": "BL", "SR": "BR"}.get(name, name) for name in layout)
    return layout if {"FL", "FR"} <= set(layout) and ("BL" in layout) == ("BR" in layout) else ()


def way_of(fx: ResolvedEffects, path: str, fmt: str, channels: int, rate: int, only_mix: bool = False) -> tuple[str, tuple[str, ...]]:
    """How a track is played, and the channels that the engine gets if they are more than left and right. Nothing for a track of one
    or two channels. `rate`: that at which the engine gets it. Where the player takes more channels, discrete.py has its say first."""
    if channels <= 2:
        return "", ()
    room = "brir" in fx.on and not only_mix and not fx.pre_stages_spec and rate >= 44100  # the least for loudspeakers in the room
    speakers = _speakers(layout_of(path, fmt, channels)) if room else ()
    return ("room", speakers) if speakers and (not fx.own_room or can_play(fx.own_room, speakers)) else ("mix", ())


def peak_of(way: str, layout: tuple[str, ...], levels: tuple[float, ...] = STANDARD, is_dsd: bool = False) -> float:
    """As loud as a channel can be that the engine gets, in times of full scale, when all channels of a track are at full scale at once.
    `layout`: their names. Without them it may have any."""
    if not way:
        return 1.0
    sums = (sum(part for name, part in _parts(levels).items() if not layout or name.format(side) in layout) for side in "LR")
    return _front(is_dsd) * (max(sums) if way == "mix" else max(1.0, *levels))


def filters_for(speakers: tuple[str, ...], channels: int, levels: tuple[float, ...] = STANDARD, is_dsd: bool = False) -> list[str]:
    """What FFmpeg does to a file of so many channels for an engine that takes those of `speakers`, or else left and right."""
    if not speakers:
        return [mix(levels, is_dsd)] if channels > 2 else []
    # A track beside one with more channels has silence in the others, and one with fewer is given what it has.
    also = {"BL": ("BL", "SL"), "BR": ("BR", "SR")} if "SL" not in speakers else {}
    of = {"FL": 1.0, "FR": 1.0, "FC": levels[0], "LFE": levels[2]}
    share = _front(is_dsd) if channels > 2 else 1.0
    sums = ("+".join(f"{share * of.get(name, levels[1])}*{part}" for part in also.get(name, (name,))) for name in speakers)
    stereo = ":channel_layouts=stereo" if channels <= 2 else ""
    return ["aformat=sample_fmts=dblp" + stereo, f"pan={len(speakers)}C|" + "|".join(f"c{n}={parts}" for n, parts in enumerate(sums))]


def dsd_plus_options(way: str, levels: tuple[float, ...] = STANDARD) -> list[str]:
    """The same for a DSD file."""
    channels = {"mix": "mix", "room": "all"}.get(way)
    return ["--channels", channels, "--levels", ",".join(str(_front(True) * level) for level in (1.0, *levels))] if channels else []
