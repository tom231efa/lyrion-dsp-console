"""Constants, fallback schemas, and POSIX signal lifecycle controller."""

from contextlib import contextmanager, suppress
import os
import select
import signal

from .effect_rules import ENGINES

PIPELINE_ENTRY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hifi-pipeline.py"))

# The plug-in sets these when it runs from its own package; the defaults are those of an installation in /opt.
BIN_DIR = os.environ.get("HIFI_DSP_BIN") or "/opt/hifi-dsp/bin"
DATA_DIR = os.environ.get("HIFI_DSP_DATA") or "/opt/hifi-dsp"
CACHE_DIR = os.environ.get("HIFI_DSP_CACHE") or "/var/cache/hyper-sinc"
TELEMETRY_DIR = os.environ.get("HIFI_DSP_RUN") or "/mnt/hifi-dsp"
CONFIG_PATH = DATA_DIR + "/configs/profiles.json"
EFFECTS_PATH = DATA_DIR + "/configs/effects.json"
BRIR_DIR = DATA_DIR + "/filters/brir"
HYPER_SINC = BIN_DIR + "/hyper-sinc"
DSD_PLUS = BIN_DIR + "/dsd-plus"
SOX_DSD = os.environ.get("HIFI_DSP_SOX") or "/usr/local/bin/sox-dsd"
SOX_DSD_MAX_RATE = 24576000  # above DSD512 it is hardly faster than the music with one or two processors, or slower, and dsd-plus has to go first
CAMILLADSP = "/usr/local/bin/camilladsp"
PLAYER_CAPS_PATH = TELEMETRY_DIR + "/player_caps.json"
LUFS_DB_PATH = CACHE_DIR + "/lufs_cache.sqlite"
LUFS_SCAN_STATUS = TELEMETRY_DIR + "/lufs_scan_status.json"

PREEMPH_KEYS = {"PRE_EMPHASIS", "PREEMPHASIS", "DEEMPHASIS", "DE_EMPHASIS", "EMPHASIS"}
PREEMPH_VALS = {"1", "true", "yes", "on", "50/15", "50/15us", "cd"}

LEGACY_MODEL_MAX_RATES = {
    "slimp3": 48000,
    "squeezebox": 48000,
    "squeezebox2": 48000,
    "boom": 48000,
    "receiver": 48000,
    "softsqueeze": 48000,
    "squeezeslave": 48000,
    "fab4": 96000,
    "baby": 96000,
    "transporter": 96000,
}

MANAGED_SIGNALS = {signal.SIGTERM, signal.SIGINT}
if hasattr(signal, "SIGHUP"):
    MANAGED_SIGNALS.add(signal.SIGHUP)

_FILES = {
    "peq": {"file": DATA_DIR + "/filters/peq.txt"},
    "room_fir": {"wav": ""},
    "camilladsp": {"config_yml": "/opt/camilladsp/configs/default_config.yml"},
}
FALLBACK_EFFECTS = [{"id": fid, "engine": engine, "config": _FILES.get(fid, {})} for fid, engine in ENGINES.items()]
DECLIP_MAX_RATE = 96000

FALLBACK_PRESETS = {
    "pcm_192k": {
        "name": "192k · 4M taps",
        "headroom_db": -4.5,
        "effects": {
            "wta_upsampler": {"enabled": True, "mode": "pcm192", "taps": 4194304, "window": "wta", "shaper": "auto"},
            "dsd_plus": {"enabled": True, "mode": "dsd-30k"},
            "chord_voicing": {"enabled": False, "voicing": "wta-warm-iir"},
        },
    },
    "pcm_768k": {
        "name": "768k · 16M taps",
        "headroom_db": -4.5,
        "effects": {
            "wta_upsampler": {"enabled": True, "mode": "pcm768", "taps": 16777216, "window": "wta", "shaper": "auto"},
            "dsd_plus": {"enabled": True, "mode": "dsd-30k"},
            "chord_voicing": {"enabled": False, "voicing": "wta-warm-iir"},
        },
    },
}


class PipelineInterrupted(BaseException):
    """Raised once from POSIX signal handler ONLY when explicitly inside an interruptible wait."""
    def __init__(self, signum: int) -> None:
        super().__init__(f"interrupted by signal {signum}")
        self.signum = signum


class SignalController:
    """
    One-shot interrupt controller:
    - By default `allow_interrupt` is False, so signals ONLY set `interrupted_sig` and NEVER
      raise during resource allocation, registration, exception unwinding, or finally cleanup!
    - Inside `interruptible()`, a signal raises PipelineInterrupted AT MOST ONCE and atomically
      disarms `allow_interrupt = False` before raising.
    """
    def __init__(self) -> None:
        self.output_closed = False
        self.interrupted_sig = 0
        self.allow_interrupt = False

    def handle_sig(self, signum, frame) -> None:
        self.interrupted_sig = signum
        if self.allow_interrupt:
            self.allow_interrupt = False
            raise PipelineInterrupted(signum)

    def install(self) -> None:
        for sig in MANAGED_SIGNALS:
            signal.signal(sig, self.handle_sig)

    def check(self) -> None:
        if self.interrupted_sig:
            raise PipelineInterrupted(self.interrupted_sig)

    @contextmanager
    def interruptible(self):
        if self.interrupted_sig:
            raise PipelineInterrupted(self.interrupted_sig)
        self.allow_interrupt = True
        try:
            if self.interrupted_sig:
                self.allow_interrupt = False
                raise PipelineInterrupted(self.interrupted_sig)
            yield
        finally:
            self.allow_interrupt = False


@contextmanager
def defer_signals():
    """Block SIGTERM/SIGINT/SIGHUP across atomic Popen + registration steps."""
    has_mask = hasattr(signal, "pthread_sigmask")
    if has_mask:
        prev = signal.pthread_sigmask(signal.SIG_BLOCK, MANAGED_SIGNALS)
    try:
        yield
    finally:
        if has_mask:
            signal.pthread_sigmask(signal.SIG_SETMASK, prev)


def _unblock_child_signals() -> None:
    """Restore default unblocked signal mask inside forked child right before exec()."""
    if hasattr(signal, "pthread_sigmask"):
        signal.pthread_sigmask(signal.SIG_UNBLOCK, MANAGED_SIGNALS)


def drop_unread_log() -> None:
    """Where nobody reads the log any more, the programs that the pipeline runs, for they write to it as well, would wait for ever, as
    for a full pipe, or end with the track, as for one that is closed at the other end."""
    with suppress(OSError, ValueError):
        log = select.poll()
        log.register(2, select.POLLOUT)
        if [(2, select.POLLOUT)] != log.poll(0):
            with open(os.devnull, "wb") as nowhere:
                os.dup2(nowhere.fileno(), 2)


_told: set[str] = set()


def tell(text: str) -> None:
    """A line for the log, once. One that cannot be written is left out: on a full disk or a closed terminal Python would end the
    track over it, and where nobody reads any more, as from a full pipe, it would wait for ever."""
    if text in _told:
        return
    _told.add(text)
    try:
        if select.select((), (2,), (), 0)[1]:  # then there is room for a page
            os.write(2, f"hifi-pipeline: {text}".encode("utf-8", "backslashreplace")[:4095] + b"\n")
    except OSError:
        pass
