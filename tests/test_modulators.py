#!/usr/bin/env python3
"""DSD modulators that are files: found, offered, handed to the engine and named. The engine itself is a stand-in here; the whole way with
the real one is in test_pipeline.py. The last class needs aiohttp and numpy."""

import asyncio
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tests import test_dsd_output
from tests import test_effect_schema as schema  # sets up the paths
from tests import test_panel
from tests.test_effect_rules import PERL
from dsp_app import constants as web_constants, effective_rules, filter_styles as web_styles, i18n, validation
from hifi_pipeline import constants, dsd_stream, menu_files, modulators, settings
from hifi_pipeline.constants import SignalController

UP = {"enabled": True, "mode": "dsd256", "taps": 1048576, "window": "wta", "shaper": "auto", "dsd_modulator": "low-noise"}


class Folders(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.shipped, self.own = Path(box.name) / "shipped", Path(box.name) / "own"
        for name, folder in (("shipped_dir", self.shipped), ("own_dir", self.own)):
            folder.mkdir()
            patch = mock.patch.object(modulators.FILES, name, str(folder))
            patch.start()
            self.addCleanup(patch.stop)
        (self.shipped / "low-noise.txt").write_text("dsd 1\nname Low noise\nname.zh 低噪声\norder 10\n", encoding="utf-8")


class FilesTest(Folders):
    def test_the_names_of_sox_dsd_stay_its_own(self):
        """Whatever files there are: a preset that has one of them sounds as before."""
        for name in ("clans-7", "clans-5", "mine"):
            (self.own / f"{name}.txt").write_text(f"name {name}\n")
        self.assertEqual([m for m, _, _ in modulators.FILES.listed()], ["low-noise", "mine"])
        self.assertEqual(modulators.FILES.left_out(), [str(self.own / "clans-5.txt"), str(self.own / "clans-7.txt")])
        self.assertEqual([modulators.file_of(m) for m in ("clans-7", "clans-5")], ["", ""])
        for odd in ("", "../low-noise", "a/b", "Low-noise", "low-noise.txt", "-a", "a\n", "a" * 33, None, 5, ["low-noise"]):
            with self.subTest(odd):
                self.assertFalse(modulators.is_modulator(odd))
                self.assertEqual(modulators.file_of(odd), "")

    def test_one_of_the_users_own_goes_first(self):
        self.assertEqual(modulators.file_of("low-noise"), str(self.shipped / "low-noise.txt"))
        (self.own / "low-noise.txt").write_text("name Mine\n")
        self.assertEqual(modulators.file_of("low-noise"), str(self.own / "low-noise.txt"))
        self.assertEqual(modulators.FILES.listed(), [("low-noise", str(self.own / "low-noise.txt"), True)])

    def test_they_come_with_the_program(self):
        self.assertEqual((menu_files.MenuFiles("dsd-modulators", "modulators").shipped_dir, menu_files.MenuFiles("x", "modulators").own_dir),
                         (str(schema.REPO / "dsd-modulators"), constants.DATA_DIR + "/filters/modulators"))


class SettingsTest(Folders):
    """Whether there is such a file is no question of the settings, which may come from another machine."""

    def test_all_layers_accept_the_same_names(self):
        names = ["clans-7", "clans-5", "low-noise", "a" * 32, "a" * 33, "", "Low", "a.b", "a/b", "-a", "a\n", "style:a"]
        cases = [{"wta_upsampler": {**UP, "dsd_modulator": n}} for n in names]
        plugin = [bool(r["valid"]["wta_upsampler"]) for r in schema.run_perl("", cases, PERL)]
        self.assertEqual(plugin, [True] * 4 + [False] * 8)
        self.assertEqual([schema.accepted(schema.resolve, c) for c in cases], plugin)
        catalog = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        configs = [{"version": web_constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": -3.0, "effects": c}}} for c in cases]
        self.assertEqual([schema.accepted(validation.validate_and_sanitize_config, c, catalog) for c in configs], plugin)
        stored = validation.validate_and_sanitize_config(configs[3], catalog)["presets"]["p"]["effects"]["wta_upsampler"]
        self.assertEqual(stored["dsd_modulator"], "a" * 32)  # there is no such file

    def test_it_counts_only_for_dsd(self):
        def signature(**changes):
            return effective_rules.effective_dsp_signature({"default_preset": "p", "presets": {"p": {"effects": {"wta_upsampler": {**UP, **changes}}}}}, "", [])
        self.assertNotEqual(signature(), signature(dsd_modulator="clans-7"))
        self.assertNotEqual(signature(), signature(dsd_modulator="mine"))
        self.assertEqual(signature(mode="pcm768"), signature(mode="pcm768", dsd_modulator="clans-7"))
        files = [schema.resolve({"wta_upsampler": {**UP, **changes}}).modulator_file for changes in ({}, {"dsd_modulator": "clans-7"}, {"dsd_modulator": "gone"}, {"mode": "pcm768"}, {"enabled": False})]
        self.assertEqual(files, [str(self.shipped / "low-noise.txt"), "", "", "", ""])

    def test_a_join_hears_of_another_file(self):
        """It was one sound only if both conversions had the same modulator, which matters where there is DSD."""
        song = self.own.parent / "song"
        song.write_bytes(b"x")

        def sound(out_fmt, text, chosen="low-noise"):
            (self.shipped / "low-noise.txt").write_text(text)
            now = settings.Settings(settings.Order("", "", "", out_fmt, 16, 0), "p", {"wta_upsampler": {**UP, "dsd_modulator": chosen}}, web_constants.DEFAULT_EFFECTS_CATALOG["effects"], 0.0, False, 0, 0)
            return settings.sound_of(now, str(song), (44100, "flc", False, False, 2))

        self.assertEqual(sound("dsf", "a"), sound("dsf", "a"))
        self.assertNotEqual(sound("dsf", "a"), sound("dsf", "b"))
        self.assertEqual(sound("flc", "a"), sound("flc", "b"))
        self.assertEqual(sound("dsf", "a", "clans-7"), sound("dsf", "b", "clans-7"))


@unittest.skipUnless(test_dsd_output.np is not None, "needs numpy")
class StageTest(Folders):
    dsf_plan = test_dsd_output.DsdOutputTest.dsf_plan

    def setUp(self):
        super().setUp()
        self.box = self.own.parent
        self.file = str(self.shipped / "low-noise.txt")

    def plan(self, chosen, mode="dsd256", on=True, join=None, **changed):
        effects = {"wta_upsampler": {"mode": mode, "dsd_modulator": chosen}} if on else {}
        with self.dsf_plan(on=effects, modulator_file=modulators.file_of(chosen), **changed) as (build, _), mock.patch.object(constants, "tell") as said:
            out = build(**(join or {}))
        if out.seekable_dsf_tmp:
            self.addCleanup(Path(out.seekable_dsf_tmp).unlink, missing_ok=True)
        return out, [call.args[0] for call in said.call_args_list]

    def test_which_way_a_track_goes(self):
        """The choice, whether the modes for DSD are on, and whether the DSD rate is a whole multiple, 4 to 192 times. Nothing else."""
        engine, sox = ("low-noise", True), ("clans-7", False)
        for changed, way in (({}, engine), ({"mode": "dsd512", "out_rate": 705600}, engine), ({"chosen": "clans-7"}, sox), ({"chosen": "clans-5"}, ("clans-5", False)),
                             ({"on": False}, sox), ({"mode": "pcm768"}, sox), ({"mode": "dsd512", "out_rate": 128000, "is_441_input": False}, engine),
                             ({"out_rate": 302400, "is_441_input": False}, sox), ({"out_rate": 400000, "is_441_input": False}, sox),
                             ({"player_max_rate": 96000, "out_rate": 705600}, engine), ({"pre_stages_spec": [("cmd", ["x"])]}, engine)):
            with self.subTest(changed):
                out, said = self.plan(**{"chosen": "low-noise", **changed})
                self.assertEqual((out.dsd_modulator, bool(out.engine_dsd)), way)
                self.assertEqual((out.stage_cmd is None, said), (way[1], []))
                if out.stage_cmd:
                    self.assertEqual(out.stage_cmd[5], way[0])
                else:
                    self.assertEqual(out.engine_dsd, ["--dsd", str(out.final_dsd_rate), "--modulator-file", self.file])

    def test_without_its_file_the_engine_has_one(self):
        out, said = self.plan("gone")
        self.assertEqual((out.engine_dsd, out.stage_cmd, out.dsd_modulator), (["--dsd", "11289600"], None, ""))
        self.assertEqual(said, ["no file for the DSD modulator gone, playing with the one that the engine has of its own"])
        self.assertEqual(self.plan("gone", out_rate=302400, is_441_input=False)[1], [])  # it is not at work there

    def test_edges_and_length_are_the_same_on_both_ways(self):
        for prev, following in ((False, False), (False, True), (True, False), (True, True)):
            with self.subTest(prev=prev, next=following):
                by_engine, by_sox = (self.plan(m, join={"joined_prev": prev, "joined_next": following})[0] for m in ("low-noise", "clans-7"))
                for key in ("patch_dsf_bits", "edge_frames", "dsf_edge_bits", "final_dsd_rate", "final_wire_rate", "final_wire_bits", "seekable_dsf_tmp"):
                    self.assertEqual(getattr(by_engine, key), getattr(by_sox, key))
                self.assertEqual(by_sox.stage_cmd[-2], str(8192 * 32 * prev))  # the engine is told by --edge-frames

    def test_the_command_of_sox_dsd(self):
        """Word for word, as the sound of CLANS depends on it."""
        self.assertEqual(self.plan("clans-5", join={"joined_prev": True})[0].stage_cmd, [
            constants.SOX_DSD, "modulate", "352800", "24", "11289600", "clans-5", "262144", "-"])

    def test_the_last_stage_writes_to_the_file_and_keeps_its_pipes(self):
        """A whole track goes to a file first. The engine has it as its standard output, where it goes back to the head in the end, and
        hears the neighbours through pipes of its own."""
        bits = 32768 + 5
        path = test_dsd_output.write_dsf(self.box / "whole.dsf", test_dsd_output.np.ones((bits, 2), test_dsd_output.np.uint8), 2822400)
        want, out = path.read_bytes(), self.box / "out.dsf"
        code = """if True:
            import os, sys
            want = open(sys.argv[1], 'rb').read()
            assert sys.stdin.buffer.read() == b'track' and os.read(int(sys.argv[2]), 99) == b'neighbour'
            os.write(1, b'?' * 92 + want[92:]); os.lseek(1, 0, 0); os.write(1, want[:92])"""
        read_end, write_end = os.pipe()
        os.write(write_end, b"neighbour")
        os.close(write_end)
        with tempfile.TemporaryFile() as player, open(out, "w+b") as file, mock.patch.object(sys.stdout, "fileno", player.fileno, create=True):
            rc = dsd_stream.run_stages([[sys.executable, "-c", "print('track', end='')"], [sys.executable, "-c", code, str(path), str(read_end)]], [], SignalController(),
                                       seekable_dsf_tmp=str(out), last_out=file, expected_dsd_rate=2822400, stage_fds={1: (read_end,)})
            player.seek(0)
            self.assertEqual((rc, player.read() == want), (0, True))


class NamesTest(Folders):
    def setUp(self):
        super().setUp()
        self.addCleanup(i18n.use, "en")

    def test_what_plays_is_called_by_its_name(self):
        (self.own / "low-noise.txt").write_text("name Mine\n")
        names = {"name": "Mild one", "name.zh": "柔和", "short": "Mild"}
        for sidecar, tel, want in (
            ({"dsd_modulator": "clans-7"}, None, ("clans-7", "CLANS-7")),
            ({"dsd_modulator": "clans-5", "modulator_names": {}}, {"modulator": None}, ("clans-5", "CLANS-5")),
            ({"dsd_modulator": "mild", "modulator_names": names}, None, ("mild", "Mild")),
            ({"dsd_modulator": "mild", "modulator_names": names}, {"modulator": "mild"}, ("mild", "Mild")),
            ({"dsd_modulator": "bare", "modulator_names": {}}, {"modulator": "bare"}, ("bare", "bare")),
            ({"dsd_modulator": "mild", "modulator_names": names}, {"modulator": "low-noise", "modulator_error": "line 3"}, ("low-noise", "Low noise")),
            ({"dsd_modulator": "low-noise", "modulator_names": {"name": "Mine"}}, {"modulator": "low-noise"}, ("low-noise", "Mine")),
            ({"dsd_modulator": "low-noise", "modulator_names": {"name": "Mine"}}, {"modulator": "low-noise", "modulator_error": "x"}, ("low-noise", "Low noise")),  # not the file of the user
            ({"dsd_modulator": "", "modulator_names": {}}, {"modulator": "low-noise"}, ("low-noise", "Low noise")),  # there was no file
            ({"dsd_modulator": "", "modulator_names": {}}, None, ("", "")),
            ({}, {}, ("", "")),
            ({"dsd_modulator": "../x", "modulator_names": ["x"]}, {"modulator": "../low-noise"}, ("", "")),
        ):
            with self.subTest(sidecar, tel=tel):
                self.assertEqual(web_styles.modulator(sidecar, tel), {"dsd_modulator": want[0], "modulator_name": want[1]})
        i18n.use("zh_CN")
        self.assertEqual(web_styles.modulator({"dsd_modulator": ""}, {"modulator": "low-noise"})["modulator_name"], "低噪声")


ENGINE = """#!/bin/sh
echo "$*" >> "$0.calls"
case $2 in *bad.txt|*/own/low-noise.txt) echo "${2##*/} line 4: 2.1 is not between -2 and 2" >&2; exit 1;; *slow.txt) kill -9 $$;; esac
"""


@unittest.skipUnless(test_panel.api, "needs aiohttp and numpy")
class MenuTest(unittest.IsolatedAsyncioTestCase, Folders):
    client = test_panel.PanelTest.client

    async def asyncSetUp(self):
        await test_panel.PanelTest.asyncSetUp(self)
        from dsp_app import filter_styles_api
        filter_styles_api._ANSWERS.clear(), filter_styles_api._LOGGED.clear()
        engine = self.box / "engine"
        engine.write_text(ENGINE)
        engine.chmod(0o700)
        for patch in (mock.patch.object(web_constants, "HYPER_SINC_BIN", engine),
                      mock.patch.object(filter_styles_api, "_AT_ONCE", asyncio.Semaphore(2))):  # which belongs to the event loop that first waits for it
            patch.start()
            self.addCleanup(patch.stop)
        (self.box / "profiles.json").unlink()

    async def test_the_menu_has_those_that_the_engine_takes(self):
        (self.shipped / "other.txt").write_text("name Other one\nshort Other\ngroup House\norder 20\n")
        for name in ("bad", "good", "slow", "clans-7"):
            (self.own / f"{name}.txt").write_text(f"name My {name}\ngroup Mine\n")
        client = await self.client()
        with contextlib.redirect_stderr(io.StringIO()) as log:
            state = await (await client.get("/api/state")).json()
        self.assertEqual(state["dsd_modulators"], [
            {"id": "low-noise", "name": "低噪声", "short": "低噪声", "group": "", "own": False},
            {"id": "other", "name": "Other one", "short": "Other", "group": "House", "own": False},
            {"id": "good", "name": "My good", "short": "My good", "group": "", "own": True},
            {"id": "slow", "name": "My slow", "short": "My slow", "group": "", "own": True}])
        self.assertEqual(sorted(log.getvalue().splitlines()), [f"[dsp_panel] modulator file {self.own / name}" for name in (
            "bad.txt: bad.txt line 4: 2.1 is not between -2 and 2", "clans-7.txt: its name is not allowed, it cannot be read, or it is larger than 256 KiB", "slow.txt: exit code -9")])
        calls = (self.box / "engine.calls").read_text().splitlines()
        self.assertEqual(sorted(calls), [f"--check-modulator {self.own / name}.txt" for name in ("bad", "good", "slow")])  # the shipped ones need no check
        await client.get("/api/state")
        self.assertEqual(len((self.box / "engine.calls").read_text().splitlines()), 4)  # only what was stopped is tried again

    async def test_low_noise_stays_where_a_copy_of_it_is_bad(self):
        """The engine has that one itself and plays it. The page would show CLANS-7 if it were not there."""
        (self.own / "low-noise.txt").write_text("name Mine\n")
        client = await self.client()
        with contextlib.redirect_stderr(io.StringIO()) as log:
            state = await (await client.get("/api/state")).json()
        self.assertEqual(state["dsd_modulators"], [{"id": "low-noise", "name": "低噪声", "short": "低噪声", "group": "", "own": False}])
        self.assertIn("low-noise.txt line 4", log.getvalue())


if __name__ == "__main__":
    unittest.main()
