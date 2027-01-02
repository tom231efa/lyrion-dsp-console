"""What plays of a preset, by the rules of effect_rules.json, and the command line of the engine for it."""

from dataclasses import dataclass, field
import math
import os
import shlex

from . import camilla, constants, effect_rules as rules, headphones, modulators, peq_file
from .config_routing import load_player_caps, norm_client_id
from .filter_styles import file_of, is_style
from .room_file import why_no_room, why_not
from .validators import fmt_exact_float

_PROGRAMS = ("sox", "cmd", "camilladsp")  # engines of effects that run programs of the user's own
_BY_FILE = ("room_fir", "camilladsp", "sox_chain")  # nothing but a file or arguments, which ResolvedEffects has fields for
_BY_TRACK = ("dsd_plus", "declip_restore")  # the route plan says whether they play
TOLD_AS_SET = ("wta_upsampler", "brir", "loudness_match")  # the engine hears of their idle settings as well


def brir_dir() -> str:
    return os.environ.get("HIFI_BRIR_DIR") or constants.BRIR_DIR


@dataclass
class ResolvedEffects:
    """What plays for a track."""

    on: dict[str, dict] = field(default_factory=dict)  # the effects that do something, each with its settings as they count
    up_style: str = ""  # the file, when the window is one of the styles that are files
    modulator_file: str = ""  # likewise for DSD output
    peq_file: str = ""
    conv_wav: str = ""
    camilla_yml: str = ""  # instead of it
    curves: dict[str, headphones.Curve] = field(default_factory=dict)  # of the headphone, by what they aim at
    volume: list[str] = field(default_factory=list)  # how the engine follows the volume of the player
    pre_stages_spec: list[tuple[str, list[str]]] = field(default_factory=list)
    for_two: bool = False  # something in the preset needs the music in two channels, whether or not its file is there
    declip_active: bool = False

    def of(self, fid: str, key: str):
        """A setting, or its usual value while the effect is off."""
        return self.on[fid][key] if fid in self.on else rules.EFFECTS[fid]["settings"][key]["default"]

    @property
    def own_room(self) -> str:
        """The WAV of the room for headphones, if that is one of the user's own."""
        return os.path.join(brir_dir(), self.of("brir", "wav_file")) if self.of("brir", "room") == "custom" else ""

    def headphone_bands(self) -> list[headphones.Band]:
        """The sections that correct the headphone. Which curve it is depends on whether the room plays at the rate."""
        p = self.on.get("headphone_target")
        curve = headphones.chosen(self.curves, p["target"], bool(self.own_room)) if p and p["strength"] > 0.0 else None
        return curve.bands if curve else []

    def apply_rate_eligibility(self, dec_rate: int, out_rate: int) -> None:
        """Leave out what has no room at these rates."""
        if p := self.on.get("pultec_eqp1a"):
            used = p["lf_freq"], p["hf_freq"] if p["hf_boost"] else 0, p["hf_atten_freq"] if p["hf_atten"] else 0
            if max(used) >= 0.49 * out_rate:
                del self.on["pultec_eqp1a"]
        if out_rate < 44100:
            self.on.pop("neve_1073", None)
        if p := self.on.get("quartet_eq"):
            if dec_rate <= rules.EFFECTS["quartet_eq"]["settings"]["hf"]["above"].get(p["hf"], 0):
                self.on["quartet_eq"] = p = rules.heard("quartet_eq", {**p, "hf": "off"})
                if rules.idle("quartet_eq", p):
                    del self.on["quartet_eq"]
        if self.camilla_yml:
            self.conv_wav, why = camilla.room_of(self.camilla_yml, dec_rate)
            if why:
                constants.tell(f"the CamillaDSP configuration {self.camilla_yml} {why}, playing without it")

    def needs_auto_headroom(self) -> bool:
        return bool(self.conv_wav or self.pre_stages_spec or self.declip_active
                    or any(rules.EFFECTS[fid].get("headroom", True) for fid in self.on if fid not in _BY_TRACK))

    def has_effective_pcm_fx(self) -> bool:
        return self.needs_auto_headroom() or any(fid not in _BY_TRACK for fid in self.on)


