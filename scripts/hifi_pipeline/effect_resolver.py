"""Effect parameter resolution, cross-effect mutex checks, and hyper-sinc CLI construction."""

from dataclasses import dataclass, field
import math
import os
import shlex

from . import camilla, constants
from .config_routing import load_player_caps, norm_client_id
from .filter_styles import file_of, is_style
from .field_effects import FIELD_EFFECTS, check_field_conflicts, field_cli, is_field_noop, read_field_params, take_chamber
from .room_file import why_not
from .validators import (
    fmt_exact_float,
    strict_bool,
    strict_enum,
    strict_float,
    strict_int_choice,
    strict_int_range,
    upsampler_window,
    validate_builtin_params,
)


def _quantize_quartet_gain(x: float) -> float:
    """Half-away-from-zero 0.5 dB quantization matching C++ std::round(v * 2.0) * 0.5."""
    fx = float(x)
    ax = abs(fx) * 2.0
    fl = math.floor(ax)
    q = (fl + 1.0 if (ax - fl) >= 0.5 else fl) * 0.5
    if q == 0.0:
        return 0.0
    return -q if fx < 0.0 else q


@dataclass
class ResolvedEffects:
    up_on: bool = False
    up_mode: str = "bypass"
    up_taps: int = 4194304
    up_window: str = "wta"
    up_style: str = ""  # the file, when the window is one of the styles that are files
    up_shaper: str = "auto"
    up_beta: float = 22.0
    dsd_modulator: str = "clans-7"
    declip_enabled: bool = False
    declip_active: bool = False
    voicing: str = "wta-ref"
    dsd_plus_on: bool = False
    dsd_plus_mode: str = "dsd-30k"
    peq_file: str = ""
    peq_mode: str = "linear"
    conv_wav: str = ""
    camilla_yml: str = ""  # instead of it
    xfeed_lvl: str = "off"
    mojo2_eq: str | None = None
    mojo2_fit: int = 2
    quartet_eq: str | None = None
    quartet_strict: bool = False
    quartet_hf: str = "off"
    quartet_lf: str = "off"
    deemph_arg: str = "off"
    phase_invert: bool = False
    linkwitz_arg: tuple[float, float, float, float] | None = None
    rme_arg: str | None = None
    rme_vol_file: str = ""
    rme_vol_curve: str = "squeezeplay"
    tape_arg: str | None = None
    tube_300b_arg: str | None = None
    pass_h2_arg: str | None = None
    pultec_arg: tuple[int, float, float, int, float, float, int, float] | None = None
    neve_1073_arg: str | None = None
    otl_hd820_arg: str | None = None  # output impedance, chamber correction of the headphone target, headphone if not the HD 820
    hd820_chamber_pct: float = 0.0
    r2r_arg: str | None = None
    r2r_mode: str = "nos"
    turntable_arg: str | None = None
    shellac_arg: str | None = None
    brir_arg: str | None = None
    brir_wav: str = ""
    brir_head: str = "ku100"
    field_fx: dict[str, dict] = field(default_factory=dict)
    loudness_enabled: bool = False
    loudness_dsp_auto_gain: bool = False
    loudness_track_mode: str = "off"
    loudness_target_lufs: float = -18.0
    loudness_prevent_clipping: bool = True
    pre_stages_spec: list[tuple[str, object]] = field(default_factory=list)

    def apply_rate_eligibility(self, dec_rate_cand: int, out_rate_cand: int) -> None:
        if self.linkwitz_arg:
            f0, _q0, fp, _qp = self.linkwitz_arg
            if not (f0 < 0.45 * dec_rate_cand and fp < 0.45 * dec_rate_cand):
                self.linkwitz_arg = None
        if self.pultec_arg:
            lf_f, _lf_b, _lf_a, hf_f, hf_b, _hf_bw, hf_af, hf_a = self.pultec_arg
            eps = constants.PULTEC_KNOB_EPS
            if not (
                lf_f < 0.49 * out_rate_cand
                and (hf_b <= eps or hf_f < 0.49 * out_rate_cand)
                and (hf_a <= eps or hf_af < 0.49 * out_rate_cand)
            ):
                self.pultec_arg = None
        if self.neve_1073_arg and out_rate_cand < 44100:
            self.neve_1073_arg = None
        if self.quartet_hf == "40k" and dec_rate_cand <= 80000:
            self.quartet_hf = "off"
        elif self.quartet_hf == "18k" and dec_rate_cand <= 36000:
            self.quartet_hf = "off"
        if not self.quartet_eq and self.quartet_hf == "off":
            self.quartet_strict = False
        if self.camilla_yml:
            self.conv_wav, why = camilla.room_of(self.camilla_yml, dec_rate_cand)
            if why:
                constants.tell(f"the CamillaDSP configuration {self.camilla_yml} {why}, playing without it")

    def needs_auto_headroom(self) -> bool:
        return any([
            self.up_on,
            self.voicing != "wta-ref",
            bool(self.peq_file),
            bool(self.conv_wav),
            self.xfeed_lvl != "off",
            bool(self.mojo2_eq),
            bool(self.quartet_eq),
            self.quartet_hf != "off",
            self.quartet_lf != "off",
            bool(self.linkwitz_arg),
            bool(self.rme_arg),
            bool(self.tape_arg),
            bool(self.tube_300b_arg),
            bool(self.pass_h2_arg),
            bool(self.pultec_arg),
            bool(self.neve_1073_arg),
            bool(self.otl_hd820_arg),
            bool(self.r2r_arg),
            bool(self.turntable_arg),
            bool(self.shellac_arg),
            bool(self.brir_arg),
            bool(self.field_fx),
            self.declip_active,
            bool(self.pre_stages_spec),
        ])

    def has_effective_pcm_fx(self) -> bool:
        return self.needs_auto_headroom() or any([
            self.loudness_enabled,
            self.deemph_arg != "off",
            self.phase_invert,
        ])


