"""Music with more than two channels, for a player that takes as many, or at least six. Each pair of loudspeakers has a decoder and an
engine of its own, with the settings of a stereo track, and FFmpeg puts the pairs together as FLAC. Channels that the player has no
loudspeaker for are mixed into the nearest ones. Loudspeakers without a channel stay silent."""

from collections.abc import Callable
from dataclasses import dataclass, replace
import errno
import fcntl
import math
import os
import select
import signal
import subprocess
import sys
import time

from . import constants, lead_out
from .constants import SignalController, _unblock_child_signals, defer_signals
from .decode_stages import build_decode_and_pre_stages, ffmpeg_cmd, loudness_method, read_part
from .dsd_stream import _stream_file_interruptible, normalize_rc, run_stages, terminate_and_reap
from .effect_resolver import ResolvedEffects, build_hyper_sinc_cmd
from .gapless import Join, Neighbour, converted_as, level_edges, parse_neighbour, plan_join, ready_sec, start_edge_decoders
from .join_ticket import give_back, level_of, write_level
from .loudness_plan import build_loudness_plan
from .menu_files import names_of
from .probe import probe_audio_meta_with_channels
from .route_context import copy_finished_preset_telemetry
from .route_plan import RoutePlan, unreported_effects
from .settings import Settings
from .surround import STANDARD, layout_of, mix
from .validators import fmt_exact_float, safe_float, safe_int

PAIRS = (("FL", "FR"), ("FC", "LFE"), ("BL", "BR"), ("SL", "SR"))  # the channels of FLAC, in its order
HALF_POWER = 0.7071067811865476
_LAYOUT = {6: "5.1", 8: "7.1"}
_NOT_THE_SAME_TWICE = {"--tape", "--tube-300b", "--r2r-dac"}  # their noise and flutter begin with a random number


@dataclass
class Track:
    """A file, or a part of it, with what probe_audio_meta_with_channels() tells."""

    where: Neighbour
    rate: int
    fmt: str
    preemph: bool
    dst: bool
    samples: int
    count: int
    channels: tuple[str, ...]  # their names, if there are more than two

    @classmethod
    def at(cls, where: Neighbour, about: tuple = ()) -> "Track | None":
        rate, preemph, dst, fmt, samples, _be, ok, count = about or probe_audio_meta_with_channels(where.path, "")
        return cls(where, rate, fmt, preemph, dst, samples, count, layout_of(where.path, fmt, count)) if ok else None


def loudspeakers(channels: tuple[str, ...], most: int, levels: tuple[float, ...] = STANDARD) -> dict[str, list[tuple[int, float]]]:
    """What each of 6 or 8 loudspeakers plays: channels of the file, and how loud. Those that are not named stay silent. Nothing for a
    track of one or two channels, and for one with channels that belong elsewhere, such as above the listener. `levels`: of the centre,
    the surrounds and the subwoofer, 0 for one that is off."""
    if not {"FL", "FR"} < set(channels) <= {"BC", *sum(PAIRS, ())}:
        return {}
    plays: dict[str, list[tuple[int, float]]] = {}
    # A single pair of surrounds is the one at the back, unless another channel is behind it.
    single = most < 8 or not {"BL", "SL"} <= set(channels)
    place = "S" if most >= 8 and "BC" in channels else "B"
    for i, name in enumerate(channels):
        level = {"FL": 1.0, "FR": 1.0, "FC": levels[0], "LFE": levels[2]}.get(name, levels[1])
        if not level:
            continue
        if name == "BC":  # with half of its power on either side
            to = [("BL", HALF_POWER), ("BR", HALF_POWER)]
        else:
            to = [(place + name[1] if single and name in PAIRS[2] + PAIRS[3] else name, 1.0)]
        for speaker, factor in to:
            plays.setdefault(speaker, []).append((i, factor * level))
    return plays


def channels_out(fx: ResolvedEffects, channels: tuple[str, ...], player: int) -> int:
    """With how many channels a track goes out to a player that takes so many: 6 or 8, or 0 when it has to be made into two. The
    plug-in has to come to the same answer, see _keepsChannels() of ConfigValidator.pm."""
    if player < 6 or fx.for_two or not loudspeakers(channels, 6):
        return 0
    return 8 if player >= 8 and "SL" in loudspeakers(channels, 8) else 6


