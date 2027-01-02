"""Joins between tracks that follow each other without a pause.

Every track is converted by a process of its own. Filters and rooms need to know what sounds right before and after it:
otherwise each join carries a tick, and the room's decay is played out as a hole before the next track. The plugin names
the neighbours in the play queue; their edges are decoded here and handed to the engine.

A track that runs into the next one leaves its room decay to that one, and its last 20 ms unless it is no longer than
that. A ticket settles whether it does (join_ticket.py): it is normally claimed when the track has been decoded to its end
(lead_out.py), and only then does the next conversion get --prev-track.
"""

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
import math
import os
import re
import subprocess
import sys

from . import lead_out
from .constants import _unblock_child_signals, defer_signals
from .decode_stages import decoder_cmd, engine_input, ffmpeg_cmd, loudness_method, read_part
from .effect_resolver import ResolvedEffects, build_hyper_sinc_cmd
from .join_ticket import claim_now, is_known, ticket_path
from .loudness_plan import build_loudness_plan
from .output_stages import decoded_frames, query_tail
from .probe import pcm_range, probe_audio_meta_with_channels, probe_duration
from .route_plan import RoutePlan
from .validators import fmt_exact_float, normalize_time_seconds

LEAD_IN_SEC = 1.0
LEAD_IN_LONG_SEC = 3.0  # rooms last up to 2.5 s, narrow bass filters ring for more than a second
LEAD_IN_MOST_SEC = 15.0  # for a long room correction; the engine takes 16
LEAD_OUT_SEC = 1.0
RECORD_SEC = 2.0  # on a worn record the grooves next to each other are heard faintly, 1.8 s before and after
# Perl stringifies very small seek offsets in scientific notation, just as it does for --start.
_SPAN_RE = re.compile(r"(\d+(?:\.\d+)?(?:e-\d{1,3})?)-(\d+(?:\.\d+)?)?")


@dataclass
class Neighbour:
    path: str
    start: str = ""  # a track of a CUE sheet is a range of its file, in seconds; one may also be played from later on
    end: str = ""


@dataclass
class Join:
    prev: Neighbour | None = None
    next: Neighbour | None = None
    prev_path: str = ""  # files the decoder of this track has to know as well
    next_path: str = ""
    lead_in_cmd: list[str] = field(default_factory=list)
    lead_out_cmd: list[str] = field(default_factory=list)
    prev_short: bool = False  # so it has left nothing but its decay
    prev_route: tuple[ResolvedEffects, RoutePlan, str] | None = None  # when it was not converted like this track
    next_route: tuple[ResolvedEffects, RoutePlan, str] | None = None  # when it will not be
    lead_in_gain_db: float = 0.0  # what the neighbour is played at, relative to this track
    lead_out_gain_db: float = 0.0
    ticket: str = ""
    claimed: bool = False  # at the start already, not when the track has been decoded


def parse_neighbour(token: str) -> Neighbour | None:
    """Neighbouring track from `<base64url of its path>[:<start>-[<end>]]`; None when there is none."""
    name, ranged, span = token.partition(":")
    times = _SPAN_RE.fullmatch(span)
    if not name or (ranged and not times):
        return None
    start, end = map(normalize_time_seconds, times.groups("")) if times else ("", "")
    if end and Decimal(end) <= Decimal(start):
        return None
    try:
        path = os.fsdecode(base64.b64decode(name + "=" * (-len(name) % 4), altchars=b"-_", validate=True))
    except (binascii.Error, ValueError):
        return None
    if "\0" in path or not os.path.isabs(path) or not os.path.isfile(path):
        return None
    return Neighbour(path, start, end)


def is_worn_record(fx: ResolvedEffects) -> bool:
    return "defects" in fx.on.get("turntable_vinyl", {})  # or wobble, which is given along with them


def load_settles_sec(fx: ResolvedEffects) -> float:
    """How long the bass resonance of a headphone entered by hand is heard behind a tube amplifier, down to -156 dB. Only
    values that no real headphone has take more than a fraction of a second. The Q of 0.6 is that of otl_load.hpp."""
    amp = fx.on.get("otl_hd820")
    if not amp or amp["load"] != "custom":
        return 0.0
    r_out, ohms, peak, peak_hz = (amp[key] for key in ("r_out", "load_ohms", "peak_ohms", "peak_hz"))
    return 18.0 * (peak + r_out) / (2.0 * math.pi * 0.6 * peak_hz * (ohms + r_out))


