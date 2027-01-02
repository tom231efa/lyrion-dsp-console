#!/usr/bin/env python3
"""What the plug-in answers for a track by the preset of its player: the container, whether DSD passes untouched, the preset,
and whether the pipeline is needed. Needs only Python and Perl.

    python3 -m unittest tests.test_plugin_rules
"""

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_effect_schema import REPO, run_perl
from tests.test_rule_table import PERL_PLUGIN
from dsp_app.presets import DEFAULT_CONFIG
from hifi_pipeline import constants, discrete, effect_rules
from hifi_pipeline.effect_resolver import resolve_active_effects

PERL = r"""
use strict; use warnings; use JSON::PP;
use Plugins::HiFiDSPCaps::ConfigValidator;
{ package Fake; sub new { my $c = shift; bless {@_}, $c } sub id { $_[0]{id} } sub channels { $_[0]{channels} } sub samplerate { $_[0]{samplerate} }
  sub formats { ('flc', $_[0]{takes} ? "mch$_[0]{takes}" : ()) } sub syncGroupActiveMembers { $_[0] } }
local $/; my $players = decode_json(<STDIN>);
my @files = map { [$_->[0], Fake->new(samplerate => $_->[1], channels => $_->[3]), $_->[2], $_->[4]] } @{decode_json($ENV{FILES})};
print encode_json([map {
    my $client = Fake->new(id => $_);
    [map { my ($takes, @track) = @$_[3, 0 .. 2]; $client->{takes} = $takes; my @a = _desiredContainerForClient($client, @track); "@a[0, 1, 3]" } @files];
} @$players]);
"""
ON = {"enabled": True}
NATIVE, NEEDED = ["dsf 1 0", "flc 0 0"], ["flc 0 1", "flc 0 1"]
CATALOG = json.loads((REPO / "configs/effects.json").read_text("utf-8"))["effects"]


def answers(*presets, catalog=CATALOG, files=(("dsf", 2822400, 0), ("flc", 96000, 0)), own={}, **env):
    """By preset and file (type, sample rate, highest rate of the player, channels, channels of the player): "container, DSD untouched,
    pipeline needed"."""
    with tempfile.TemporaryDirectory() as tmp:
        players = {f"02:00:00:00:{i // 256:02x}:{i % 256:02x}": f"p{i}" for i in range(len(presets))}
        doc = {"default_preset": "p0", "device_bindings": players, "presets": {f"p{i}": {"headroom_db": 0.0, **own, "effects": fx} for i, fx in enumerate(presets)}}
        documents = {"HIFI_PROFILES_FILE": doc, "HIFI_EFFECTS_FILE": {"effects": catalog}}
        for name, content in documents.items():
            (Path(tmp) / name).write_text(json.dumps(content), encoding="utf-8")
        return run_perl("", list(players), PERL, FILES=json.dumps(files), **{name: str(Path(tmp) / name) for name in documents}, **env)


def needs_more(fid: str, st: dict) -> bool:
    try:
        effect_rules.read(fid, st)
        return False
    except effect_rules.RuleError:
        return True