def next_alike(token: str, fx: ResolvedEffects, player: int, channels: int) -> str:
    """The next track as the plug-in names it, unless the player has to begin anew for it: it goes on for as many channels only."""
    where = parse_neighbour(token)
    track = Track.at(where) if where else None
    return token if track and channels_out(fx, track.channels, player) == channels else ""


def _is_mixed(sources: list[tuple[int, float]]) -> bool:
    return len(sources) > 1 or any(factor != 1.0 for _channel, factor in sources)


def _pan(layout: str, row: list[list[tuple[int, float]]]) -> str:
    """The filter that puts these channels in a row. FFmpeg copies the samples as they are where nothing is mixed."""
    terms = ("+".join(f"{factor!r}*c{channel}" for channel, factor in sources) or "0*c0" for sources in row)
    exact = not any(map(_is_mixed, row))
    return ("" if exact else "aformat=sample_fmts=dblp,") + f"pan={layout}|" + "|".join(f"c{i}={term}" for i, term in enumerate(terms))


def _for_pair(cmd: list[str], pair: tuple[str, str], plays: dict[str, list[tuple[int, float]]], samples: str, levels: tuple[float, ...]) -> list[str]:
    """The command that decodes a file to stereo, with what these two loudspeakers play of it instead. `samples`: s32le, f32le or
    s24le. A track of one or two channels is heard in front, as ever."""
    as_ever = not plays and pair == PAIRS[0]
    row = [plays.get(name, []) for name in pair]
    if cmd[0] == constants.DSD_PLUS:  # always f32le, and silence for a channel that the file does not have
        at = cmd.index("--channels") if "--channels" in cmd else len(cmd)
        return [*cmd[:at], "--channels", ",".join(pair), "--levels", ",".join(map(str, (1.0, *levels))), *cmd[at + 4:]]
    if cmd[0] != "ffmpeg" or cmd[cmd.index("-i") + 1] == "-":
        return cmd  # it has to do with all channels of a DSD file, or with none but these any more
    at = cmd.index("-map") + 2
    filters = []
    if cmd[at] == "-af":
        filters = [one for one in cmd[at + 1].replace(mix(levels), "").replace(mix(levels, True), "").split(",") if one]
        cmd = cmd[:at] + cmd[at + 2:]
    filters += [] if as_ever else [_pan("stereo", row)]
    output = [samples if word in ("s32le", "f32le") else word for word in cmd[at:] if word not in ("-c:a", "pcm_f32le")]
    return [*cmd[:at], *(["-af", ",".join(filters)] if filters else []), *output]


