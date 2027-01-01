"""Unified playback route, rate ladder, bypass eligibility, and declip planning."""

from dataclasses import dataclass
import os

from . import constants
from .config_routing import choose_target_and_ratio, family_rate_cap, mode_rate_cap
from .effect_resolver import ResolvedEffects

VALIDATED_BRIR_RATES = (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)

_CANON_IN_FMT_MAP = {
    "flac": "flc", "flc": "flc",
    "wav": "wav", "wave": "wav",
    "aiff": "aif", "aif": "aif",
    "alac": "alc", "alc": "alc", "alcx": "alc", "m4a": "alc", "mp4": "alc",
    "wv": "wvp", "wvp": "wvp", "wavpack": "wvp",
    "dsf": "dsf", "dff": "dff",
    "pcm": "pcm", "mp3": "mp3", "aac": "aac", "ogg": "ogg", "opus": "opus",
}


def nearest_validated_brir_rate(raw_rate: int, cur_rate: int, rate_cap: int) -> int:
    """Snap non-standard PCM sample rates (e.g. 32/64 kHz) onto upload-validated 44.1k/48k BRIR rates."""
    ladder = (44100, 88200, 176400, 352800) if (raw_rate % 11025 == 0) else (48000, 96000, 192000, 384000)
    hi = [r for r in ladder if r >= cur_rate and r <= rate_cap]
    if hi:
        return hi[0]
    lo = [r for r in ladder if r <= rate_cap]
    return lo[-1] if lo else 0


def effective_brir_analog_rate(in_rate: int, out_rate: int, ratio: int, window: str, feeds_dac: bool) -> int:
    if out_rate <= 192000 or (window == "nos" and not feeds_dac):
        return out_rate
    for cand_f in (192000, 176400):
        if cand_f % in_rate == 0 and out_rate % cand_f == 0:
            a = cand_f // in_rate
            b = out_rate // cand_f
            if a in (1, 2, 4, 8, 16) and b in (2, 4) and a * b == ratio:
                return cand_f
    return out_rate


def canonical_in_fmt(detected_fmt: str, cli_in_fmt: str) -> str:
    df = (detected_fmt or "").strip().lower()
    cf = (cli_in_fmt or "").strip().lower()
    if df in _CANON_IN_FMT_MAP:
        return _CANON_IN_FMT_MAP[df]
    if df and any(tok in df.split(",") for tok in ("m4a", "mp4", "mov", "alac")):
        return "alc" if cf in ("alc", "alcx", "alac", "") else "m4a"
    if cf in _CANON_IN_FMT_MAP:
        return _CANON_IN_FMT_MAP[cf]
    return cf or "pcm"


@dataclass
class RoutePlan:
    is_dsd_input: bool
    is_441_input: bool
    canon_in_fmt: str
    rate_cap: int
    dec_rate: int
    out_rate: int
    ratio: int
    out_bits: int
    has_effective_pcm_fx: bool
    has_headroom: bool
    custom_brir_configured: bool
    effective_headroom_db: float = 0.0
    dsd_plus_active: bool = False
    declip_active: bool = False
    declip_bypass_reason: str = ""
    use_f32_input: bool = False
    force_proof: bool = False


def unreported_effects(fx: ResolvedEffects, plan: RoutePlan) -> list[str]:
    """Ids of the effects in use that the engine's telemetry does not tell of; "external" stands for other programs."""
    used = {
        "dsd_plus": plan.dsd_plus_active,
        "external": bool(fx.pre_stages_spec),
        "camilladsp": bool(fx.camilla_yml and fx.conv_wav),  # which the engine takes for a room correction
        "deemphasis": fx.deemph_arg != "off",
        "quartet_eq": bool(fx.quartet_eq) or fx.quartet_hf != "off" or fx.quartet_lf != "off",
        "mojo2_uhd_dsp": bool(fx.mojo2_eq),
        "headphone_target": fx.hd820_chamber_pct > 0.0,  # runs in the engine's OTL stage
        "phase_invert": fx.phase_invert,
    }
    return [fid for fid, on in used.items() if on]