def correction_sec(fx: ResolvedEffects, plan: RoutePlan) -> float:
    """How long a room correction still plays what it has heard."""
    return (query_tail(fx, plan) or 0) / plan.out_rate if fx.conv_wav else 0.0


def ready_sec(fx: ResolvedEffects) -> float:
    """How long a conversion that takes over the end of a track may need until it can be heard, on two cores. It has more
    to do than one that starts afresh, most of all when a room and stages that are costly to run have to hear that end."""
    costly = {"r2r_dac", "analog_tape", "tube_300b", "neve_1073", "otl_hd820", "turntable_vinyl", "shellac_78"}
    room = "brir" in fx.on or bool(fx.conv_wav)
    return max(1.0, room + len(costly & fx.on.keys()) + (2.0 if is_worn_record(fx) else 0.0))


def _runs_across(before: Neighbour, after: Neighbour, before_bits: int) -> bool:
    """Whether a DSD decoder has to be told that one follows the other. Inside a file it hears that by itself."""
    # dsd-plus can only borrow whole bytes across a file boundary.
    return before_bits % 8 == 0 and not before.end and not float(after.start or 0)


def _edge_cmd(
    fx: ResolvedEffects, plan: RoutePlan, path: str, rate: int, is_dsd: bool, start: str, end: str, channels: int = 2, alike: bool = True, **beside: str
) -> list[str]:
    """The command that decodes the edge of a neighbouring track as its own conversion does. Another decoder or another
    rate would be some microseconds off, and there would be a tick where one conversion takes over from the other.
    Not `alike`: it has other channels than this engine takes, which dsd-plus cannot make up for."""
    if not is_dsd or (plan.dsd_plus_active and alike):
        return decoder_cmd(fx, plan, path, rate, start_sec=start, end_sec=end, channels=channels, **beside)
    given, filters = read_part(path, rate, start, end)
    mixed, output = engine_input(plan, channels, True)
    lowered = [] if plan.dsd_plus_active else ["volume=-6dB"]  # as the other DSD decoders do
    return ffmpeg_cmd(given, [*filters, *mixed, *lowered], ["-ar", str(plan.dec_rate), *output])


def converted_as(join: Join, fx: ResolvedEffects, plan: RoutePlan, out_fmt: str, loudness_cli: str | None) -> list[str]:
    """The engine option that tells how the previous track was converted, if that was not like this one. The effects are the
    same, but many of them depend on the rate or are left out at some rates. Its level is told separately."""
    if not join.prev_route:
        return []

    def options(a_fx: ResolvedEffects, a_plan: RoutePlan) -> list[str]:
        return build_hyper_sinc_cmd(
            a_fx, "", a_plan.dec_rate, a_plan.out_rate, a_plan.ratio, plan.out_bits, out_fmt, plan.effective_headroom_db,
            loudness_cli=loudness_cli, in_f32=a_plan.use_f32_input, force_proof=a_plan.force_proof, in_layout=a_plan.in_layout,
            in_peak=a_plan.in_peak, pair=a_plan.pair,
        )[1:]

    its = options(*join.prev_route[:2])
    return ["--lead-in-as", "\x1f".join(its)] if its != options(fx, plan) else []


