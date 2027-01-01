"""What the user has set for a player, and how a track is converted with it."""

from dataclasses import asdict, dataclass, replace
import hashlib
import json
import os

from . import constants
from .config_routing import load_effects_catalog, load_profiles_data, resolve_player_max_rate, resolve_preset_for_client
from .filter_styles import is_style
from .effect_resolver import ResolvedEffects, build_hyper_sinc_cmd, resolve_active_effects
from .route_plan import RoutePlan, compute_route_plan
from .validators import strict_float


@dataclass
class Order:
    """What the plugin asks for, apart from the track itself."""

    client: str
    preset: str
    player: str
    out_fmt: str
    in_bits: int
    in_channels: int
    max_rate: int


@dataclass
class Settings:
    order: Order
    preset_id: str
    effects: dict
    catalog: list[dict]
    headroom_db: float
    headroom_auto: bool
    player_max_rate: int
    known_max_rate: int  # without what the plugin has worked out, which stays the same for the whole conversion

    @classmethod
    def read(cls, order: Order) -> "Settings":
        """As they are now. Raises ValueError when they are not valid."""
        profiles = load_profiles_data()
        preset_id, preset = resolve_preset_for_client(order.client, order.preset, profiles)
        player_max_rate, known_max_rate = (
            resolve_player_max_rate(order.client, order.player, limit, profiles) for limit in (order.max_rate, 0)
        )
        catalog = load_effects_catalog()
        effects = preset.get("effects")
        if not isinstance(effects, dict):
            raise ValueError(f"preset 'effects' must be a JSON object, got {type(effects).__name__}")
        headroom_db = strict_float(preset, "headroom_db", 0.0, -24.0, 0.0, "preset")
        headroom_auto = preset.get("headroom_auto", False)
        if not isinstance(headroom_auto, bool):
            raise ValueError(f"preset.headroom_auto must be a boolean, got {headroom_auto!r}")
        return cls(order, preset_id, effects, catalog, headroom_db, headroom_auto, player_max_rate, known_max_rate)

    def effects_for(self, rate: int, preemph: bool, is_dsd: bool) -> ResolvedEffects:
        order = self.order
        return resolve_active_effects(self.effects, self.catalog, order.client, order.player, is_dsd, rate, preemph)

    def plan(self, fx: ResolvedEffects, rate: int, fmt: str, is_dst: bool, channels: int, in_fmt: str = "") -> RoutePlan:
        return compute_route_plan(
            fx,
            raw_rate=rate,
            detected_fmt=fmt,
            in_fmt=in_fmt,
            out_fmt=self.order.out_fmt,
            in_bits=self.order.in_bits,
            in_channels=self.order.in_channels,
            src_channels=channels,
            player_max_rate=self.player_max_rate,
            headroom_db=self.headroom_db,
            headroom_auto=self.headroom_auto,
            is_dst_compressed=is_dst,
        )

    def route(self, rate: int, fmt: str, preemph: bool, is_dst: bool, channels: int) -> tuple[ResolvedEffects, RoutePlan]:
        """How a track with these properties is converted."""
        fx = self.effects_for(rate, preemph, fmt in ("dsf", "dff"))
        return fx, self.plan(fx, rate, fmt, is_dst, channels)


def files_of(fx: ResolvedEffects) -> list[str]:
    """Filters that the user can replace under the same name."""
    own_room = fx.brir_arg and fx.brir_wav and os.path.join(os.environ.get("HIFI_BRIR_DIR") or constants.BRIR_DIR, fx.brir_wav)
    return [path for path in (own_room, fx.conv_wav, fx.peq_file, fx.up_style) if path]


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while block := f.read(65536):
                digest.update(block)
    except OSError:
        return ""
    return digest.hexdigest()


def version_of(path: str) -> str:
    """Changes when the file is replaced or still grows. A FLAC file knows a digest of its audio, so new tags change
    nothing there; with others the track merely ends by itself."""
    try:
        with open(path, "rb") as f:
            start = f.read(42)
            about = os.fstat(f.fileno())
    except OSError:
        return ""
    return start[8:].hex() if start[:4] == b"fLaC" and any(start[26:]) else f"{about.st_size} {about.st_mtime_ns}"


def _heard(fx: ResolvedEffects, plan: RoutePlan, out_fmt: str) -> list:
    """What the settings come down to. The engine is not told of controls that do nothing as things stand, such as the
    frequency of a crossover that is off, so its options tell what counts. Around it are the other stages."""
    # Compare effective filters without rewriting the command used to render either track.
    if fx.mojo2_eq and fx.mojo2_fit == 1 and fx.mojo2_eq.startswith("0,0,"):
        fx = replace(fx, mojo2_fit=0)
    fx = replace(fx, voicing={"lab-orange": "wta-warm-iir", "lab-red": "hugo2-warm-iir"}.get(fx.voicing, fx.voicing))
    window = "nos" if fx.r2r_arg else fx.up_window  # the converter has its own filter, or none
    if window == "wta" and fx.up_taps > 1048576:
        window = "p20"
    window = "gauss150" if window == "gauss" else window
    fixed = window in ("nos", "fluency", "apodizing", "gauss150", "gauss180") or is_style(window)
    fx = replace(fx, up_window=window, up_taps=26368 if fixed else fx.up_taps, up_beta=fx.up_beta if window == "kaiser" else 22.0)
    if fx.brir_wav:
        fx = replace(fx, brir_arg=(fx.brir_arg or "").rpartition(",")[0])  # a measured room has its own angle
    return [
        build_hyper_sinc_cmd(fx, "", plan.dec_rate, plan.out_rate, plan.ratio, plan.out_bits, out_fmt, plan.effective_headroom_db),
        asdict(plan),
        fx.pre_stages_spec,
        fx.dsd_plus_mode if plan.is_dsd_input else "",
        [fx.up_on, fx.up_mode, fx.dsd_modulator] if out_fmt == "dsf" else [],
        [fx.loudness_dsp_auto_gain, fx.loudness_track_mode] if fx.loudness_enabled else [],
        [fx.loudness_target_lufs, fx.loudness_prevent_clipping] if fx.loudness_enabled and fx.loudness_track_mode != "off" else [],
    ]


def sound_of(settings: Settings, track: str, kind: tuple[int, str, bool, bool, int]) -> str:
    """Digest of what a conversion of this track sounds like: the effects that are heard, the filters and the audio.
    `kind` is what Settings.route() takes."""
    fx, plan = replace(settings, player_max_rate=settings.known_max_rate).route(*kind)
    heard = [_heard(fx, plan, settings.order.out_fmt), version_of(track), *map(file_sha256, files_of(fx))]
    return hashlib.sha256(json.dumps(heard, sort_keys=True).encode()).hexdigest()
