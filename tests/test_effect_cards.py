#!/usr/bin/env python3
"""The cards of the effects and what happens on the page while they are used. Needs aiohttp and Node.

    python3 -m unittest tests.test_effect_cards
"""

import itertools
import json
import re
import shutil
import unittest

from tests.test_effect_schema import USUAL
from tests.test_live_text import CATALOG, HEADPHONES, STATIC, live_api, page
from dsp_app import validation  # noqa: E402
from hifi_pipeline import effect_rules as rules, headphones  # noqa: E402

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

# What a preset may have and no card offers: second names, a voicing and the shape of the Kaiser window.
NOT_OFFERED = {"wta_upsampler": {"window": {"gauss"}, "beta": {}}, "chord_voicing": {"voicing": {"lab-orange", "lab-red", "hugo2-warm-hf"}}}


def controls(html):
    """[(setting, what can be chosen)] and [(setting, lowest, highest)] of a card."""
    lists = [(key, re.findall(r'<option value="([^"]*)" (selected)?', options)) for key, options in re.findall(r'<select[^>]* data-key="(\w+)"[^>]*>(.*?)</select>', html, re.S)]
    lists += [(key, [(val, pressed == "true")]) for pressed, key, val in re.findall(r'aria-pressed="(\w+)"[^>]* data-key="(\w+)" data-val="([^"]*)"', html)]
    lists += [("room", [(val, pressed == "true")]) for pressed, val in re.findall(r'aria-pressed="(\w+)"[^>]* data-room="([^"]*)"', html)]
    limits = [(key, float(lo), float(hi)) for lo, hi, key in re.findall(r'<input type="(?:range|number)"[^>]* min="([^"]+)" max="([^"]+)"[^>]* data-key="(\w+)"', html)]
    limits += [("gains", float(lo), float(hi)) for lo, hi in re.findall(r'min="([^"]+)" max="([^"]+)"[^>]* data-idx=', html)]
    return lists, limits, re.findall(r'<input type="checkbox"[^>]* data-key="(\w+)"', html)


@unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
class EffectCardTest(unittest.TestCase):
    def test_every_choice_of_the_rules_is_on_its_card(self):
        """And no other. One that is not the usual counts where another is set, as a list also shows the one that is."""
        asked = [(fid, {}) for fid in rules.EFFECTS]
        for fid, effect in rules.EFFECTS.items():
            for key, d in effect["settings"].items():
                asked += [(fid, {key: v}) for v in d.get("one_of", [False, True] if isinstance(d["default"], bool) else [])]
        cards = page("""(catalog, headphones, asked) => asked.map(([fid, st]) => {
            STATE = {config: {presets: {}}, effects_catalog: catalog, headphones, brir_files: []};
            return renderEffectBody(catalog.find(e => e.id === fid), {enabled: true, ...st});
        })""", CATALOG, HEADPHONES, asked)
        offered, limits = {}, {}
        for (fid, st), html in zip(asked, cards):
            lists, numbers, checks = controls(html)
            for key, choices in lists:
                usual = str(rules.EFFECTS[fid]["settings"][key]["default"])
                offered.setdefault((fid, key), set()).update(val for val, on in choices if not on or val == usual)
            for key in checks:
                offered.setdefault((fid, key), set()).update(("true", "false"))
            for key, *ends in numbers:
                limits.setdefault((fid, key), set()).add(tuple(ends))
        for fid, effect in rules.EFFECTS.items():
            hidden = NOT_OFFERED.get(fid, {})
            for key, d in effect["settings"].items():
                with self.subTest(f"{fid}.{key}"):
                    if key in hidden and not hidden[key]:
                        self.assertNotIn((fid, key), {*offered, *limits})
                    elif ends := d.get("range") or d.get("whole"):
                        if key == "taps":  # a list, as the lengths are far apart
                            self.assertTrue(all(ends[0] <= int(v) <= ends[1] for v in offered[fid, key]))
                        elif key == "peak_ohms":  # within those of the rated impedance
                            self.assertEqual(limits[fid, key], {(300, 2000)})
                        else:
                            self.assertEqual(limits[fid, key], {tuple(ends)})
                    elif key == "strict":
                        self.assertEqual(offered[fid, key], {"0", "1"})
                    elif isinstance(d["default"], bool):
                        self.assertEqual(offered[fid, key], {"true", "false"})
                    elif key == "model" and fid == "headphone_target":
                        self.assertEqual(offered[fid, key], {h["id"] for h in HEADPHONES})
                    else:
                        self.assertEqual(offered[fid, key], {str(v) for v in d["one_of"]} - hidden.get(key, set()))

    def test_headphones_come_from_their_files(self):
        """The lists follow the files. With a preset for one that has none nothing is chosen, drawn or named, and the preset stays as it is."""
        flat = [["P", 1000, 6, 1]]
        own = [{"id": "hd650", "name": "HD 650 <b>", "short": "", "group": "", "own": True, "curves": {"": flat}},
               {"id": "k702", "name": "AKG K702", "short": "K702", "group": "AKG", "own": True, "curves": {"diffuse": flat}},
               {"id": "k371", "name": "AKG K371", "short": "", "group": "AKG", "own": True, "curves": {"harman": flat, "diffuse": flat}}]
        cases = [{}, {"target": "diffuse"}, {"target": "chamber"}, {"model": "ie900"}, {"model": "hd650"}, {"model": "hd650", "target": "harman"}, {"model": "k702"},
                 {"model": "k702", "target": "harman"}, {"model": "k371"}, {"model": "gone", "target": "harman"}, {"model": "gone", "bass_db": 3}]
        shown = page("""(catalog, headphones, cases) => cases.map(st => {
            const p = {effects: {headphone_target: {enabled: true, ...st}}};
            STATE = {config: {presets: {p}}, effects_catalog: catalog, headphones};
            const html = renderEffectBody(catalog.find(e => e.id === 'headphone_target'), p.effects.headphone_target);
            return [html, computeActiveChain(p), fieldPrepareCurve(p, 192000)(1000), JSON.stringify(p.effects.headphone_target)];
        })""", CATALOG, HEADPHONES + own, cases)
        models = [dict(controls(html)[0])["model"] for html, *_ in shown]
        self.assertEqual([val for val, _ in models[0]], ["hd820", "hd800s", "ie900", "hd650", "k702", "k371"])
        self.assertEqual([[val for val, _ in m] for m in models], [[val for val, _ in models[0]]] * len(cases))
        self.assertEqual([[val for val, on in m if on] for m in models], [[st.get("model", "hd820")] for st in cases[:-2]] + [[]] * 2)
        self.assertEqual(["<option selected hidden></option>" in html for html, *_ in shown], [False] * 9 + [True] * 2)
        self.assertEqual(re.findall(r'<optgroup label="([^"]+)">', shown[0][0]), ["自定义", "AKG"])
        self.assertIn(">HD 650 &lt;b&gt;</option>", shown[0][0])
        targets = [dict(controls(html)[0]).get("target") for html, *_ in shown]
        every = ["auto", "harman", "diffuse", "chamber"]
        self.assertEqual([t and [val for val, _ in t] for t in targets], [every] * 3 + [every[:3]] + [None] * 2 + [["auto", "diffuse"], every[:3], every[:3]] + [None] * 2)
        self.assertEqual([chain for _, chain, *_ in shown], [["HD 820 目标曲线"]] * 2 + [["HD 820 凹陷修正（100%）"], ["IE 900 目标曲线"]] + [["HD 650 <b> 目标曲线"]] * 2
                         + [["K702 目标曲线"], [], ["AKG K371 目标曲线"], [], ["低频 +3 dB"]])
        self.assertEqual([round(db) for *_, db, _ in shown[4:]], [6, 6, 6, 0, 6, 0, 0])
        self.assertEqual([json.loads(kept) for *_, kept in shown], [{"enabled": True, **st} for st in cases])

    def test_page_draws_the_curve_that_plays(self):
        sets = [{t: [["P", hz, 6, 1]] for t, hz in (("harman", 500), ("diffuse", 1000), ("", 2000)) if t in some}
                for n in range(4) for some in itertools.combinations(("harman", "diffuse", ""), n)]
        asked = [(targets, target, room) for targets in sets for target in ("auto", "harman", "diffuse") for room in (False, True)]
        drawn = page("""asked => asked.map(([curves, target, room]) => {
            STATE = {headphones: [{id: 'x', curves}]};
            return headphoneBands({model: 'x', target}, room);
        })""", asked)
        self.assertEqual(drawn, [headphones.chosen(*case) or [] for case in asked])

    def test_a_conflict_can_be_left_step_by_step(self):
        """Switching off one of the effects is never refused, and one that adds to a conflict always is."""
        got = page("""(catalog, on, steps) => {
            for (const name of ['refreshState', 'startLiveMonitor', 'updateTabIndicator']) globalThis[name] = () => {};
            globalThis.fetch = () => new Promise(() => {});
            load('app_controller.js');
            const said = [];
            for (const name of ['syncAutoHeadroom', 'setDirty', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab']) globalThis[name] = () => {};
            globalThis.isEditableState = () => true;
            globalThis.toast = text => said.push(text);
            const effects = Object.fromEntries(on.map(fid => [fid, {enabled: true}]));
            STATE = {config: {presets: {p: {effects}}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            return steps.map(([fid, enabled]) => {
                setEffectField(fid, 'enabled', enabled);
                const now = STATE.config.presets.p;
                return [Object.keys(now.effects).filter(f => isOn(now, f)), detectPresetConflicts(now).length, said.splice(0)];
            });
        }""", CATALOG, ["analog_tape", "turntable_vinyl", "r2r_dac"], [["shellac_78", True], ["peq", True], ["r2r_dac", False], ["turntable_vinyl", False]])
        self.assertEqual(got, [[["analog_tape", "turntable_vinyl", "r2r_dac"], 2, ["「经典黑胶唱机」与「开盘磁带模拟」与「虫胶唱片留声机」不能同时启用"]],
                               [["analog_tape", "turntable_vinyl", "r2r_dac", "peq"], 2, []], [["analog_tape", "turntable_vinyl", "peq"], 1, []], [["analog_tape", "peq"], 0, []]])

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
        on = {e["id"]: {**USUAL.get(e["id"], {}), "enabled": True} for e in CATALOG}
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

    def test_chain_and_card_agree_on_the_usual_voicing(self):
        """A preset need not name it. What the chain leaves out is the one that does nothing."""
        got = page("""(catalog, all) => all.map(st => {
            STATE = {effects_catalog: catalog};
            const html = renderEffectBody(catalog.find(e => e.id === 'chord_voicing'), {enabled: true, ...st});
            return [computeActiveChain({effects: {chord_voicing: {enabled: true, ...st}}}), html.match(/aria-pressed="true"[^>]*data-val="([\\w-]+)"/)[1]];
        })""", CATALOG, [{}, {"voicing": "wta-warm-iir"}, {"voicing": "lab-red"}, {"voicing": "wta-ref"}])
        self.assertEqual(got, [[["Hugo 2 · Orange"], "wta-warm-iir"]] * 2 + [[["Hugo 2 · Red"], "hugo2-warm-iir"], [[], "wta-ref"]])

    def test_chain_leaves_out_what_the_track_is_too_low_for(self):
        """The ultrasonic filters of the Quartet need a track of more than 80 or 36 kHz. Before one plays they are listed."""
        chains = page("""(catalog, rates, all) => all.map(st => rates.map(rate => {
            const p = {effects: {quartet_eq: {enabled: true, ...st}}};
            STATE = {config: {presets: {p}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            PLAYING_SOURCE = rate && {preset: rate > 0 ? 'p' : 'q', mac: 'm', rate: Math.abs(rate)};
            return computeActiveChain(p).join();
        }))""", CATALOG, [None, -44100, 32000, 36000, 44100, 80000, 88200], [{"hf": "40k"}, {"hf": "18k"}, {"hf": "40k", "lf": "10"}, {"lf": "10"}])
        name = "Quartet EQ（{}）".format
        high, low, both, rest = name("HF 40K (>80k)"), name("HF 18K"), name("HF 40K (>80k) · LF 10 Hz"), name("LF 10 Hz")
        self.assertEqual(chains, [[high] * 2 + [""] * 4 + [high], [low] * 2 + [""] * 2 + [low] * 3, [both] * 2 + [rest] * 4 + [both], [rest] * 7])

    def test_chain_leaves_out_dsd_plus_for_a_player_of_low_rates(self):
        chains = page("""(catalog, limits) => limits.map(max_rate => {
            const p = {effects: {dsd_plus: {enabled: true}}};
            STATE = {config: {presets: {p}, device_bindings: {m: 'p'}}, player_caps: max_rate ? {m: {max_rate}} : {}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            return computeActiveChain(p).join();
        })""", CATALOG, [0, 96000, 176400, 768000])
        self.assertEqual(chains, ["DSD+ 30 kHz", "", "DSD+ 30 kHz", "DSD+ 30 kHz"])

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
        self.assertEqual((loads[0], loads[-1], set(loads)), ("hd820", "custom", set(rules.EFFECTS["otl_hd820"]["settings"]["load"]["one_of"])))

    def test_peak_follows_the_rated_impedance_until_one_is_entered(self):
        got = page("""(_, runs) => {
            for (const name of ['refreshState', 'startLiveMonitor', 'updateTabIndicator']) globalThis[name] = () => {};
            globalThis.fetch = () => new Promise(() => {});
            load('app_controller.js');
            for (const name of ['isEditableState', 'syncAutoHeadroom', 'setDirty', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab', 'toast']) globalThis[name] = () => name === 'isEditableState';
            return runs.map(steps => {
                const otl_hd820 = {enabled: true, load: 'custom'};
                STATE = {config: {presets: {p: {headroom_db: -4.5, effects: {otl_hd820}}}}, effects_catalog: []}; ACTIVE_PRESET = 'p';
                return steps.map(([key, val]) => { setEffectField('otl_hd820', key, val); return otlEntered(settings(STATE.config.presets.p, 'otl_hd820')).peak; });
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

    def test_more_than_two_channels_are_a_matter_of_the_preset(self):
        """Its settings have the limits of the rules. A change goes into the preset, and the lowest level is none at all."""
        usual, after, said, lowest = page("""() => {
            const preset = {name: 'p', headroom_db: 0, channels: '5.1', lfe_db: -12.5, effects: {}}, said = {};
            STATE = {config: {presets: {p: preset}}}; ACTIVE_PRESET = 'p';
            globalThis.isEditableState = () => true;
            globalThis.renderPresetEditor = globalThis.setDirty = () => {};
            document.getElementById = id => (said[id] ??= {});
            const usual = renderChannelsHtml({effects: {}}), lowest = renderChannelsHtml(preset);
            setPresetField('channels', 'stereo');
            onFxFloatSlide('', 'center_db', -12.5, 'level');
            onFxFloatSlide('', 'surround_db', 1.5, 'level');
            return [usual, preset, [said['fv--center_db'].textContent, said['fv--surround_db'].textContent], lowest];
        }""")
        own = {key: d for key, d in rules.RULES["preset"].items() if not key.startswith("headroom")}
        lists, limits, _ = controls(usual)
        self.assertEqual(lists, [("channels", [(v, "selected" if v == "auto" else "") for v in own["channels"]["one_of"]])])
        self.assertEqual(limits, [(key, *map(float, d["range"])) for key, d in own.items() if "range" in d])
        self.assertEqual(after, {"name": "p", "headroom_db": 0, "channels": "stereo", "center_db": -12.5, "surround_db": 1.5, "lfe_db": -12.5, "effects": {}})
        self.assertEqual(said, ["关闭", "+1.5 dB"])
        self.assertEqual(re.findall(r'id="fv--(\w+)">([^<]*)<', lowest), [("center_db", "+0.0 dB"), ("surround_db", "+0.0 dB"), ("lfe_db", "关闭")])

    def test_an_import_shows_until_it_ends(self):
        shown = page("""async () => {
            const brir = {enabled: true, room: 'custom', wav_file: ''}, shown = [];
            STATE = {config: {presets: {p: {effects: {brir}}}}, effects_catalog: []}; ACTIVE_PRESET = 'p';
            globalThis.isEditableState = () => true;
            globalThis.toast = () => {};
            globalThis.renderPresetEditor = () => {
                const html = renderEffectBody({id: 'brir', engine: 'builtin_brir'}, brir);
                shown.push([html.includes('>导入中<'), /<input type="file"[^>]* disabled data-conflict-disabled="1"/.test(html)]);
            };
            globalThis.sendInParts = async () => { throw new Error('gone'); };
            await uploadBrirWavFile('brir', {name: 'a.sofa'});
            return shown;
        }""")
        self.assertEqual(shown, [[True, True], [False, False]])

    def test_the_chart_keeps_the_room_and_asks_for_one_at_a_time(self):
        asked, drawn = page("""async () => {
            const st = {...usual('brir'), enabled: true}, asked = [], drawn = [];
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

    def test_a_choice_without_a_label_shows_its_value(self):
        html = page("""() => { STATE = {config: {presets: {p: {effects: {}}}}, effects_catalog: []}; ACTIVE_PRESET = 'p';
            return renderEffectBody({id: 'mine', engine: 'cmd', options: {key: 'size', choices: [{value: 'a', label: ''}, {value: 'b', label: 'Big'}]}}, {enabled: true, size: 'b'}); }""")
        self.assertEqual(re.findall(r'<option value="([^"]+)" ?([^>]*)>([^<]*)', html), [("a", "", "a"), ("b", "selected", "Big")])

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