def _merge_cmd(rate: int, bits: int, pairs: list[tuple[str, str]], ends: list[int], channels: int, heard: set[str]) -> list[str]:
    """FFmpeg reads the pairs from these ends of pipes. Loudspeakers that nothing is heard from stay silent."""
    given = [word for end in ends for word in ("-f", f"s{bits}le", "-ar", str(rate), "-ac", "2", "-i", f"pipe:{end}")]
    row = [name for pair in pairs for name in pair]
    places = [[(row.index(name), 1.0)] if name in heard else [] for pair in PAIRS[:channels // 2] for name in pair]
    graph = f"{''.join(f'[{i}:a]' for i in range(len(pairs)))}amerge=inputs={len(pairs)},{_pan(_LAYOUT[channels], places)}"
    # It would write seven lines about a player that has left. Nothing can be wrong with raw samples, and how it ends is looked at.
    return ["ffmpeg", "-v", "fatal", *given, "-filter_complex", graph, "-c:a", "flac", "-compression_level", "0", "-f", "flac", "-"]


def _pipe() -> tuple[int, int]:
    ends = os.pipe()
    safe = tuple(fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3) for fd in ends)  # clear of the standard streams
    for fd in ends:
        os.close(fd)
    return safe


def _start(stages: list[list[str]], out: int, helpers: list[subprocess.Popen], fds: tuple[int, ...]) -> list[subprocess.Popen]:
    """Start programs, each of which reads what the one before puts out. The last one writes to `out` and inherits `fds`."""
    started: list[subprocess.Popen] = []
    for i, cmd in enumerate(stages):
        last = cmd is stages[-1]
        with defer_signals():
            started.append(subprocess.Popen(
                cmd, stdin=started[-1].stdout if started else subprocess.DEVNULL, stdout=out if last else subprocess.PIPE,
                preexec_fn=_unblock_child_signals, pass_fds=fds if last else (),
            ))
            helpers.append(started[-1])
            if i:
                started[-2].stdout.close()
    return started


def _start_lead_out(join: Join, cmds: list[list[str]], noted: str, helpers: list[subprocess.Popen]) -> tuple[list[tuple[int, list[str]]], int]:
    """Start what hands the start of the next track, decoded by these commands, to all engines or to none. Returns for each of them
    the end of a pipe and the options, and the end of a pipe to close when this track has been decoded."""
    decoded, decoding = _pipe()
    pipes = [_pipe() for _ in cmds]
    words = [word for cmd in cmds for word in (lead_out.NEXT, *cmd)][1:]
    outs = tuple(write for _read, write in pipes)
    with defer_signals():
        helpers.append(subprocess.Popen(
            [sys.executable, "-I", lead_out.__file__, ",".join(map(str, (decoded, *outs))), join.ticket, noted, *words],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, preexec_fn=_unblock_child_signals, pass_fds=(decoded, *outs),
        ))
    for fd in (decoded, *outs):
        os.close(fd)
    gain = ["--lead-out-gain", fmt_exact_float(join.lead_out_gain_db)] if join.lead_out_gain_db else []
    return [(read, ["--lead-out", f"/dev/fd/{read}", *gain]) for read, _write in pipes], decoding


def _nobody_listens() -> bool:
    out = select.poll()
    out.register(1, 0)  # errors and hangups are reported in any case
    return bool(out.poll(0))


def _wait(programs: list[tuple[str, subprocess.Popen]], decoders: list[subprocess.Popen], decoding: list[int], sigctl: SignalController) -> int:
    """Until all of them have ended, the last of which puts the pairs together. Returns 0 if they did so well. When one fails, the
    others could wait for it for ever, so nothing goes on then."""
    while programs[-1][1].poll() is None and not any(program.poll() for _what, program in programs):
        if decoding and any(decoder.poll() == 0 for decoder in decoders):
            # The engine behind it is about to wait for the start of the next track, and the other pairs for this one.
            os.close(decoding.pop())
        if _nobody_listens():  # of which the programs hear only once there is something to play
            sigctl.output_closed = True
            return 0
        with sigctl.interruptible():
            time.sleep(0.05)
    until = time.monotonic() + 5.0
    while any(program.poll() is None for _what, program in programs) and not any(program.poll() for _what, program in programs) and time.monotonic() < until:
        with sigctl.interruptible():
            time.sleep(0.005)
    failed = [(what, program) for what, program in programs if program.poll() != 0]
    if not failed:
        return 0
    if _nobody_listens():
        sigctl.output_closed = True
        return 0
    # The programs around the one that failed find nobody to talk to any more, of which FFmpeg tells in its own way.
    what, program = next((one for one in failed if one[1].poll() not in (None, -signal.SIGPIPE, 256 - errno.EPIPE)), failed[0])
    code = program.poll()
    constants.tell(f"{what} broke off: {os.path.basename(program.args[0])} " + ("does not end" if code is None else f"ended with {code}"))
    return 1 if code is None else normalize_rc(code)


def _as_it_is(track: Track, plan: RoutePlan, channels: int, sigctl: SignalController, procs: list[subprocess.Popen], publish: Callable[..., None], in_bits: int) -> int:
    """Nothing is calculated without effects. A FLAC file goes out as it is, any other one with its channels in their places."""
    where, lower = track.where, track.rate > min(plan.rate_cap, 655350)
    out_rate = plan.rate_cap if lower else track.rate
    given = {"in_fmt": plan.canon_in_fmt, "out_fmt": "flc", "raw_rate": track.rate, "dec_rate": track.rate, "out_rate": out_rate, "out_bits": in_bits,
             "channels": channels, "source_channels": track.count, "surround": "discrete"}
    plays = loudspeakers(track.channels, channels, plan.levels)
    if track.fmt == "flc" and not (where.start or where.end or lower) and track.channels == tuple(plays) == sum(PAIRS, ())[:channels]:
        publish("pipe_copy_flac", "running", **given)
        _stream_file_interruptible(where.path, sigctl)
        publish("pipe_copy_flac", "finished")
        return 0
    publish("transcode_external", "running", **given)
    files, filters = read_part(where.path, track.rate, where.start, where.end)
    filters.append(_pan(_LAYOUT[channels], [plays.get(name, []) for pair in PAIRS[:channels // 2] for name in pair]))
    rc = run_stages([ffmpeg_cmd(files, filters, [*(["-ar", str(out_rate)] if lower else []), "-c:a", "flac", "-compression_level", "0", "-f", "flac", "-"])], procs, sigctl)
    publish("transcode_external", "finished" if rc == 0 else "error")
    return rc


def play(
    track: Track,
    fx: ResolvedEffects,
    plan: RoutePlan,
    settings: Settings,
    channels: int,
    args,
    *,
    entry_path: str,
    ids: dict[str, str],
    sigctl: SignalController,
    procs: list[subprocess.Popen],
    helpers: list[subprocess.Popen],
    publish: Callable[..., None],
) -> int:
    """Convert a track for a player that takes `channels` of them. `args` are the options of the pipeline, `ids` those by which the
    engine tells whose telemetry it writes. The caller ends what is left in `procs` and `helpers`."""
    where = track.where
    prev, next_ = parse_neighbour(args.prev_track), parse_neighbour(args.next_track)
    plays = loudspeakers(track.channels, channels, plan.levels)
    plain = not (plan.is_dsd_input or plan.has_effective_pcm_fx or plan.has_headroom)
    if plain:
        if not prev and not any(map(_is_mixed, plays.values())):
            return _as_it_is(track, plan, channels, sigctl, procs, publish, settings.order.in_bits)
        next_ = None  # nothing of it is heard in this one

    ready = ready_sec(fx) + channels / 2 - 1.0  # a pair more takes about as long to get going as a stereo track
    held = safe_int(args.player_buffer, 0, 0, 1 << 40) / (4 * channels) / plan.out_rate or math.inf
    length = (float(where.end) if where.end else track.samples / track.rate or math.inf) - float(where.start or 0)
    join = plan_join(
        fx, plan, own=where, prev=prev, next_=next_ if min(held, length) >= ready else None, raw_rate=track.rate,
        has_preemph_tag=track.preemph, is_dst_compressed=track.dst, src_channels=track.count, total_samples=track.samples,
        ticket_id=args.join_ticket, fixed_length=False, player_sec=held, route=settings.route,
    )
    ended_well = False
    try:
        lookup = {
            "out_fmt": "flc",
            "player_max_rate": settings.player_max_rate,
            "headroom_db": plan.effective_headroom_db,
            "decode_method": loudness_method(fx, plan, track.rate, track.dst),
            "all_channels": True,
        }
        loudness_cli, lufs_meta = build_loudness_plan(fx, plan, file_path=where.path, end_sec=where.end, **lookup)
        level_db = level_edges(
            join, fx, plan, loudness_cli,
            prev_level_db=level_of(args.prev_stream), prev_gain_db=safe_float(args.prev_gain, 0.0, -60.0, 60.0), **lookup,
        )
        if join.ticket and not write_level(join.ticket, level_db):
            give_back(join.ticket)  # never leave the end to a conversion that would have to guess the level
            join.ticket, join.next = "", None
            join.lead_out_cmd.clear()

        stages = build_decode_and_pre_stages(
            fx, plan, entry_path=entry_path, file_path=where.path, detected_fmt=track.fmt, is_dst_compressed=track.dst, raw_rate=track.rate,
            start_sec=where.start, end_sec=where.end, sigctl=sigctl, prev_path=join.prev_path, next_path=join.next_path,
        )
        before, after = (Track.at(track) if track else None for track in (join.prev, join.next))
        of_before, of_after = (loudspeakers(track.channels, channels, plan.levels) if track else {} for track in (before, after))
        heard = plays.keys() | of_before.keys()
        pairs = [pair for pair in PAIRS if heard & set(pair)]
        by_dsd_plus = any(cmd[:1] == [constants.DSD_PLUS] for cmd in (*stages, join.lead_in_cmd, join.lead_out_cmd))
        mixed = [any(_is_mixed(those.get(name, [])) for those in (plays, of_before, of_after) for name in pair) for pair in pairs]
        # Without effects, the engine is only there for what is mixed: that can be too loud.
        samples = ["f32le" if by_dsd_plus or mixes else "s24le" if plain and not before else "s32le" for mixes in mixed]
        speaks = next((k for k, kind in enumerate(samples) if kind != "s24le"), 0)  # for all of them, in the telemetry
        sums = [[sum(factor for _channel, factor in those.get(name, [])) for those in (plays, of_before, of_after) for name in pair] for pair in pairs]
        peaks = [max(1.0, *each) if "r2r_dac" in fx.on else 1.0 for each in sums]
        seed = str(int.from_bytes(os.urandom(8), "little"))  # the tracks of one tape machine flutter together

        def engine(k: int) -> list[str]:
            def its(a_plan: RoutePlan) -> RoutePlan:
                return replace(a_plan, use_f32_input=samples[k] == "f32le", force_proof=mixed[k], in_peak=peaks[k], pair="other" if k else "front")

            its_plan = its(plan)
            cmd = build_hyper_sinc_cmd(
                fx, settings.preset_id, plan.dec_rate, plan.out_rate, plan.ratio, plan.out_bits, "flc", plan.effective_headroom_db,
                loudness_cli=loudness_cli, in_f32=its_plan.use_f32_input, force_proof=its_plan.force_proof, in_peak=its_plan.in_peak, pair=its_plan.pair,
                **(ids if k == speaks else {}),
            )
            if k != speaks:
                at = cmd.index("--telemetry")
                del cmd[at:at + 2]
            before_it = join.prev_route and (join.prev_route[0], its(join.prev_route[1]), *join.prev_route[2:])
            other = converted_as(replace(join, prev_route=before_it), fx, its_plan, "flc", loudness_cli)
            if _NOT_THE_SAME_TWICE & set(cmd):
                cmd += ["--turntable-seed", seed]
            if other and _NOT_THE_SAME_TWICE & set(other[1].split("\x1f")):
                other[1] += f"\x1f--turntable-seed\x1f{seed}"
            soft = where.start and (not where.end or args.cue_seek) and not join.prev
            return [*cmd, *other, *(["--soft-start"] if soft else [])]

        lead_outs, decoding = [(None, [])] * len(pairs), []
        if join.lead_out_cmd:
            kind = track.rate, track.fmt, track.preemph, track.dst, track.count
            noted = lead_out.note(settings, where.path, kind) if join.ticket else ""
            cmds = [_for_pair(join.lead_out_cmd, pair, of_after, samples[k], plan.levels) for k, pair in enumerate(pairs)]
            lead_outs, end = _start_lead_out(join, cmds, noted, helpers)
            decoding = [end]
        programs: list[tuple[str, subprocess.Popen]] = []
        decoders: list[subprocess.Popen] = []
        ends: list[int] = []
        for k, pair in reversed(list(enumerate(pairs))):
            lead_in = _for_pair(join.lead_in_cmd, pair, of_before, samples[k], plan.levels) if before else []
            options, lead_in_fds, _ = start_edge_decoders(replace(join, lead_in_cmd=lead_in, lead_out_cmd=[]), helpers, "")
            end, more = lead_outs[k]
            fds = (*lead_in_fds, *(() if end is None else (end,)))
            chain = [_for_pair(cmd, pair, plays, samples[k], plan.levels) for cmd in stages]
            if samples[k] != "s24le":
                chain.append([*engine(k), *options, *more])
            read, write = _pipe()
            ends.insert(0, read)
            started = _start(chain, write, helpers, fds)
            decoders.append(started[0])
            programs += [(" and ".join(pair), program) for program in started]
            for fd in (write, *fds):
                os.close(fd)
        merge = _merge_cmd(plan.out_rate, plan.out_bits, pairs, ends, channels, heard)
        programs += [("the output", program) for program in _start([merge], 1, helpers, tuple(ends))]
        for fd in ends:
            os.close(fd)
        publish(
            "hyper", "running", in_fmt=plan.canon_in_fmt, out_fmt="flc", raw_rate=track.rate, dec_rate=plan.dec_rate, measured_rate=plan.measured_rate,
            engine_out_rate=plan.out_rate, engine_out_bits=plan.out_bits, out_rate=plan.out_rate, out_bits=plan.out_bits,
            channels=channels, source_channels=track.count, surround="discrete", ratio=plan.ratio,
            headroom_db=plan.effective_headroom_db, telemetry_file=os.path.basename(ids["telemetry_path"]), declip_active=plan.declip_active,
            declip_bypass_reason=plan.declip_bypass_reason, unreported_effects=unreported_effects(fx, plan),
            filter_names=names_of(fx.up_style) if fx.up_style else {}, **lufs_meta,
        )
        rc = _wait(programs, decoders, decoding, sigctl)
        ended_well = rc == 0 and not sigctl.output_closed and not sigctl.interrupted_sig
        publish("hyper", "finished" if rc == 0 else "error")
        if ended_well:
            copy_finished_preset_telemetry(ids["telemetry_path"], settings.preset_id)
        return rc
    finally:
        if join.ticket and not ended_well:
            with defer_signals():
                terminate_and_reap(helpers)
                give_back(join.ticket)
