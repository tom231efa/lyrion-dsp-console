"""Paths and limits. Every path the add-on writes to lives under its own cache and state directories."""

import os
from pathlib import Path


def _path(env: str, default: str) -> Path:
    return Path(os.environ.get(env) or default)


# The HIFI_DSP_ names are set by install.sh when DSP Console is installed as an LMS plug-in.
DSP_ROOT = _path("HIFI_DSP_DATA", "/opt/hifi-dsp")
PROFILES_FILE = DSP_ROOT / "configs" / "profiles.json"
EFFECTS_FILE = DSP_ROOT / "configs" / "effects.json"
PLAYER_CAPS_FILE = _path("HIFI_ABX_PLAYER_CAPS", "/mnt/hifi-dsp/player_caps.json")
LUFS_DB_FILE = _path("HIFI_DSP_CACHE", "/var/cache/hyper-sinc") / "lufs_cache.sqlite"
# Set, it stands in for the music folders of LMS.
MUSIC_ROOT = os.environ.get("HIFI_ABX_MUSIC") or ""
LMS_PIPELINE = Path("/usr/share/squeezeboxserver/Bin/x86_64-linux/hifi-pipeline")
if os.environ.get("HIFI_DSP_SCRIPTS"):
    LMS_PIPELINE = Path(os.environ["HIFI_DSP_SCRIPTS"]) / "hifi-pipeline.py"


def pipeline_entry() -> Path | None:
    """The pipeline script LMS itself runs, so clips sound exactly like normal playback."""
    for link in (LMS_PIPELINE, DSP_ROOT / "bin" / "hifi-pipeline", DSP_ROOT / "scripts" / "hifi-pipeline.py"):
        entry = link.resolve()
        if entry.is_file() and (entry.parent / "hifi_pipeline" / "runner.py").is_file():
            return entry
    return None


# systemd passes these two; the defaults match the unit file.
CACHE_ROOT = _path("CACHE_DIRECTORY", "/var/cache/hifi-abx")
STATE_ROOT = _path("STATE_DIRECTORY", "/var/lib/hifi-abx")
WORK_DIR = CACHE_ROOT / "work"
PLAY_DIR = CACHE_ROOT / "play"

LMS_HOST = os.environ.get("HIFI_ABX_LMS_HOST") or "127.0.0.1"
LMS_PORT = int(os.environ.get("HIFI_ABX_LMS_PORT") or 9000)
LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = int(os.environ.get("HIFI_ABX_PORT") or 8091)

# Where the console is, and on which port when this page is opened without nginx. A plug-in has it among the pages of LMS.
CONSOLE, CONSOLE_PORT = ("/plugins/HiFiDSPCaps/panel/", LMS_PORT) if os.environ.get("HIFI_DSP_SCRIPTS") else ("/dsp/", 80)

# Under 30 seconds: from there on Last.fm would count a looping clip as a play.
CLIP_SECONDS = (10, 15, 20, 25)
TRIAL_COUNTS = (10, 16, 20)
PREROLL_SEC = 2.0
FADE_SEC = 0.03
# Used only when the two sides have different sample rates, see render_job.
LEAD_SEC = 0.8
SPACER_SEC = 4.0
MIN_LISTEN_SEC = 1.0
MIN_FREE_BYTES = 2 * 1024**3
RENDER_TIMEOUT_SEC = 300.0

# A session nobody touches for this long is closed, and an unused service then exits; its socket wakes it again.
SESSION_IDLE_SEC = float(os.environ.get("HIFI_ABX_SESSION_IDLE") or 600)
SERVICE_IDLE_SEC = float(os.environ.get("HIFI_ABX_SERVICE_IDLE") or 900)
# How long the language and the music folders of LMS are taken as known, so that polling does not ask for them every time.
LMS_KEEP_SEC = 30.0
