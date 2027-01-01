"""Constants, runtime path defaults, valid schema sets, and built-in effects catalog."""

import asyncio
import os
from pathlib import Path
import re

# The plug-in sets these when it runs from its own package; the defaults are those of an installation in /opt.
BIN_DIR = Path(os.environ.get("HIFI_DSP_BIN") or "/opt/hifi-dsp/bin")
DATA_DIR = Path(os.environ.get("HIFI_DSP_DATA") or "/opt/hifi-dsp")
CACHE_DIR = Path(os.environ.get("HIFI_DSP_CACHE") or "/var/cache/hyper-sinc")
RUN_DIR = Path(os.environ.get("HIFI_DSP_RUN") or "/mnt/hifi-dsp")
CONFIG_DIR = DATA_DIR / "configs"
FILTERS_DIR = DATA_DIR / "filters"
BRIR_DIR = FILTERS_DIR / "brir"
PROFILES_FILE = CONFIG_DIR / "profiles.json"
EFFECTS_FILE = CONFIG_DIR / "effects.json"
LMS_RESTART_MARKER = CONFIG_DIR / ".lms_restart_pending"
PLAYER_CAPS_FILE = RUN_DIR / "player_caps.json"
LMS_STATE_FILE = RUN_DIR / "server.json"  # written by the LMS plug-in: language, address and music folders
LUFS_DB_FILE = CACHE_DIR / "lufs_cache.sqlite"
LUFS_SCAN_STATUS_FILE = RUN_DIR / "lufs_scan_status.json"
LUFS_SCAN_LOCK_FILE = RUN_DIR / "lufs_scanner.lock"
MUSIC_ROOT = Path("/music")
HYPER_SINC_BIN = BIN_DIR / "hyper-sinc"
SCRIPTS_DIR = Path(os.environ.get("HIFI_DSP_SCRIPTS") or "/opt/hifi-dsp/scripts")
# In the plug-in's own package LMS does not read this file; the plug-in applies it.
LMS_CUSTOM_CONVERT = Path(os.environ.get("HIFI_DSP_RULES") or "/etc/squeezeboxserver/custom-convert.conf")
MANAGED = "HIFI_DSP_RULES" in os.environ  # started by the plug-in, which also applies the rules
LMS_URL = "http://127.0.0.1:9000/jsonrpc.js"

PRESET_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
MAC_RE = re.compile(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
SAFE_BRIR_WAV_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,123}\.[Ww][Aa][Vv]\Z")
VALID_UP_MODES = {"pcm192", "pcm384", "pcm768", "dsd256", "dsd512"}
VALID_WINDOWS = {
    "wta", "p20", "q20", "kaiser",
    "fluency", "apodizing", "gauss", "gauss150", "gauss180", "nos",
}
VALID_SHAPERS = {"auto", "ns192", "ns768", "tpdf", "none"}
VALID_DSD_MODULATORS = {"clans-7", "clans-5"}
SUPPORTED_PROFILE_VERSIONS = (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15)
CURRENT_PROFILE_VERSION = 15
VALID_VOICINGS = {
    "wta-ref", "wta-hf", "wta-warm", "wta-warm-hf",
    "hugo2-hf", "hugo2-warm-hf", "wta-warm-iir", "hugo2-warm-iir",
    "lab-orange", "lab-red", "mojo1-classic",
}
VALID_DSD_MODES = {"dsd-30k", "dsd-50k"}
VALID_CROSSFEED = {
    "off", "low", "mid", "high",
    "meier-gentle", "meier", "meier-strong",
    "bs2b-default", "bs2b-cmoy", "bs2b-jmeier",
    "bs2b-default-flat", "bs2b-cmoy-flat", "bs2b-jmeier-flat",
}
VALID_DEEMPH = {"auto_min", "auto_lin", "minimum", "linear"}
VALID_PEQ_MODES = {"linear", "minimum"}
VALID_RME_SOURCES = {"auto", "manual"}
VALID_RME_STYLES = {"rme", "iso226"}
VALID_TAPE_SPEEDS = {0, 15, 30}
VALID_H2_POLARITIES = {"pos", "neg"}
VALID_PULTEC_LF_FREQS = {20, 30, 60, 100}
VALID_PULTEC_HF_FREQS = {3000, 4000, 5000, 8000, 10000, 12000, 16000}
VALID_PULTEC_HF_ATTEN_FREQS = {5000, 10000, 20000}
VALID_TURNTABLE_MODELS = {"lp12_mc", "sl1200_mm", "garrard_spu", "emt_927"}
VALID_R2R_MODELS = {"tda1541a", "pcm63k", "holo_may", "msb_select"}
VALID_R2R_MODES = {"nos", "os"}
VALID_OTL_LOADS = {"hd820", "hd800s", "hd650", "hd600", "hd660s", "t1", "dt880_250", "dt990_250", "dt990_600", "adx5000", "custom"}
VALID_SHELLAC_MODELS = {"acoustic_1910", "orthophonic_1926", "radiogram_1938"}
VALID_SHELLAC_NEEDLES = {"soft", "medium", "loud"}
VALID_BRIR_ROOMS = {"studio_nearfield", "reference_room", "jazz_salon", "concert_hall", "custom"}
VALID_BRIR_HEADS = {"ku100", "fabian"}
VALID_LOUDNESS_MODES = {"off", "track", "album"}
VALID_QUARTET_HF = {"off", "18k", "40k"}
VALID_QUARTET_LF = {"off", "15", "10", "3"}
NON_CHORD_WINDOWS = {"fluency", "apodizing", "nos"}