class PluginRulesTest(unittest.TestCase):
    def test_a_record_is_played_by_one_machine(self):
        """The engine refuses a shellac record on a turntable or on tape, so no format that only it can write is asked for."""
        up = {**ON, "mode": "pcm768"}
        for other in ("turntable_vinyl", "analog_tape"):
            quiet = {**ON, "mix": 0.0, **({"crosstalk": 0.0} if other == "turntable_vinyl" else {})}
            refused, played = answers({"wta_upsampler": up, "shellac_78": ON, other: ON}, {"wta_upsampler": up, "shellac_78": ON, other: quiet})
            self.assertEqual([refused, played], [NEEDED, ["wav 0 1"] * 2], other)

    def test_a_shipped_effect_keeps_its_engine(self):
        for fid, engine, want in (("camilladsp", "camilladsp", NATIVE), ("camilladsp", "sox", NEEDED), ("sox_chain", "cmd", NEEDED), ("peq", "builtin_fir", NEEDED)):
            catalog = [{**e, "engine": engine} if e["id"] == fid else e for e in CATALOG]
            self.assertEqual(answers({}, catalog=catalog), [want], (fid, engine))

    def test_shipped_presets(self):
        presets = DEFAULT_CONFIG["presets"]
        for pid, got in zip(presets, answers(*(p["effects"] for p in presets.values()))):
            up = presets[pid]["effects"]["wta_upsampler"]
            want = NATIVE if pid == "bitperfect" else ["wav 0 1" if up["enabled"] and up["mode"] == "pcm768" else "flc 0 1"] * 2
            self.assertEqual(got, want, pid)

    def test_dsd_stays_as_it_is_only_where_the_player_takes_its_rate(self):
        """That is up to 32 times its highest rate of PCM."""
        files = [("dsf", times * base, limit) for times, base, limit in ((512, 48000, 768000), (1024, 44100, 768000), (1024, 48000, 1536000), (2048, 44100, 1536000))]
        self.assertEqual(answers({}, files=files), [["dsf 1 0", "flc 0 0", "dsf 1 0", "flc 0 0"]])
        up = {"wta_upsampler": {**ON, "mode": "dsd512"}, "dsd_plus": ON}
        self.assertEqual(answers(up, files=files), [["dsf 0 1"] * 4])

    def test_a_track_that_keeps_its_channels_goes_out_as_flac(self):
        """Only FLAC has room for them. One that is made into two has the container of a stereo track."""
        files = [(kind, rate, 768000, channels, player) for kind, rate in (("flc", 96000), ("dsf", 2822400))
                 for channels, player in ((2, 8), (6, None), (6, 2), (6, 6), (6, 8), (8, 6), (8, 8), (12, 8))]
        for mode, usual in (("pcm768", "wav 0 1"), ("dsd512", "dsf 0 1")):
            kept = ["flc 0 1"]
            up = {"wta_upsampler": {**ON, "mode": mode}}
            for most in ("auto", "5.1"):
                self.assertEqual(answers(up, files=files, own={"channels": most}), [[usual] * 3 + kept * 4 + [usual] + [usual] * 3 + kept * 2 + [usual] * 3])
            self.assertEqual(answers(up, files=files, own={"channels": "stereo"}), [[usual] * len(files)])

    def test_more_than_two_channels_never_go_out_as_they_are(self):
        self.assertEqual(answers({}, files=[(kind, rate, 0, channels, 8) for kind, rate in (("flc", 96000), ("dsf", 2822400)) for channels in (1, 2, 3, 6)]),
                         [["flc 0 0"] * 2 + ["flc 0 1"] * 2 + ["dsf 1 0"] * 2 + ["flc 0 1"] * 2])

    def test_the_pipeline_keeps_the_same_tracks_together(self):
        up = {"wta_upsampler": {**ON, "mode": "pcm768"}}
        tried = [{fid: {**ON, **more}} for fid, effect in effect_rules.EFFECTS.items() for more in ({}, {"mix": 0.0}, {"level": "off"}) if set(more) <= set(effect["settings"])]
        tried = [fx for fx in tried if "wta_upsampler" not in fx and not any(needs_more(fid, st) for fid, st in fx.items())]
        # One whose file has gone does not play, but the plug-in does not know that.
        gone = {"brir": {"room": "custom", "wav_file": "gone.wav"}, "headphone_target": {"model": "gone"}, "room_fir": {}, "camilladsp": {}}
        tried += [{fid: {**ON, **gone[fid]} for fid in fids} for fids in (("brir",), ("headphone_target",), ("room_fir",), ("camilladsp",), ("room_fir", "camilladsp"))]
        tried += [{fid: dict(ON) for fid in fids} for fids in (("named",), ("blank",), ("named", "blank"), ("blank", "named"))]
        named = {"room_fir": {"wav": "/gone.wav"}, "camilladsp": {"config_yml": "/gone.yml"}}
        catalog = [{**item, "config": named.get(item["id"], item.get("config"))} for item in CATALOG]
        catalog += [{"id": fid, "name": fid, "engine": "camilladsp", "config": {"config_yml": path}} for fid, path in (("named", "/gone.yml"), ("blank", " "))]
        said = answers(*({**up, **fx} for fx in tried), catalog=catalog, files=[("flc", 96000, 0, 6, 8)])
        with mock.patch.object(constants, "tell"):
            told = [discrete.channels_out(resolve_active_effects({**up, **fx}, catalog, "", "", False, 96000, False), ("FL", "FR", "FC", "LFE", "BL", "BR"), 8)
                    for fx in tried]
        self.assertEqual([got == ["flc 0 1"] for got in said], [kept == 6 for kept in told], tried)
        self.assertTrue({0, 6} == set(told))

    def test_without_the_rules_nothing_can_be_played(self):
        """As with a preset that is not valid: the pipeline is asked, and the log tells why."""
        code = PERL_PLUGIN.replace("addLogCategory {}", "addLogCategory { bless {}, 'Slim::Utils::Log' }") + r"""
            our @told; sub Slim::Utils::Log::error { push @told, $_[1] }
            $p->initPlugin;
            print encode_json(\@told);"""
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "hifi_pipeline/effect_rules.json"
            file.parent.mkdir()
            for content in (None, "", "{", "[]", "{}"):
                if content is not None:
                    file.write_text(content)
                self.assertEqual(answers({}, {"wta_upsampler": {**ON, "mode": "pcm768"}}, {"peq": {"enabled": False}}, HIFI_DSP_SCRIPTS=tmp), [NEEDED] * 3, content)
                told = run_perl("log", code=code, HIFI_DSP_SCRIPTS=tmp)
                self.assertEqual((len(told), str(file) in told[0]), (1, True), content)
            shutil.copy(REPO / "scripts/hifi_pipeline/effect_rules.json", file)
            self.assertEqual([answers({}, HIFI_DSP_SCRIPTS=tmp), run_perl("log", code=code, HIFI_DSP_SCRIPTS=tmp)], [[NATIVE], []])

    def test_an_effect_that_is_gone_matters_only_while_it_is_on(self):
        up, catalog = {"wta_upsampler": {**ON, "mode": "pcm768"}}, [*CATALOG, {"id": "mine", "engine": "cmd", "config": {"command": ["tool"]}}]
        off, on = {"enabled": False, "level": 3}, {"enabled": True, "level": 3}
        self.assertEqual(answers({"gone": off}, {"gone": {}}, {**up, "gone": off}, {**up, "gone": on}, {"gone": on}, {**up, "mine": on}, {"mine": off}, catalog=catalog),
                         [NATIVE, NATIVE, ["wav 0 1"] * 2, NEEDED, NEEDED, ["wav 0 1"] * 2, NATIVE])

    def test_an_effect_without_a_file_or_arguments_does_nothing(self):
        """DSD stays as it is. Whether a file that is named is there shows only when it plays."""
        keys = {"peq": "file", "room_fir": "wav", "camilladsp": "config_yml", "sox_chain": "args", "own_sox": "args", "own_cmd": "command"}
        own = [{"id": "own_sox", "engine": "sox"}, {"id": "own_cmd", "engine": "cmd"}]

        def told(named, *presets):
            return answers(*presets, catalog=[{**e, **({"config": {keys[e["id"]]: named}} if e["id"] in keys else {})} for e in [*CATALOG, *own]])

        alone = [{fid: ON} for fid in keys]
        for nothing in ("", None, "  "):
            self.assertEqual(told(nothing, *alone), [NATIVE] * 6, repr(nothing))
        self.assertEqual(told("/not/there", *alone), [NEEDED] * 6)
        self.assertEqual(told([], {"own_cmd": ON}) + told(["tool"], {"own_cmd": ON}), [NATIVE, NEEDED])
        self.assertEqual(answers({"own_sox": ON}, {"own_cmd": ON}, catalog=[*CATALOG, *own]), [NATIVE] * 2)
        # as shipped, and where the catalogue does not list them: no room correction and no arguments for SoX
        for catalog in (CATALOG, []):
            self.assertEqual(answers(*({fid: ON} for fid in list(keys)[:4]), catalog=catalog), [NEEDED, NATIVE, NEEDED, NATIVE])
        # It still does not go together with what the pipeline refuses beside it, and its settings still have to be right.
        self.assertEqual(told("", {"room_fir": ON, "brir": ON}, {"sox_chain": ON, "declip_restore": ON}, {"peq": {**ON, "mode": "x"}}, {"peq": ON, "pass_h2": ON}), [NEEDED] * 4)


if __name__ == "__main__":
    unittest.main()
