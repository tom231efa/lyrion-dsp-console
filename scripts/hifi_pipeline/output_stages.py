"""Output container encoder stage builder (FLAC, PCM, MP3, DSF) and BRIR WAV identity hash."""

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
import math
import os
import subprocess

from . import constants
from .constants import defer_signals
from .dsd_slices import cut_bits
from .effect_resolver import ResolvedEffects, build_hyper_sinc_cmd
from .modulators import is_modulator
from .probe import pcm_range, probe_duration
from .route_plan import RoutePlan
from .settings import file_sha256


DSF_EDGE_FRAMES = 8192  # what the modulator hears of each neighbouring track; the resampler of sox-dsd needs far less


@dataclass
class OutputPlan:
    stage_cmd: list[str] | None = None
    engine_dsd: list[str] = field(default_factory=list)  # instead of a stage: options for the engine, which makes the DSD itself
    patch_dsf_bits: int | Callable[[int], int] | None = None  # or what they are for a number of decoded frames
    seekable_dsf_tmp: str | None = None
    final_dsd_rate: int = 0
    final_wire_rate: int = 0
    final_wire_bits: int = 0
    dsd_modulator: str = ""
    edge_frames: int = 0  # engine output frames of each neighbour
    dsf_edge_bits: tuple[int, int] = (0, 0)  # the same in DSD bits, before and after the track
    error_code: str = ""
    error_msg: str = ""


