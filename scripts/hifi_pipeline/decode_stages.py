"""Input decoding, optional source-rate FFmpeg adeclip, and external pre-stage argv builders."""

import base64
import os
import sys

from . import constants
from .config_routing import build_camilla_stdin_yml
from .constants import SignalController
from .dsd_slices import _has_nonzero_slice
from .effect_resolver import ResolvedEffects
from .flac_seek import find_frame, is_flac
from .probe import pcm_range
from .route_plan import RoutePlan

_SCRIPTS_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _SCRIPTS_ROOT not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT)
from hifi_lufs.measure import decode_method_tag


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
    plain_channels: int = 0,
) -> list[str]:
    """One-process decoder to the engine's input format: dsd-plus for DSD, FFmpeg for PCM."""
    dec_rate = plan.dec_rate
    if plan.is_dsd_input:
        cmd = [constants.DSD_PLUS, path, "--mode", fx.dsd_plus_mode, "--rate", str(dec_rate)]
        for option, value in (("--start", start_sec), ("--end", end_sec), ("--prev", prev_path), ("--next", next_path)):
            if value:
                cmd.extend([option, value])
        return cmd
    given, filters = read_part(path, raw_rate, start_sec, end_sec)
    # A track that is otherwise played as it is has to sound the same here: the player puts a single channel on both sides
    # and plays the first two of more, while FFmpeg would lower the one by 3 dB and mix the others.
    if plain_channels == 1:
        filters.append("pan=stereo|c0=c0|c1=c0")
    elif plain_channels > 2:
        filters.append("pan=stereo|c0=c0|c1=c1")
    output = ["-ac", "2", "-f", "s32le", "-"]
    if plan.declip_active:
        # Source-rate overlap-save AR declip BEFORE any resampling; float32 output preserves >0 dBFS peaks
        filters.append("adeclip=m=s:w=20:o=75:a=2:t=10")
        if dec_rate != raw_rate:
            filters.append(f"aresample={dec_rate}:resampler=soxr:precision=28")
        output = ["-ac", "2", "-c:a", "pcm_f32le", "-f", "f32le", "-"]
    elif dec_rate != raw_rate:
        output = ["-ar", str(dec_rate), *output]
    return ffmpeg_cmd(given, filters, output)


def loudness_method(fx: ResolvedEffects, plan: RoutePlan, raw_rate: int, is_dst_compressed: bool) -> str:
    """How this track is decoded, as the key of its loudness measurement."""
    return decode_method_tag(
        plan.is_dsd_input,
        is_dst_compressed,
        plan.dsd_plus_active,
        fx.dsd_plus_mode,
        plan.dec_rate,
        plan.dsd_plus_active,
        os.path.exists(constants.SOX_DSD),
        raw_rate=raw_rate,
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
    temp_files: list[str],
    prev_path: str = "",
    next_path: str = "",
    plain_channels: int = 0,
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
        elif os.path.exists(constants.SOX_DSD) and not is_dst_compressed:
            if _has_nonzero_slice(start_sec, end_sec) and detected_fmt in ("dsf", "dff"):
                stages.append([
                    sys.executable, entry_path,
                    "--internal-slice-dsd", detected_fmt,
                    "--file", file_path,
                    "--start", start_sec,
                    "--end", end_sec,
                ])
                dec_cmd = [
                    constants.SOX_DSD, "-q", "-t", detected_fmt, "-",
                    "-t", "raw", "-e", "signed-integer", "-b", "32", "-c", "2", "-L", "-",
                    "gain", "-6.0", "rate", "-v", "-s", str(dec_rate),
                ]
            else:
                dec_cmd = [
                    constants.SOX_DSD, "-q", file_path,
                    "-t", "raw", "-e", "signed-integer", "-b", "32", "-c", "2", "-L", "-",
                    "gain", "-6.0", "rate", "-v", "-s", str(dec_rate),
                ]
        else:
            given, filters = read_part(file_path, raw_rate, start_sec, end_sec)
            dec_cmd = ffmpeg_cmd(given, [*filters, "volume=-6dB"], ["-ar", str(dec_rate), "-ac", "2", "-f", "s32le", "-"])
    else:
        dec_cmd = decoder_cmd(fx, plan, file_path, raw_rate, start_sec=start_sec, end_sec=end_sec, plain_channels=plain_channels)

    stages.append(dec_cmd)

    for kind, payload in fx.pre_stages_spec:
        sigctl.check()
        if kind == "camilladsp":
            tmp_yml = build_camilla_stdin_yml(str(payload), dec_rate, temp_files)
            if tmp_yml:
                stages.append([constants.CAMILLADSP, "-l", "off", tmp_yml])
        elif kind == "sox":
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
