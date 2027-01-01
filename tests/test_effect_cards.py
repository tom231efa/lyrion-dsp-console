#!/usr/bin/env python3
"""The cards of the effects and what happens on the page while they are used. Needs aiohttp and Node.

    python3 -m unittest tests.test_effect_cards
"""

import itertools
import re
import shutil
import unittest

from tests.test_live_text import CATALOG, STATIC, live_api, page
from dsp_app import constants as web_constants, effect_defaults, validation  # noqa: E402

# The buttons of a card as the document would find them. Only the attributes in a selector count.
BUTTONS = """html => {
    const buttons = [...html.matchAll(/<button([^>]*tt-cond-btn[^>]*)>/g)].map(([, tag]) => {
        const dataset = Object.fromEntries([...tag.matchAll(/data-([\\w-]+)="([^"]*)"/g)].map(([, k, v]) => [k, v]));
        const state = {dataset, active: / active"/.test(tag)};
        return {...state, classList: {toggle(_, on) { this.owner.active = on; }}};
    });
    buttons.forEach(b => { b.classList.owner = b; });
    document.querySelectorAll = selector => buttons.filter(b => {
        const wanted = [...selector.matchAll(/\\[data-([\\w-]+)="([^"]*)"\\]/g)];
        return wanted.length && wanted.every(([, k, v]) => b.dataset[k] === v);
    });
    return () => buttons.filter(b => b.active).map(b => b.dataset.val ?? b.dataset.def);
}"""


@unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
class EffectCardTest(unittest.TestCase):
    def test_what_was_clicked_stays_where_it_is(self):
        """A card that opens above it moves the page instead; the side column is left alone."""
        moved = page("""catalog => {
            const control = top => ({tagName: 'INPUT', attributes: [{name: 'data-fx', value: 'x'}], getBoundingClientRect: () => ({top}), focus() {}});
            const before = control(300), after = control(560), side = control(400), body = document.activeElement = document.body;
            Object.assign(document.getElementById('preset-editor'), {contains: el => el === before, querySelector: () => after});
            Object.assign(document.getElementById('pane-rack'), {contains: el => el === before || el === side, querySelector: () => after});
            document.getElementById('active-svg').setAttribute = () => {};
            globalThis.CSS = {escape: s => s};
            STATE = {config: {presets: {p: {effects: {}}}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            return [before, side, body].map(focused => {
                const moved = [];
                window.scrollBy = (x, y) => moved.push(y);
                document.activeElement = focused;
                renderPresetEditor();
                return moved;
            });
        }""", CATALOG)
        self.assertEqual(moved, [[260], [], []])

    def test_page_and_server_refuse_the_same_pairs(self):
        """Or the page would save what it calls a conflict, or offer what cannot be saved."""
        on = {e["id"]: {**effect_defaults.EFFECT_DEFAULTS.get(e["id"], {}), "enabled": True} for e in CATALOG}
        pairs = [{a: on[a], b: on[b]} for a, b in itertools.combinations(on, 2)]
        issues = page("""(catalog, pairs) => {
            STATE = {config: {presets: {}}, effects_catalog: catalog};
            return pairs.map(effects => detectPresetConflicts({effects}));
        }""", CATALOG, pairs)
        for pair, shown in zip(pairs, issues):
            with self.subTest(" + ".join(pair)):
                try:
                    validation._validate_preset_switch_rules("p", "p", pair, CATALOG)
                    refused = False
                except ValueError:
                    refused = True
                self.assertEqual(refused, bool(shown), shown)
        self.assertGreater(sum(map(bool, issues)), 40)

    def test_a_room_correction_stands_where_it_is_applied(self):
        """Behind the soundstage, which mixes the channels. A preset of 1.3 may have CamillaDSP next to a room, which plays alone."""
        catalog = [{**e, "configured": True, "name": e["id"]} for e in CATALOG]
        chains, live = page("""catalog => {
            const on = {enabled: true}, xtc = {speaker_xtc: on, quartet_eq: {...on, gains: [0, 3, 0, 0]}, wta_upsampler: {...on, mode: 'pcm192', window: 'wta'}};
            STATE = {config: {presets: {}}, effects_catalog: catalog};
            const chain = effects => computeActiveChain({effects});
            return [[{...xtc, room_fir: on}, {...xtc, camilladsp: on}, {camilladsp: on, brir: on}, {camilladsp: on, brir: {...on, mix: 0}}, {camilladsp: on, room_fir: on}].map(chain),
                [[], ['camilladsp']].map(more => liveEffectNames({unreported_effects: ['quartet_eq', ...more]}, {room_conv_active: true, field_active: true, r2r_active: true, r2r_mode: 'nos'}))];
        }""", catalog)
        for chain, name in zip(chains, ("room_fir", "camilladsp")):
            self.assertEqual((len(chain), chain[2]), (4, name), chain)
        self.assertEqual([[x for x in chain if x in ("room_fir", "camilladsp")] for chain in chains[2:]], [[], ["camilladsp"], ["room_fir"]])
        for names, name in zip(live, ("room_fir", "camilladsp")):
            self.assertEqual((names[0], names[2]), ("quartet_eq", name), names)

    def test_an_effect_says_whether_it_is_set_up(self):
        """The file of the parametric equaliser exists from the start, but holds nothing until the user writes into it."""
        ids = ["peq", "room_fir", "sox_chain", "crossfeed"]
        catalog = [{**e, "configured": e["id"] in ("peq", "crossfeed"), "config_hint": f"/{e['id']}"} for e in CATALOG]
        rows, chains = page("""(catalog, ids) => {
            const rows = [], chains = [];
            for (const peq_text of ['# Filter 1: ON PK Fc 63 Hz Gain -4 dB Q 3', 'PK 1000 6 1\\nPK 2000 6 1']) for (const enabled of [false, true]) {
                const p = {effects: Object.fromEntries(ids.map(id => [id, {enabled}]))};
                STATE = {config: {presets: {p}}, effects_catalog: catalog, peq_text}; ACTIVE_PRESET = 'p';
                rows.push(ids.map(id => renderFxRow({effects: {[id]: {enabled}}}, catalog.find(e => e.id === id))));
                chains.push(computeActiveChain({effects: {peq: {enabled}}}).length);
            }
            return [rows, chains];
        }""", catalog, ids)
        badges = [[re.findall(r'<span class="badge (\w*)"[^>]*>([^<]*)', row) for row in state] for state in rows]
        off, on = [[("", "未配置")]], [[("warn", "未配置")]]
        self.assertEqual(badges, [off * 3 + [[]], on * 3 + [[]], [[("", "2")], *off * 2, []], [[("on", "2")], *on * 2, []]])
        self.assertEqual(chains, [0, 0, 0, 1])
        self.assertNotIn("已配置", "".join(rows[1]))
        self.assertIn('title="滤波规则 2 条"', rows[3][0])

    def test_chain_has_what_is_active_in_the_order_of_processing(self):
        chains = page("""(catalog, cases) => cases.map(([usable, on]) => {
            STATE = {effects_catalog: catalog.map(e => ({...e, configured: !['room_fir', 'sox_chain'].includes(e.id) || usable}))};
            const view = signalChainView({headroom_db: -4.5, effects: Object.fromEntries(on.map(id => [id, {enabled: true}]))});
            return [view.count, ...[...view.html.matchAll(/>([^<]+)<\\/li>/g)].map(m => m[1])];
        })""", CATALOG, [[False, ["room_fir"]], [True, ["room_fir"]], [True, ["phase_invert", "sox_chain"]], [False, ["sox_chain", "pass_h2"]]])
        self.assertEqual(chains, [[0, "无生效的效果器"], [1, "房间声学校准"], [2, "SoX 扩展链", "绝对相位翻转"], [1, "Pass -H2 0.50%"]])

    def test_chain_says_what_does_not_concern_every_track(self):
        html = page("""catalog => {
            STATE = {effects_catalog: catalog};
            return [{}, {mode: 'auto_lin'}, {mode: 'minimum'}].map(st => signalChainView({effects: {dsd_plus: {enabled: true}, deemphasis: {enabled: true, ...st}}}).html);
        }""", CATALOG)
        self.assertEqual([re.findall(r'<li class="sig-node"([^>]*)>([^<]+)</li>', h) for h in html],
                         [[(' title="仅处理 DSD 曲目"', "DSD+ 30 kHz"), ("", name)] for name in ("自动去加重", "自动去加重", "去加重")])

    def test_a_conflict_greys_the_switch_and_says_why_to_the_pointer(self):
        row = page("""catalog => {
            const p = {effects: {quartet_eq: {enabled: true}}};
            STATE = {config: {presets: {p}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            return renderFxRow(p, catalog.find(e => e.id === 'pultec_eqp1a'));
        }""", CATALOG)
        why = "「Pultec EQP-1A 均衡」与「Quartet 10 段均衡」不能同时启用"
        self.assertIn(f'<div class="fx-head" title="{why}">', row)
        self.assertRegex(row, r'<input type="checkbox" role="switch"[^>]* disabled data-conflict-disabled="1"')
        self.assertNotIn("badge", row)
        self.assertIn(f'<div class="fx-why">{why}</div>', row)  # for a finger, which has to open the card
        self.assertRegex((STATIC / "effects.css").read_text(), r"\.fx-card:not\(\.enabled\):not\(\.peek\) :is\(\.fx-why,[^{]*\{ display: none; \}")

    def test_headphone_on_the_tube_amplifier_can_be_chosen_or_entered(self):
        shown = page("""catalog => {
            const item = catalog.find(e => e.id === 'otl_hd820');
            return [{}, {load: 'hd650'}, {load: 'custom', load_ohms: 32, peak_ohms: 45, peak_hz: 90}, {load: 'custom'},
                    {load: 'custom', load_ohms: 32, peak_ohms: 480}, {load: 'custom', load_ohms: 64, peak_ohms: 45}].map(st => {
                const html = renderEffectBody(item, {enabled: true, ...st});
                return [html.match(/<option value="(\\w+)" selected>/)[1], [...html.matchAll(/data-key="(\\w+_\\w+)" data-min="(\\d+)" data-max="(\\d+)"/g)].map(m => m.slice(1)),
                        [...html.matchAll(/type="number"[^>]* value="(\\d+)"/g)].map(m => m[1]), OTL_LOADS.map(([id]) => id)];
            });
        }""", CATALOG)
        fields = lambda ohms, peak: [["load_ohms", "16", "1000"], ["peak_ohms", ohms, peak], ["peak_hz", "20", "300"]]
        loads = shown[0].pop()
        self.assertEqual([row[:3] for row in shown], [["hd820", [], []], ["hd650", [], []], ["custom", fields("32", "320"), ["32", "45", "90"]], ["custom", fields("300", "2000"), ["300", "480", "100"]],
                                                         ["custom", fields("32", "320"), ["32", "320", "100"]], ["custom", fields("64", "640"), ["64", "64", "100"]]])
        self.assertEqual((loads[0], loads[-1], set(loads)), ("hd820", "custom", web_constants.VALID_OTL_LOADS))

    def test_peak_follows_the_rated_impedance_until_one_is_entered(self):
        got = page("""(_, runs) => {
            for (const name of ['refreshState', 'fetchLufsStatus', 'startLiveMonitor', 'updateTabIndicator']) globalThis[name] = () => {};
            globalThis.fetch = () => new Promise(() => {});
            load('app_controller.js');
            for (const name of ['isEditableState', 'syncAutoHeadroom', 'setDirty', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab', 'toast']) globalThis[name] = () => name === 'isEditableState';
            return runs.map(steps => {
                const otl_hd820 = {enabled: true, load: 'custom'};
                STATE = {config: {presets: {p: {headroom_db: -4.5, effects: {otl_hd820}}}}, effects_catalog: []}; ACTIVE_PRESET = 'p';
                return steps.map(([key, val]) => { setEffectField('otl_hd820', key, val); return otlEntered(STATE.config.presets.p.effects.otl_hd820).peak; });
            });
        }""", None, [[["load_ohms", x] for x in (64, 32, 16, 1000, 300, 64)],
                     [["load_ohms", 32], ["peak_ohms", 45], ["load_ohms", 40], ["load_ohms", 64], ["load_ohms", 32]],
                     [["load_ohms", 32.5], ["peak_ohms", 32.5], ["load_ohms", 60], ["load_ohms", 16]],
                     [["peak_ohms", 900], ["load_ohms", 32], ["load_ohms", 600]]])
        self.assertEqual(got, [[102, 51, 26, 1600, 480, 102], [51, 45, 45, 64, 45], [52, 32.5, 60, 16], [900, 320, 900]])

    def test_usual_values_are_marked_and_follow_the_slider(self):
        marked = page("""catalog => {
            const watch = %s, effects = {otl_hd820: {enabled: true}, turntable_vinyl: {enabled: true, groove: 0.5}}, out = [];
            STATE = {config: {presets: {p: {headroom_db: -4.5, effects}}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            globalThis.isEditableState = () => true;
            for (const name of ['syncAutoHeadroom', 'renderCurveSvg', 'renderPresetEditor', 'updateSignalChainDom']) globalThis[name] = () => false;
            for (const [fx, ...moves] of [['otl_hd820', ['r_out', 97], ['r_out', 25]], ['turntable_vinyl', ['defects', 0.3], ['groove', 0.51], ['groove', 1], ['defects', 0]]]) {
                const active = watch(renderEffectBody(catalog.find(e => e.id === fx), effects[fx]));
                out.push([active(), ...moves.map(([key, val]) => { onFxFloatSlide(fx, key, val, 'f2'); return active(); })]);
            }
            return out;
        }""" % BUTTONS, CATALOG)
        # The last one of the turntable is the button for a record without defects.
        self.assertEqual(marked, [[["43"], [], ["25"]], [["0.5", "0"], ["0.5"], [], ["1"], ["1", "0"]]])

    def test_an_import_shows_until_it_ends(self):
        shown = page("""async () => {
            const brir = {enabled: true, room: 'custom', wav_file: ''}, shown = [];
            STATE = {config: {presets: {p: {effects: {brir}}}}, effects_catalog: []}; ACTIVE_PRESET = 'p';
            globalThis.isEditableState = () => true;
            globalThis.toast = () => {};
            globalThis.renderPresetEditor = () => {
                const html = renderBrirBody({id: 'brir'}, brir);
                shown.push([html.includes('>导入中<'), /<input type="file"[^>]* disabled data-conflict-disabled="1"/.test(html)]);
            };
            globalThis.sendInParts = async () => { throw new Error('gone'); };
            await uploadBrirWavFile('brir', {name: 'a.sofa'});
            return shown;
        }""")
        self.assertEqual(shown, [[True, True], [False, False]])

    def test_the_chart_keeps_the_room_and_asks_for_one_at_a_time(self):
        asked, drawn = page("""async () => {
            const st = {enabled: true, room: 'reference_room', head: 'ku100', angle_deg: 30, mix: 1}, asked = [], drawn = [];
            let answer;
            globalThis.fetch = (_, request) => { asked.push(JSON.parse(request.body).angle_deg); return new Promise(done => { answer = done; }); };
            const draw = () => drawn.push(brirPrepareCurve(st, 44100).fn(1000));
            globalThis.renderCurveSvg = draw;
            const turn = angle => { st.angle_deg = angle; draw(); };
            const arrive = async (db, ok = true) => {
                answer({ok, json: async () => ({ok, preview: {hz: [20, 20000], power: [0, 1].map(() => [10 ** (db / 10), 0, 0, 0, 0]), energy: [1, 0, 0]}})});
                await new Promise(done => setImmediate(done));
            };
            draw(); await arrive(3);
            [31, 32, 33].forEach(turn); await arrive(4); await arrive(6);
            turn(34); turn(35); await arrive(0, false); await arrive(0, false); // the engine gives nothing: no second try by itself
            st.room = 'jazz_salon'; draw();
            return [asked, drawn.map(db => Math.round(db))];
        }""")
        self.assertEqual(asked, [30, 31, 33, 34, 35, 35])
        self.assertEqual(drawn, [0, 3, 3, 3, 3, 4, 6, 6, 6, 6, 0])  # another room says nothing about this one

    def test_measuring_everything_again_is_asked_for_twice(self):
        sent, locked = page("""async () => {
            const sent = [], answers = [false, true], button = {dataset: {}};
            globalThis.toast = globalThis.fetchLufsStatus = () => {};
            globalThis.confirm = () => answers.shift();
            globalThis.fetch = async (_, request) => { sent.push(JSON.parse(request.body).force); return {status: 202, json: async () => ({ok: true})}; };
            for (const force of [true, true, false]) await triggerLufsScan('library', force);
            document.querySelectorAll = () => [button];
            const locked = [{active: true}, {state: 'done'}].map(st => { patchLufsStatusDom(st); return [button.disabled, button.dataset.conflictDisabled]; });
            return [sent, locked];
        }""")
        self.assertEqual(sent, [True, False])
        self.assertEqual(locked, [[True, "1"], [False, "0"]])

    def test_what_has_no_effect_is_grey_and_says_why(self):
        """The filter of a converter takes the place of the one of the upsampler. A number of taps that is not offered stays as it is."""
        shown = page("""catalog => {
            const cards = [], at = (more, up) => {
                const p = {effects: {wta_upsampler: {enabled: true, ...up}, ...more}};
                STATE = {config: {presets: {p}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
                const html = renderEffectBody(catalog.find(e => e.id === 'wta_upsampler'), p.effects.wta_upsampler);
                return [...html.matchAll(/<label class="field"([^>]*)>.*?<select[^>]*data-key="(\\w+)"([^>]*)>.*?<option value="([^"]*)" selected>([^<]*)/gs)]
                    .map(m => [m[2], m[4], m[5], (m[1].match(/title="([^"]+)"/) || [])[1] ?? '', m[3].includes('disabled data-conflict-disabled="1"')]);
            };
            return [at({}, {taps: 3000000}), at({r2r_dac: {enabled: true}}, {taps: 4194304}), at({}, {window: 'apodizing', mode: 'dsd256'}), at({r2r_dac: {enabled: true}}, {window: 'nos'})];
        }""", CATALOG)
        why = "分立 R-2R 解码启用时不生效"
        rest = [["mode", "pcm192", "PCM 176.4 / 192 kHz · 24-bit", "", False], ["shaper", "auto", "自动", "", False]]
        self.assertEqual(shown, [[["window", "wta", "Chord WTA（自动）", "", False], ["taps", "3000000", "2.9M", "", False], *rest],
                                 [["window", "wta", "Chord WTA（自动）", why, True], ["taps", "4194304", "4M · Quartet", why, True], *rest],
                                 [["window", "apodizing", "Meridian Apodizing", "", False], ["mode", "dsd256", "DSD256", "", False], rest[1], ["dsd_modulator", "clans-7", "CLANS-7 · 7 阶", "", False]],
                                 # The OS mode of the converter is refused with this filter, which can therefore be changed.
                                 [["window", "nos", "NOS 无滤波", "", False], *rest]])

    def test_an_arrow_opens_something(self):
        arrows = page("""catalog => ['phase_invert', 'pass_h2', 'camilladsp'].map(id => [false, true].map(enabled => {
            const p = {effects: {[id]: {enabled}}}, item = {...catalog.find(e => e.id === id), configured: true, config_hint: id === 'camilladsp' ? '/a.yml' : ''};
            STATE = {config: {presets: {p}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            return renderFxRow(p, item).includes('fx-chevron');
        }))""", CATALOG)
        self.assertEqual(arrows, [[True, False], [True, True], [True, True]])

    def test_the_preset_stands_below_the_live_output(self):
        frame = (STATIC / "index.html").read_text()
        self.assertEqual(re.findall(r'<div id="((?:live|preset)-[\w-]+)"', frame)[:2], ["live-monitor-mount", "preset-panel"])
        areas = re.findall(r"grid-template-areas: ([^;]+);", (STATIC / "console.css").read_text())
        self.assertEqual([re.findall(r'"([^"]+)"', rows) for rows in areas], [["rail rack side"], ["rail rail", "live preset", "rack rack"], ["rail", "live", "preset", "rack"]])


if __name__ == "__main__":
    unittest.main()
