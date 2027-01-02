"""EBU R128 loudness lookup planning, declip cache bypass, and CLI/sidecar metadata assembly."""

from dataclasses import replace
import os
import sys

from . import constants
from .config_routing import mode_rate_cap
from .effect_resolver import ResolvedEffects
from .route_context import compute_track_gain, enqueue_lufs_miss
from .route_plan import RoutePlan
from .surround import louder_than_mix
from .validators import fmt_exact_float

_SCRIPTS_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _SCRIPTS_ROOT not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT)


def build_loudness_plan(
    fx: ResolvedEffects,
    plan: RoutePlan,
    *,
    file_path: str,
    out_fmt: str,
    player_max_rate: int,
    headroom_db: float,
    end_sec: str,
    decode_method: str,
    report_miss: bool = True,
    all_channels: bool = False,
) -> tuple[str | None, dict]:
    """Resolve loudness lookup, gain math, CLI flag, and sidecar loudness metadata. `all_channels`: the player gets them by themselves."""
    loudness_cli: str | None = None
    lufs_meta: dict = {
        "loudness_cache": "off",
        "loudness_method": decode_method,
        "loudness_prevent_clipping": fx.of("loudness_match", "prevent_clipping"),
        "track_lufs": None,
        "track_tp_dbtp": None,
        "album_lufs": None,
        "album_tp_dbtp": None,
        "loudness_miss_reason": "",
    }
    wanted = fx.on.get("loudness_match")
    if not wanted:
        return loudness_cli, lufs_meta

    dsp_bit, track_mode = int(wanted["dsp_auto_gain"]), wanted["track_mode"]
    u_str = fmt_exact_float(wanted["target_lufs"])
    if track_mode == "off":
        return f"{dsp_bit},0,na,{u_str},na,off", lufs_meta

    if end_sec:
        # CUE subtrack slice must NOT reuse whole-file track/album LUFS
        lufs_meta["loudness_cache"] = "miss"
        lufs_meta["loudness_miss_reason"] = "cue_slice"
        return f"{dsp_bit},0,na,{u_str},na,{track_mode}-miss", lufs_meta

    if plan.declip_active:
        # Raw S32 LUFS/True-Peak cache does not reflect reconstructed >0 dBFS crests;
        # bypass cache hit & miss-queue enqueue while preserving dsp_auto_gain & OutputProof.
        lufs_meta["loudness_cache"] = "miss"
        lufs_meta["loudness_miss_reason"] = "declip_unmeasured"
        return f"{dsp_bit},0,na,{u_str},na,{track_mode}-miss", lufs_meta

    pcm_album_cap = (
        plan.rate_cap
        if (not plan.is_dsd_input and out_fmt not in ("dsf", "pcm"))
        else 0
    )
    eff_pcm_ceiling = 0
    if not plan.is_dsd_input and out_fmt not in ("dsf", "pcm"):
        raw_ceil = 768000
        if "wta_upsampler" in fx.on:
            raw_ceil = min(raw_ceil, mode_rate_cap(False, fx.of("wta_upsampler", "mode")))
        if out_fmt == "flc":
            raw_ceil = min(raw_ceil, 384000)
        elif out_fmt == "mp3":
            raw_ceil = min(raw_ceil, 48000)
        if player_max_rate > 0:
            raw_ceil = min(raw_ceil, player_max_rate)
        eff_pcm_ceiling = raw_ceil
    require_std_brir = bool(
        plan.custom_brir_configured and out_fmt != "pcm" and not plan.is_dsd_input
    )
    from hifi_lufs.store import lookup_fast  # with SQLite, 5 ms that other tracks need not wait

    try:
        fst = os.stat(file_path)
        lres = lookup_fast(
            file_path, int(fst.st_size), int(fst.st_mtime_ns),
            decode_method, track_mode,
            db_path=os.environ.get("HIFI_LUFS_DB") or constants.LUFS_DB_PATH,
            pcm_rate_cap=pcm_album_cap,
            player_max_rate=eff_pcm_ceiling,
            dev=int(fst.st_dev),
            ino=int(fst.st_ino),
            require_standard_rates=require_std_brir,
        )
    except OSError:
        lres = None

    if lres and all_channels and plan.surround:
        more = louder_than_mix(plan.is_dsd_input)
        lres = replace(lres, **{key: value + more for key, value in vars(lres).items() if isinstance(value, float)})

    eff_lufs_method = (lres.method if (lres and lres.method) else decode_method)
    lufs_meta["loudness_method"] = eff_lufs_method
    if lres and lres.hit:
        t_gain, _capped, m_tag, m_valid = compute_track_gain(
            lres.basis_lufs, lres.basis_tp_dbtp,
            wanted["target_lufs"], headroom_db,
            wanted["prevent_clipping"], track_mode,
        )
        lufs_meta["track_lufs"] = lres.track_lufs
        lufs_meta["track_tp_dbtp"] = lres.track_tp_dbtp
        lufs_meta["album_lufs"] = lres.album_lufs
        lufs_meta["album_tp_dbtp"] = lres.album_tp_dbtp
        if m_valid and lres.basis_lufs is not None and lres.basis_tp_dbtp is not None:
            lufs_meta["loudness_cache"] = "hit"
            loudness_cli = (
                f"{dsp_bit},{fmt_exact_float(t_gain)},{fmt_exact_float(lres.basis_lufs)},"
                f"{u_str},{fmt_exact_float(lres.basis_tp_dbtp)},{m_tag}"
            )
        else:
            lufs_meta["loudness_cache"] = "unavailable"
            lufs_meta["loudness_miss_reason"] = "invalid_measurement"
            loudness_cli = f"{dsp_bit},0,na,{u_str},na,{track_mode}-miss"
    else:
        lufs_meta["loudness_cache"] = "miss"
        lufs_meta["loudness_miss_reason"] = lres.reason if lres else "stat_error"
        if lres and lres.track_lufs is not None:
            lufs_meta["track_lufs"] = lres.track_lufs
            lufs_meta["track_tp_dbtp"] = lres.track_tp_dbtp
        loudness_cli = f"{dsp_bit},0,na,{u_str},na,{track_mode}-miss"
        if report_miss and (not lres or lres.reason not in ("album_mixed_family_capped", "album_rate_strategy_mixed")):
            enqueue_lufs_miss(file_path, eff_lufs_method)

    return loudness_cli, lufs_meta
