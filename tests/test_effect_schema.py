#!/usr/bin/env python3
"""The console stores presets and the pipeline plays them, both by the rules file. This test compares what comes of it:
what each accepts, which settings change nothing, and which effects exclude each other. Needs only Python and Perl.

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
from dsp_app import effective_rules, presets, storage, validation  # noqa: E402
from hifi_pipeline import constants as pipe_constants  # noqa: E402
from hifi_pipeline import effect_resolver, effect_rules  # noqa: E402

# Every setting of an effect that nobody touched.
USUAL = {fid: effect_rules.read(fid, {}) for fid, effect in effect_rules.EFFECTS.items() if effect["settings"]}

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

def run_perl(mode: str, payload: object = None, code: str = "", **env: str) -> object:
    with tempfile.TemporaryDirectory() as tmp:
        inc = Path(tmp) / "Plugins"
        inc.mkdir()
        (inc / "HiFiDSPCaps").symlink_to(REPO / "lms-plugin" / "HiFiDSPCaps")
        out = subprocess.run(
            ["perl", f"-I{tmp}", "-e", code, mode],
            input=json.dumps(payload).encode(), capture_output=True, check=True,
            env={"HIFI_EFFECTS_FILE": str(REPO / "configs" / "effects.json"), "HIFI_DSP_SCRIPTS": str(REPO / "scripts"), "PATH": "/usr/bin:/bin", **env},
        )
        return json.loads(out.stdout)


def resolve(effects: dict) -> effect_resolver.ResolvedEffects:
    return effect_resolver.resolve_active_effects(effects, pipe_constants.FALLBACK_EFFECTS, "", "", False, 44100, False)


def stored(effects: dict) -> dict:
    """The effects of a preset as the console writes them."""
    cfg = {"default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": -4.5, "effects": effects}}}
    return validation.validate_and_sanitize_config(cfg, web_constants.DEFAULT_EFFECTS_CATALOG["effects"], True)["presets"]["p"]["effects"]


def told(effects: dict, option: str) -> str | None:
    """What the engine is told of these effects."""
    cmd = effect_resolver.build_hyper_sinc_cmd(resolve(effects), "p", 44100, 44100, 1, 32, "wav", -4.5)
    return cmd[cmd.index(option) + 1] if option in cmd else None


def choices(fid: str, key: str) -> list:
    return effect_rules.EFFECTS[fid]["settings"][key]["one_of"]


def accepted(fn, *args) -> bool:
    try:
        fn(*args)
        return True
    except ValueError:
        return False


# Valid and malformed parameters around every boundary.
def parameter_cases() -> list[tuple[str, dict]]:
    cases = []
    for fid in ("speaker_xtc", "stereo_field", "speaker_phase", "headphone_target"):
        cases.append((fid, {"enabled": True}))
        cases.append((fid, {"enabled": True, "surprise": 1}))
        for key, d in effect_rules.EFFECTS[fid]["settings"].items():
            if "range" in d:
                lo, hi = d["range"]
                values = [lo, hi, lo - 0.01, hi + 0.01, float(hi), "1", True, None]
            else:
                values = [*d.get("one_of", ("hd820", "hd800s", "ie900")), *(["nope"] if "one_of" in d else []), 3, 4.0, True, None]
            cases += [(fid, {"enabled": True, key: v}) for v in values]
    for key, values in {"head": ["ku100", "fabian", "kemar", 1], "mix": [0.0, 1.0, 1.01], "ambience": [0, 1.0, -0.1]}.items():
        cases += [("brir", {"enabled": True, key: v}) for v in values]
    cases += [("headphone_target", {"enabled": True, "model": m, "target": "chamber"}) for m in ("hd820", "hd800s")]
    cases += [("otl_hd820", {"enabled": True, **st}) for st in ({}, {"r_out": 0}, {"r_out": 120.5}, {"r_out": 43.0, "chamber_pct": 50.0})]
    cases += [("otl_hd820", {"enabled": True, "load": v}) for v in (*choices("otl_hd820", "load"), "HD820", "dt990", "", 300, None)]
    for key, (lo, hi) in {"load_ohms": (16, 1000), "peak_ohms": (16, 2000), "peak_hz": (20, 300)}.items():
        cases += [("otl_hd820", {"enabled": True, "load": "custom", "r_out": r, key: v}) for r in (43.0, 0.0) for v in (lo, float(hi), lo - 0.01, hi + 0.01, "300", True, None)]
    cases += [("rme_loudness", {"enabled": True, "style": v}) for v in (*choices("rme_loudness", "style"), "ISO226", "iso", "", 226, True, None)]
    cases += [("rme_loudness", {"enabled": True, "source": "manual", **own, **st}) for own in ({}, {"style": "rme"}, {"style": "iso226"})
              for st in ({}, {"bass_db": 0, "treble_db": 0.0}, {"manual_vol_db": -10.0}, {"manual_vol_db": -10.01}, {"bass_db": 10.5}, {"treble_db": "7"}, {"ref_db": -19.0}, {"curve": "rme"})]
    cases += [("rme_loudness", {"enabled": False, "style": v}) for v in choices("rme_loudness", "style")]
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
        self.assertEqual(effect_rules.ENGINES, web)
        for item in web_constants.DEFAULT_EFFECTS_CATALOG["effects"]:
            if option := item.get("options"):
                setting = effect_rules.EFFECTS[item["id"]]["settings"][option["key"]]
                self.assertEqual([option["default"], sorted(c["value"] for c in option["choices"])], [setting["default"], sorted(setting["one_of"])], item["id"])

    def test_ie900_targets_and_room_selection(self):
        fid = "headphone_target"
        cases = [{fid: {**ON, "model": "ie900", "target": target}} for target in ("auto", "harman", "diffuse", "chamber")]
        for fx in cases:
            target = fx[fid]["target"]
            with self.subTest(target=target):
                allowed = target != "chamber"
                self.assertEqual(accepted(stored, fx), allowed)
                self.assertEqual(accepted(resolve, fx), allowed)
        custom = {**ON, "room": "custom", "wav_file": "test.wav"}
        for room, want in (({}, "-2.3"), (ON, "-2.3"), (custom, "-14.0"), ({**custom, "mix": 0}, "-2.3")):  # of the low shelf
            with mock.patch.object(effect_resolver, "why_no_room", return_value=""):
                fx = resolve({**cases[0], "brir": room})
            cmd = effect_resolver.build_hyper_sinc_cmd(fx, "p", 44100, 44100, 1, 32, "wav", -4.5)
            strength, bass, shelf, *peaks = cmd[cmd.index("--headphone") + 1].split(",")
            self.assertEqual([strength, bass, shelf.split(":")[2], len(peaks)], ["1.0", "0.0", want, 9])
            self.assertNotIn("--otl-hd820", cmd)

    def test_plugin_knows_which_songs_the_pipeline_sends_as_wav(self):
        self.assertEqual(run_perl("routes", code=PERL_ROUTES), ["wav", "flc", "", "", ""])

    def test_parameters_judged_alike(self):
        for fid, st in parameter_cases():
            with self.subTest(effect=fid, params=st):
                pipe_ok = accepted(resolve, {fid: st})
                self.assertEqual(accepted(stored, {fid: st}), pipe_ok)
                if pipe_ok:
                    noop = not resolve({fid: st}).needs_auto_headroom()
                    data = {"default_preset": "p", "presets": {"p": {"effects": stored({fid: st})}}}
                    self.assertEqual(not effective_rules.effective_dsp_signature(data, "")["effects"], noop)

    def test_the_settings_of_a_preset_itself_are_kept_where_they_are_not_the_usual_ones(self):
        """Earlier consoles do not know those for more than two channels, and open a file without them."""
        cfg = {"default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": 0.0, "effects": {}}}}
        own, catalog = cfg["presets"]["p"], web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        for more, kept in (({}, {}), ({"channels": "auto", "center_db": 0, "surround_db": 0.0, "lfe_db": -0.0}, {}), ({"channels": "5.1", "lfe_db": -12.5}, None), ({"center_db": 6, "surround_db": -3}, None)):
            cfg["presets"]["p"] = {**own, **more}
            clean = validation.validate_and_sanitize_config(cfg, catalog, preserve_existing=True)["presets"]["p"]
            self.assertEqual({key: v for key, v in clean.items() if key not in own}, more if kept is None else kept)
        for wrong in ({"channels": "7.1"}, {"channels": 6}, {"center_db": 6.5}, {"lfe_db": -13}, {"surround_db": "0"}, {"surround_db": None}, {"surround": 0}):
            cfg["presets"]["p"] = {**own, **wrong}
            with self.assertRaises(ValueError, msg=wrong):
                validation.validate_and_sanitize_config(cfg, catalog, preserve_existing=True)

    def test_conflicts_judged_alike(self):
        for fx, refused in CONFLICTS:
            with self.subTest(effects=fx):
                self.assertEqual(not accepted(resolve, fx), refused)
                # The panel also refuses switch pairs whose parameters happen to do nothing.
                if refused:
                    self.assertFalse(accepted(validation._validate_preset_switch_rules, "p", "p", fx))

    def test_signature_presets_are_valid(self):
        catalog = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        cfg = validation.validate_and_sanitize_config(presets.DEFAULT_CONFIG, catalog, enforce_mutex=True)
        for pid in cfg["presets"]:
            with self.subTest(preset=pid):
                resolve(cfg["presets"][pid]["effects"])

    def test_headphone_on_the_tube_amplifier(self):
        """What the engine is told and what is stored. Values of the user's own stay while another model is chosen."""
        own = {"load_ohms": 32.0, "peak_ohms": 45.5, "peak_hz": 85.0}
        chamber = {"headphone_target": {**ON, "target": "chamber", "strength": 0.5}}
        for st, more, want, kept in (
                ({}, {}, "43.0,0.0", {}), ({"load": "hd820", **own}, chamber, "43.0,50.0", own),
                ({"load": "hd650", **own}, {}, "43.0,0.0,hd650", {"load": "hd650", **own}), ({"load": "t1"}, chamber, "43.0,50.0,t1", {"load": "t1"}),
                ({"load": "custom", **own}, chamber, "43.0,50.0,custom:32.0:45.5:85.0", {"load": "custom", **own}),
                ({"load": "custom"}, {}, "43.0,0.0,custom:300.0:480.0:100.0", {"load": "custom", "load_ohms": 300.0, "peak_ohms": 480.0, "peak_hz": 100.0}),
                ({"load": "custom", "load_ohms": 32.0, "peak_ohms": 16.0, "peak_hz": 80.0}, {}, "43.0,0.0,custom:32.0:32.0:100.0", {"load": "custom", "load_ohms": 32.0, "peak_ohms": 16.0, "peak_hz": 80.0}),
                ({"load": "custom", "load_ohms": 16.0, "peak_ohms": 2000.0, "peak_hz": 20.0}, {}, "43.0,0.0,custom:16.0:160.0:20.0", {"load": "custom", "load_ohms": 16.0, "peak_ohms": 2000.0, "peak_hz": 20.0}),
                ({"load": "custom", "r_out": 0.0}, chamber, "0.0,50.0", {"load": "custom", "load_ohms": 300.0, "peak_ohms": 480.0, "peak_hz": 100.0})):
            with self.subTest(st, more=more):
                fx = {"otl_hd820": {**ON, "r_out": 43.0, **st}, **more}
                self.assertEqual(told(fx, "--otl-hd820"), want)
                saved = stored(fx)["otl_hd820"]
                self.assertEqual(saved, {**ON, "r_out": st.get("r_out", 43.0), **kept})
                self.assertEqual(told({**fx, "otl_hd820": saved}, "--otl-hd820"), want)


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
        for effects, want, more in (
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
                self.assertEqual(told(now, "--otl-hd820"), want and f"{want[0]},{want[1]}")
                left = resolve(now).on.get("headphone_target")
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
