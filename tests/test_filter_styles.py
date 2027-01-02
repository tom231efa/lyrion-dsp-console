#!/usr/bin/env python3
"""Filter styles that are files: found, named, checked and handed on without anything but the file. The last class needs aiohttp and Node."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from tests import test_effect_schema as schema  # noqa: F401  (sets up the paths)
from tests import test_live_text, test_panel
from tests.test_effect_rules import PERL
from dsp_app import constants as web_constants, effective_rules, i18n, validation
from dsp_app import filter_styles as web_styles
from hifi_pipeline import constants, filter_styles, menu_files, settings

UP = {"enabled": True, "mode": "pcm192", "taps": 1048576, "window": "style:mild", "shaper": "auto", "dsd_modulator": "clans-7"}


def resolved(**changes):
    return schema.resolve({"wta_upsampler": {**UP, **changes}})


class Folders(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.shipped, self.own = Path(box.name) / "shipped", Path(box.name) / "own"
        for name, folder in (("shipped_dir", self.shipped), ("own_dir", self.own)):
            folder.mkdir()
            patch = mock.patch.object(filter_styles.FILES, name, str(folder))
            patch.start()
            self.addCleanup(patch.stop)


class FilesTest(Folders):
    def test_only_plain_names_reach_the_file_system(self):
        for window in ("style:", "style:../mild", "style:a/b", "style:Mild", "style:mild.txt", "style:-a", "style:a\n", "style:" + "a" * 33, "mild", None, 5, ["style:a"]):
            with self.subTest(window):
                self.assertFalse(filter_styles.is_style(window))
                self.assertEqual(filter_styles.file_of(window), "")
        self.assertTrue(filter_styles.is_style("style:" + "a" * 32))

    def test_a_file_is_offered_as_soon_as_it_is_there(self):
        (self.shipped / "wide.txt").write_text("order 20\nname Wide\n")
        (self.shipped / "mild.txt").write_text("order 3\nname Mild\n")
        (self.own / "mine.txt").write_text("name Mine\n")
        for ignored in ("notes.md", "Upper.txt", ".hidden.txt"):
            (self.own / ignored).write_text("name x\n")
        (self.own / "folder.txt").mkdir()
        (self.own / "huge.txt").write_text("#" * (menu_files.MAX_BYTES + 1))
        self.assertEqual([(w, own) for w, _, own in filter_styles.FILES.listed()], [("style:mild", False), ("style:wide", False), ("style:mine", True)])
        (self.own / "wide.txt").write_text("name My own\n")
        self.assertEqual(filter_styles.file_of("style:wide"), str(self.own / "wide.txt"))
        self.assertEqual([(w, own) for w, _, own in filter_styles.FILES.listed()], [("style:mild", False), ("style:mine", True), ("style:wide", True)])
        (self.own / "wide.txt").unlink()
        self.assertEqual(filter_styles.file_of("style:wide"), str(self.shipped / "wide.txt"))

    def test_a_file_that_goes_away_meanwhile_is_not_there(self):
        for folder in (self.shipped, self.own):
            (folder / "wide.txt").write_text("name Wide\n")
        look = os.path.getsize

        def gone(path):
            if Path(path).parent == self.own:
                raise FileNotFoundError(path)
            return look(path)

        with mock.patch.object(menu_files.os.path, "getsize", gone):
            self.assertEqual(filter_styles.file_of("style:wide"), str(self.shipped / "wide.txt"))
            self.assertEqual([own for _, _, own in filter_styles.FILES.listed()], [False])

    def test_words_are_apart_as_the_engine_sees_it(self):
        path = self.own / "tabs.txt"
        path.write_text("fir\t1\n\tname\t My \t own\nat-1x\t0\nshort\n")
        self.assertEqual(menu_files.about(str(path)), {"name": "My own", "at-1x": "0", "short": ""})
        path.write_text("name Mine\n", encoding="utf-8-sig")  # as some editors store it
        self.assertEqual(menu_files.about(str(path)), {"name": "Mine"})

    def test_folders_need_not_exist(self):
        self.own.rmdir(), self.shipped.rmdir()
        self.assertEqual(filter_styles.FILES.listed(), [])
        self.assertEqual(filter_styles.file_of("style:mild"), "")

    def test_names_come_from_the_file_in_the_language_of_the_page(self):
        self.addCleanup(i18n.use, "en")
        (self.shipped / "mild.txt").write_text("# name Not this\n  name   Mild   and soft \nname.zh 柔和\nshort Mild\nspan 32\nname Second\n", encoding="utf-8")
        (self.own / "bare.txt").write_bytes(b"\xff\xfe\x00name\n")
        path = filter_styles.file_of("style:mild")
        self.assertEqual(menu_files.about(path), {"name": "Mild and soft", "name.zh": "柔和", "short": "Mild"})
        for lang, long, short in (("en", "Mild and soft", "Mild"), ("zh_CN", "柔和", "Mild")):
            i18n.use(lang)
            self.assertEqual(web_styles.in_own_words(menu_files.about(path), "name"), long)
            self.assertEqual(web_styles.title("style:mild"), short)
        self.assertEqual([web_styles.title(w) for w in ("style:bare", "style:gone", "fluency")], ["bare", "gone", "Fluency"])

    def test_what_plays_keeps_the_name_that_its_file_had(self):
        self.addCleanup(i18n.use, "en")
        (self.shipped / "mild.txt").write_text("name Mild one\nname.zh 柔和\ngroup House\nshort Mild\norder 3\n" + "".join(f"name.x{chr(97 + k // 26)}{chr(97 + k % 26)} y\n" for k in range(90)), encoding="utf-8")
        told = json.loads(json.dumps(menu_files.names_of(filter_styles.file_of("style:mild"))))
        self.assertEqual((len(told), told["name"], told["name.zh"], told["short"]), (24, "Mild one", "柔和", "Mild"))
        self.assertEqual(menu_files.names_of(str(self.shipped / "gone.txt")), {})
        (self.shipped / "mild.txt").write_text("name Later\n")
        route = {"filter_names": web_styles.known_names(told)}
        for lang, shown in (("en", "Mild"), ("zh_CN", "Mild")):
            i18n.use(lang)
            self.assertEqual(web_styles.with_title({"window": "style:mild", "x": 1}, route), {"window": "style:mild", "x": 1, "window_name": shown})
        self.assertEqual(web_styles.with_title({"window": "style:mild"}, {"filter_names": {"name": "Mild", "name.zh": "柔和"}})["window_name"], "柔和")
        for less in (None, {}, {"filter_names": {}}):
            self.assertEqual(web_styles.with_title({"window": "style:mild"}, less)["window_name"], "mild")
        for other in (None, {}, {"window": "wta"}):  # as when the engine could not use the file
            self.assertIs(web_styles.with_title(other, route), other)
        for odd in (None, [], "x", {"name": 5}, {"name": "a" * 81}, {"name": "a\nb"}, {"order": "3"}, {"name." + "a" * 9: "x"}, {f"name.{'a' * k}": "x" for k in range(1, 30)}):
            self.assertEqual(web_styles.known_names(odd), {})

    def test_the_pipeline_hands_the_file_to_the_engine(self):
        (self.shipped / "mild.txt").write_text("name Mild\n")
        fx = resolved()
        self.assertEqual((fx.of("wta_upsampler", "window"), fx.up_style), ("style:mild", str(self.shipped / "mild.txt")))
        self.assertIn(fx.up_style, settings.files_of(fx))
        with mock.patch.object(constants, "tell") as said:  # it plays all the same
            fx = resolved(window="style:gone")
        self.assertEqual((fx.of("wta_upsampler", "window"), fx.up_style), ("wta", ""))
        self.assertTrue(said.called)
        self.assertEqual(resolved(window="fluency").up_style, "")
        with self.assertRaises(ValueError):
            resolved(window="style:../mild")


class RulesTest(unittest.TestCase):
    """Whether there is such a file is no question of the settings, which may come from another machine."""

    def test_all_layers_accept_the_same_names(self):
        windows = ["style:mild", "style:a-1", "style:" + "a" * 32, "style:" + "a" * 33, "style:", "style:A", "style:a.b", "style:a/b", "style:-a", "style:a\n", "Style:a", "mild"]
        cases = [{"wta_upsampler": {**UP, "window": w}} for w in windows]
        plugin = [bool(r["valid"]["wta_upsampler"]) for r in schema.run_perl("", cases, PERL)]
        self.assertEqual(plugin, [True] * 3 + [False] * 9)
        self.assertEqual([schema.accepted(schema.resolve, c) for c in cases], plugin)
        catalog = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]
        configs = [{"version": web_constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": -3.0, "effects": c}}} for c in cases]
        self.assertEqual([schema.accepted(validation.validate_and_sanitize_config, c, catalog) for c in configs], plugin)
        stored = validation.validate_and_sanitize_config(configs[0], catalog)["presets"]["p"]["effects"]["wta_upsampler"]
        self.assertEqual(stored["window"], "style:mild")

    def test_not_with_the_voicing_of_the_chord_filters(self):
        effects = {"wta_upsampler": UP, "chord_voicing": {"enabled": True, "voicing": "wta-warm"}}
        with self.assertRaisesRegex(ValueError, "with the mild filter style"):
            validation._validate_preset_switch_rules("p", "p", effects)
        validation._validate_preset_switch_rules("p", "p", {**effects, "wta_upsampler": {**UP, "window": "wta"}})

    def test_length_is_not_a_setting_of_such_a_filter(self):
        for file, same in (("/a/mild.txt", True), ("", False)):  # without the file it is one of that which plays
            with self.subTest(file), mock.patch.object(effective_rules, "file_of", return_value=file):
                signature = [effective_rules.effective_dsp_signature({"default_preset": "p", "presets": {"p": {"effects": {"wta_upsampler": {**UP, "taps": taps}}}}}, "", []) for taps in (1048576, 4194304)]
                self.assertEqual(signature[0] == signature[1], same)


ENGINE = """#!/bin/sh
echo "$*" >> "$0.calls"
for a; do case $a in *bad.txt) echo "bad.txt: no span" >&2; exit 1;; *slow.txt) kill -9 $$;; esac; done
echo '{"step_hz": 50, "db": [0, -1, -3], "span": 16, "delay": 8}'
"""


@unittest.skipUnless(test_panel.api and shutil.which("node"), "needs aiohttp and Node")
class PageTest(unittest.IsolatedAsyncioTestCase, Folders):
    client = test_panel.PanelTest.client

    async def asyncSetUp(self):
        await test_panel.PanelTest.asyncSetUp(self)
        from dsp_app import filter_styles_api
        filter_styles_api._ANSWERS.clear(), filter_styles_api._LOGGED.clear()
        engine = self.box / "engine"
        engine.write_text(ENGINE)
        engine.chmod(0o700)
        patch = mock.patch.object(web_constants, "HYPER_SINC_BIN", engine)
        patch.start()
        self.addCleanup(patch.stop)
        (self.box / "profiles.json").unlink()
        (self.shipped / "mild.txt").write_text("name Mild one\nname.zh 柔和\ngroup Experimental\ngroup.zh 实验性\nshort Mild\nat-1x 88200\n", encoding="utf-8")
        for name in ("bad", "good", "slow"):
            (self.own / f"{name}.txt").write_text(f"name My {name}\n")
        (self.own / "Not so.txt").write_text("name Not so\n")

    def calls(self):
        log = self.box / "engine.calls"
        return log.read_text().splitlines() if log.exists() else []

    async def test_menu_and_curve(self):
        from dsp_app import filter_styles_api
        client = await self.client()
        with contextlib.redirect_stderr(io.StringIO()) as log:
            styles = (await (await client.get("/api/state")).json())["filter_styles"]
        self.assertEqual([(s["id"], s["name"], s["short"], s["group"], s["own"]) for s in styles], [
            ("style:mild", "柔和", "Mild", "实验性", False), ("style:good", "My good", "My good", "", True), ("style:slow", "My slow", "My slow", "", True)])
        self.assertEqual(sorted(log.getvalue().splitlines()), [f"[dsp_panel] filter file {self.own / name}" for name in (
            "Not so.txt: its name is not allowed, it cannot be read, or it is larger than 256 KiB", "bad.txt: bad.txt: no span", "slow.txt: exit code -9")])
        self.assertEqual(len(self.calls()), 3)  # the shipped ones need no check
        with contextlib.redirect_stderr(mock.Mock(write=mock.Mock(side_effect=OSError("no space left")))):
            filter_styles_api._LOGGED.clear()
            self.assertEqual((await client.get("/api/state")).status, 200)
        self.assertEqual(len(self.calls()), 4)  # what was stopped is tried again
        with contextlib.redirect_stderr(io.StringIO()) as log:
            await client.get("/api/state")
        self.assertEqual((len(self.calls()), log.getvalue()), (5, ""))  # said once
        good = self.own / "good.txt"
        before = good.stat()
        good.write_text("name Changes\n")  # as long as it was, and with its old date
        os.utime(good, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual((good.stat().st_size, good.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))
        await client.get("/api/state")
        self.assertEqual(len(self.calls()), 7)

        ask = {"style": "style:mild", "rate": 44100, "ratio": 8}
        self.assertEqual((await client.post("/api/styles/response", json={**ask, "style": "style:slow"})).status, 503)
        reply = await client.post("/api/styles/response", json=ask)
        self.assertEqual((reply.status, await reply.json()), (200, {"ok": True, "step_hz": 50, "db": [0, -1, -3], "span": 16, "delay": 8}))
        self.assertEqual(self.calls()[-1], f"--in-rate 44100 --ratio 8 --window style:mild --style-file {self.shipped / 'mild.txt'} --style-response")
        before = len(self.calls())
        self.assertEqual((await client.post("/api/styles/response", json=ask)).status, 200)
        self.assertEqual((await client.post("/api/styles/response", json={**ask, "style": "style:bad"})).status, 422)
        for change, status in (({"style": "style:gone"}, 404), ({"style": "style:../mild"}, 400), ({"style": "wta"}, 400), ({"rate": 44101}, 400), ({"rate": 44100.0}, 400),
                               ({"ratio": 3}, 400), ({"ratio": True}, 400), ({"more": 1}, 400)):
            with self.subTest(change):
                self.assertEqual((await client.post("/api/styles/response", json={**ask, **change})).status, status)
        self.assertEqual((await client.post("/api/styles/response", json=ask, headers={"Origin": "http://elsewhere"})).status, 403)
        self.assertEqual((await client.post("/api/styles/response", data=b"{}")).status, 415)
        self.assertEqual(len(self.calls()), before + 1)

        script = """async (styles, answer) => {
            STATE = {filter_styles: styles}; let drawn = 0; const asked = [];
            renderCurveSvg = () => { ++drawn; };
            fetch = async (url, options) => { asked.push([url, JSON.parse(options.body)]); return {ok: true, json: async () => answer}; };
            const up = {enabled: true, window: 'style:mild'}, at = f => interpMagDb(f, up, 44100, 8), menu = filterMenuHtml('style:mild'), card = win => renderEffectBody({id: 'wta_upsampler', engine: 'builtin_upsampler'}, {...up, window: win});
            const reply = fetch; fetch = async (...ask) => { await reply(...ask); return {ok: false, status: 503}; };
            at(75); await new Promise(done => setTimeout(done)); fetch = reply;
            const first = at(75); at(80); await new Promise(done => setTimeout(done));
            return {menu, first, asked, drawn, later: [25, 50, 75, 100, 5000].map(at), off: interpMagDb(75, up, 44100, 1), works: [[44100, 1], [44100, 2], [88200, 1]].map(([fs, ratio]) => worksAt('style:mild', fs, ratio)),
                labels: ['style:mild', 'style:gone', 'nos', 'p20'].map(w => filterLabel(w, 1048576)),
                voicing: ['style:mild', 'nos', 'wta', 'gauss150'].map(takesVoicing), played: ['style:mild', 'style:bad', 'style:gone', 'nos'].map(playedWindow), body: card('style:mild'), without: ['style:bad', 'style:gone'].map(w => card(w) === card('wta'))}; }"""
        got = test_live_text.page(script, styles, {"ok": True, "step_hz": 50, "db": [0, -1, -3]})
        self.assertRegex(got["menu"], r'<optgroup label="实验性"><option value="style:mild" selected>柔和</option></optgroup><optgroup label="自定义"><option value="style:good" >My good</option><option value="style:slow" >My slow<')
        self.assertEqual(got["menu"].count("selected"), 1)
        self.assertEqual((got["first"], got["drawn"], got["off"]), (0, 1, 0))
        self.assertEqual([body for _, body in got["asked"]], [ask, ask])  # the first time there was no answer
        self.assertTrue(all(url.endswith("api/styles/response") for url, _ in got["asked"]))
        self.assertEqual(got["later"], [-0.5, -1, -2, -3, -3])
        self.assertEqual(got["labels"], ["Mild", "gone", "NOS", "1M P20"])
        self.assertEqual(got["works"], [False, True, True])
        self.assertEqual([s["at_1x"] for s in styles], [88200, None, None])
        self.assertEqual(got["voicing"], [False, False, True, True])
        self.assertEqual(got["played"], ["style:mild", "wta", "wta", "nos"])
        self.assertNotIn("tap-grid", got["body"])
        self.assertEqual(got["without"], [True, True])  # it looks as it plays

    def test_the_voicing_goes_with_the_filter_on_the_card(self):
        """That of a style without its file is the automatic one."""
        got = test_live_text.page("""async catalog => {
            const out = [];
            for (const name of ['renderAll', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab', 'toast',
                                'hideRecoveryBanner', 'updateTabIndicator', 'startLiveMonitor', 'fetchBrirFiles'])
                globalThis[name] = () => {};
            const p = {name: 'p', headroom_db: -4.5, effects: {}}, config = {default_preset: 'p', presets: {p}, players: {}};
            globalThis.fetch = async () => ({ok: true, json: async () => ({config, effects_catalog: catalog, filter_styles: [{id: 'style:mild'}]})});
            load('app_controller.js');
            await new Promise(done => setImmediate(done));
            for (const window of ['style:mild', 'style:gone', 'p20']) {
                p.effects = {wta_upsampler: {enabled: true, window}, chord_voicing: {enabled: false, voicing: 'wta-warm'}};
                const grey = Boolean(getEffectConflictReason(p, 'chord_voicing'));
                setEffectField('chord_voicing', 'enabled', true);
                out.push([p.effects.wta_upsampler.window, p.effects.chord_voicing.enabled, grey]);
            }
            return out;
        }""", test_live_text.CATALOG)
        self.assertEqual(got, [["style:mild", False, True], ["wta", True, False], ["p20", True, False]])


if __name__ == "__main__":
    unittest.main()
