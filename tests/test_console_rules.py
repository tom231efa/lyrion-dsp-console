#!/usr/bin/env python3
"""What the console makes of the rules of the effects: how a file is read and stored, and what it says of a refused one.

    python3 -m unittest tests.test_console_rules
"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.test_effect_schema import ON, effective_rules, effect_rules, storage, stored, validation, web_constants
from dsp_app import i18n

CATALOG = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]


def read(effects: dict, catalog: list[dict] = CATALOG, **preset) -> dict:
    """A preset as the console reads it from the file."""
    data = {"version": web_constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": {"name": "p", **preset, "effects": effects}}}
    return storage._prepare_config_in_memory(catalog, json.dumps(data).encode(), True)[0]["presets"]["p"]


def catalog_with(fid: str, **more) -> list[dict]:
    return [{**item, **more} if item["id"] == fid else item for item in CATALOG]


class StoredTest(unittest.TestCase):
    def test_nothing_is_written_that_goes_without_saying(self):
        """So a preset can go back to a version that does not know the setting."""
        up = {**ON, "window": "kaiser"}
        self.assertEqual([stored({"wta_upsampler": {**up, "beta": beta}})["wta_upsampler"].get("beta") for beta in (22, 22.0, 18)], [None, None, 18.0])
        self.assertNotIn("load", stored({"otl_hd820": ON})["otl_hd820"])
        self.assertNotIn("style", stored({"rme_loudness": ON})["rme_loudness"])

    def test_a_preset_without_headroom_has_none(self):
        """As it plays."""
        self.assertEqual([read({})["headroom_db"], read({}, headroom_db=-3)["headroom_db"]], [0.0, -3.0])
        for wrong in (None, "0", True, 1, -24.5):
            self.assertRaises(ValueError, read, {}, headroom_db=wrong)

    def test_the_catalogue_has_no_say_in_what_is_usual(self):
        """Or the page would show another value than the one that plays. Only an equaliser in use keeps what its catalogue says."""
        option = {"key": "mode", "default": "linear", "choices": [{"value": "linear"}, {"value": "minimum"}]}
        self.assertEqual([read({"peq": st}, catalog_with("peq", options=option))["effects"]["peq"]["mode"] for st in (ON, {}, {**ON, "mode": "minimum"})],
                         ["linear", "minimum", "minimum"])
        for other in ({}, {**option, "default": "loud"}):
            self.assertEqual(read({"peq": ON}, catalog_with("peq", options=other))["effects"]["peq"]["mode"], "minimum")
        for fid, key, other in (("dsd_plus", "mode", "dsd-50k"), ("crossfeed", "level", "high"), ("deemphasis", "mode", "linear")):
            now = read({fid: ON}, catalog_with(fid, options={"key": key, "default": other}))["effects"][fid]
            self.assertEqual(now[key], effect_rules.EFFECTS[fid]["settings"][key]["default"])

    def test_an_effect_of_the_user_keeps_its_one_setting(self):
        option = {"key": "kind", "default": "a", "choices": [{"value": "a"}, {"value": "b"}]}
        own = {"id": "mine", "name": "Mine", "engine": "cmd", "options": option}
        catalog = [*catalog_with("sox_chain", options={"key": "size", "default": "9"}), own]
        self.assertEqual([read({}, catalog)["effects"][fid] for fid in ("mine", "sox_chain")], [{"enabled": False, "kind": "a"}, {"enabled": False, "size": "9"}])
        now = read({"mine": {**ON, "kind": "b"}, "sox_chain": {**ON, "size": "x"}}, catalog)["effects"]
        self.assertEqual([now["mine"], now["sox_chain"]], [{**ON, "kind": "b"}, {**ON, "size": "x"}])
        validation._validate_preset_switch_rules("p", "p", now, catalog)
        with self.assertRaisesRegex(ValueError, "Clipping repair cannot be enabled with “Mine”, “SoX extension chain”"):
            validation._validate_preset_switch_rules("p", "p", {**now, "declip_restore": ON}, catalog)
        sounds = [effective_rules.effective_dsp_signature({"default_preset": "p", "presets": {"p": {"effects": {"mine": {**ON, "kind": kind}}}}}, "") for kind in "ab"]
        self.assertNotEqual(*sounds)
        for wrong in ({"mine": {**ON, "kind": "c"}}, {"mine": {**ON, "more": 1}}, {"mine": []}, {"sox_chain": {**ON, "size": 5}}, {"camilladsp": {**ON, "more": 1}}):
            self.assertRaises(ValueError, read, wrong, catalog)


class HeardTest(unittest.TestCase):
    """Which changes reach the music that plays, which then starts anew at its place."""

    @staticmethod
    def sound(effects: dict) -> dict:
        return effective_rules.effective_dsp_signature({"default_preset": "p", "presets": {"p": {"effects": stored(effects)}}}, "")

    def test_an_effect_is_switched_whether_its_file_is_there_or_not(self):
        """What plays may have begun with the file, and switching its effect off and on again is how a change of it is heard at once."""
        with tempfile.TemporaryDirectory() as box:
            (rules := Path(box, "peq.txt")).write_text("Filter 1: OFF PK Fc 1000 Hz Gain 3 dB Q 1\n")
            (catalogue := Path(box, "effects.json")).write_text(json.dumps({"effects": catalog_with("peq", config={"file": str(rules)})}))
            with mock.patch.object(web_constants, "EFFECTS_FILE", catalogue):
                for fid, st in (("peq", {}), ("room_fir", {}), ("camilladsp", {}), ("headphone_target", {"model": "gone"}), ("brir", {"room": "custom", "wav_file": "gone.wav"})):
                    self.assertNotEqual(self.sound({fid: {**ON, **st}}), self.sound({fid: {**st, "enabled": False}}), fid)

    def test_a_filter_style_without_its_file_is_not_the_automatic_filter(self):
        gone, automatic, other = (self.sound({"wta_upsampler": {**ON, "window": window}}) for window in ("style:gone", "wta", "style:gone-too"))
        self.assertEqual(len({json.dumps(sound) for sound in (gone, automatic, other)}), 3)


class RefusedTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.use, "en")

    def refusal(self, call, *args) -> list[str]:
        out = []
        for lang in ("en", "zh_CN"):
            i18n.use(lang)
            with self.assertRaises(ValueError) as caught:
                call(*args)
            out.append(str(caught.exception))
        return out

    def test_combinations(self):
        frame = ["Preset “p” (p): ", "方案「p」（p）："]
        for effects, *told in (
                (("chord_voicing",), "WTA filter voicing requires Long-tap upsampling to be enabled", "WTA 滤波调音需与超长抽头升频同时启用"),
                (("analog_tape", "turntable_vinyl"), "“Classic vinyl turntable”, “Reel-to-reel tape” cannot be enabled together", "「经典黑胶唱机」、「开盘磁带模拟」不能同时启用"),
                (("brir", "crossfeed"), "Binaural room (BRIR) cannot be active with “Headphone crossfeed”", "双耳房间模拟不能与「耳机交叉馈送」同时生效"),
                (("room_fir", "crossfeed", "otl_hd820"), "Headphone effects “Headphone crossfeed”, “OTL tube headphone amp” and speaker effects “Room correction” cannot be enabled together",
                 "耳机效果器「耳机交叉馈送」、「OTL 胆机耳放」与音箱效果器「房间声学校准」不能同时启用")):
            with self.subTest(effects):
                got = self.refusal(validation._validate_preset_switch_rules, "p", "p", stored({fid: ON for fid in effects}))
                self.assertEqual(got, [a + b for a, b in zip(frame, told)])

    def test_every_rule_for_saving_has_its_sentence(self):
        for rule in effect_rules.RULES["conflicts"]:
            if rule.get("at") != "play":
                shown = i18n.table("zh_CN")[rule["text"]].format(effects="「甲」", first="「乙」", others="「丙」", style="丁")
                self.assertNotRegex(shown, r"[{}。]")

    def test_settings(self):
        for effects, *told in (
                ({"wta_upsampler": {**ON, "taps": 5}}, "presets.p.wta_upsampler.taps is out of the valid range [26368, 33554432]", "presets.p.wta_upsampler.taps 超出有效范围 [26368, 33554432]"),
                ({"linkwitz_transform": {"q0": 9}}, "presets.p.linkwitz_transform.q0 is out of the valid range [0.2, 5]", "presets.p.linkwitz_transform.q0 超出有效范围 [0.2, 5]"),
                ({"quartet_eq": {"gains": [1]}}, "presets.p.quartet_eq.gains must contain 10 numbers", "presets.p.quartet_eq.gains 必须为 10 个数值"),
                ({"brir": {**ON, "room": "custom"}}, "presets.p.brir.wav_file is required here", "presets.p.brir.wav_file 在当前设置下不能为空"),
                ({"tube_300b": {"x": 1}}, "presets.p.tube_300b contains unknown settings: x", "presets.p.tube_300b 包含未知设置：x")):
            with self.subTest(effects):
                self.assertEqual(self.refusal(stored, effects), told)


if __name__ == "__main__":
    unittest.main()
