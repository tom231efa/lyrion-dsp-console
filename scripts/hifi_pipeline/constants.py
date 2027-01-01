"""Constants, fallback schemas, and POSIX signal lifecycle controller."""

from contextlib import contextmanager, suppress
import os
import select
import signal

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

FALLBACK_EFFECTS = [
    {"id": "wta_upsampler", "engine": "builtin_upsampler", "stage": "upsample", "config": {}},
    {"id": "chord_voicing", "engine": "builtin_voicing", "stage": "voicing", "config": {}},
    {"id": "dsd_plus", "engine": "builtin_dsd_plus", "stage": "dsd", "config": {}},
    {"id": "declip_restore", "engine": "builtin_declip", "stage": "pre", "config": {}},
    {"id": "quartet_eq", "engine": "builtin_quartet_eq", "stage": "core", "config": {}},
    {"id": "mojo2_uhd_dsp", "engine": "builtin_mojo2_eq", "stage": "post_eq", "config": {}},
    {"id": "rme_loudness", "engine": "builtin_rme_loudness", "stage": "core", "config": {}},
    {"id": "linkwitz_transform", "engine": "builtin_linkwitz", "stage": "core", "config": {}},
    {"id": "analog_tape", "engine": "builtin_tape", "stage": "post", "config": {}},
    {"id": "neve_1073", "engine": "builtin_neve_1073", "stage": "post", "config": {}},
    {"id": "pass_h2", "engine": "builtin_pass_h2", "stage": "post", "config": {}},
    {"id": "tube_300b", "engine": "builtin_tube_300b", "stage": "post", "config": {}},
    {"id": "pultec_eqp1a", "engine": "builtin_pultec", "stage": "post", "config": {}},
    {"id": "r2r_dac", "engine": "builtin_r2r_dac", "stage": "post", "config": {}},
    {"id": "turntable_vinyl", "engine": "builtin_turntable_vinyl", "stage": "post", "config": {}},
    {"id": "shellac_78", "engine": "builtin_shellac_78", "stage": "post", "config": {}},
    {"id": "crossfeed", "engine": "builtin_crossfeed", "stage": "post", "config": {}},
    {"id": "brir", "engine": "builtin_brir", "stage": "post", "config": {}},
    {"id": "headphone_target", "engine": "builtin_headphone_target", "stage": "core", "config": {}},
    {"id": "speaker_xtc", "engine": "builtin_xtc", "stage": "core", "config": {}},
    {"id": "stereo_field", "engine": "builtin_stereo_field", "stage": "core", "config": {}},
    {"id": "speaker_phase", "engine": "builtin_speaker_phase", "stage": "core", "config": {}},
    {"id": "loudness_match", "engine": "builtin_loudness_match", "stage": "post", "config": {}},
    {"id": "otl_hd820", "engine": "builtin_otl_hd820", "stage": "post", "config": {}},
    {"id": "deemphasis", "engine": "builtin_deemph", "stage": "core", "config": {}},
    {"id": "phase_invert", "engine": "builtin_phase", "stage": "post", "config": {}},
    {"id": "peq", "engine": "builtin_peq", "stage": "core", "config": {"file": DATA_DIR + "/filters/peq.txt"}},
    {"id": "room_fir", "engine": "builtin_fir", "stage": "core", "config": {"wav": ""}},
    {"id": "camilladsp", "engine": "camilladsp", "stage": "pre", "config": {"config_yml": "/opt/camilladsp/configs/default_config.yml"}},
    {"id": "sox_chain", "engine": "sox", "stage": "pre", "config": {"args": ""}},
]

VALID_UP_MODES = ("pcm192", "pcm384", "pcm768", "dsd256", "dsd512")
VALID_WINDOWS = (
    "wta", "p20", "q20", "kaiser",
    "fluency", "apodizing", "gauss", "gauss150", "gauss180", "nos",
)
VALID_SHAPERS = ("auto", "ns192", "ns768", "tpdf", "none")
VALID_DSD_MODULATORS = ("clans-7", "clans-5")
DECLIP_MAX_RATE = 96000
VALID_VOICINGS = (
    "wta-ref", "wta-hf", "wta-warm", "wta-warm-hf",
    "hugo2-hf", "hugo2-warm-hf", "wta-warm-iir", "hugo2-warm-iir",
    "lab-orange", "lab-red", "mojo1-classic",
)
VALID_DSD_MODES = ("dsd-30k", "dsd-50k")
VALID_CROSSFEED = (
    "off", "low", "mid", "high",
    "meier-gentle", "meier", "meier-strong",
    "bs2b-default", "bs2b-cmoy", "bs2b-jmeier",
    "bs2b-default-flat", "bs2b-cmoy-flat", "bs2b-jmeier-flat",
)
VALID_DEEMPH = ("auto_min", "auto_lin", "minimum", "linear")
VALID_PEQ_MODES = ("linear", "minimum")
VALID_TURNTABLE_MODELS = ("lp12_mc", "sl1200_mm", "garrard_spu", "emt_927")
VALID_R2R_MODELS = ("tda1541a", "pcm63k", "holo_may", "msb_select")
VALID_R2R_MODES = ("nos", "os")
VALID_RME_STYLES = ("rme", "iso226")
VALID_OTL_LOADS = ("hd820", "hd800s", "hd650", "hd600", "hd660s", "t1", "dt880_250", "dt990_250", "dt990_600", "adx5000", "custom")
VALID_SHELLAC_MODELS = ("acoustic_1910", "orthophonic_1926", "radiogram_1938")
VALID_SHELLAC_NEEDLES = ("soft", "medium", "loud")
VALID_BRIR_ROOMS = ("studio_nearfield", "reference_room", "jazz_salon", "concert_hall", "custom")
VALID_BRIR_HEADS = ("ku100", "fabian")
VALID_LOUDNESS_MODES = ("off", "track", "album")
VALID_QUARTET_HF = ("off", "18k", "40k")
VALID_QUARTET_LF = ("off", "15", "10", "3")
PULTEC_KNOB_EPS = 5e-6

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