def resolve_active_effects(
    preset_fx: dict,
    catalog: list[dict],
    client_id: str,
    player_model: str,
    is_dsd_input: bool,
    raw_rate: int,
    has_preemph_tag: bool,
) -> ResolvedEffects:
    res = ResolvedEffects()
    active_fx: list[tuple[dict, dict]] = []
    room_fir_enabled = False
    ext_pre_enabled = False
    otl_r_out, otl_load = 0.0, ""
    camilla_yml = ""

    catalog_ids = {item.get("id", "") for item in catalog if isinstance(item, dict) and item.get("id")}
    for fx_id, raw_st in preset_fx.items():
        if fx_id not in catalog_ids:
            raise ValueError(f"unknown effect '{fx_id}' not in effects catalog")
        if not isinstance(raw_st, dict):
            raise ValueError(f"effect '{fx_id}' config must be a JSON object")
        if "enabled" in raw_st and not isinstance(raw_st["enabled"], bool):
            raise ValueError(f"effect '{fx_id}'.enabled must be a boolean, got {raw_st['enabled']!r}")

    for item in catalog:
        fid = item.get("id", "")
        eng = item.get("engine", "")
        if fid in preset_fx:
            st = preset_fx[fid]
            if eng in FIELD_EFFECTS:
                field_params = read_field_params(eng, st)
                if st.get("enabled") is True and not is_field_noop(eng, field_params):
                    res.field_fx[eng] = field_params
            else:
                validate_builtin_params(eng, st, item)
        else:
            st = {}
        if st.get("enabled") is not True:
            continue
        if eng == "builtin_upsampler":
            res.up_on = True
            res.up_mode = strict_enum(st, "mode", "pcm192", constants.VALID_UP_MODES, "wta_upsampler")
            res.up_taps = strict_int_range(st, "taps", 4194304, 26368, 33554432, "wta_upsampler")
            res.up_window = upsampler_window(st)
            res.up_style = file_of(res.up_window)
            if is_style(res.up_window) and not res.up_style:
                constants.tell(f"no file for the filter {res.up_window}, playing with the automatic one")
                res.up_window = "wta"
            res.up_shaper = strict_enum(st, "shaper", "auto", constants.VALID_SHAPERS, "wta_upsampler")
            res.up_beta = strict_float(st, "beta", 22.0, 0.0, 40.0, "wta_upsampler")
            res.dsd_modulator = strict_enum(st, "dsd_modulator", "clans-7", constants.VALID_DSD_MODULATORS, "wta_upsampler")
        elif eng == "builtin_voicing":
            res.voicing = strict_enum(st, "voicing", "wta-warm-iir", constants.VALID_VOICINGS, "chord_voicing")
        elif eng == "builtin_dsd_plus":
            res.dsd_plus_on = True
            res.dsd_plus_mode = strict_enum(st, "mode", "dsd-30k", constants.VALID_DSD_MODES, "dsd_plus")
        elif eng == "builtin_declip":
            res.declip_enabled = True
        elif eng in ("sox", "cmd"):
            ext_pre_enabled = True
        active_fx.append((item, st))

    for item, st in active_fx:
        eng = item.get("engine", "")
        cfg = item.get("config") or {}
        if eng == "builtin_peq":
            cand = str(cfg.get("file", "") or "")
            pm_def = str((item.get("options") or {}).get("default", "minimum") or "minimum")
            pm = strict_enum(st, "mode", pm_def, constants.VALID_PEQ_MODES, "peq")
            if os.path.isfile(cand) and os.access(cand, os.R_OK):
                res.peq_file = cand
                res.peq_mode = pm
            elif cand:
                constants.tell(f"the PEQ file {cand} cannot be read, playing without it")
        elif eng == "builtin_fir":
            room_fir_enabled = True
            cand = str(cfg.get("wav", "") or "")
            why = why_not(cand) if cand else "is not set"
            if not why:
                res.conv_wav = cand
            elif cand:
                constants.tell(f"the room-correction file {cand} {why}, playing without it")
        elif eng == "builtin_crossfeed":
            cf_def = str((item.get("options") or {}).get("default", "low") or "low")
            res.xfeed_lvl = strict_enum(st, "level", cf_def, constants.VALID_CROSSFEED, "crossfeed")
        elif eng == "builtin_mojo2_eq":
            g20 = strict_int_range(st, "g20", 0, -9, 9, "mojo2_uhd_dsp")
            g125 = strict_int_range(st, "g125", 0, -9, 9, "mojo2_uhd_dsp")
            g3k = strict_int_range(st, "g3k", 0, -9, 9, "mojo2_uhd_dsp")
            g20k = strict_int_range(st, "g20k", 0, -9, 9, "mojo2_uhd_dsp")
            fit_val = strict_int_choice(st, "fit", 2, (0, 1, 2), "mojo2_uhd_dsp")
            if g20 or g125 or g3k or g20k:
                res.mojo2_eq = f"{g20},{g125},{g3k},{g20k}"
                res.mojo2_fit = fit_val
        elif eng == "builtin_quartet_eq":
            q_strict = strict_bool(st, "strict", False, "quartet_eq")
            q_hf = strict_enum(st, "hf", "off", constants.VALID_QUARTET_HF, "quartet_eq")
            q_lf = strict_enum(st, "lf", "off", constants.VALID_QUARTET_LF, "quartet_eq")
            if "gains" in st:
                raw_g = st["gains"]
                if not isinstance(raw_g, list) or len(raw_g) != 10:
                    raise ValueError(f"quartet_eq.gains must be an array of 10 numbers, got {raw_g!r}")
                gains: list[float] = []
                for idx, gv in enumerate(raw_g):
                    if isinstance(gv, bool) or not isinstance(gv, (int, float)):
                        raise ValueError(f"quartet_eq.gains[{idx}] must be a finite number, got {gv!r}")
                    try:
                        fx_g = float(gv)
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise ValueError(f"quartet_eq.gains[{idx}] overflow/invalid: {gv!r}") from exc
                    if not math.isfinite(fx_g) or fx_g < -18.0 or fx_g > 18.0:
                        raise ValueError(f"quartet_eq.gains[{idx}] out of range [-18, 18]: {gv!r}")
                    gains.append(_quantize_quartet_gain(fx_g))
            else:
                gains = [0.0] * 10
            if any(abs(x) > 1e-9 for x in gains):
                res.quartet_eq = ",".join(f"{x:.1f}" for x in gains)
            if res.quartet_eq or q_hf != "off":
                res.quartet_strict = q_strict
            res.quartet_hf = q_hf
            res.quartet_lf = q_lf
        elif eng == "builtin_rme_loudness":
            iso226 = strict_enum(st, "style", "rme", constants.VALID_RME_STYLES, "rme_loudness") == "iso226"
            bass_db = strict_float(st, "bass_db", 7.0, 0.0, 10.0, "rme_loudness")
            treble_db = strict_float(st, "treble_db", 7.0, 0.0, 10.0, "rme_loudness")
            ref_db = strict_float(st, "ref_db", -30.0, -90.0, -20.0, "rme_loudness")
            manual_vol_db = strict_float(st, "manual_vol_db", -25.0, -120.0, 0.0, "rme_loudness")
            src_mode = strict_enum(st, "source", "auto", ("auto", "manual"), "rme_loudness")
            is_live_auto = (src_mode == "auto" and bool(client_id))
            fixed_zero_weight = (not is_live_auto) and (manual_vol_db >= ref_db + 20.0 - 1e-9)
            if (iso226 or bass_db > 1e-9 or treble_db > 1e-9) and not fixed_zero_weight:
                curve = "iso226" if iso226 else f"{bass_db:.2f},{treble_db:.2f}"
                res.rme_arg = f"{curve},{ref_db:.2f},{manual_vol_db:.2f}"
                if is_live_auto:
                    target_norm = norm_client_id(client_id)
                    caps = load_player_caps()
                    cinfo: dict = {}
                    for mac, info in caps.items():
                        if isinstance(info, dict) and norm_client_id(mac) == target_norm:
                            cinfo = info
                            break
                    mdl = str(cinfo.get("model") or player_model or "").strip().lower()
                    res.rme_vol_curve = str(
                        cinfo.get("volume_curve")
                        or (
                            "squeezebox2"
                            if mdl in constants.LEGACY_MODEL_MAX_RATES and mdl not in ("fab4", "baby")
                            else "squeezeplay"
                        )
                    )
                    if res.rme_vol_curve not in ("squeezeplay", "squeezebox2"):
                        res.rme_vol_curve = "squeezeplay"
                    cid_dash = "".join(ch for ch in target_norm if ch.isalnum() or ch in "_-")
                    if cid_dash:
                        raw_caps = os.environ.get("HIFI_PLAYER_CAPS", constants.PLAYER_CAPS_PATH)
                        vol_dir = os.path.dirname(os.path.abspath(raw_caps)) if raw_caps else constants.TELEMETRY_DIR
                        res.rme_vol_file = os.path.join(vol_dir, f"vol_{cid_dash}.txt")
        elif eng == "builtin_linkwitz":
            f0 = strict_float(st, "f0", 80.0, 10.0, 500.0, "linkwitz_transform")
            q0 = strict_float(st, "q0", 0.707, 0.2, 5.0, "linkwitz_transform")
            fp = strict_float(st, "fp", 40.0, 10.0, 500.0, "linkwitz_transform")
            qp = strict_float(st, "qp", 0.707, 0.2, 5.0, "linkwitz_transform")
            if abs(f0 - fp) > 1e-6 or abs(q0 - qp) > 1e-6:
                res.linkwitz_arg = (f0, q0, fp, qp)
        elif eng == "builtin_tape":
            drive = strict_float(st, "drive", 0.5, 0.0, 1.0, "analog_tape")
            sat = strict_float(st, "sat", 0.8, 0.0, 1.0, "analog_tape")
            width = strict_float(st, "width", 0.17, 0.0, 0.96, "analog_tape")
            mix = strict_float(st, "mix", 0.25, 0.0, 1.0, "analog_tape")
            asym = strict_float(st, "asym", 0.03, -0.15, 0.15, "analog_tape")
            speed = strict_int_choice(st, "speed", 15, (0, 15, 30), "analog_tape")
            if mix > 1e-9:
                res.tape_arg = (
                    f"{fmt_exact_float(drive)},{fmt_exact_float(sat)},{fmt_exact_float(width)},"
                    f"{fmt_exact_float(mix)},{fmt_exact_float(asym)},{speed}"
                )
        elif eng == "builtin_tube_300b":
            drive = strict_float(st, "drive", 0.35, 0.0, 1.0, "tube_300b")
            mix = strict_float(st, "mix", 0.50, 0.0, 1.0, "tube_300b")
            if mix > 1e-9:
                res.tube_300b_arg = f"{fmt_exact_float(drive)},{fmt_exact_float(mix)}"
        elif eng == "builtin_pass_h2":
            lvl = strict_float(st, "level_pct", 0.5, 0.0, 5.0, "pass_h2")
            pol = strict_enum(st, "polarity", "neg", ("pos", "neg"), "pass_h2")
            if lvl > 1e-9:
                res.pass_h2_arg = f"{fmt_exact_float(lvl)},{pol}"
        elif eng == "builtin_pultec":
            lf_f = strict_int_choice(st, "lf_freq", 60, (20, 30, 60, 100), "pultec_eqp1a")
            lf_b = strict_float(st, "lf_boost", 0.0, 0.0, 10.0, "pultec_eqp1a")
            lf_a = strict_float(st, "lf_atten", 0.0, 0.0, 10.0, "pultec_eqp1a")
            hf_f = strict_int_choice(st, "hf_freq", 10000, (3000, 4000, 5000, 8000, 10000, 12000, 16000), "pultec_eqp1a")
            hf_b = strict_float(st, "hf_boost", 0.0, 0.0, 10.0, "pultec_eqp1a")
            hf_bw = strict_float(st, "hf_bw", 5.0, 0.0, 10.0, "pultec_eqp1a")
            hf_af = strict_int_choice(st, "hf_atten_freq", 10000, (5000, 10000, 20000), "pultec_eqp1a")
            hf_a = strict_float(st, "hf_atten", 0.0, 0.0, 10.0, "pultec_eqp1a")
            eps = constants.PULTEC_KNOB_EPS
            # Whatever cannot be heard gets one value, so that turning it does not count as another sound. The bass
            # frequency always can: the capacitor of the bass cut stays in the circuit with both of its knobs at zero.
            lf_b, lf_a, hf_b, hf_a = (x if x > eps else 0.0 for x in (lf_b, lf_a, hf_b, hf_a))
            if hf_b <= eps:
                hf_f, hf_bw = 10000, 5.0
            if hf_a <= eps:
                hf_af = 10000
            if lf_b > eps or lf_a > eps or hf_b > eps or hf_a > eps:
                res.pultec_arg = (lf_f, lf_b, lf_a, hf_f, hf_b, hf_bw, hf_af, hf_a)
        elif eng == "builtin_neve_1073":
            drive = strict_float(st, "drive", 0.45, 0.0, 1.0, "neve_1073")
            mix = strict_float(st, "mix", 0.65, 0.0, 1.0, "neve_1073")
            if mix > 1e-9:
                res.neve_1073_arg = f"{fmt_exact_float(drive)},{fmt_exact_float(mix)}"
        elif eng == "builtin_otl_hd820":
            r_out = strict_float(st, "r_out", 43.0, 0.0, 120.0, "otl_hd820")
            if r_out > 1e-9:
                otl_r_out = r_out
                load = strict_enum(st, "load", "hd820", constants.VALID_OTL_LOADS, "otl_hd820")
                if load == "custom":
                    ohms = strict_float(st, "load_ohms", 300.0, 16.0, 1000.0, "otl_hd820")
                    peak = strict_float(st, "peak_ohms", 480.0, 16.0, 2000.0, "otl_hd820")
                    peak_hz = strict_float(st, "peak_hz", 100.0, 20.0, 300.0, "otl_hd820")
                    # Without a peak its frequency means nothing. No headphone comes near ten times its rated impedance, and
                    # such a resonance would go on for many seconds.
                    peak = min(max(peak, ohms), 10.0 * ohms)
                    peak_hz = peak_hz if peak > ohms else 100.0
                    otl_load = f",custom:{fmt_exact_float(ohms)}:{fmt_exact_float(peak)}:{fmt_exact_float(peak_hz)}"
                elif load != "hd820":
                    otl_load = f",{load}"
        elif eng == "builtin_r2r_dac":
            r_mdl = strict_enum(st, "model", "tda1541a", constants.VALID_R2R_MODELS, "r2r_dac")
            r_mode = strict_enum(st, "mode", "nos", constants.VALID_R2R_MODES, "r2r_dac")
            r_mix = strict_float(st, "mix", 1.0, 0.0, 1.0, "r2r_dac")
            r_tol = strict_float(st, "tolerance", 0.5, 0.0, 1.0, "r2r_dac")
            r_out = strict_float(st, "output_stage", 0.5, 0.0, 1.0, "r2r_dac")
            if r_mix != 0.0:
                res.r2r_mode = r_mode
                res.r2r_arg = ",".join((r_mdl, r_mode, *(fmt_exact_float(x) for x in (r_mix, r_tol, r_out))))
        elif eng == "builtin_turntable_vinyl":
            tt_model = strict_enum(st, "model", "lp12_mc", constants.VALID_TURNTABLE_MODELS, "turntable_vinyl")
            tt_mix = strict_float(st, "mix", 0.70, 0.0, 1.0, "turntable_vinyl")
            tt_groove = strict_float(st, "groove", 0.35, 0.0, 1.0, "turntable_vinyl")
            tt_ct = strict_float(st, "crosstalk", 0.75, 0.0, 1.0, "turntable_vinyl")
            tt_sub = strict_int_choice(st, "subsonic", 0, (0, 1), "turntable_vinyl")
            tt_def = strict_float(st, "defects", 0.0, 0.0, 1.0, "turntable_vinyl")
            tt_wow = strict_float(st, "wow", 0.0, 0.0, 1.0, "turntable_vinyl")
            if tt_mix > 1e-9 or tt_ct > 1e-9 or tt_sub == 1 or tt_def > 1e-9 or tt_wow > 1e-9:
                if tt_def > 1e-9 or tt_wow > 1e-9:
                    res.turntable_arg = (
                        f"{tt_model},{fmt_exact_float(tt_mix)},{fmt_exact_float(tt_groove)},"
                        f"{fmt_exact_float(tt_ct)},{tt_sub},{fmt_exact_float(tt_def)},{fmt_exact_float(tt_wow)}"
                    )
                else:
                    res.turntable_arg = (
                        f"{tt_model},{fmt_exact_float(tt_mix)},{fmt_exact_float(tt_groove)},"
                        f"{fmt_exact_float(tt_ct)},{tt_sub}"
                    )
        elif eng == "builtin_shellac_78":
            res.shellac_arg = ",".join((
                strict_enum(st, "model", "orthophonic_1926", constants.VALID_SHELLAC_MODELS, "shellac_78"),
                strict_enum(st, "needle", "medium", constants.VALID_SHELLAC_NEEDLES, "shellac_78"),
                fmt_exact_float(strict_float(st, "level_db", 0.0, -6.0, 6.0, "shellac_78")),
                *(fmt_exact_float(strict_float(st, key, 1.0, 0.0, 2.0, "shellac_78")) for key in ("noise", "crackle", "wow")),
            ))
        elif eng == "builtin_deemph":
            dm = strict_enum(st, "mode", "auto_min", constants.VALID_DEEMPH, "deemphasis")
            if dm == "minimum":
                res.deemph_arg = "minimum"
            elif dm == "linear":
                res.deemph_arg = "linear"
            elif dm == "auto_min" and not is_dsd_input and raw_rate in (44100, 48000) and has_preemph_tag:
                res.deemph_arg = "minimum"
            elif dm == "auto_lin" and not is_dsd_input and raw_rate in (44100, 48000) and has_preemph_tag:
                res.deemph_arg = "linear"
        elif eng == "builtin_phase":
            res.phase_invert = True
        elif eng == "builtin_brir":
            b_room = strict_enum(st, "room", "reference_room", constants.VALID_BRIR_ROOMS, "brir")
            b_wav = str(st.get("wav_file", "") or "")
            b_mix = strict_float(st, "mix", 1.0, 0.0, 1.0, "brir")
            b_amb = strict_float(st, "ambience", 1.0, 0.0, 1.0, "brir")
            b_ang = math.floor(strict_float(st, "angle_deg", 30.0, 15.0, 45.0, "brir") * 100 + 0.5) / 100  # as the engine does
            if b_mix > 0.0:
                if b_room == "custom" and not b_wav:
                    raise ValueError("brir custom room requires non-empty wav_file when mix > 0")
                res.brir_arg = (
                    f"{b_room},{fmt_exact_float(b_mix)},{fmt_exact_float(b_amb)},{fmt_exact_float(b_ang)}"
                )
                res.brir_wav = b_wav if b_room == "custom" else ""
                res.brir_head = strict_enum(st, "head", "ku100", constants.VALID_BRIR_HEADS, "brir")
        elif eng == "builtin_loudness_match":
            l_dsp = strict_bool(st, "dsp_auto_gain", True, "loudness_match")
            l_mode = strict_enum(st, "track_mode", "off", constants.VALID_LOUDNESS_MODES, "loudness_match")
            l_tgt = strict_float(st, "target_lufs", -18.0, -23.0, -14.0, "loudness_match")
            l_clip = strict_bool(st, "prevent_clipping", True, "loudness_match")
            if l_dsp or l_mode != "off":
                res.loudness_enabled = True
                res.loudness_dsp_auto_gain = l_dsp
                res.loudness_track_mode = l_mode
                res.loudness_target_lufs = l_tgt
                res.loudness_prevent_clipping = l_clip
        elif eng == "camilladsp":
            camilla_yml = str(cfg.get("config_yml", "") or "")
        elif eng == "sox":
            raw_args = str(cfg.get("args") or "").strip()
            if raw_args:
                tokens = shlex.split(raw_args)
                if tokens:
                    res.pre_stages_spec.append(("sox", tokens))
        elif eng == "cmd":
            cmd_tmpl = cfg.get("command") or []
            if isinstance(cmd_tmpl, str):
                cmd_tmpl = shlex.split(cmd_tmpl)
            if cmd_tmpl:
                res.pre_stages_spec.append(("cmd", [str(tok) for tok in cmd_tmpl]))

    if res.r2r_arg:
        if res.turntable_arg or res.tape_arg or res.shellac_arg:
            raise ValueError("r2r_dac cannot be combined with turntable_vinyl, analog_tape or shellac_78")
        if res.voicing != "wta-ref":
            raise ValueError("r2r_dac cannot be combined with non-reference chord_voicing")
        if res.r2r_mode == "os" and res.up_on and res.up_window == "nos":
            raise ValueError("r2r_dac os mode conflicts with wta_upsampler window=nos")
        if res.r2r_mode == "nos" and res.mojo2_eq:
            raise ValueError("r2r_dac nos mode conflicts with active mojo2_uhd_dsp")

    if camilla_yml and (res.brir_arg or room_fir_enabled):
        constants.tell("CamillaDSP does not go together with a room correction or a binaural room, playing without it")
    else:
        res.camilla_yml = camilla_yml

    if res.brir_arg:
        if res.xfeed_lvl != "off":
            raise ValueError("brir cannot be combined with active crossfeed")
        if res.conv_wav or room_fir_enabled or res.linkwitz_arg:
            raise ValueError("brir cannot be combined with speaker room_fir or linkwitz_transform")

    if res.field_fx:
        check_field_conflicts(
            res.field_fx,
            headphone_fx=bool(res.brir_arg or otl_r_out or res.xfeed_lvl != "off"),
            speaker_fx=bool(res.conv_wav or room_fir_enabled or res.linkwitz_arg),
        )
    res.hd820_chamber_pct = take_chamber(res.field_fx)
    if otl_r_out or res.hd820_chamber_pct > 1e-9:
        res.otl_hd820_arg = f"{fmt_exact_float(otl_r_out)},{fmt_exact_float(res.hd820_chamber_pct)}{otl_load}"

    if res.declip_enabled and ext_pre_enabled:
        raise ValueError("declip_restore cannot be combined with external S32 pre-stages (sox/cmd)")

    return res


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
) -> list[str]:
    eff_taps = fx.up_taps
    if dec_rate >= 352800:
        eff_taps = min(eff_taps, 2097152)
    elif dec_rate >= 176400:
        eff_taps = min(eff_taps, 4194304)
    elif dec_rate >= 88200:
        eff_taps = min(eff_taps, 8388608)
    if ratio > 1:
        eff_taps = min(eff_taps, 1048576 * ratio)

    safe_id = "".join(c if c.isalnum() or c in "_-" else "_" for c in preset_id) or "default"
    tel_path = telemetry_path or os.path.join(constants.TELEMETRY_DIR, f"telemetry_{safe_id}.json")
    hs_cmd = [
        constants.HYPER_SINC,
        "--in-rate", str(dec_rate),
        "--ratio", str(ratio),
        "--taps", str(eff_taps),
        "--window", fx.up_window,
        "--voicing", fx.voicing,
        "--shaper", fx.up_shaper if (fx.up_on and out_fmt not in ("pcm", "mp3")) else "tpdf",
        "--peq-mode", str(fx.peq_mode),
        "--crossfeed", str(fx.xfeed_lvl),
        "--beta", str(fx.up_beta),
        "--headroom", str(headroom_db),
        "--out-bits", str(out_bits),
        "--cache-dir", constants.CACHE_DIR,
        "--telemetry", tel_path,
    ]
    if fx.up_style:
        hs_cmd.extend(["--style-file", fx.up_style])
    if fx.peq_file:
        hs_cmd.extend(["--peq", fx.peq_file])
    if fx.conv_wav:
        hs_cmd.extend(["--conv", fx.conv_wav])
    if fx.mojo2_eq:
        hs_cmd.extend(["--mojo2-eq", fx.mojo2_eq, "--mojo2-fit", str(fx.mojo2_fit)])
    if fx.quartet_eq:
        hs_cmd.extend(["--quartet-eq", fx.quartet_eq])
    if fx.quartet_hf != "off":
        hs_cmd.extend(["--quartet-hf", fx.quartet_hf])
    if (fx.quartet_eq or fx.quartet_hf != "off") and fx.quartet_strict:
        hs_cmd.append("--quartet-strict")
    if fx.quartet_lf != "off":
        hs_cmd.extend(["--quartet-lf", fx.quartet_lf])
    if fx.deemph_arg != "off":
        hs_cmd.extend(["--deemph", fx.deemph_arg])
    if fx.linkwitz_arg:
        f0, q0, fp, qp = fx.linkwitz_arg
        if f0 < 0.45 * dec_rate and fp < 0.45 * dec_rate:
            hs_cmd.extend(["--linkwitz", f"{f0:.3f},{q0:.4f},{fp:.3f},{qp:.4f}"])
    if fx.rme_arg:
        hs_cmd.extend(["--rme-loudness", fx.rme_arg])
        if fx.rme_vol_file:
            hs_cmd.extend(["--volume-file", fx.rme_vol_file, "--volume-curve", fx.rme_vol_curve])
    if fx.tape_arg:
        hs_cmd.extend(["--tape", fx.tape_arg])
    if fx.tube_300b_arg:
        hs_cmd.extend(["--tube-300b", fx.tube_300b_arg])
    if fx.pass_h2_arg:
        hs_cmd.extend(["--pass-h2", fx.pass_h2_arg])
    if fx.pultec_arg:
        lf_f, lf_b, lf_a, hf_f, hf_b, hf_bw, hf_af, hf_a = fx.pultec_arg
        eps = constants.PULTEC_KNOB_EPS
        if (
            lf_f < 0.49 * out_rate
            and (hf_b <= eps or hf_f < 0.49 * out_rate)
            and (hf_a <= eps or hf_af < 0.49 * out_rate)
        ):
            hs_cmd.extend([
                "--pultec",
                f"{lf_f},{fmt_exact_float(lf_b)},{fmt_exact_float(lf_a)},{hf_f},"
                f"{fmt_exact_float(hf_b)},{fmt_exact_float(hf_bw)},{hf_af},{fmt_exact_float(hf_a)}",
            ])
    if fx.neve_1073_arg and out_rate >= 44100:
        hs_cmd.extend(["--neve-1073", fx.neve_1073_arg])
    if fx.otl_hd820_arg:
        hs_cmd.extend(["--otl-hd820", fx.otl_hd820_arg])
    if fx.r2r_arg:
        hs_cmd.extend(["--r2r-dac", fx.r2r_arg])
    if fx.turntable_arg:
        hs_cmd.extend(["--turntable", fx.turntable_arg])
    if fx.shellac_arg:
        hs_cmd.extend(["--shellac", fx.shellac_arg])
    if fx.brir_arg:
        brir_dir = os.environ.get("HIFI_BRIR_DIR") or constants.BRIR_DIR
        hs_cmd.extend(["--brir", fx.brir_arg, "--brir-dir", brir_dir])
        if fx.brir_wav:
            hs_cmd.extend(["--brir-wav", fx.brir_wav])
        else:
            hs_cmd.extend(["--brir-head", fx.brir_head])
    hs_cmd.extend(field_cli(fx.field_fx, measured_room=bool(fx.brir_arg and fx.brir_wav)))
    if loudness_cli:
        hs_cmd.extend(["--loudness-match", loudness_cli])
    if route_id:
        hs_cmd.extend(["--route-id", route_id])
    if stream_id:
        hs_cmd.extend(["--stream-id", stream_id])
    if safe_id:
        hs_cmd.extend(["--preset-id", safe_id])
    if client_mac12:
        hs_cmd.extend(["--client-mac", client_mac12])
    if fx.phase_invert:
        hs_cmd.append("--phase-invert")
    if in_f32:
        hs_cmd.append("--in-f32")
    if force_proof:
        hs_cmd.append("--force-proof")
    if out_fmt == "wav":
        hs_cmd.append("--wav-header")
    return hs_cmd
