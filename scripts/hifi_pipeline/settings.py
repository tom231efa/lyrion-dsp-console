"""What the user has set for a player, and how a track is converted with it."""

from dataclasses import asdict, dataclass, replace
import hashlib
import json
import os

from . import effect_rules as rules, surround
from .config_routing import load_effects_catalog, load_profiles_data, resolve_player_channels, resolve_player_max_rate, resolve_preset_for_client
from .effect_resolver import TOLD_AS_SET, ResolvedEffects, build_hyper_sinc_cmd, resolve_active_effects
from .route_plan import RoutePlan, compute_route_plan


@dataclass
class Order:
    """What the plugin asks for, apart from the track itself."""

    client: str
    preset: str
    player: str
    out_fmt: str
    in_bits: int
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
    only_mix: bool = False  # whether the preset wants all music in two channels
    levels: tuple[float, ...] = surround.STANDARD
    player_channels: int = 2  # as many as are to go out at most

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
        own = {key: rules.value(d, preset.get(key, d["default"]), f"preset.{key}") for key, d in rules.RULES["preset"].items()}
        return cls(
            order, preset_id, effects, catalog, own["headroom_db"], own["headroom_auto"], player_max_rate, known_max_rate,
            own["channels"] == "stereo", surround.levels_of(own), surround.most_of(own, resolve_player_channels(order.client)),
        )

    def effects_for(self, rate: int, preemph: bool, is_dsd: bool) -> ResolvedEffects:
        order = self.order
        return resolve_active_effects(self.effects, self.catalog, order.client, order.player, is_dsd, rate, preemph)

    def plan(self, fx: ResolvedEffects, rate: int, fmt: str, is_dst: bool, channels: int, path: str = "", in_fmt: str = "") -> RoutePlan:
        return compute_route_plan(
            fx,
            raw_rate=rate,
            detected_fmt=fmt,
            in_fmt=in_fmt,
            out_fmt=self.order.out_fmt,
            in_bits=self.order.in_bits,
            src_channels=channels,
            player_max_rate=self.player_max_rate,
            headroom_db=self.headroom_db,
            headroom_auto=self.headroom_auto,
            is_dst_compressed=is_dst,
            file_path=path,
            only_mix=self.only_mix,
            levels=self.levels,
        )

    def route(self, rate: int, fmt: str, preemph: bool, is_dst: bool, channels: int, path: str = "") -> tuple[ResolvedEffects, RoutePlan]:
        """How a track with these properties is converted."""
        fx = self.effects_for(rate, preemph, fmt in ("dsf", "dff"))
        return fx, self.plan(fx, rate, fmt, is_dst, channels, path)


def files_of(fx: ResolvedEffects) -> list[str]:
    """Filters that the user can replace under the same name."""
    return [path for path in (fx.own_room, fx.conv_wav, fx.peq_file, fx.up_style, fx.modulator_file) if path]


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
    on = {fid: dict(p) for fid, p in fx.on.items()}
    if (bands := on.get("mojo2_uhd_dsp")) and bands["fit"] == 1 and not bands["g20"] and not bands["g125"]:
        bands["fit"] = 0  # differs in the two low shelves only
    if filters := on.get("chord_voicing"):
        filters["voicing"] = {"lab-orange": "wta-warm-iir", "lab-red": "hugo2-warm-iir"}.get(filters["voicing"], filters["voicing"])
    if up := on.get("wta_upsampler"):
        window = "nos" if "r2r_dac" in on else up["window"]  # the converter has its own filter, or none
        if window == "wta" and up["taps"] > 1048576:
            window = "p20"
        up["window"] = "gauss150" if window == "gauss" else window
    for fid in on.keys() & TOLD_AS_SET:
        on[fid] = rules.heard(fid, on[fid])
    fx = replace(fx, on=on)
    return [
        build_hyper_sinc_cmd(fx, "", plan.dec_rate, plan.out_rate, plan.ratio, plan.out_bits, out_fmt, plan.effective_headroom_db),
        asdict(plan if plan.surround else replace(plan, levels=surround.STANDARD)),
        fx.pre_stages_spec,
        fx.of("dsd_plus", "mode") if plan.is_dsd_input else "",
        [on["wta_upsampler"][key] for key in ("mode", "dsd_modulator")] if up and out_fmt == "dsf" else [],
        on.get("loudness_match"),
    ]


def sound_of(settings: Settings, track: str, kind: tuple[int, str, bool, bool, int]) -> str:
    """Digest of what a conversion of this track sounds like: the effects that are heard, the filters and the audio.
    `kind` is what Settings.route() takes besides the track."""
    fx, plan = replace(settings, player_max_rate=settings.known_max_rate).route(*kind, track)
    if "r2r_dac" in fx.on:
        fx = replace(fx, up_style="")  # the converter has its own filter, or none
    if settings.order.out_fmt != "dsf":
        fx = replace(fx, modulator_file="")
    heard = [_heard(fx, plan, settings.order.out_fmt), version_of(track), *map(file_sha256, files_of(fx))]
    if plan.surround:
        heard.append(settings.player_channels)
    return hashlib.sha256(json.dumps(heard, sort_keys=True).encode()).hexdigest()
