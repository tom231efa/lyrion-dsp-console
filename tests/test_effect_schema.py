#!/usr/bin/env python3
"""Every layer keeps its own copy of the effect rules: the panel, the pipeline and the LMS plugin.
This test compares defaults, ranges, no-op rules and conflicts across them. Needs only Python and Perl.

    python3 -m unittest discover -s tests
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "web"), str(REPO / "scripts")]

from dsp_app import constants as web_constants  # noqa: E402
from dsp_app import effect_defaults, presets, storage, validation  # noqa: E402
from dsp_app import field_effects as web_field  # noqa: E402
from hifi_pipeline import constants as pipe_constants  # noqa: E402
from hifi_pipeline import effect_resolver, field_effects as pipe_field  # noqa: E402

PERL = r"""
use strict; use warnings; use JSON::PP;
use Plugins::HiFiDSPCaps::FieldEffects qw(%FIELD_SCHEMA);
use Plugins::HiFiDSPCaps::ConfigValidator;
my $js = JSON::PP->new->utf8(1)->canonical(1)->allow_nonref(1);
if ($ARGV[0] eq 'schema') { print $js->encode(\%FIELD_SCHEMA); exit 0 }
local $/; my $cases = $js->decode(<STDIN>);
print $js->encode([map {
    my $fx = $_;
    { valid => { map { $_ => _validateBuiltinEffectParams($_, $fx->{$_}) } keys %$fx },
      noop  => { map { $_ => _isNoopEffectForDsd($_, $fx->{$_}) } keys %$fx },
      fatal => Plugins::HiFiDSPCaps::ConfigValidator::_hasRuntimeFatalConflict($fx) }
} @$cases]);
"""

# A client, a song and a track that know just enough for the plugin's route bookkeeping.
PERL_ROUTES = r"""
use strict; use warnings; use JSON::PP;
{ package Fake; sub new { my $c = shift; bless {@_}, $c } sub id { $_[0]{id} } sub url { $_[0]{url} } sub channels { 2 } sub samplerate { 44100 } }
use Plugins::HiFiDSPCaps::LiveRoute;
my ($client, @got) = (Fake->new(id => '02:00:00:00:00:01'));
for my $case (['[hifi-pipeline] --out-fmt wav', 'wav'], ['[hifi-pipeline] --out-fmt flc', 'flc'], ['-', 'wav']) {
    my $song = Fake->new;
    my ($item) = _lrRegisterRoute($song, $client, { command => $case->[0] }, $case->[1], 'flc', Fake->new(id => 1, url => 'file:///a.flac'), 0, 0, 'p');
    _lrOnTokenize($item);
    push @got, _lrPipelineFormat($song);
}
print encode_json([@got, _lrPipelineFormat(undef), _lrPipelineFormat(Fake->new)]);
"""

def run_perl(mode: str, payload: object = None, code: str = PERL, **env: str) -> object:
    with tempfile.TemporaryDirectory() as tmp:
        inc = Path(tmp) / "Plugins"
        inc.mkdir()
        (inc / "HiFiDSPCaps").symlink_to(REPO / "lms-plugin" / "HiFiDSPCaps")
        out = subprocess.run(
            ["perl", f"-I{tmp}", "-e", code, mode],
            input=json.dumps(payload).encode(), capture_output=True, check=True,
            env={"HIFI_EFFECTS_FILE": str(REPO / "configs" / "effects.json"), "PATH": "/usr/bin:/bin", **env},
        )
        return json.loads(out.stdout)


def resolve(effects: dict) -> effect_resolver.ResolvedEffects:
    return effect_resolver.resolve_active_effects(effects, pipe_constants.FALLBACK_EFFECTS, "", "", False, 44100, False)


def accepted(fn, *args) -> bool:
    try:
        fn(*args)
        return True
    except ValueError:
        return False


# Valid and malformed parameters around every boundary.
def parameter_cases() -> list[tuple[str, dict]]:
    cases = []
    for fid, ranges in web_field.FIELD_RANGES.items():
        cases.append((fid, {"enabled": True}))
        cases.append((fid, {"enabled": True, "surprise": 1}))
        for key, allowed in ranges.items():
            if isinstance(effect_defaults.EFFECT_DEFAULTS[fid][key], float):
                lo, hi = allowed
                values = [lo, hi, lo - 0.01, hi + 0.01, int(hi), "1", True, None]
            else:
                values = [*allowed, "nope", 3, 4.0, True, None]
            cases += [(fid, {"enabled": True, key: v}) for v in values]
    for key, values in {"head": ["ku100", "fabian", "kemar", 1], "mix": [0.0, 1.0, 1.01], "ambience": [0, 1.0, -0.1]}.items():
        cases += [("brir", {"enabled": True, key: v}) for v in values]
    cases += [("headphone_target", {"enabled": True, "model": m, "target": "chamber"}) for m in ("hd820", "hd800s")]
    cases += [("otl_hd820", {"enabled": True, **st}) for st in ({}, {"r_out": 0}, {"r_out": 120.5}, {"r_out": 43.0, "chamber_pct": 50.0})]
    cases += [("otl_hd820", {"enabled": True, "load": v}) for v in (*pipe_constants.VALID_OTL_LOADS, "HD820", "dt990", "", 300, None)]
    for key, (lo, hi) in {"load_ohms": (16, 1000), "peak_ohms": (16, 2000), "peak_hz": (20, 300)}.items():
        cases += [("otl_hd820", {"enabled": True, "load": "custom", "r_out": r, key: v}) for r in (43.0, 0.0) for v in (lo, float(hi), lo - 0.01, hi + 0.01, "300", True, None)]
    cases += [("rme_loudness", {"enabled": True, "style": v}) for v in (*pipe_constants.VALID_RME_STYLES, "ISO226", "iso", "", 226, True, None)]
    cases += [("rme_loudness", {"enabled": True, "source": "manual", **own, **st}) for own in ({}, {"style": "rme"}, {"style": "iso226"})
              for st in ({}, {"bass_db": 0, "treble_db": 0.0}, {"manual_vol_db": -10.0}, {"manual_vol_db": -10.01}, {"bass_db": 10.5}, {"treble_db": "7"}, {"ref_db": -19.0}, {"curve": "rme"})]
    cases += [("rme_loudness", {"enabled": False, "style": v}) for v in pipe_constants.VALID_RME_STYLES]
    return cases


ON = {"enabled": True}
CONFLICTS = [
    # (effects, refused)
    ({"speaker_xtc": ON, "stereo_field": ON}, True),
    ({"speaker_xtc": ON, "stereo_field": {**ON, "width_db": 0.0}}, False),
    ({"speaker_xtc": ON, "speaker_phase": ON}, False),
    ({"speaker_xtc": ON, "brir": ON}, True),
    ({"speaker_xtc": {**ON, "strength": 0.0}, "brir": ON}, False),
    ({"stereo_field": ON, "crossfeed": ON}, True),
    ({"speaker_phase": ON, "otl_hd820": ON}, True),
    ({"speaker_phase": ON, "headphone_target": ON}, True),
    ({"speaker_xtc": ON, "headphone_target": {**ON, "model": "ie900"}}, True),
    ({"headphone_target": {**ON, "model": "ie900"}, "crossfeed": ON, "tube_300b": ON, "otl_hd820": ON}, False),
    ({"headphone_target": ON, "brir": ON}, False),
    ({"headphone_target": ON, "crossfeed": ON}, False),
    ({"headphone_target": ON, "otl_hd820": ON}, False),
    ({"headphone_target": {**ON, "target": "chamber"}, "otl_hd820": ON}, False),
    ({"headphone_target": {**ON, "target": "chamber"}, "speaker_phase": ON}, True),
    ({"headphone_target": ON, "linkwitz_transform": ON}, True),
    ({"headphone_target": ON, "room_fir": ON}, True),
    ({"brir": ON, "crossfeed": ON}, True),
    ({"brir": {**ON, "mix": 0.0}, "crossfeed": ON}, False),
    ({"brir": {**ON, "mix": 0.0}, "camilladsp": ON}, False),
]


class EffectSchema(unittest.TestCase):
    def test_catalogs_agree(self):
        web = {e["id"]: e["engine"] for e in web_constants.DEFAULT_EFFECTS_CATALOG["effects"]}
        self.assertEqual(json.loads((REPO / "configs/effects.json").read_text("utf-8")), web_constants.DEFAULT_EFFECTS_CATALOG)
        self.assertEqual({e["id"]: e["engine"] for e in pipe_constants.FALLBACK_EFFECTS}, web)
        self.assertEqual(set(web_constants.VALID_BRIR_HEADS), set(pipe_constants.VALID_BRIR_HEADS))
        self.assertEqual(set(web_constants.VALID_BRIR_ROOMS), set(pipe_constants.VALID_BRIR_ROOMS))

    def test_field_tables_agree(self):
        web = {
            fid: {key: [effect_defaults.EFFECT_DEFAULTS[fid][key], *allowed] for key, allowed in ranges.items()}
            for fid, ranges in web_field.FIELD_RANGES.items()
        }
        pipe = {
            fid: {key: [spec[0], *(spec[1:] if len(spec) == 3 else spec[1])] for key, spec in schema.items()}
            for fid, schema in pipe_field.FIELD_EFFECTS.values()
        }
        perl = {fid: {key: spec[1:] for key, spec in schema.items()} for fid, schema in run_perl("schema").items()}
        self.assertEqual(web, pipe)
        self.assertEqual(web, perl)

    def test_ie900_targets_and_room_selection(self):
        fid = "headphone_target"
        cases = [{fid: {**ON, "model": "ie900", "target": target}} for target in ("auto", "harman", "diffuse", "chamber")]
        for fx, plugin in zip(cases, run_perl("judge", cases)):
            target = fx[fid]["target"]
            with self.subTest(target=target):
                allowed = target != "chamber"
                self.assertEqual(bool(plugin["valid"][fid]), allowed)
                self.assertEqual(accepted(web_field.clean_field_params, fid, fx[fid], fid), allowed)
                self.assertEqual(accepted(resolve, fx), allowed)
        custom = {**ON, "room": "custom", "wav_file": "test.wav"}
        for room, want in (({}, "harman"), (ON, "harman"), (custom, "diffuse"), ({**custom, "mix": 0}, "harman")):
            fx = resolve({**cases[0], "brir": room})
            cmd = effect_resolver.build_hyper_sinc_cmd(fx, "p", 44100, 44100, 1, 32, "wav", -4.5)
            self.assertEqual(cmd[cmd.index("--headphone-eq") + 1], f"ie900_{want},1.0,0.0")
            self.assertNotIn("--otl-hd820", cmd)

    def test_plugin_knows_which_songs_the_pipeline_sends_as_wav(self):
        self.assertEqual(run_perl("routes", code=PERL_ROUTES), ["wav", "flc", "", "", ""])

    def test_parameters_judged_alike(self):
        catalog = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        cases = parameter_cases()
        perl = run_perl("judge", [{fid: st} for fid, st in cases])
        for (fid, st), judged in zip(cases, perl):
            with self.subTest(effect=fid, params=st):
                pipe_ok = accepted(resolve, {fid: st})
                cfg = {"default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": 0.0, "effects": {fid: st}}}}
                self.assertEqual(accepted(validation.validate_and_sanitize_config, cfg, catalog, True), pipe_ok)
                self.assertEqual(bool(judged["valid"][fid]), pipe_ok)
                noop = pipe_ok and not resolve({fid: st}).needs_auto_headroom()
                self.assertEqual(validation._is_noop_effect(fid, st), noop)
                self.assertEqual(bool(judged["noop"][fid]), noop)

    def test_conflicts_judged_alike(self):
        perl = run_perl("judge", [fx for fx, _ in CONFLICTS])
        for (fx, refused), judged in zip(CONFLICTS, perl):
            with self.subTest(effects=fx):
                self.assertEqual(not accepted(resolve, fx), refused)
                self.assertEqual(bool(judged["fatal"]), refused)
                # The panel also refuses switch pairs whose parameters happen to do nothing.
                if refused:
                    self.assertFalse(accepted(validation._validate_preset_switch_rules, "p", "p", fx))

    def test_signature_presets_are_valid(self):
        catalog = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        cfg = validation.validate_and_sanitize_config(presets.DEFAULT_CONFIG, catalog, enforce_mutex=True)
        perl = run_perl("judge", [p["effects"] for p in cfg["presets"].values()])
        for pid, judged in zip(cfg["presets"], perl):
            with self.subTest(preset=pid):
                resolve(cfg["presets"][pid]["effects"])
                self.assertFalse(judged["fatal"])


    def test_headphone_on_the_tube_amplifier(self):
        """What the engine is told and what is stored. A preset with the HD 820 reads as it did up to 1.3.2."""
        self.assertEqual(web_constants.VALID_OTL_LOADS, set(pipe_constants.VALID_OTL_LOADS))
        catalog, own = web_constants.DEFAULT_EFFECTS_CATALOG["effects"], {"load_ohms": 32.0, "peak_ohms": 45.5, "peak_hz": 85.0}
        chamber = {"headphone_target": {**ON, "target": "chamber", "strength": 0.5}}
        for st, more, told, kept in (
                ({}, {}, "43.0,0.0", {}), ({"load": "hd820", **own}, chamber, "43.0,50.0", {}),
                ({"load": "hd650", **own}, {}, "43.0,0.0,hd650", {"load": "hd650"}), ({"load": "t1"}, chamber, "43.0,50.0,t1", {"load": "t1"}),
                ({"load": "custom", **own}, chamber, "43.0,50.0,custom:32.0:45.5:85.0", {"load": "custom", **own}),
                ({"load": "custom"}, {}, "43.0,0.0,custom:300.0:480.0:100.0", {"load": "custom", "load_ohms": 300.0, "peak_ohms": 480.0, "peak_hz": 100.0}),
                ({"load": "custom", "load_ohms": 32.0, "peak_ohms": 16.0, "peak_hz": 80.0}, {}, "43.0,0.0,custom:32.0:32.0:100.0", {"load": "custom", "load_ohms": 32.0, "peak_ohms": 16.0, "peak_hz": 80.0}),
                ({"load": "custom", "load_ohms": 16.0, "peak_ohms": 2000.0, "peak_hz": 20.0}, {}, "43.0,0.0,custom:16.0:160.0:20.0", {"load": "custom", "load_ohms": 16.0, "peak_ohms": 2000.0, "peak_hz": 20.0}),
                ({"load": "custom", "r_out": 0.0}, chamber, "0.0,50.0", {"load": "custom", "load_ohms": 300.0, "peak_ohms": 480.0, "peak_hz": 100.0})):
            with self.subTest(st, more=more):
                fx = {"otl_hd820": {**ON, "r_out": 43.0, **st}, **more}
                cmd = effect_resolver.build_hyper_sinc_cmd(resolve(fx), "p", 44100, 44100, 1, 32, "wav", -4.5)
                self.assertEqual(cmd[cmd.index("--otl-hd820") + 1], told)
                cfg = {"default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": -4.5, "effects": fx}}}
                stored = validation.validate_and_sanitize_config(cfg, catalog, True)["presets"]["p"]["effects"]["otl_hd820"]
                self.assertEqual(stored, {**ON, "r_out": st.get("r_out", 43.0), **kept})
                self.assertEqual(resolve({**fx, "otl_hd820": stored}).otl_hd820_arg, told)


class ProfileUpgrade(unittest.TestCase):
    def upgrade(self, version: int, effects: dict) -> dict:
        raw = {"version": version, "default_preset": "p",
               "presets": {"p": {"name": "p", "headroom_db": -4.5, "effects": effects}}}
        catalog = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        cfg, dirty = storage._prepare_config_in_memory(catalog, json.dumps(raw).encode(), True)
        self.assertEqual(dirty, version != web_constants.CURRENT_PROFILE_VERSION)
        self.assertEqual(cfg["version"], web_constants.CURRENT_PROFILE_VERSION)
        return cfg

    def test_brir_defaults_move_once(self):
        def brir(version, st):
            out = self.upgrade(version, {"brir": st})["presets"]["p"]["effects"]["brir"]
            return out["mix"], out["ambience"]

        for version in (7, 11, 12):
            self.assertEqual(brir(version, {"enabled": True, "mix": 0.70, "ambience": 0.50}), (1.0, 1.0))
            self.assertEqual(brir(version, {"enabled": True, "mix": 0.75, "ambience": 0.50}), (1.0, 1.0))
            self.assertEqual(brir(version, {"enabled": True, "mix": 0.60, "ambience": 0.50}), (0.60, 0.50))
            self.assertEqual(brir(version, {"enabled": False}), (1.0, 1.0))
            custom = {"enabled": True, "room": "custom", "wav_file": "a.wav", "mix": 0.70, "ambience": 0.50}
            self.assertEqual(brir(version, custom), (0.70, 0.50))
        self.assertEqual(brir(13, {"enabled": True, "mix": 0.70, "ambience": 0.50}), (0.70, 0.50))

    def test_an_upgrade_brings_back_no_preset_that_is_gone(self):
        for version, new in ((11, ["shellac_78"]), (13, ["shellac_78"]), (14, ["shellac_78"]), (15, [])):  # which came with 15
            self.assertEqual(list(self.upgrade(version, {})["presets"]), ["p", *new])

    def test_equaliser_default_moves_but_a_preset_in_use_keeps_its_sound(self):
        for version in (7, 13):
            for before, after in (({"enabled": False, "mode": "linear"}, "minimum"), ({"enabled": False}, "minimum"), ({}, "minimum"),
                                  ({"enabled": False, "mode": "minimum"}, "minimum"), ({"enabled": True}, "linear"),
                                  ({"enabled": True, "mode": "linear"}, "linear"), ({"enabled": True, "mode": "minimum"}, "minimum")):
                with self.subTest(version=version, before=before):
                    self.assertEqual(self.upgrade(version, {"peq": before})["presets"]["p"]["effects"]["peq"]["mode"], after)
        self.assertEqual(self.upgrade(14, {"peq": {"enabled": False, "mode": "linear"}})["presets"]["p"]["effects"]["peq"]["mode"], "linear")

    def test_chamber_correction_moves_without_a_change_of_sound(self):
        """Up to v14 it was a part of the OTL card. (what was there, what the engine is told, what it has besides)"""
        otl = lambda r, pct: {"otl_hd820": {"enabled": True, "r_out": r, "chamber_pct": pct}}
        bass = {"enabled": True, "strength": 0.0, "bass_db": 2.0}
        for effects, told, more in (
                (otl(43.0, 50.0), (43.0, 50.0), {}), (otl(0.0, 75.0), (0.0, 75.0), {}), (otl(60.0, 0.0), (60.0, 0.0), {}), ({"otl_hd820": {"enabled": True}}, (43.0, 50.0), {}),
                (otl(0.0, 0.0), None, {}), ({"otl_hd820": {"enabled": False, "r_out": 43.0, "chamber_pct": 50.0}}, None, {}),
                *((otl(25.0, float(pct)), (25.0, float(pct)), {}) for pct in range(5, 101, 5)),
                ({**otl(43.0, 0.0), "headphone_target": {"enabled": True, "strength": 0.5}}, (43.0, 0.0), {"strength": 0.5, "target": "auto"}),
                ({**otl(43.0, 50.0), "headphone_target": {"enabled": True, "model": "hd800s"}}, (43.0, 0.0), {"model": "hd800s"}),
                ({**otl(43.0, 50.0), "headphone_target": {**bass, "enabled": False}}, (43.0, 50.0), {}),
                ({**otl(43.0, 50.0), "headphone_target": bass}, (43.0, 50.0), {"strength": 0.0, "bass_db": 2.0})):
            with self.subTest(effects):
                now = self.upgrade(14, effects)["presets"]["p"]["effects"]
                self.assertNotIn("chamber_pct", now["otl_hd820"])
                got = resolve(now)
                self.assertEqual(got.otl_hd820_arg, told and f"{told[0]},{told[1]}")
                left = got.field_fx.get("builtin_headphone_target")
                self.assertEqual(bool(left), bool(more))
                self.assertLessEqual(more.items(), (left or {}).items())
                self.assertEqual(self.upgrade(15, now)["presets"]["p"]["effects"], now)

    def test_renamed_preset_keeps_a_name_the_user_chose(self):
        catalog = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        for before, after in (("Meridian · Apodizing 消振铃", "Meridian · Apodizing 无前振铃"), ("我的", "我的")):
            raw = {"version": 13, "default_preset": "meridian_apodizing",
                   "presets": {"meridian_apodizing": {"name": before, "headroom_db": -4.5, "effects": {}}}}
            cfg, _ = storage._prepare_config_in_memory(catalog, json.dumps(raw).encode(), True)
            self.assertEqual(cfg["presets"]["meridian_apodizing"]["name"], after)

    def test_catalog_upgrade_moves_the_shipped_equaliser_default(self):
        old = json.loads(json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG))
        old["version"] = 15
        entry = next(e for e in old["effects"] if e["id"] == "peq")
        entry["options"]["default"], entry["config"]["file"] = "linear", "/mine.txt"
        with mock.patch.object(storage, "_read_bytes_if_present", return_value=(json.dumps(old).encode(), True)):
            items, pending = storage._load_effects_catalog()
        merged = next(e for e in items if e["id"] == "peq")
        self.assertEqual((merged["options"]["default"], merged["config"]["file"]), ("minimum", "/mine.txt"))
        self.assertEqual(pending["version"], web_constants.DEFAULT_EFFECTS_CATALOG["version"])
        self.assertEqual(effect_defaults.EFFECT_DEFAULTS["peq"]["mode"], "minimum")

    def test_catalog_upgrade_renames_the_otl_card_unless_the_user_did(self):
        otl = next(e for e in web_constants.DEFAULT_EFFECTS_CATALOG["effects"] if e["id"] == "otl_hd820")
        for before, after in (("OTL 阻尼 & HD 820 校准", otl["name"]), ("我的 OTL", "我的 OTL")):
            old = json.loads(json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG))
            old["version"] = 17
            next(e for e in old["effects"] if e["id"] == "otl_hd820")["name"] = before
            with mock.patch.object(storage, "_read_bytes_if_present", return_value=(json.dumps(old).encode(), True)):
                items, _ = storage._load_effects_catalog()
            self.assertEqual(next(e for e in items if e["id"] == "otl_hd820")["name"], after)

    def test_older_catalog_takes_the_new_text_without_resetting_customisations(self):
        expected = json.loads(json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG))
        items = expected["effects"]
        items.sort(key=lambda e: e["id"] != "headphone_target")
        items[0]["name"] = "我的耳机"
        peq = next(e for e in items if e["id"] == "peq")
        peq["config"]["file"], peq["options"]["default"] = "/mine.txt", "linear"
        old = json.loads(json.dumps(expected))
        old["effects"][0].update(vendor="HD 820 / HD 800 S", official_desc="旧说明")
        for version in (18, 20, 21):
            old["version"] = version
            with mock.patch.object(storage, "_read_bytes_if_present", return_value=(json.dumps(old).encode(), True)):
                merged, pending = storage._load_effects_catalog()
            self.assertEqual(merged, items)
            self.assertEqual(pending, expected)

    def test_present_catalog_shows_the_texts_of_this_program_and_is_not_rewritten(self):
        shipped = web_constants.DEFAULT_EFFECTS_CATALOG
        old = json.loads(json.dumps(shipped))
        own = {"id": "mine", "name": "Mine", "vendor": "Me", "official_desc": "My text", "engine": "cmd", "stage": "post", "config": {}}
        old["effects"].append(own)
        old["effects"][0].update(name="我的升频", official_desc="Sharpens transients and soundstage depth; higher taps increase CPU load.")
        with mock.patch.object(storage, "_read_bytes_if_present", return_value=(json.dumps(old).encode(), True)):
            items, pending = storage._load_effects_catalog()
        self.assertIsNone(pending)
        self.assertEqual(items, [{**shipped["effects"][0], "name": "我的升频"}, *shipped["effects"][1:], own])

    def test_v21_catalog_upgrades_text_and_translates_both_languages(self):
        from dsp_app import i18n

        old = json.loads(json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG))
        old["version"] = 21
        for entry in old["effects"]:
            entry["vendor"] = "v21 vendor"
            entry["official_desc"] = "v21 old description"
        # Simulate an older Chinese built-in name kept on disk alongside v21 descriptions
        zh = i18n.table("zh_CN")
        otl = next(e for e in old["effects"] if e["id"] == "otl_hd820")
        otl["name"] = zh[otl["name"]]
        with mock.patch.object(storage, "_read_bytes_if_present", return_value=(json.dumps(old).encode(), True)):
            merged, pending = storage._load_effects_catalog()
        self.assertEqual(pending["version"], 22)
        shipped_by_id = {e["id"]: e for e in web_constants.DEFAULT_EFFECTS_CATALOG["effects"]}
        for entry in merged:
            ref = shipped_by_id[entry["id"]]
            self.assertEqual(entry["vendor"], ref["vendor"])
            self.assertEqual(entry["official_desc"], ref["official_desc"])
            for lang in ("en", "zh_CN"):
                i18n.use(lang)
                want_name = ref["name"] if lang == "en" else zh[ref["name"]]
                want_desc = ref["official_desc"] if lang == "en" else zh[ref["official_desc"]]
                self.assertEqual(i18n.shipped(entry["name"]), want_name)
                self.assertEqual(i18n.shipped(entry["official_desc"]), want_desc)
        i18n.use("en")

    def test_catalog_upgrade_keeps_what_the_user_chose(self):
        """Version 16 shipped the same choices, but called the settings of X-PHD 3, 6 and 9 dB."""
        shipped = web_constants.DEFAULT_EFFECTS_CATALOG
        old = json.loads(json.dumps(shipped))
        old["version"] = 16
        choices = {c["value"]: c for c in next(e for e in old["effects"] if e["id"] == "crossfeed")["options"]["choices"]}
        for value, label in (("low", "Low (3 dB)"), ("mid", "Mid (6 dB)"), ("high", "High (9 dB)")):
            choices[value]["label"] = f"Chord X-PHD · {label}"

        def upgraded():
            with mock.patch.object(storage, "_read_bytes_if_present", return_value=(json.dumps(old).encode(), True)):
                return storage._load_effects_catalog()[1]
        self.assertEqual(upgraded(), shipped)
        choices["mid"]["label"] = "我的绿灯"
        next(e for e in old["effects"] if e["id"] == "peq")["options"]["default"] = "linear"
        items = {e["id"]: e["options"] for e in upgraded()["effects"] if e.get("options")}
        self.assertEqual([c["label"] for c in items["crossfeed"]["choices"][1:4]],
                         ["Chord X-PHD · Low (650 Hz / 9.5 dB)", "我的绿灯", "Chord X-PHD · High (700 Hz / 4.5 dB)"])
        self.assertEqual(items["peq"]["default"], "linear")


if __name__ == "__main__":
    unittest.main()