def _volume_of(client_id: str, player_model: str) -> list[str]:
    """Where the engine finds the volume of the player, and what its steps mean."""
    client = norm_client_id(client_id)
    known = next((info for mac, info in load_player_caps().items() if isinstance(info, dict) and norm_client_id(mac) == client), {})
    model = str(known.get("model") or player_model or "").strip().lower()
    curve = known.get("volume_curve") or ("squeezebox2" if model in constants.LEGACY_MODEL_MAX_RATES and model not in ("fab4", "baby") else "squeezeplay")
    name = "".join(ch for ch in client if ch.isalnum() or ch in "_-")
    if not name:
        return []
    raw_caps = os.environ.get("HIFI_PLAYER_CAPS", constants.PLAYER_CAPS_PATH)
    folder = os.path.dirname(os.path.abspath(raw_caps)) if raw_caps else constants.TELEMETRY_DIR
    return ["--volume-file", os.path.join(folder, f"vol_{name}.txt"), "--volume-curve", curve if curve in ("squeezeplay", "squeezebox2") else "squeezeplay"]


def _settings_of(preset_fx: dict, engines: dict[str, str]) -> dict[str, dict]:
    """The settings of the effects that are switched on. Those of the others have to be valid as well."""
    wanted = {}
    for fid, st in preset_fx.items():
        if engines.get(fid) in _PROGRAMS and isinstance(st, dict):
            st = {"enabled": st.get("enabled", False)}  # whatever else there is does no harm
        rules.read(fid, st)
        if st.get("enabled"):
            if fid not in engines:  # one that is off may come from a later version
                raise ValueError(f"unknown effect '{fid}' not in effects catalog")
            wanted[fid] = st
    return wanted


def _use_files(fx: ResolvedEffects, items: list[dict]) -> None:
    """Leave out what has no file that can be used, or play the usual in its place."""
    def told(what: str, path: str, why: str) -> bool:
        if why and path:
            constants.tell(f"the {what} {path} {why}, playing without it")
        return not why

    for item in items:
        given = item.get("config") or {}
        if item["id"] == "peq":
            path = str(given.get("file") or "")
            if told("PEQ file", path, peq_file.why_not(path)):
                fx.peq_file = path
            else:
                del fx.on["peq"]
        elif item["id"] == "room_fir":
            path = str(given.get("wav") or "")
            if told("room-correction file", path, why_not(path) if path else "is not set"):
                fx.conv_wav = path
        elif item["engine"] in ("sox", "cmd"):
            program = given.get("args" if item["engine"] == "sox" else "command") or []
            program = shlex.split(program) if isinstance(program, str) else [str(word) for word in program]
            if program:
                fx.pre_stages_spec.append((item["engine"], program))
    if (room := fx.own_room) and not told("room", room, why_no_room(*os.path.split(room))):
        del fx.on["brir"]
    if is_style(fx.of("wta_upsampler", "window")):
        up = fx.on["wta_upsampler"]
        fx.up_style = file_of(up["window"])
        if not fx.up_style:
            constants.tell(f"no file for the filter {up['window']}, playing with the automatic one")
            up["window"] = "wta"
    if fx.of("wta_upsampler", "mode") in ("dsd256", "dsd512"):
        fx.modulator_file = modulators.file_of(fx.of("wta_upsampler", "dsd_modulator"))


def _use_headphone_files(fx: ResolvedEffects) -> None:
    """Without a file that can be used nothing but the lift of the bass is left of the effect."""
    p = fx.on.get("headphone_target")
    if not p or p["strength"] <= 0.0 or p["target"] == "chamber":
        return
    left_out: list[str] = []
    fx.curves = headphones.curves(p["model"], left_out).get(p["model"], {})
    for line in left_out:
        constants.tell(f"leaving out the headphone curve {line}")
    if not headphones.chosen(fx.curves, p["target"], False):  # the room only makes a difference to which one it is
        constants.tell(f"no curve of the headphone {p['model']} for the target {p['target']}, playing without it")
        p["strength"] = 0.0
        if p["bass_db"] <= 0.0:
            del fx.on["headphone_target"]