LMS_RESTART_PENDING = False
SAVE_LOCK = asyncio.Lock()


DEFAULT_EFFECTS_CATALOG = {
    "version": 22,
    "effects": [
        {
            "id": "wta_upsampler",
            "name": "Long-tap upsampling",
            "vendor": "Up to 768 kHz / DSD512",
            "official_desc": "Upsamples to the chosen rate or the player's limit.",
            "engine": "builtin_upsampler",
            "stage": "upsample",
            "config": {}
        },
        {
            "id": "chord_voicing",
            "name": "WTA filter voicing",
            "vendor": "DAVE / Hugo 2 / TT 2 / Mojo",
            "official_desc": "Shapes treble with Chord filter voicings, from flat reference to warm roll-off.",
            "engine": "builtin_voicing",
            "stage": "voicing",
            "config": {}
        },
        {
            "id": "dsd_plus",
            "name": "DSD+ native demodulation",
            "vendor": "DSD64–512",
            "official_desc": "30 kHz filters more ultrasonic noise; 50 kHz retains more high-frequency detail.",
            "engine": "builtin_dsd_plus",
            "stage": "dsd",
            "config": {},
            "options": {
                "key": "mode",
                "label": "Demod. bandwidth",
                "default": "dsd-30k",
                "choices": [
                    {"value": "dsd-30k", "label": "30 kHz standard bandwidth (recommended)"},
                    {"value": "dsd-50k", "label": "50 kHz wide bandwidth"}
                ]
            }
        },
        {
            "id": "declip_restore",
            "name": "Clipping repair",
            "vendor": "Stereo PCM · up to 96 kHz",
            "official_desc": "Restores clipped peaks in loud recordings to recover dynamic range.",
            "engine": "builtin_declip",
            "stage": "pre",
            "config": {}
        },
        {
            "id": "tube_300b",
            "name": "WE 300B single-ended triode",
            "vendor": "Single-ended class A tube",
            "official_desc": "Adds warm, full midrange and relaxed bass; higher full-scale power deepens tube character.",
            "engine": "builtin_tube_300b",
            "stage": "post",
            "config": {}
        },
        {
            "id": "pass_h2",
            "name": "Pass pure class A H2",
            "vendor": "Nelson Pass · First Watt",
            "official_desc": "Adds warm harmonic density (0–5%), with relaxed depth or forward vocal voicing.",
            "engine": "builtin_pass_h2",
            "stage": "post",
            "config": {}
        },
        {
            "id": "pultec_eqp1a",
            "name": "Pultec EQP-1A equalizer",
            "vendor": "Pulse Techniques",
            "official_desc": "Boosts and cuts bass together for tight fullness, with smooth treble boost.",
            "engine": "builtin_pultec",
            "stage": "post",
            "config": {}
        },
        {
            "id": "neve_1073",
            "name": "Neve 1073 transformer",
            "vendor": "British console tone",
            "official_desc": "Adds weighty, focused bass and dense midrange; higher drive deepens coloration.",
            "engine": "builtin_neve_1073",
            "stage": "post",
            "config": {}
        },
        {
            "id": "otl_hd820",
            "name": "OTL tube headphone amp",
            "vendor": "0–120 Ω",
            "official_desc": "Softens headphone bass; choose a measured model or enter a custom impedance.",
            "engine": "builtin_otl_hd820",
            "stage": "post",
            "config": {}
        },
        {
            "id": "rme_loudness",
            "name": "Dynamic equal-loudness",
            "vendor": "RME ADI-2 / ISO 226",
            "official_desc": "Keeps the sound full at low volume and tapers smoothly off over 20 dB.",
            "engine": "builtin_rme_loudness",
            "stage": "core",
            "config": {}
        },
        {
            "id": "linkwitz_transform",
            "name": "Linkwitz sealed-box bass",
            "vendor": "10–500 Hz",
            "official_desc": "Extends low-frequency cutoff for a sealed speaker or sealed subwoofer.",
            "engine": "builtin_linkwitz",
            "stage": "core",
            "config": {}
        },
        {
            "id": "analog_tape",
            "name": "Reel-to-reel tape",
            "vendor": "15 / 30 ips",
            "official_desc": "Adds tape low-end contour, smooth high-level saturation, and subtle tape noise.",
            "engine": "builtin_tape",
            "stage": "post",
            "config": {}
        },
        {
            "id": "r2r_dac",
            "name": "Discrete R-2R DAC",
            "vendor": "TDA1541A / PCM63 / Holo May / MSB",
            "official_desc": "Delivers dense, smooth 16–24-bit R-2R tone with NOS or built-in OS mode.",
            "engine": "builtin_r2r_dac",
            "stage": "post",
            "config": {}
        },
        {
            "id": "turntable_vinyl",
            "name": "Classic vinyl turntable",
            "vendor": "LP12 / SL-1200G / Garrard / EMT",
            "official_desc": "Adds classic vinyl weight and ambience, with selectable groove radius and wear.",
            "engine": "builtin_turntable_vinyl",
            "stage": "post",
            "config": {}
        },
        {
            "id": "shellac_78",
            "name": "Shellac gramophone",
            "vendor": "78 rpm · 1910 / 1926 / 1938",
            "official_desc": "Produces vintage mono sound with narrow bandwidth, optional noise, crackle, and drift.",
            "engine": "builtin_shellac_78",
            "stage": "post",
            "config": {}
        },
        {
            "id": "quartet_eq",
            "name": "Quartet 10-band EQ",
            "vendor": "20 Hz–16 kHz · ±18 dB",
            "official_desc": "Provides ten-band tonal shaping plus ultrasonic and subsonic filters.",
            "engine": "builtin_quartet_eq",
            "stage": "core",
            "config": {}
        },
        {
            "id": "mojo2_uhd_dsp",
            "name": "Mojo 2 4-band EQ",
            "vendor": "20 / 125 Hz · 3 / 20 kHz · ±9 dB",
            "official_desc": "Provides quick four-band tone control for adjusting warmth and balance.",
            "engine": "builtin_mojo2_eq",
            "stage": "post_eq",
            "config": {}
        },
        {
            "id": "crossfeed",
            "name": "Headphone crossfeed",
            "vendor": "X-PHD / Meier / BS2B",
            "official_desc": "Reduces excessive left-right separation on headphones for easier listening.",
            "engine": "builtin_crossfeed",
            "stage": "post",
            "config": {},
            "options": {
                "key": "level",
                "label": "Style and level",
                "default": "low",
                "choices": [
                    {"value": "off", "label": "Off (bypass)"},
                    {"value": "low", "label": "Chord X-PHD · Low (650 Hz / 9.5 dB)"},
                    {"value": "mid", "label": "Chord X-PHD · Mid (700 Hz / 6.0 dB)"},
                    {"value": "high", "label": "Chord X-PHD · High (700 Hz / 4.5 dB)"},
                    {"value": "meier-gentle", "label": "Meier Corda · gentle (0.5×)"},
                    {"value": "meier", "label": "Meier Corda · standard (646 Hz)"},
                    {"value": "meier-strong", "label": "Meier Corda · strong (1.25×)"},
                    {"value": "bs2b-default", "label": "BS2B · Default (700 Hz / 4.5 dB)"},
                    {"value": "bs2b-cmoy", "label": "BS2B · Chu Moy (700 Hz / 6.0 dB)"},
                    {"value": "bs2b-jmeier", "label": "BS2B · Jan Meier (650 Hz / 9.5 dB)"},
                    {"value": "bs2b-default-flat", "label": "BS2B · Default (flat center)"},
                    {"value": "bs2b-cmoy-flat", "label": "BS2B · Chu Moy (flat center)"},
                    {"value": "bs2b-jmeier-flat", "label": "BS2B · Jan Meier (flat center)"}
                ]
            }
        },
        {
            "id": "brir",
            "name": "Binaural room (BRIR)",
            "vendor": "4 rooms · WAV / SOFA import",
            "official_desc": "Reproduces front stereo speakers and listening-room acoustics on headphones.",
            "engine": "builtin_brir",
            "stage": "post",
            "config": {}
        },
        {
            "id": "headphone_target",
            "name": "Headphone target curve",
            "vendor": "Harman / diffuse field",
            "official_desc": "Corrects frequency response for the selected headphone to a balanced target.",
            "engine": "builtin_headphone_target",
            "stage": "core",
            "config": {}
        },
        {
            "id": "speaker_xtc",
            "name": "Crosstalk cancellation",
            "vendor": "Near-field speakers · 10–70°",
            "official_desc": "Extends the soundstage beyond the speakers and sharpens centered imaging.",
            "engine": "builtin_xtc",
            "stage": "core",
            "config": {}
        },
        {
            "id": "stereo_field",
            "name": "Stereo soundstage",
            "vendor": "Bass widening · center correction",
            "official_desc": "Widens low-frequency space and subtly refines centered vocals (±30° layout).",
            "engine": "builtin_stereo_field",
            "stage": "core",
            "config": {}
        },
        {
            "id": "speaker_phase",
            "name": "Speaker phase linearization",
            "vendor": "LR2 / LR4 / LR8 · sealed / ported",
            "official_desc": "Aligns speaker band timing for cleaner bass transients without altering tone.",
            "engine": "builtin_speaker_phase",
            "stage": "core",
            "config": {}
        },
        {
            "id": "loudness_match",
            "name": "Auto loudness matching",
            "vendor": "EBU R128",
            "official_desc": "Balances volume across effects, tracks, or albums (-23 to -14 LUFS) without clipping.",
            "engine": "builtin_loudness_match",
            "stage": "post",
            "config": {}
        },
        {
            "id": "deemphasis",
            "name": "Redbook de-emphasis",
            "vendor": "50/15 µs",
            "official_desc": "Restores normal treble balance on early pre-emphasized CD recordings.",
            "engine": "builtin_deemph",
            "stage": "core",
            "config": {},
            "options": {
                "key": "mode",
                "label": "Operating mode",
                "default": "auto_min",
                "choices": [
                    {"value": "auto_min", "label": "Auto · minimum phase"},
                    {"value": "auto_lin", "label": "Auto · linear phase"},
                    {"value": "minimum", "label": "Forced · minimum phase"},
                    {"value": "linear", "label": "Forced · linear phase"}
                ]
            }
        },
        {
            "id": "phase_invert",
            "name": "Absolute phase inversion",
            "vendor": "0° / 180°",
            "official_desc": "Inverts both channels together for recordings mastered with reversed polarity.",
            "engine": "builtin_phase",
            "stage": "post",
            "config": {}
        },
        {
            "id": "peq",
            "name": "Parametric EQ (PEQ)",
            "vendor": "REW / Equalizer APO",
            "official_desc": "Corrects headphone or room response peaks and dips from a filter file (L/R or stereo).",
            "engine": "builtin_peq",
            "stage": "core",
            "config": {
                "file": str(FILTERS_DIR / "peq.txt")
            },
            "options": {
                "key": "mode",
                "label": "Phase mode",
                "default": "minimum",
                "choices": [
                    {"value": "linear", "label": "Linear phase"},
                    {"value": "minimum", "label": "Minimum phase"}
                ]
            }
        },
        {
            "id": "room_fir",
            "name": "Room correction",
            "vendor": "REW / Acourate / rePhase",
            "official_desc": "Applies a WAV room correction filter for cleaner bass and more stable imaging.",
            "engine": "builtin_fir",
            "stage": "core",
            "config": {
                "wav": ""
            }
        },
        {
            "id": "camilladsp",
            "name": "CamillaDSP extension",
            "vendor": "External engine",
            "official_desc": "Runs a custom CamillaDSP configuration in stereo, for example with your own filters.",
            "engine": "camilladsp",
            "stage": "pre",
            "config": {
                "config_yml": "/opt/camilladsp/configs/default_config.yml"
            }
        },
        {
            "id": "sox_chain",
            "name": "SoX extension chain",
            "vendor": "External effect",
            "official_desc": "Adds resampling or other audio processing using custom SoX arguments.",
            "engine": "sox",
            "stage": "pre",
            "config": {
                "args": ""
            }
        }
    ]
}



BUILTIN_EFFECT_ENGINES = {
    item["id"]: item["engine"]
    for item in DEFAULT_EFFECTS_CATALOG["effects"]
}
VALID_EFFECT_ENGINES = set(BUILTIN_EFFECT_ENGINES.values()) | {"cmd"}


LMS_BUILTIN_COMPETING_RULES = [
    ("flc", "flc", "*"),
    ("flc", "pcm", "*"),
    ("flc", "aif", "*"),
    ("flc", "mp3", "*"),
    ("flc", "flc", "transcode"),
    ("wav", "wav", "*"),
    ("wav", "pcm", "*"),
    ("wav", "flc", "*"),
    ("wav", "mp3", "*"),
    ("aif", "aif", "*"),
    ("aif", "pcm", "*"),
    ("aif", "flc", "*"),
    ("aif", "mp3", "*"),
    ("alc", "alc", "*"),
    ("alc", "pcm", "*"),
    ("alc", "flc", "*"),
    ("alc", "mp3", "*"),
    ("alcx", "pcm", "*"),
    ("alcx", "flc", "*"),
    ("alcx", "mp3", "*"),
    ("wvp", "pcm", "*"),
    ("wvp", "flc", "*"),
    ("wvp", "mp3", "*"),
]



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