def compute_route_plan(
    fx: ResolvedEffects,
    *,
    raw_rate: int,
    detected_fmt: str,
    in_fmt: str,
    out_fmt: str,
    in_bits: int,
    in_channels: int,
    src_channels: int,
    player_max_rate: int,
    headroom_db: float,
    headroom_auto: bool = False,
    is_dst_compressed: bool = False,
) -> RoutePlan:
    """Compute a single coherent rate, eligibility, and declip plan for the entire pipeline."""
    is_dsd_ext = (detected_fmt in ("dsf", "dff")) or (in_fmt in ("dsf", "dff"))
    is_dsd_input = is_dsd_ext or raw_rate >= 2822400
    is_441_input = (raw_rate in (11025, 22050) or raw_rate % 44100 == 0) if not is_dsd_input else (raw_rate % 48000 != 0)
    canon = canonical_in_fmt(detected_fmt, in_fmt)

    rate_cap = 768000
    if fx.up_on:
        rate_cap = min(rate_cap, mode_rate_cap(is_441_input, fx.up_mode))
    if out_fmt == "flc":
        rate_cap = min(rate_cap, 352800 if is_441_input else 384000)
    elif out_fmt == "mp3":
        rate_cap = min(rate_cap, 44100 if is_441_input else 48000)
    if player_max_rate > 0:
        # Preserve the PCM ladder used by existing room filters for quarter/half CD sources.
        # DSD needs its own 44.1 kHz family to stream without an intermediate file.
        legacy_pcm = raw_rate in (11025, 22050) and out_fmt != "dsf"
        rate_cap = min(rate_cap, family_rate_cap(is_441_input and not legacy_pcm, player_max_rate))

    if is_dsd_input:
        is_48k_dsd = (raw_rate % 48000 == 0)
        low_out = (not fx.up_on) or (fx.up_mode == "pcm192")
        dec_rate = (192000 if is_48k_dsd else 176400) if low_out else (384000 if is_48k_dsd else 352800)
        if out_fmt != "dsf" and dec_rate > rate_cap:
            dec_rate = rate_cap
    else:
        dec_rate = raw_rate
        if out_fmt not in ("dsf", "pcm") and dec_rate > rate_cap:
            dec_rate = rate_cap
        if fx.brir_arg and fx.brir_arg.startswith("custom,") and out_fmt != "pcm" and dec_rate not in VALIDATED_BRIR_RATES:
            std_r = nearest_validated_brir_rate(raw_rate, dec_rate, rate_cap)
            if std_r > 0:
                dec_rate = std_r

    if out_fmt == "pcm":
        out_rate, ratio = dec_rate, 1
        out_bits = 32 if in_bits >= 32 else 24
    elif out_fmt == "mp3":
        out_rate, ratio = dec_rate, 1
        out_bits = 24
    else:
        eff_mode = fx.up_mode if fx.up_on else "bypass"
        if out_fmt == "flc" and eff_mode in ("pcm768", "dsd512"):
            eff_mode = "pcm384"
        out_rate, ratio = choose_target_and_ratio(
            dec_rate, eff_mode, rate_cap if (out_fmt != "dsf" or player_max_rate > 0) else 0
        )
        if out_fmt == "flc":
            while out_rate > min(655350, rate_cap) and ratio > 1:
                ratio //= 2
                out_rate = dec_rate * ratio
        out_bits = 24

    fx.apply_rate_eligibility(dec_rate, out_rate)

    # Evaluate real-time declip eligibility strictly (<= 96 kHz verified stereo PCM, no S32 external pre-stages)
    declip_active = False
    declip_bypass_reason = ""
    if fx.declip_enabled:
        if is_dsd_input:
            declip_bypass_reason = "dsd_input"
        elif out_fmt == "pcm" and in_channels > 2:
            declip_bypass_reason = "multichannel_pcm"
        elif src_channels <= 0:
            declip_bypass_reason = "unknown_channels"
        elif src_channels != 2:
            declip_bypass_reason = "non_stereo_source"
        elif raw_rate > constants.DECLIP_MAX_RATE:
            declip_bypass_reason = "high_sample_rate"
        elif fx.pre_stages_spec:
            declip_bypass_reason = "external_pre_stage"
        else:
            declip_active = True
    fx.declip_active = declip_active

    # Preserve album-uniform custom BRIR intent BEFORE per-track unvalidated-rate bypass
    custom_brir_configured = bool(fx.brir_arg and fx.brir_arg.startswith("custom,"))
    if fx.brir_arg:
        eff_win = fx.up_window if fx.up_on else "p20"
        f_ana = effective_brir_analog_rate(dec_rate, out_rate, ratio, eff_win, bool(fx.r2r_arg))
        if f_ana < 44100 or (custom_brir_configured and f_ana not in VALIDATED_BRIR_RATES):
            constants.tell(f"bypassing the room at unsupported operating rate {f_ana} Hz")
            fx.brir_arg = None
            fx.brir_wav = ""

    dsd_plus_active = bool(
        is_dsd_input
        and fx.dsd_plus_on
        and not is_dst_compressed
        and os.path.exists(constants.DSD_PLUS)
        and dec_rate in (176400, 192000, 352800, 384000)
    )

    eff_headroom_db = headroom_db
    if (
        headroom_auto
        and abs(headroom_db - (-4.5)) <= 1e-9
        and not fx.needs_auto_headroom()
        and not dsd_plus_active
    ):
        eff_headroom_db = 0.0

    return RoutePlan(
        is_dsd_input=is_dsd_input,
        is_441_input=is_441_input,
        canon_in_fmt=canon,
        rate_cap=rate_cap,
        dec_rate=dec_rate,
        out_rate=out_rate,
        ratio=ratio,
        out_bits=out_bits,
        has_effective_pcm_fx=fx.has_effective_pcm_fx(),
        has_headroom=abs(eff_headroom_db) > 1e-6,
        custom_brir_configured=custom_brir_configured,
        effective_headroom_db=eff_headroom_db,
        dsd_plus_active=dsd_plus_active,
        declip_active=declip_active,
        declip_bypass_reason=declip_bypass_reason,
        use_f32_input=declip_active,
        force_proof=declip_active,
    )