def resolve_active_effects(
    preset_fx: dict,
    catalog: list[dict],
    client_id: str,
    player_model: str,
    is_dsd_input: bool,
    raw_rate: int,
    has_preemph_tag: bool,
) -> ResolvedEffects:
    """Raises ValueError for a preset that cannot be played. What does not go together is judged by the settings alone, as the
    plug-in does, whatever files there are."""
    fx = ResolvedEffects()
    items = {item["id"]: item for item in catalog}
    wanted = _settings_of(preset_fx, {fid: item["engine"] for fid, item in items.items()})
    judged, stages = dict(wanted), []
    for fid, item in items.items():
        if fid in wanted and item["engine"] == "camilladsp":
            fx.camilla_yml = str((item.get("config") or {}).get("config_yml") or "")
            judged["camilladsp"] = {"enabled": True}  # under whatever name
            fx.for_two |= bool(fx.camilla_yml.strip())  # there may be several
        elif fid in wanted and item["engine"] in ("sox", "cmd"):
            stages.append(fid)
    for rule, used in rules.conflicts(judged, stages, "play"):
        sides = " cannot be combined with ".join(", ".join(side) for side in used)
        if "without" not in rule:
            raise ValueError(sides + (f" while {rule['if']}" if "if" in rule else ""))
        if fx.camilla_yml:
            constants.tell("CamillaDSP does not go together with a room correction or a binaural room, playing without it")
            fx.camilla_yml = ""

    if "peq" in wanted and "mode" not in wanted["peq"]:
        # A preset from before version 14 means what the catalogue says, until the console has rewritten the file.
        usual = items["peq"].get("options") or {}
        if usual.get("default") in rules.EFFECTS["peq"]["settings"]["mode"]["one_of"]:
            wanted["peq"] = {**wanted["peq"], "mode": usual["default"]}
    if "rme_loudness" in wanted and not client_id:
        wanted["rme_loudness"] = {**wanted["rme_loudness"], "source": "manual"}  # there is no volume to follow
    for fid in rules.EFFECTS:
        if fid in wanted and fid not in _BY_FILE:
            p = rules.read(fid, wanted[fid])
            if not rules.idle(fid, p):
                fx.on[fid] = p if fid in TOLD_AS_SET else rules.heard(fid, p)
                fx.for_two |= rules.EFFECTS[fid].get("stereo", False)
    _use_files(fx, [item for fid, item in items.items() if fid in wanted])
    fx.for_two |= bool(fx.pre_stages_spec)
    _use_headphone_files(fx)

    if fx.on.get("rme_loudness", {}).get("source") == "auto":
        fx.volume = _volume_of(client_id, player_model)
    if p := fx.on.get("brir"):
        p["angle_deg"] = math.floor(p["angle_deg"] * 100 + 0.5) / 100  # as the engine does
    if p := fx.on.get("turntable_vinyl"):
        if p["defects"] <= 1e-9 and p["wow"] <= 1e-9:  # the engine need not hear of them, see is_worn_record()
            del p["defects"], p["wow"]
    if p := fx.on.get("deemphasis"):
        if p["mode"].startswith("auto") and (is_dsd_input or raw_rate not in (44100, 48000) or not has_preemph_tag):
            del fx.on["deemphasis"]
        else:
            p["mode"] = {"auto_min": "minimum", "auto_lin": "linear"}.get(p["mode"], p["mode"])
    if fx.of("headphone_target", "target") == "chamber":  # the engine applies it next to the output impedance
        p = fx.on["headphone_target"]
        chamber = round(100.0 * p["strength"], 9)
        if chamber > 1e-9 or "otl_hd820" in fx.on:
            fx.on["otl_hd820"] = {"r_out": 0.0, "load": "hd820", **fx.on.get("otl_hd820", {}), "chamber": chamber}
        p["strength"] = 0.0
        if p["bass_db"] <= 0.0:
            del fx.on["headphone_target"]
    return fx


def _text(*values, by: str = ",") -> str:
    """Numbers to their last bit, or a limit would not survive the command line."""
    return by.join(repr(v) if isinstance(v, float) else str(v) for v in values)