def plan_join(
    fx: ResolvedEffects,
    plan: RoutePlan,
    *,
    own: Neighbour,
    prev: Neighbour | None,
    next_: Neighbour | None,
    raw_rate: int,
    has_preemph_tag: bool,
    is_dst_compressed: bool,
    src_channels: int,
    total_samples: int,
    ticket_id: str,
    fixed_length: bool,
    player_sec: float = math.inf,
    plain: bool = False,
    route: Callable[..., tuple[ResolvedEffects, RoutePlan]],
) -> Join:
    """Decide which neighbours take part. With `fixed_length` the output header already promises where the track ends, so
    the ticket is claimed at once. Manual conversions may omit the ticket. The next track is still subject to the player's
    buffer limit of `player_sec` seconds. `plain`: without effects, so that a next track of one or two channels is played as
    it is. `route` plans the conversion of a track by its rate, format, pre-emphasis, DST, channels and path."""
    join = Join()
    if fx.pre_stages_spec:
        return join
    if next_:
        ends = float(own.end) if own.end else total_samples / raw_rate if total_samples > 0 else probe_duration(own.path)
        if player_sec < math.inf:  # it asks for the next track when it holds all of this one, but not before this one sounds
            player_sec = min(player_sec, ends - float(own.start or 0) + 1e-9)  # the times of a CUE sheet are not exact in binary
        # The next conversion could not find the end of this track, or might come too late: then this one plays all of it.
        if ends <= 0 or player_sec < ready_sec(fx):
            next_ = None
    worn_record = is_worn_record(fx)

    def boundary(t: float, rate: int, is_dsd: bool) -> str:
        return f"{t:.12f}" if rate > 655350 and not is_dsd else f"{t:.6f}"

    if prev:
        # It has ended a moment early and without its decay, so whatever has changed, they have to be heard here.
        rate, preemph, dst, fmt, samples, _be, ok, channels = probe_audio_meta_with_channels(prev.path, "")
        ends = float(prev.end) if prev.end else (samples / rate if ok and samples > 0 else probe_duration(prev.path))
        if ok and ends > 0:
            is_dsd = fmt in ("dsf", "dff")
            join.prev = prev
            if (rate, preemph, dst, is_dsd) != (raw_rate, has_preemph_tag, is_dst_compressed, plan.is_dsd_input) or channels != src_channels or channels > 2:
                prev_fx, prev_plan = route(rate, fmt, preemph, dst, channels, prev.path)
                join.prev_route = prev_fx, prev_plan, loudness_method(prev_fx, prev_plan, rate, dst)
            its_fx, its_plan = join.prev_route[:2] if join.prev_route else (fx, plan)
            long = "brir" in its_fx.on or its_fx.conv_wav or its_fx.peq_file or any(band.rings() > LEAD_IN_SEC for band in its_fx.headphone_bands())
            want = LEAD_IN_LONG_SEC if long else RECORD_SEC if worn_record else LEAD_IN_SEC
            want = max(want, min(LEAD_IN_MOST_SEC, LEAD_IN_SEC + correction_sec(its_fx, its_plan)))
            begin = max(float(prev.start or 0), ends - max(want, load_settles_sec(its_fx)))
            if not is_dsd:
                # A resampler has to begin where it has been at a sample of its own in the conversion of that track.
                first = pcm_range(rate, 1 << 62, prev.start, "")[0]
                step = rate // math.gcd(rate, its_plan.dec_rate)
                begin = (first + max(int(begin * rate) - first, 0) // step * step) / rate
            frames = decoded_frames(its_plan, fmt, rate, samples, prev.start, prev.end)
            frames = frames or int((ends - float(prev.start or 0)) * its_plan.dec_rate + 0.5)
            join.prev_short = frames * its_plan.ratio <= its_plan.out_rate // 50
            # The DSD decoder can only read on in another DSD file of the same rate.
            across = is_dsd and not dst and plan.dsd_plus_active and rate == raw_rate and _runs_across(prev, own, samples)
            join.prev_path = prev.path if across else ""
            join.lead_in_cmd = _edge_cmd(
                its_fx, its_plan, prev.path, rate, is_dsd, boundary(begin, rate, is_dsd) if begin > 0 else "", prev.end,
                channels=channels, next_path=own.path if across else "",
            )

    if next_ and not is_dst_compressed and (plan.dsd_plus_active or not plan.is_dsd_input):
        rate, preemph, dst, fmt, _samples, _be, ok, channels = probe_audio_meta_with_channels(next_.path, "")
        is_dsd = fmt in ("dsf", "dff")
        alike = ok and rate == raw_rate and preemph == has_preemph_tag and not dst and is_dsd == plan.is_dsd_input
        alike = alike and ("declip_restore" not in fx.on or channels == src_channels)  # declipping depends on the channels
        if alike and not (plain and channels <= 2):
            ticket = ticket_path(ticket_id)
            if not ticket or (is_known(ticket) and (not fixed_length or claim_now(ticket))):
                begin = float(next_.start or 0)
                end = begin + (RECORD_SEC if worn_record else LEAD_OUT_SEC)
                end = min(end, float(next_.end)) if next_.end else end
                across = _runs_across(own, next_, total_samples if is_dsd else 0)
                join.next = next_
                if max(channels, src_channels) > 2:
                    next_fx, next_plan = route(rate, fmt, preemph, dst, channels, next_.path)
                    join.next_route = next_fx, next_plan, loudness_method(next_fx, next_plan, rate, dst)
                its_plan = join.next_route[1] if join.next_route else plan
                # Otherwise something else may still follow; a joined track leaves the end, where that matters, to the next one.
                join.next_path = next_.path if across and (fixed_length or not ticket) else ""
                join.lead_out_cmd = _edge_cmd(
                    fx, plan, next_.path, rate, is_dsd, next_.start if begin > 0 else "", boundary(end, rate, is_dsd),
                    channels=channels, alike=(its_plan.surround, its_plan.in_layout) == (plan.surround, plan.in_layout), prev_path=own.path if across else "",
                )
                join.ticket, join.claimed = ticket, fixed_length
    return join


def _track_gain_db(loudness_cli: str | None) -> float:
    return float(loudness_cli.split(",")[1]) if loudness_cli else 0.0


def level_edges(
    join: Join, fx: ResolvedEffects, plan: RoutePlan, loudness_cli: str | None,
    prev_level_db: float | None = None, prev_gain_db: float = 0.0, **lookup,
) -> float:
    """Each neighbour has to sound here as loud as it does in its own conversion, which has noted that of the previous
    track in its ticket: `prev_level_db`. The player itself plays that track `prev_gain_db` louder than this one. Returns
    how loud this track is played."""
    own = plan.effective_headroom_db + _track_gain_db(loudness_cli)

    def level(track: Neighbour, track_fx: ResolvedEffects, track_plan: RoutePlan, method: str) -> float:
        cli = None
        if "loudness_match" in fx.on:
            how = {**lookup, "headroom_db": track_plan.effective_headroom_db, "decode_method": method}
            cli, _meta = build_loudness_plan(track_fx, track_plan, file_path=track.path, end_sec=track.end, report_miss=False, **how)
        return track_plan.effective_headroom_db + _track_gain_db(cli)

    alike = fx, plan, lookup["decode_method"]
    if join.prev:
        gain = (level(join.prev, *(join.prev_route or alike)) if prev_level_db is None else prev_level_db) - own + prev_gain_db
        join.lead_in_gain_db = min(max(round(gain, 6), -60.0), 60.0)  # what the engine takes
    if join.next:
        join.lead_out_gain_db = round(level(join.next, *(join.next_route or alike)) - own, 6)
    return own


def start_edge_decoders(join: Join, helpers: list[subprocess.Popen], note: str) -> tuple[list[str], tuple[int, ...], tuple[int, ...]]:
    """Start decoding the edges. `note` tells what this conversion sounds like (lead_out.py). Returns the
    engine options and the pipe ends that the engine and the decoder of this track have to inherit; the latter tells by
    closing that the track has been decoded to its end."""
    if not (join.lead_in_cmd or join.lead_out_cmd):
        return [], (), ()
    import fcntl  # not on Windows, where the tests of this package also run

    def new_pipe() -> tuple[int, int]:
        ends = os.pipe()
        safe = tuple(fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3) for fd in ends)  # clear of the standard streams
        for fd in ends:
            os.close(fd)
        return safe

    def start(cmd: list[str], out: int, inherit: tuple[int, ...] = ()) -> None:
        helpers.append(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, preexec_fn=preexec, pass_fds=inherit))

    options: list[str] = []
    engine_fds: list[int] = []
    decoder_fds: list[int] = []
    preexec = _unblock_child_signals if os.name == "posix" else None
    edges = (("--lead-in", join.lead_in_cmd, join.lead_in_gain_db), ("--lead-out", join.lead_out_cmd, join.lead_out_gain_db))
    for option, cmd, gain_db in edges:
        if not cmd:
            continue
        with defer_signals():
            read_end, write_end = new_pipe()
            engine_fds.append(read_end)
            options += [option, f"/dev/fd/{read_end}"]
            if gain_db:
                options += [f"{option}-gain", fmt_exact_float(gain_db)]
            if option == "--lead-in":
                options += ["--lead-in-short"] if join.prev_short else []
            try:
                if option == "--lead-out":
                    decoded, decoding = new_pipe()
                    decoder_fds.append(decoding)
                    ticket = "" if join.claimed else join.ticket
                    wait = [sys.executable, "-I", lead_out.__file__, str(decoded), ticket, note]
                    start([*wait, *cmd], write_end, (decoded,))
                    os.close(decoded)
                else:
                    start(cmd, write_end)
            finally:
                os.close(write_end)
    return options, tuple(engine_fds), tuple(decoder_fds)
