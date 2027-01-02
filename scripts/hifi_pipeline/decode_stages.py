"""Input decoding, optional source-rate FFmpeg adeclip, and external pre-stage argv builders."""

import base64
import os
import sys

from . import constants
from .constants import SignalController
from .dsd_file import needs_new_header
from .dsd_slices import _has_nonzero_slice
from .effect_resolver import ResolvedEffects
from .flac_seek import find_frame, is_flac
from .probe import pcm_range
from .route_plan import RoutePlan
from .surround import dsd_plus_options, filters_for

_SCRIPTS_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _SCRIPTS_ROOT not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT)
from hifi_lufs.method import decode_method_tag


def read_part(path: str, rate: int, start_sec: str, end_sec: str) -> tuple[list[str], list[str]]:
    """FFmpeg options that open a file, or a part of it, and the filters that have to come first."""
    if rate >= 2822400:
        rate //= 8  # FFmpeg makes one sample of each byte of DSD
    first, frames = pcm_range(rate, 1 << 62, start_sec, end_sec)
    given, begins = ["-ss", start_sec] if first else [], first
    if first and rate > 655350:
        # A microsecond, all that FFmpeg looks at, is up to a sample here. Also more than a frame of FLAC can tell, so its
        # decoder has to see the start of the file.
        seconds = max(first // rate - 1, 0)
        given, begins = ["-ss", str(seconds)], seconds * rate
    if is_flac(path):
        frame = find_frame(path, first) if first and rate <= 655350 else None
        if frame:
            offset, begins, header = frame
            given = ["-f", "flac"]
            if not header:
                given += ["-skip_initial_bytes", str(offset)]
            else:
                # The name stays as it is: made absolute, "link/.." could be another directory.
                name = path.replace("'", "'\\''")
                parts = "".join(f"'subfile,,start,{part},,:file:{name}'\n" for part in (f"0,end,{header}", offset))
                given += ["-protocol_whitelist", "concatf,data,subfile,file"]
                path = "concatf:data:text/plain;base64," + base64.b64encode(os.fsencode(parts)).decode()
        if not frame and rate <= 655350:
            given, begins = [], 0  # FFmpeg's own search may find nothing at all
        # Reading 1 KiB at a time, FFmpeg 7.1 misses the frames of high-rate files, which are far larger.
        given = ["-raw_packet_size", "65536", *given]
    cut = [f"start_sample={first - begins}"] if first > begins else []
    cut += [f"end_sample={first - begins + frames}"] if end_sec else []
    return [*given, "-i", path], [f"atrim={':'.join(cut)}", "asetpts=N/SR/TB"] if cut else []


def ffmpeg_cmd(given: list[str], filters: list[str], output: list[str]) -> list[str]:
    return ["ffmpeg", "-v", "error", *given, "-map", "0:a:0", *(["-af", ",".join(filters)] if filters else []), *output]


def engine_input(plan: RoutePlan, channels: int, is_dsd: bool) -> tuple[list[str], list[str]]:
    """What FFmpeg does last to a file of so many channels, and the options for its output: the engine takes the same channels and
    the same kind of samples of every track that goes through it."""
    samples = ["-c:a", "pcm_f32le", "-f", "f32le", "-"] if plan.use_f32_input else ["-f", "s32le", "-"]
    return filters_for(plan.in_layout, channels, plan.levels, is_dsd), [*([] if plan.in_layout else ["-ac", "2"]), *samples]


def decoder_cmd(
    fx: ResolvedEffects,
    plan: RoutePlan,
    path: str,
    raw_rate: int,
    *,
    start_sec: str = "",
    end_sec: str = "",
    prev_path: str = "",
    next_path: str = "",
    channels: int = 2,
    on_both_sides: bool = False,
) -> list[str]:
    """One-process decoder to the engine's input format: dsd-plus for DSD, FFmpeg for PCM."""
    dec_rate = plan.dec_rate
    if plan.is_dsd_input:
        cmd = [constants.DSD_PLUS, path, "--mode", fx.of("dsd_plus", "mode"), "--rate", str(dec_rate), *dsd_plus_options(plan.surround, plan.levels)]
        for option, value in (("--start", start_sec), ("--end", end_sec), ("--prev", prev_path), ("--next", next_path)):
            if value:
                cmd.extend([option, value])
        return cmd
    given, filters = read_part(path, raw_rate, start_sec, end_sec)
    # A single channel that is otherwise played as it is has to sound the same here: the player puts it on both sides, while FFmpeg
    # would lower it by 3 dB.
    if on_both_sides:
        filters.append("pan=stereo|c0=c0|c1=c0")
    mixed, output = engine_input(plan, channels, False)
    filters += mixed
    if plan.declip_active:
        # Source-rate overlap-save AR declip BEFORE any resampling; float32 output preserves >0 dBFS peaks
        filters.append("adeclip=m=s:w=20:o=75:a=2:t=10")
        if dec_rate != raw_rate:
            filters.append(f"aresample={dec_rate}:resampler=soxr:precision=28")
    elif dec_rate != raw_rate:
        output = ["-ar", str(dec_rate), *output]
    return ffmpeg_cmd(given, filters, output)


def loudness_method(fx: ResolvedEffects, plan: RoutePlan, raw_rate: int, is_dst_compressed: bool) -> str:
    """How this track is decoded, as the key of its loudness measurement. With more than two channels that is of their mix, also where
    a room plays them."""
    return decode_method_tag(
        plan.is_dsd_input,
        is_dst_compressed,
        plan.dsd_plus_active,
        fx.of("dsd_plus", "mode"),
        plan.measured_rate,
        plan.dsd_plus_active,
        os.path.exists(constants.DSD_PLUS if plan.surround else constants.SOX_DSD),
        raw_rate=raw_rate,
        mixed=bool(plan.surround),
    )


def build_decode_and_pre_stages(
    fx: ResolvedEffects,
    plan: RoutePlan,
    *,
    entry_path: str,
    file_path: str,
    detected_fmt: str,
    is_dst_compressed: bool,
    raw_rate: int,
    start_sec: str,
    end_sec: str,
    sigctl: SignalController,
    prev_path: str = "",
    next_path: str = "",
    channels: int = 2,
    on_both_sides: bool = False,
) -> list[list[str]]:
    """Build ordered input decoder + external pre-stage command vectors."""
    stages: list[list[str]] = []
    dec_rate = plan.dec_rate

    if plan.is_dsd_input:
        if plan.dsd_plus_active:
            dec_cmd = decoder_cmd(
                fx, plan, file_path, raw_rate,
                start_sec=start_sec, end_sec=end_sec, prev_path=prev_path, next_path=next_path,
            )
        elif os.path.exists(constants.DSD_PLUS if plan.surround else constants.SOX_DSD) and not is_dst_compressed:
            source = [file_path]
            first = dec_rate if dec_rate >= 176400 else 192000 if raw_rate % 48000 == 0 else 176400
            if plan.surround or raw_rate > constants.SOX_DSD_MAX_RATE:
                stages.append([constants.DSD_PLUS, file_path, "--mode", "dsd-50k", "--rate", str(first), *dsd_plus_options(plan.surround, plan.levels),
                               *(["--start", start_sec] if start_sec else []), *(["--end", end_sec] if end_sec else [])])
                source = ["-", str(first)]
            elif detected_fmt in ("dsf", "dff") and (_has_nonzero_slice(start_sec, end_sec) or needs_new_header(file_path)):
                stages.append([
                    sys.executable, entry_path,
                    "--internal-slice-dsd", detected_fmt,
                    "--file", file_path,
                    "--start", start_sec,
                    "--end", end_sec,
                ])
                source = ["-", detected_fmt]
            dec_cmd = [constants.SOX_DSD, "decode", str(dec_rate), *source]
            if plan.surround:  # whose sum SoX would clip
                count = str(len(plan.in_layout) or 2)
                resampled = [f"aresample={dec_rate}:resampler=soxr:precision=28"] if dec_rate != first else []
                dec_cmd = ffmpeg_cmd(["-f", "f32le", "-ar", str(first), "-ac", count, "-i", "-"], ["volume=-6dB", *resampled],
                                     ["-c:a", "pcm_f32le", "-f", "f32le", "-"])
        else:
            given, filters = read_part(file_path, raw_rate, start_sec, end_sec)
            mixed, output = engine_input(plan, channels, True)
            dec_cmd = ffmpeg_cmd(given, [*filters, *mixed, "volume=-6dB"], ["-ar", str(dec_rate), *output])
    else:
        dec_cmd = decoder_cmd(fx, plan, file_path, raw_rate, start_sec=start_sec, end_sec=end_sec, channels=channels, on_both_sides=on_both_sides)

    stages.append(dec_cmd)
    if fx.pre_stages_spec and plan.use_f32_input:  # these programs take whole numbers, and give them to the engine
        stages.append(ffmpeg_cmd(["-f", "f32le", "-ar", str(dec_rate), "-ac", "2", "-i", "-"], [], ["-c:a", "pcm_s32le", "-f", "s32le", "-"]))

    for kind, payload in fx.pre_stages_spec:
        sigctl.check()
        if kind == "sox":
            sox_bin = constants.SOX_DSD if os.path.exists(constants.SOX_DSD) else "sox"
            stages.append([
                sox_bin, "-q",
                "-t", "raw", "-r", str(dec_rate), "-e", "signed-integer", "-b", "32", "-c", "2", "-L", "-",
                "-t", "raw", "-r", str(dec_rate), "-e", "signed-integer", "-b", "32", "-c", "2", "-L", "-",
                *payload,
            ])
        elif kind == "cmd":
            stages.append([tok.replace("{rate}", str(dec_rate)) for tok in payload])

    return stages