def query_tail(fx: ResolvedEffects, plan: RoutePlan) -> int | None:
    """Ask hyper-sinc how many output frames a room rings past the last input frame; None when it cannot say."""
    cmd = build_hyper_sinc_cmd(
        fx, "tail", plan.dec_rate, plan.out_rate, plan.ratio, plan.out_bits, "dsf", plan.effective_headroom_db, in_layout=plan.in_layout
    )
    try:
        done = subprocess.run(
            [*cmd, "--tail"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5.0, check=True
        )
        return max(0, int(done.stdout))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def decoded_frames(plan: RoutePlan, fmt: str, raw_rate: int, samples: int, start_sec: str, end_sec: str) -> int:
    """How many frames the decoder puts out, where that follows from the header of the file and the range; otherwise 0."""
    if samples <= 0 or raw_rate <= 0:
        return 0
    if not plan.is_dsd_input:
        whole = not start_sec and not end_sec
        exact = plan.dec_rate == raw_rate and (whole or fmt in ("flc", "wav", "aif"))
        return pcm_range(raw_rate, samples, start_sec, end_sec)[1] if exact else 0
    start, end = Decimal(start_sec or 0), Decimal(end_sec) if end_sec else None
    if plan.dsd_plus_active or plan.surround or raw_rate > constants.SOX_DSD_MAX_RATE:  # by dsd-plus
        total = -(-samples * plan.dec_rate // raw_rate)
        first, last = (min(total, math.ceil(t * plan.dec_rate)) if t is not None else total for t in (start, end))
        return max(0, last - first)
    bits = cut_bits(samples, raw_rate, start, end, fmt == "dff")[1] if start or end is not None else samples
    return max(0, (2 * bits * plan.dec_rate + raw_rate) // (2 * raw_rate))


def _place_for(size: float) -> str | None:
    """Directory for a file of about `size` bytes: the usual one, unless only the system's own has enough space left."""
    import shutil  # slow to load, and only this kind of output needs it
    import tempfile

    place, most = None, -1
    for candidate in (constants.TELEMETRY_DIR, tempfile.gettempdir()):
        try:
            free = shutil.disk_usage(candidate).free if os.access(candidate, os.W_OK) else -1
        except OSError:
            continue
        if free >= size:
            return candidate
        if free > most:
            place, most = candidate, free
    return place


def dsd_rate_for(fx: ResolvedEffects, plan: RoutePlan, player_max_rate: int) -> int:
    """The rate of DSF output, 0 if the player cannot take any."""
    tiers = (22579200, 11289600, 5644800, 2822400) if plan.is_441_input else (24576000, 12288000, 6144000, 3072000)
    wanted = tiers[{"dsd512": 0, "dsd256": 1}.get(fx.of("wta_upsampler", "mode"), 3)]
    return next((r for r in tiers if r <= wanted and (player_max_rate <= 0 or r <= player_max_rate * 32)), 0)


def _modulator_for(fx: ResolvedEffects, dsd_rate: int, out_rate: int) -> str:
    """The modulator of DSF output. Only the modes for DSD have a choice. One that is a file is at work in the engine, which takes
    whole multiples of its output rate; what does not fit it is left to sox-dsd."""
    chosen = fx.of("wta_upsampler", "dsd_modulator") if fx.of("wta_upsampler", "mode") in ("dsd256", "dsd512") else "clans-7"
    if is_modulator(chosen) and (dsd_rate % out_rate or not 4 <= dsd_rate // out_rate <= 192):
        return "clans-7"
    return chosen


def _mp3_rate_for(out_rate: int, player_max_rate: int) -> int:
    """The encoder may resample even when the input is below 48 kHz."""
    ceiling = min(48000, player_max_rate) if player_max_rate > 0 else 48000
    preferred = 44100 if out_rate % 44100 == 0 else 48000
    if preferred <= ceiling:
        return preferred
    rates = (48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000)
    return next((rate for rate in rates if rate <= ceiling), 8000)


def frames_per_second(fx: ResolvedEffects, plan: RoutePlan, out_fmt: str, player_max_rate: int) -> int:
    """How many frames of 8 bytes the player holds for a second of this output."""
    if out_fmt == "dsf":
        return dsd_rate_for(fx, plan, player_max_rate) // 16  # as DoP; half of that when the DAC takes DSD itself
    return _mp3_rate_for(plan.out_rate, player_max_rate) if out_fmt == "mp3" else plan.out_rate


def build_output_stage(
    fx: ResolvedEffects,
    plan: RoutePlan,
    *,
    file_path: str,
    out_fmt: str,
    in_fmt: str,
    detected_fmt: str,
    in_bits: int,
    in_channels: int,
    is_big_endian_pcm: bool,
    player_max_rate: int,
    raw_rate: int,
    total_src_samples: int,
    start_sec: str,
    end_sec: str,
    temp_files: list[str],
    joined_prev: bool = False,
    prev_short: bool = False,
    joined_next: bool = False,
    mp3_kbps: int = 320,
) -> OutputPlan:
    """Build trailing container encoder stage and exact output stream metadata."""
    out_rate = plan.out_rate
    out_bits = plan.out_bits
    res = OutputPlan(final_wire_rate=out_rate, final_wire_bits=out_bits)

    if out_fmt == "flc":
        res.stage_cmd = [
            "flac", "-cs", "--totally-silent", "--compression-level-0",
            "--endian=little", "--sign=signed", "--channels=2",
            f"--bps={out_bits}", f"--sample-rate={out_rate}", "-",
        ]
    elif out_fmt == "pcm":
        be = is_big_endian_pcm and (in_fmt == "aif" or detected_fmt == "aif")
        pcm_fmt_map = (
            {8: "s8", 16: "s16be", 24: "s24be", 32: "s32be"}
            if be
            else {8: "s8", 16: "s16le", 24: "s24le", 32: "s32le"}
        )
        tgt_bits = 8 if in_bits <= 8 else (16 if in_bits <= 16 else (24 if in_bits <= 24 else 32))
        res.final_wire_bits = tgt_bits
        in_channels = min(in_channels, 2)  # more have become two
        if tgt_bits != out_bits or in_channels != 2 or be:
            res.stage_cmd = [
                "ffmpeg", "-v", "error",
                "-f", f"s{out_bits}le", "-ar", str(out_rate), "-ac", "2", "-i", "-",
                "-ac", str(in_channels), "-f", pcm_fmt_map[tgt_bits], "-",
            ]
    elif out_fmt == "mp3":
        mp3_rate = _mp3_rate_for(out_rate, player_max_rate)
        res.final_wire_rate = mp3_rate
        res.final_wire_bits = 0
        res.stage_cmd = [
            "ffmpeg", "-v", "error",
            "-f", f"s{out_bits}le", "-ar", str(out_rate), "-ac", "2", "-i", "-",
            "-ar", str(mp3_rate), "-ac", "2", "-c:a", "libmp3lame", "-b:a", f"{mp3_kbps}k", "-f", "mp3", "-",
        ]
    elif out_fmt == "dsf":
        dsd_rate = dsd_rate_for(fx, plan, player_max_rate)
        if not dsd_rate:
            res.error_code = "dsd_rate_cap_exceeded"
            res.error_msg = f"player max_rate={player_max_rate} cannot transport DSF (min DSD64 exceeds 32x cap)"
            return res

        res.final_dsd_rate = dsd_rate
        res.final_wire_bits = 1
        res.dsd_modulator = eff_mod = _modulator_for(fx, dsd_rate, out_rate)

        # The header of a DSF file tells its length. Without knowing that, nothing can leave before the whole track is done.
        dsf_target = ""
        if not fx.pre_stages_spec and dsd_rate % out_rate == 0:
            tail = query_tail(fx, plan) if ("brir" in fx.on or fx.conv_wav) and not joined_next else 0
            if tail is not None:
                last_moments = out_rate // 50  # left to the next track, if this one is longer

                def dsf_bits(decoded: int) -> int:
                    # Checked against what the engine has put out (_verify_engine_dsf_bits) before the last block leaves.
                    frames = decoded * plan.ratio
                    moved = last_moments * ((joined_prev and not prev_short) - (joined_next and frames > last_moments))
                    return (frames + tail + moved) * (dsd_rate // out_rate)

                known = decoded_frames(plan, detected_fmt, raw_rate, total_src_samples, start_sec, end_sec)
                res.patch_dsf_bits = dsf_bits(known) if known else dsf_bits
                dsf_target = "-"
        if not dsf_target:
            ends = float(end_sec) if end_sec else total_src_samples / raw_rate if total_src_samples > 0 else probe_duration(file_path)
            size = (ends - float(start_sec or 0)) * dsd_rate / 4 + (64 << 20) if ends > 0 else math.inf
            import tempfile

            with defer_signals():
                tf = tempfile.NamedTemporaryFile(prefix="hifi_dsf_", suffix=".dsf", dir=_place_for(size), delete=False)
                res.seekable_dsf_tmp = tf.name
                tf.close()
                temp_files.append(res.seekable_dsf_tmp)
            dsf_target = res.seekable_dsf_tmp

        if (joined_prev or joined_next) and dsd_rate % out_rate == 0:
            bits = DSF_EDGE_FRAMES * (dsd_rate // out_rate)
            res.edge_frames = DSF_EDGE_FRAMES
            res.dsf_edge_bits = (bits if joined_prev else 0, bits if joined_next else 0)
        if is_modulator(eff_mod):
            res.engine_dsd = ["--dsd", str(dsd_rate)]
            if fx.modulator_file:
                res.engine_dsd += ["--modulator-file", fx.modulator_file]
            else:
                constants.tell(f"no file for the DSD modulator {eff_mod}, playing with the one that the engine has of its own")
                res.dsd_modulator = ""  # the engine tells which one that is
        else:  # what it makes of the track before is dropped; the engine does that by itself
            res.stage_cmd = [constants.SOX_DSD, "modulate", str(out_rate), str(out_bits), str(dsd_rate), eff_mod, str(res.dsf_edge_bits[0]), dsf_target]

    return res


def compute_brir_wav_sha(fx: ResolvedEffects) -> tuple[str, str]:
    """Compute short SHA-256 of active custom BRIR WAV using the same BRIR dir override as hyper-sinc."""
    if not (wp := fx.own_room):
        return "", ""
    return os.path.basename(wp), file_sha256(wp)[:16] if os.path.isfile(wp) and not os.path.islink(wp) else ""
