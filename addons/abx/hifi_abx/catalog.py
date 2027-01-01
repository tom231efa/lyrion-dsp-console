"""What can be tested right now: players with a suitable track, and presets that render to PCM."""

import json
from pathlib import Path
from urllib.parse import unquote_to_bytes

from . import config
from .i18n import Text, preset_name
from .lms import Lms, as_float, as_int
from .transport import is_synced

# LMS type -> pipeline input format; the same lossless set the DSP plug-in handles.
LOSSLESS = {"flc", "wav", "aif", "alc", "alcx", "wvp", "dsf", "dff"}
DSD = {"dsf", "dff"}
MAX_JSON_BYTES = 8 * 1024 * 1024
WAV_MIN_RATE = 705600
NOT_CONNECTED = Text("The player is not connected")
TOO_SHORT = Text("The current track is too short")


class NotReady(Exception):
    """Why something cannot be done now, in words for the user."""

    def __init__(self, text: Text | str, **values) -> None:
        self.text = text if isinstance(text, Text) else Text(text, **values)
        super().__init__(self.text.show("en"))


def read_json(path: Path) -> dict:
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def output_mode(preset: dict) -> str:
    up = (preset.get("effects") or {}).get("wta_upsampler") or {}
    return str(up.get("mode") or "pcm192") if up.get("enabled") else ""


def list_presets(profiles: dict) -> list[dict]:
    presets = profiles.get("presets")
    out = []
    for pid, preset in presets.items() if isinstance(presets, dict) else ():
        if isinstance(preset, dict) and isinstance(preset.get("effects") or {}, dict):
            out.append({
                "id": pid,
                "name": preset_name(str(preset.get("name") or pid)),
                "why": Text("DSD output") if output_mode(preset).startswith("dsd") else "",
            })
    return out


def container_for(preset: dict, max_rate: int) -> str:
    """The container the DSP plug-in would pick, which also decides the highest output rate."""
    return "wav" if output_mode(preset) == "pcm768" and max_rate >= WAV_MIN_RATE else "flc"


def bound_preset(profiles: dict, player: str) -> str:
    bindings = profiles.get("device_bindings")
    for mac, pid in bindings.items() if isinstance(bindings, dict) else ():
        if str(mac).strip().lower() == player.lower():
            return str(pid)
    return str(profiles.get("default_preset") or "")


def local_file(url: str, folders: list[str]) -> tuple[Path, float, float]:
    """Resolve an LMS file URL to (path, cue start, cue end); cue end is 0 for a whole file."""
    if not url.startswith("file:///"):
        raise NotReady("The current track is not a local file")
    raw, _, span = url[len("file://"):].partition("#")
    path = Path(unquote_to_bytes(raw).decode("utf-8", "surrogateescape"))
    try:
        real = path.resolve(strict=True)
        with open(real, "rb"):
            pass
    except OSError as exc:
        raise NotReady("The file of the current track cannot be read") from exc
    if not any(Path(folder).resolve() in real.parents for folder in folders):
        raise NotReady("The current track is not in the music library folder")
    start, _, end = span.partition("-")
    return real, as_float(start), as_float(end)


def describe_player(lms: Lms, item: dict, caps: dict, profiles: dict, limit: int) -> dict:
    """One row for the player list. "why" is empty when a test can start; "job" holds what rendering needs."""
    pid = str(item["playerid"])
    row = {"id": pid, "name": str(item.get("name") or pid), "preset": bound_preset(profiles, pid), "why": "", "track": None}
    try:
        row["job"] = _inspect(lms, item, caps, limit, row)
    except NotReady as exc:
        row["why"] = exc.text
    return row


def _inspect(lms: Lms, item: dict, caps: dict, limit: int, row: dict) -> dict:
    pid = row["id"]
    if not as_int(item.get("connected")):
        raise NotReady(NOT_CONNECTED)
    cap = caps.get(pid.lower())
    max_rate = as_int(cap.get("max_rate")) if isinstance(cap, dict) else 0
    if max_rate < 44100:
        raise NotReady("The formats supported by the player are not known yet")
    if "ogf" not in (cap.get("formats") or ()):
        raise NotReady("The player does not support the format used for the test")
    st = lms.status(pid)
    track = st["track"]
    if not as_int(st.get("power"), 1):
        raise NotReady("The player is switched off")
    if is_synced(st):
        raise NotReady("The player is in a sync group. Please remove it from the group first")
    if not track.get("url"):
        raise NotReady("The play queue is empty")
    # A test needs two slots for a moment; past the limit LMS would drop tracks from the user's queue.
    if limit and as_int(st.get("playlist_tracks")) + 2 > limit:
        raise NotReady("The play queue needs two free places. Please remove some tracks first")
    duration = as_float(track.get("duration") or st.get("duration"))
    row["track"] = {
        "title": str(track.get("title") or ""),
        "artist": str(track.get("artist") or ""),
        "duration": duration,
        "position": as_float(st.get("time")),
    }
    kind = str(track.get("type") or "").lower()
    path, cue_start, cue_end = local_file(str(track["url"]), lms.music_folders())
    if kind not in LOSSLESS:
        raise NotReady("The format of the current track is not supported")
    if cue_end > cue_start:
        duration = min(duration, cue_end - cue_start) if duration else cue_end - cue_start
    if duration < min(config.CLIP_SECONDS) + 1:
        raise NotReady(TOO_SHORT)
    row["track"]["duration"] = duration
    return {
        "player": pid,
        "model": str(item.get("modelname") or item.get("model") or ""),
        "file": str(path),
        "in_fmt": kind,
        "bits": as_int(track.get("samplesize"), 16),
        "offset": cue_start,
        "cue_end": cue_end,
        "native_dsd": kind in DSD and kind in cap["formats"],
        "max_rate": max_rate,
    }


def plays_native_dsd(preset: dict, job: dict) -> bool:
    """A DSD track without upsampling can reach the player as DSD, which a PCM clip would not represent."""
    return job["native_dsd"] and not output_mode(preset)


def list_players(lms: Lms) -> list[dict]:
    caps = {str(k).lower(): v for k, v in read_json(config.PLAYER_CAPS_FILE).items()}
    profiles = read_json(config.PROFILES_FILE)
    limit = lms.queue_limit()
    return [describe_player(lms, item, caps, profiles, limit) for item in lms.players()]
