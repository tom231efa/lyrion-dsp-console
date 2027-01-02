#!/usr/bin/env python3
"""The DSD modulators on the page and in the tip of the toolbar button: those of the rules, and those that are files. Needs aiohttp
and Node.

    python3 -m unittest tests.test_page_modulators
"""

import re
import shutil
import unittest

from tests import test_live_text
from tests.test_live_text import CATALOG, live_api, page

FILES = [{"id": "low-noise", "name": "低噪声", "short": "低噪声", "group": "", "own": False},
         {"id": "lab", "name": "From the lab", "short": "Lab", "group": "Trials", "own": False},
         {"id": "mine", "name": "Mine <b>", "short": "Mine", "group": "", "own": True}]


@unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
class ModulatorPageTest(unittest.TestCase):
    def test_menu(self):
        """Without its file, a modulator shows as the one that plays instead."""
        cards = page("""(cases, catalog) => cases.map(([dsd_modulators, dsd_modulator]) => {
            STATE = {config: {presets: {p: {effects: {}}}}, effects_catalog: catalog, dsd_modulators}; ACTIVE_PRESET = 'p';
            return renderEffectBody(catalog.find(e => e.id === 'wta_upsampler'), {enabled: true, mode: 'dsd512', dsd_modulator});
        })""", [[FILES, "low-noise"], [FILES, "clans-5"], [FILES, "mine"], [FILES, "gone"], [[], "low-noise"], [None, "gone"]], CATALOG)
        menus = [re.search(r'data-key="dsd_modulator"[^>]*>(.*?)</select>', card, re.S)[1] for card in cards]
        self.assertEqual(re.sub(' ?(selected)?>', '>', menus[0]), '<option value="clans-7">CLANS-7 · 7 阶</option><option value="clans-5">CLANS-5 · 5 阶</option>'
                         '<option value="low-noise">低噪声</option><optgroup label="Trials"><option value="lab">From the lab</option></optgroup>'
                         '<optgroup label="自定义"><option value="mine">Mine &lt;b&gt;</option></optgroup>')
        self.assertEqual([re.findall('value="([^"]+)" selected', menu) for menu in menus], [["low-noise"], ["clans-5"], ["mine"], ["low-noise"], ["clans-7"], ["clans-7"]])

    def test_signal_chain(self):
        """A file needs a whole ratio of the two rates, which a source of 37.8 kHz does not give."""
        chains = page("""(cases, catalog, dsd_modulators) => cases.map(([dsd_modulator, rate, mode]) => {
            STATE = {config: {}, effects_catalog: catalog, dsd_modulators}; ACTIVE_PRESET = 'p'; PLAYING_SOURCE = {preset: 'p', rate};
            return computeActiveChain({effects: {wta_upsampler: {enabled: true, mode, dsd_modulator, window: 'p20', taps: 1048576}}})[0];
        })""", [["low-noise", 44100, "dsd512"], ["lab", 192000, "dsd256"], ["gone", 8000, "dsd512"], ["clans-5", 44100, "dsd512"], ["lab", 37800, "dsd512"], ["clans-5", 37800, "dsd512"],
                ["low-noise", 44100, "pcm768"]], CATALOG, FILES)
        self.assertEqual(chains, [f"1M P20 · {out}" for out in ("DSD512 低噪声", "DSD256 Lab", "DSD512 低噪声", "DSD512 CLANS-5", "DSD512 CLANS-7", "DSD512 CLANS-5", "705.6k")])

    def test_name_while_it_plays(self):
        route = {"kind": "hyper", "format": "dsf", "out_rate": 705600, "dsd_out_rate": 22579200}
        named, plain = {**route, "dsd_modulator": "low-noise", "modulator_name": "低噪声"}, {**route, "dsd_modulator": "clans-7"}
        said = page("routes => routes.map(route => liveOutputText(route, null).replaceAll('\\u00a0', ' '))", [named, plain, {**named, "kind": "slice_dsf"}])
        self.assertEqual(said, ["DSD512 DSF · 低噪声（PCM 705.6 kHz）", "DSD512 DSF · CLANS-7（PCM 705.6 kHz）", "DSD512 DSF 切片直通（PCM 705.6 kHz）"])
        tips = [tip.splitlines()[0] for _, tip in test_live_text.LiveTextTest.button(self, [{"route": r, "track": {"samplerate": 44100}, "telemetry": None, "fresh": False} for r in (named, plain)])]
        self.assertEqual(tips, ["输出：44.1k → DSD512 DSF · 低噪声", "输出：44.1k → DSD512 DSF · CLANS-7"])

    def test_the_setting_outlives_its_file(self):
        """Only the menu shows what plays instead: with the file back in its place, the preset uses it again. Files that come meanwhile are offered."""
        got = page("""async (catalog, files) => {
            for (const name of ['renderAll', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab', 'toast',
                                'hideRecoveryBanner', 'updateTabIndicator', 'startLiveMonitor', 'fetchBrirFiles'])
                globalThis[name] = () => {};
            const p = {name: 'p', headroom_db: -4.5, effects: {wta_upsampler: {enabled: true, mode: 'dsd512', dsd_modulator: 'mine'}}}, config = {default_preset: 'p', presets: {p}, players: {}};
            let dsd_modulators = files.slice(0, 1);
            globalThis.fetch = async () => ({ok: true, json: async () => ({config: JSON.parse(JSON.stringify(config)), effects_catalog: catalog, dsd_modulators})});
            load('app_controller.js');
            await new Promise(done => setImmediate(done));
            setEffectField('wta_upsampler', 'mode', 'dsd256');
            const up = () => STATE.config.presets.p.effects.wta_upsampler, seen = [[up().mode, up().dsd_modulator, playedModulator(up().dsd_modulator)]];
            dsd_modulators = files;
            await refreshState(false, EDIT_REV - 1); // edited again while it saved
            return [...seen, [up().mode, up().dsd_modulator, playedModulator(up().dsd_modulator)]];
        }""", CATALOG, FILES)
        self.assertEqual(got, [["dsd256", "mine", "low-noise"], ["dsd256", "mine", "mine"]])


if __name__ == "__main__":
    unittest.main()