def _effect_options(fx: ResolvedEffects) -> list[str]:
    """What the engine is told of the effects. Joins between tracks compare it, so the same sound has to give the same text."""
    out: list[str] = []
    on = fx.on
    for fid, effect in rules.EFFECTS.items():
        if "option" in effect and fid in on:
            out += [effect["option"], _text(*on[fid].values())]
    if p := on.get("mojo2_uhd_dsp"):
        out += ["--mojo2-eq", _text(p["g20"], p["g125"], p["g3k"], p["g20k"]), "--mojo2-fit", str(p["fit"])]
    if p := on.get("quartet_eq"):
        out += ["--quartet-eq", ",".join(f"{x:.1f}" for x in p["gains"])] if any(p["gains"]) else []
        out += ["--quartet-hf", p["hf"]] if p["hf"] != "off" else []
        out += ["--quartet-strict"] if p["strict"] else []
        out += ["--quartet-lf", p["lf"]] if p["lf"] != "off" else []
    if p := on.get("deemphasis"):
        out += ["--deemph", p["mode"]]
    if p := on.get("linkwitz_transform"):
        out += ["--linkwitz", f"{p['f0']:.3f},{p['q0']:.4f},{p['fp']:.3f},{p['qp']:.4f}"]
    if p := on.get("rme_loudness"):
        curve = "iso226" if p["style"] == "iso226" else f"{p['bass_db']:.2f},{p['treble_db']:.2f}"
        out += ["--rme-loudness", f"{curve},{p['ref_db']:.2f},{p['manual_vol_db']:.2f}"]
    if p := on.get("otl_hd820"):
        load = [] if p["load"] == "hd820" else [p["load"]]
        if p["load"] == "custom":
            load = [_text("custom", p["load_ohms"], p["peak_ohms"], p["peak_hz"], by=":")]
        out += ["--otl-hd820", _text(p["r_out"], p.get("chamber", 0.0), *load)]
    if p := on.get("brir"):
        out += ["--brir", _text(p["room"], p["mix"], p["ambience"], p["angle_deg"]), "--brir-dir", brir_dir()]
        out += ["--brir-wav", p["wav_file"]] if p["room"] == "custom" else ["--brir-head", p["head"]]
    if p := on.get("speaker_phase"):
        crossovers = [_text(p[f"xo{i}_hz"], p[f"xo{i}_order"], by=":") for i in (1, 2) if p[f"xo{i}_order"]]
        out += ["--xo-phase", ",".join(crossovers)] if crossovers else []
        out += ["--box-phase", _text(p["box"], p["box_hz"], p["box_q"])] if p["box"] != "none" else []
    if p := on.get("headphone_target"):
        out += ["--headphone", _text(p["strength"], p["bass_db"], *(_text(*band, by=":") for band in fx.headphone_bands()))]
    return out


def build_hyper_sinc_cmd(
    fx: ResolvedEffects,
    preset_id: str,
    dec_rate: int,
    out_rate: int,
    ratio: int,
    out_bits: int,
    out_fmt: str,
    headroom_db: float,
    *,
    loudness_cli: str | None = None,
    route_id: str = "",
    stream_id: str = "",
    client_mac12: str = "",
    telemetry_path: str = "",
    in_f32: bool = False,
    force_proof: bool = False,
    in_layout: tuple[str, ...] = (),
    in_peak: float = 1.0,
    pair: str = "",
) -> list[str]:
    taps = fx.of("wta_upsampler", "taps")
    for rate, most in ((352800, 2097152), (176400, 4194304), (88200, 8388608)):
        if dec_rate >= rate:
            taps = min(taps, most)
    if ratio > 1:
        taps = min(taps, 1048576 * ratio)

    safe_id = "".join(c if c.isalnum() or c in "_-" else "_" for c in preset_id) or "default"
    tel_path = telemetry_path or os.path.join(constants.TELEMETRY_DIR, f"telemetry_{safe_id}.json")
    shapes = "wta_upsampler" in fx.on and out_fmt not in ("pcm", "mp3")
    hs_cmd = [
        constants.HYPER_SINC,
        "--in-rate", str(dec_rate),
        "--ratio", str(ratio),
        "--taps", str(taps),
        "--window", fx.of("wta_upsampler", "window"),
        "--voicing", fx.of("chord_voicing", "voicing") if "chord_voicing" in fx.on else "wta-ref",
        "--shaper", fx.of("wta_upsampler", "shaper") if shapes else "tpdf",
        "--peq-mode", fx.of("peq", "mode") if "peq" in fx.on else "linear",
        "--crossfeed", fx.of("crossfeed", "level") if "crossfeed" in fx.on else "off",
        "--beta", _text(fx.of("wta_upsampler", "beta")),
        "--headroom", str(headroom_db),
        "--out-bits", str(out_bits),
        "--cache-dir", constants.CACHE_DIR,
        "--telemetry", tel_path,
    ]
    for option, value in (("--style-file", fx.up_style), ("--peq", fx.peq_file), ("--conv", fx.conv_wav)):
        if value:
            hs_cmd.extend([option, value])
    hs_cmd.extend(_effect_options(fx))
    hs_cmd.extend(fx.volume)
    for option, value in (("--loudness-match", loudness_cli), ("--route-id", route_id), ("--stream-id", stream_id), ("--preset-id", safe_id), ("--client-mac", client_mac12), ("--in-layout", ",".join(in_layout)),
                          ("--in-peak", fmt_exact_float(in_peak) if in_peak != 1.0 else ""), ("--pair", pair if fx.conv_wav or fx.peq_file else "")):
        if value:
            hs_cmd.extend([option, value])
    for option, given in (("--phase-invert", "phase_invert" in fx.on), ("--in-f32", in_f32), ("--force-proof", force_proof), ("--wav-header", out_fmt == "wav")):
        if given:
            hs_cmd.append(option)
    return hs_cmd
