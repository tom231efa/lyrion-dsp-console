"""Names of the ways to decode a track. The start of every track needs them, so nothing slow is imported here."""


def decode_method_tag(
    is_dsd: bool,
    is_dst: bool,
    dsd_plus_on: bool,
    dsd_plus_mode: str,
    dec_rate: int,
    dsd_plus_exists: bool = True,
    sox_dsd_exists: bool = True,
    raw_rate: int = 0,
) -> str:
    """Canonical v2 method key isolating downmix/rate-capped PCM and DSD+ vs sox-dsd vs FFmpeg DSD."""
    if not is_dsd:
        if raw_rate > 0 and dec_rate > 0 and int(dec_rate) != int(raw_rate):
            return f"pcm_v2_ar{int(dec_rate)}"
        return "pcm_v2_native"
    if dsd_plus_on and not is_dst and dec_rate in (176400, 192000, 352800, 384000) and dsd_plus_exists:
        mode = dsd_plus_mode if dsd_plus_mode in ("dsd-30k", "dsd-50k") else "dsd-30k"
        return f"dsd_plus_v2_{mode}_{int(dec_rate)}"
    if sox_dsd_exists and not is_dst:
        return f"dsd_sox_v2_{int(dec_rate)}"
    return f"dsd_ffmpeg_v2_{int(dec_rate)}"
