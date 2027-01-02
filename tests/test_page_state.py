#!/usr/bin/env python3
"""What the page keeps and follows by itself: unsaved edits, the players, settings saved elsewhere, and what it says of them. Needs aiohttp and Node.

    python3 -m unittest tests.test_page_state
"""

import json
import re
import shutil
import unittest

from tests.test_effect_schema import validation, web_constants
from tests.test_live_text import live_api, page

A, B = "02:00:00:00:00:0a", "02:00:00:00:00:0b"
CONFIG = {"version": 15, "default_preset": "p", "device_bindings": {A: "q"}, "device_max_rates": {}, "custom_devices": [], "presets": {
    "p": {"name": "P", "headroom_db": 0, "effects": {"pass_h2": {"enabled": False}}},
    "q": {"name": "Q", "headroom_db": 0, "effects": {"pass_h2": {"enabled": False}}}}}
# Opens the page on what `server` holds: `state` is the answer of api/state, `kept` the storage of this tab, `said` every message.
OPEN = """
    const kept = {...stored}, said = [], server = {state: {config: JSON.parse(JSON.stringify(config)), config_digest: 'one', players: [], player_caps: {}, effects_catalog: []}};
    Object.defineProperty(globalThis, 'sessionStorage', {configurable: true, value: {getItem: k => kept[k] ?? null, setItem(k, v) { kept[k] = v; }, removeItem(k) { delete kept[k]; }}});
    for (const name of ['renderAll', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab', 'updateTabIndicator', 'startLiveMonitor', 'fetchBrirFiles']) globalThis[name] = () => {};
    globalThis.toast = (msg, bad = false) => said.push([msg, bad]);
    globalThis.CSS = {escape: x => x};
    globalThis.fetch = async (url, request) => {
        if (server.down) throw new Error('down');
        if (request) await wait(server.slow ?? 0);
        return {ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(request ? server.save(JSON.parse(request.body).config, JSON.parse(request.body).save_id) : server.state))};
    };
    const on = {}; document.addEventListener = (name, f) => { (on[name] ??= []).push(f); };
    const wait = ms => new Promise(done => setTimeout(done, ms));
    const draft = () => (kept.hifi_dsp_draft_v1 ? JSON.parse(kept.hifi_dsp_draft_v1) : null);
    const note = document.getElementById('save-note'); note.classList.toggle = (name, set) => { note.hidden = set; };
    const bar = () => elements['dirty-text'].textContent + (note.hidden ? '' : ` [${note.textContent}]`);
    document.getElementById('recovery-banner').classList.remove = () => {};
"""


@unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
class PageStateTest(unittest.TestCase):
    def test_unsaved_edits_outlive_the_page(self):
        stored = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10);
            ACTIVE_PRESET = 'p'; bindDeviceToPreset('02:00:00:00:00:0b', 'q'); setEffectField('pass_h2', 'enabled', true);
            await wait(330);
            return kept;
        }""", CONFIG, {})
        self.assertEqual(json.loads(stored["hifi_dsp_draft_v1"])["headroom"], [])  # without it the console of 1.4.2 does not open
        reopen = "async (config, stored, change) => {" + OPEN + """
            const own = STATE => [STATE.config.presets.p.effects.pass_h2.enabled, STATE.config.presets.p.headroom_db, Object.keys(STATE.config.device_bindings).length];
            (0, eval)('(' + change + ')')(server);
            load('app_controller.js'); await wait(10);
            if (server.down) { server.down = false; await refreshState(false); }
            const seen = [own(STATE), ACTIVE_PRESET, STATE.config.presets.p.headroom_auto ?? '', DIRTY, said.map(x => x[0])];
            await wait(330);
            seen.push(Boolean(draft())); await refreshState(false); seen.push(draft(), own(STATE), DIRTY);
            return seen;
        }"""
        edited, plain, lost = [True, -4.5, 2], [False, 0, 1], "设置在此期间已更改，未保存的更改无法恢复"
        gone = [None, plain, False]
        for change, wanted in (
                ("server => {}", [edited, "p", True, True, [], True, *gone]),
                # The first answer never came; "Recheck" opens the page.
                ("server => { server.down = true; }", [edited, "p", True, True, None, True, *gone]),
                ("server => { server.state.config_digest = 'two'; }", [plain, "p", "", False, [lost], False, *gone])):
            with self.subTest(change):
                got = page(reopen, CONFIG, stored, change)
                if wanted[4] is None:
                    self.assertNotIn(lost, got[4])
                    got[4] = None
                self.assertEqual(got, wanted)
        self.assertEqual(page(reopen, CONFIG, {"hifi_dsp_draft_v1": "{ broken"}, "server => {}")[3:5], [False, []])

    def test_headroom_set_by_hand_stays(self):
        """0 dB as well, when the last effect goes off and one comes on again. Set to 0 dB while none is on, it is automatic again."""
        run = "async (config, stored, jobs) => {" + OPEN + """
            load('app_controller.js'); await wait(10); prompt = () => 'Copy';
            const field = {value: '0', type: 'number', dataset: {input: 'preset-headroom', change: 'preset-headroom'}, closest: () => field};
            const act = {on: () => setEffectField('pass_h2', 'enabled', true), off: () => setEffectField('pass_h2', 'enabled', false), copy: createPreset, polarity: () => setEffectField('phase_invert', 'enabled', true), type: () => on.input.forEach(f => f({target: field})),
                half: () => { for (const value of ['-3', '']) { field.value = value; act.type(); } on.change.forEach(f => f({target: field})); }};
            const step = name => { (act[name] ?? (() => setPresetHeadroom(name)))(); const p = STATE.config.presets[ACTIVE_PRESET]; return [p.headroom_db, p.headroom_auto ?? null]; }, done = [];
            for (const [config, preset, steps] of jobs) {
                server.state.config = config; setDirty(false); await refreshState(true); ACTIVE_PRESET = preset;
                done.push([steps.map(step), STATE.config, ACTIVE_PRESET]);
            }
            return done;
        }"""
        auto, usual, own, kept, typed = [-4.5, True], [0, None], [0, None], [0, False], [-4.5, None]
        cases = [(["on", "off", "on"], [auto, usual, auto]), (["on", 0, "off", "on", "off"], [auto, own, kept, own, kept]),
                 (["on", 0, "off", "copy", "on"], [auto, own, kept, kept, own]), (["on", 0, "off", 0, "on"], [auto, own, kept, usual, auto]),
                 (["on", 0, "off", "type", "on"], [auto, own, kept, usual, auto]), (["on", -4.5, "off", "on"], [auto, typed, typed, typed]),
                 (["polarity", "on"], [usual, auto]), (["on", 0, "off", "half", "on"], [auto, own, kept, kept, own]), (["on", "half", "off"], [auto, auto, usual])]
        self.assertEqual([seen for seen, *_ in page(run, CONFIG, {}, [[CONFIG, "p", steps] for steps, _ in cases])], [wanted for _, wanted in cases])
        # The same when every step is saved and the page opened anew for the next.
        at = [(CONFIG, "p")] * len(cases)
        for i in range(5):
            jobs = [[*at[n], steps[i:i + 1]] for n, (steps, _) in enumerate(cases)]
            for n, (seen, config, preset) in enumerate(page(run, CONFIG, {}, jobs)):
                self.assertEqual(seen, cases[n][1][i:i + 1], (cases[n][0], i))
                at[n] = validation.validate_and_sanitize_config(config, web_constants.DEFAULT_EFFECTS_CATALOG["effects"]), preset

    def test_page_works_without_storage(self):
        self.assertEqual(page("async (config, stored) => {" + OPEN + """
            Object.defineProperty(globalThis, 'sessionStorage', {get() { throw new Error('denied'); }});
            load('app_controller.js'); await wait(10);
            setAsDefaultPreset('q'); await wait(330); const edited = DIRTY; await refreshState(false);
            return [edited, DIRTY, STATE.config.default_preset, said];
        }""", CONFIG, {}), [True, False, "p", []])

    def test_draft_ends_with_the_save_and_takes_its_revision(self):
        got = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10); const seen = [];
            const digests = ['two', 'three'];
            server.save = config => { const config_digest = digests.shift(); Object.assign(server.state, {config, config_digest}); return {ok: true, saved: true, config_digest, restart_pending: false}; };
            setAsDefaultPreset('q'); await wait(330); seen.push(draft().digest); await saveAll(); await wait(330); seen.push(draft(), bar());
            server.slow = 400; setAsDefaultPreset('p'); const saving = saveAll(); setDeviceMaxRate('02:00:00:00:00:0a', '96000'); await saving; await wait(330);
            seen.push([draft().digest, draft().config.device_max_rates, bar()]);
            return seen;
        }""", CONFIG, {})
        self.assertEqual(got, ["one", None, "已同步", ["three", {A: 96000}, "有未保存的更改"]])

    def test_page_closed_while_it_saved(self):
        """Only the number of the save tells whether the settings on the server are the page's own. What they hold does not: the server
        completes effects and leaves out headphone values that are not in use, and somebody else may have chosen another headphone."""
        close = "async (config, stored, later, pause) => {" + OPEN + """
            load('app_controller.js'); await wait(10);
            server.slow = 5000; setEffectField('otl_hd820', 'load', 'hd820'); await wait(pause); saveAll();
            if (later) setDeviceMaxRate('02:00:00:00:00:0a', '96000');
            await wait(330); return kept;
        }"""
        reopen = "async (config, stored, change) => {" + OPEN + """
            const otl = server.state.config.presets.p.effects.otl_hd820;
            (0, eval)('(' + change + ')')(server, otl, draft().sent[0].id);
            load('app_controller.js'); await wait(10);
            const seen = [STATE.config.presets.p.effects.otl_hd820.load ?? '', STATE.config.device_max_rates, STATE.config_digest, DIRTY, said.map(x => x[0])];
            await refreshState(false); return [...seen, DIRTY];
        }"""
        config = json.loads(json.dumps(CONFIG))
        config["presets"]["p"]["effects"]["otl_hd820"] = {"enabled": True, "r_out": 43, "load": "custom", "load_ohms": 32, "peak_ohms": 60, "peak_hz": 80}
        done = "(server, otl, id) => { for (const key of ['load', 'load_ohms', 'peak_ohms', 'peak_hz']) delete otl[key]; Object.assign(server.state, {config_digest: 'two', last_save: {id, digest: 'two'}}); "
        lost = "设置在此期间已更改，未保存的更改无法恢复"
        for later, pause in ((False, 0), (True, 0), (False, 330)):  # the draft may have been written before the save began
            kept, rate = page(close, config, {}, later, pause), {A: 96000} if later else {}
            for change, wanted in (
                    ("server => { server.state.last_save = {}; }", ["hd820", rate, "one", True, []]),  # the save never came through
                    (done + "}", ["hd820", rate, "two", True, []] if later else ["", {}, "two", False, []]),
                    # Saved again elsewhere: with a number of its own, without one, or by a program that knows of none.
                    (done + "otl.load = 'hd650'; Object.assign(server.state, {config_digest: 'three', last_save: {id: 'x', digest: 'three'}}); }", ["hd650", {}, "three", False, [lost]]),
                    (done + "otl.load = 'hd650'; Object.assign(server.state, {config_digest: 'three', last_save: {id: '', digest: 'three'}}); }", ["hd650", {}, "three", False, [lost]]),
                    (done + "otl.load = 'hd650'; server.state.config_digest = 'three'; }", ["hd650", {}, "three", False, [lost]])):
                with self.subTest(change, later=later, pause=pause):
                    self.assertEqual(page(reopen, config, kept, change), [*wanted, False])

    def test_answer_to_a_save_gets_lost(self):
        """What came through is taken for saved, what was edited after it is not, and nobody else's settings are touched."""
        lose = "async (config, stored, other, again) => {" + OPEN + """
            load('app_controller.js'); await wait(10); ACTIVE_PRESET = 'p'; const seen = [], digests = ['two', 'three', 'four'];
            const write = (config, id) => { const digest = digests.shift(); Object.assign(server.state, {config, config_digest: digest, last_save: {id, digest}}); return {ok: true, saved: true, config_digest: digest}; };
            server.save = (config, id) => { write(config, id); throw new Error('lost'); };
            setAsDefaultPreset('q'); await saveAll();
            setDeviceMaxRate('02:00:00:00:00:0a', '96000'); await wait(330);
            for (const seq of [1, 2]) followSettings({config_revision: 'two', seq});
            seen.push(bar());
            if (other) write({...server.state.config, default_preset: 'p'}, 'x');
            if (again) {
                let expected; const post = fetch;
                globalThis.fetch = (url, request) => { if (request) expected = JSON.parse(request.body).expected_digest; return post(url, request); };
                server.save = (config, id) => expected === server.state.config_digest ? write(config, id) : {ok: false, conflict_reason: 'digest_mismatch', message: 'conflict'};
                await saveAll(); await wait(330);
            }
            return [...seen, server.state.config.default_preset, server.state.config.device_max_rates, bar(), kept, server.state];
        }"""
        reopen = "async (config, stored, state) => {" + OPEN + "server.state = state; load('app_controller.js'); await wait(10); return [STATE.config.default_preset, STATE.config.device_max_rates, DIRTY, said.map(x => x[0])]; }"
        rate, lost = {A: 96000}, "设置在此期间已更改，未保存的更改无法恢复"
        for other, again, server, reopened in (
                (False, True, ["q", rate, "已同步"], ["q", rate, False, []]),
                (False, False, ["q", {}, "有未保存的更改"], ["q", rate, True, []]),
                (True, True, ["p", {}, "有未保存的更改"], ["p", {}, False, [lost]]),
                (True, False, ["p", {}, "有未保存的更改"], ["p", {}, False, [lost]])):
            with self.subTest(other=other, again=again):
                first, *got, kept, state = page(lose, CONFIG, {}, other, again)
                self.assertEqual((first, got[:2], got[2][:6]), ("有未保存的更改", server[:2], server[2][:6]))
                self.assertEqual(page(reopen, CONFIG, kept, state), reopened)
        # The second save is refused before the page finds out about the first, and the page is closed.
        kept = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10); server.save = () => { throw new Error('lost'); };
            setAsDefaultPreset('q'); await saveAll(); setDeviceMaxRate('02:00:00:00:00:0a', '96000'); await saveAll(); await wait(330); return kept;
        }""", CONFIG, {})
        sent = json.loads(kept["hifi_dsp_draft_v1"])["sent"]
        state = {"config": {**CONFIG, "default_preset": "q"}, "config_digest": "two", "last_save": {"id": sent[0]["id"], "digest": "two"}, "players": [], "player_caps": {}, "effects_catalog": []}
        self.assertEqual((len(sent), page(reopen, CONFIG, kept, state)), (2, ["q", rate, True, []]))

    def test_draft_of_the_other_headphone_comes_back(self):
        """Back to the HD 820, not saved, closed. Also a draft that a page of an earlier release left while it saved."""
        config = json.loads(json.dumps(CONFIG))
        config["presets"]["p"]["effects"]["otl_hd820"] = {"enabled": True, "r_out": 43, "load": "hd650"}
        kept = page("async (config, stored) => {" + OPEN + "load('app_controller.js'); await wait(10); setEffectField('otl_hd820', 'load', 'hd820'); await wait(330); return kept; }", config, {})
        reopen = "async (config, stored) => {" + OPEN + "load('app_controller.js'); await wait(10); return [STATE.config.presets.p.effects.otl_hd820.load, DIRTY, said]; }"
        self.assertEqual(page(reopen, config, kept), ["hd820", True, []])
        old = json.loads(kept["hifi_dsp_draft_v1"])
        del old["rev"]
        self.assertEqual(page(reopen, config, {"hifi_dsp_draft_v1": json.dumps({**old, "sent": old["config"]})}), ["hd820", True, []])
        self.assertEqual(page(reopen, config, {"hifi_dsp_draft_v1": json.dumps({**old, "digest": "before", "sent": old["config"]})})[:2], ["hd650", False])

    def test_page_closed_right_after_a_save_has_nothing_unsaved(self):
        """The settings are saved, the page has not loaded them again yet."""
        kept = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10);
            server.save = config => { fetch = () => new Promise(() => {}); return {ok: true, saved: true, config_digest: 'two', restart_pending: false}; };
            setAsDefaultPreset('q'); await wait(330); const before = Boolean(draft()); saveAll(); await wait(330);
            for (const f of heard.pagehide ?? []) f(); return [before, draft(), DIRTY];
        }""", CONFIG, {})
        self.assertEqual(kept, [True, None, True])

    def test_a_number_still_being_typed_outlives_the_page(self):
        got = page("async (config, stored) => {" + OPEN + """
            const tell = (name, target) => { for (const f of [...(heard[name] ?? []), ...(on[name] ?? [])]) f({target}); };
            load('app_controller.js'); await wait(10); ACTIVE_PRESET = 'p';
            const field = value => ({type: 'number', value, isConnected: true, dataset: {change: 'set-fx-float', fx: 'pass_h2', key: 'level_pct', min: '0', max: '5'},
                closest(sel) { return sel === '[data-change]' ? this : null; }, dispatchEvent(ev) { tell(ev.type, this); }});
            const type = el => tell('input', el), close = () => tell('pagehide');
            const seen = [], level = () => draft()?.config.presets.p.effects.pass_h2.level_pct ?? null;
            type(field('')); close(); seen.push([level(), DIRTY]);
            const same = field('1'); type(same); tell('focusout', same); close(); seen.push([level(), DIRTY]);
            type(field('9')); close(); seen.push([level(), DIRTY]);
            return seen;
        }""", CONFIG, {})
        self.assertEqual(got, [[None, False], [None, False], [5, True]])

    def test_a_preset_is_renamed_in_the_list(self):
        config = json.loads(json.dumps(CONFIG))
        config["presets"]["q"]["name"] = "Bit-perfect"
        got = page("async (config, stored) => {" + OPEN + """
            const tell = (name, target, more) => { for (const f of [...(heard[name] ?? []), ...(on[name] ?? [])]) f({target, preventDefault() {}, ...more}); };
            load('app_controller.js'); await wait(10); ACTIVE_PRESET = 'p'; STATE.shipped_names = {'Bit-perfect': '原码直通'}; document.querySelector = () => null;
            const field = value => ({type: 'text', value, defaultValue: '原码直通', left: 0, isConnected: true, dataset: {change: 'preset-name', id: 'q'}, matches: s => s === '.preset-field',
                closest(s) { return s === '[data-change]' ? this : null; }, dispatchEvent(ev) { tell(ev.type, this); }, blur() { this.left++; }});
            const seen = [], see = () => seen.push([STATE.config.presets.q.name, DIRTY, ACTIVE_PRESET, said.splice(0).map(x => x[0])]);
            for (const typed of ['原码直通', '  ', ' Evening ', '夜'.repeat(90)]) { tell('change', field(typed)); see(); }
            // Enter of an input method ends a word; Escape puts the old name back, and both keys leave the field
            for (const key of [{key: 'Enter', isComposing: true}, {key: 'Enter', keyCode: 229}, {key: 'a'}, {key: 'Enter'}, {key: 'Escape'}]) { const el = field('Other'); tell('keydown', el, key); seen.push([el.value, el.left]); }
            RENAMING = 'q'; tell('focusout', field('')); seen.push([RENAMING, RENDER_QUEUE.has(renderPresetBar)]);
            tell('input', field('Night')); tell('pagehide'); see(); seen.push(draft().config.presets.q.name);
            return seen;
        }""", config, {})
        self.assertEqual(got[:4], [["Bit-perfect", False, "p", []], ["Bit-perfect", False, "p", ["方案名称不能为空"]], ["Evening", True, "p", []], ["夜" * 80, True, "p", []]])
        self.assertEqual(got[4:], [["Other", 0], ["Other", 0], ["Other", 0], ["Other", 1], ["原码直通", 1], ["", True], ["Night", True, "p", []], "Night"])

    def test_the_name_becomes_a_field_in_its_row(self):
        rows, field, focused = page("""config => {
            STATE = {config, shipped_names: {}}; ACTIVE_PRESET = 'p'; config.presets.q.name = '<b>"Q"</b>';
            const bar = document.getElementById('preset-bar'), el = {focus() { this.focused = true; }, select() { this.selected = true; }};
            bar.querySelector = s => (s === '.preset-field' ? el : null); CSS = {escape: x => x};
            renderPresetBar(); const rows = bar.innerHTML;
            globalThis.isEditableState = () => true; renamePreset('gone'); const none = RENAMING; renamePreset('q');
            return [rows, bar.innerHTML, [none, el.focused, el.selected, TYPING_EL === el]];
        }""", CONFIG)
        name = "&lt;b&gt;&quot;Q&quot;&lt;/b&gt;"
        self.assertEqual(rows.count('data-action="rename-preset"'), 2)
        self.assertIn(f'aria-label="重命名 {name}"', rows)
        self.assertNotIn("<input", rows)
        self.assertEqual((field.count('data-action="rename-preset"'), field.count('data-action="select-preset"')), (1, 1))  # a click into the field opens nothing
        self.assertRegex(field, f'<input type="text" class="preset-field"[^>]* value="{name}" data-change="preset-name" enterkeyhint="done" data-id="q">')
        self.assertEqual(focused, ["", True, True, True])

    def test_save_bar_says_when_lms_did_not_take_the_settings(self):
        got = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10); const seen = [];
            const reply = {ok: false, saved: true, config_digest: 'two', message: 'M'};
            for (const restart_pending of [true, false]) {
                server.save = () => ({...reply, restart_pending}); setAsDefaultPreset('q'); seen.push(bar()); await saveAll(); seen.push(bar());
            }
            const live = {players: [], config_revision: 'two', seq: 1};
            for (const restart_pending of [true, false]) { followSettings({...live, restart_pending}); seen.push(bar()); }
            return seen;
        }""", CONFIG, {})
        self.assertEqual(got, ["有未保存的更改", "设置已保存 [未生效]", "有未保存的更改", "已同步", "设置已保存 [未生效]", "已同步"])

    def test_settings_saved_elsewhere(self):
        """A page without edits follows them; one with edits is told, and loses none."""
        got = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10); const seen = [];
            const at = async (seq, config_revision = 'two') => { followSettings({seq, config_revision}); await wait(5); return [STATE.config.default_preset, DIRTY, bar()]; };
            const other = JSON.parse(JSON.stringify(config)); other.default_preset = 'q'; server.state = {...server.state, config: other, config_digest: 'twofold'};
            seen.push(await at(1), await at(1), await at(2, 'one'), await at(3));   // one answer, or an older one, is not enough
            BRIR_MUTS_IN_FLIGHT = 1; seen.push(await at(4)); BRIR_MUTS_IN_FLIGHT = 0;  // a room is being imported
            seen.push(await at(5)); PRESSED_EL = {}; seen.push(await at(6)); PRESSED_EL = null;
            seen.push(await at(7));
            server.state = {...server.state, config, config_digest: 'one'}; setDeviceMaxRate('02:00:00:00:00:0b', '96000');
            seen.push(await at(8, 'one'), await at(9, 'one'), STATE.config.device_max_rates);
            seen.push(await at(10)); return seen;
        }""", CONFIG, {})
        self.assertEqual(got[:8], [["p", False, "已同步"]] * 7 + [["q", False, "已同步"]])
        self.assertEqual(got[8:], [["q", True, "有未保存的更改"], ["q", True, "有未保存的更改 [已在其他位置修改]"], {B: 96000}, ["q", True, "有未保存的更改"]])

    def test_list_of_players_follows_and_leaves_the_draft_alone(self):
        got = page("async (config, stored) => {" + OPEN + """
            const names = {}; let drawn = 0;
            Object.defineProperty(globalThis, 'localStorage', {configurable: true, value: {getItem: k => names[k] ?? null, setItem(k, v) { names[k] = v; }}});
            globalThis.renderDevicesTab = () => { drawn++; };
            load('app_controller.js'); await wait(10); setDeviceMaxRate('02:00:00:00:00:0a', '96000'); drawn = 0;
            const [a, b] = ['02:00:00:00:00:0a', '02:00:00:00:00:0b'], seen = [];
            const see = answer => { followPlayers(answer); seen.push([drawn, ...allKnownDevices().map(d => [d.name, d.online, d.leader, d.maxRate].join())]); };
            const study = {id: a, name: 'Study', connected: true}, room = {id: b, name: 'Room', connected: true, sync_master: b}, player_caps = {[a]: {max_rate: 768000}};
            see({players: []}); see({players: [study], player_caps}); see({players: [study], player_caps});
            see({players: [{...study, sync_master: b}, room], player_caps}); see({players: [], partial: true}); see({players: [{...study, connected: false}]}); see({players: []});
            seen.push([STATE.config.device_max_rates, DIRTY, names.hifi_dsp_player_names_v1, syncBadge(syncLeader({id: a, sync_master: b}, [room])), syncBadge('')]);
            STATE.player_caps = {[b]: {max_rate: 192000}}; see({players: [], partial: true}); // LMS has just gone away
            return seen;
        }""", CONFIG, {})
        self.assertEqual(got[:7], [[0, f"{A},false,,0"], [1, "Study,true,,768000"], [1, "Study,true,,768000"], [2, "Study,true,Room,768000", "Room,true,,0"],
                                   [2, "Study,true,Room,768000", "Room,true,,0"], [3, "Study,false,,0"], [4, "Study,false,,0"]])
        self.assertEqual(got[7][:4:1][:2] + [json.loads(got[7][2]), got[7][4]], [{A: 96000}, True, {A: "Study", B: "Room"}, ""])
        self.assertRegex(got[7][3], r'title="使用「Room」的方案播放".*>同步 · Room<')
        self.assertEqual(got[8][1:], ["Room,false,,192000", "Study,false,,0"])

    def test_scrolling_with_the_finger_on_a_slider_changes_nothing(self):
        got = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10); ACTIVE_PRESET = 'p';
            const st = STATE.config.presets.p.effects.pass_h2 = {enabled: true, level_pct: 1}, seen = [];
            updateSignalChainDom = renderCurveSvg = () => {};
            const slider = {value: '1', dataset: {input: 'fx-float-slide', fx: 'pass_h2', key: 'level_pct', fmt: 'pct2'}, closest: s => (s === '.mojo-row' ? null : slider),
                dispatchEvent: () => fire('input')};
            const fire = (name, more) => on[name].forEach(f => f({target: slider, ...more}));
            for (const [pointerType, end, dirty, to = '3'] of [['touch', 'pointercancel', false], ['touch', 'pointerup', false], ['mouse', 'pointercancel', false], ['touch', 'pointercancel', true], ['touch', 'pointercancel', false, '0']]) {
                st.level_pct = 1; slider.value = '1'; setDirty(dirty); const rev = EDIT_REV;
                fire('pointerdown', {pointerType}); slider.value = to; fire('input'); fire(end); seen.push([st.level_pct, slider.value, DIRTY, EDIT_REV === rev]);
            }
            fire('pointercancel'); seen.push(st.level_pct);
            // The settings are saved while the finger is down: the server has the value that is taken back.
            st.level_pct = 1; slider.value = '1'; setDirty(false); server.slow = 50;
            server.save = config => { server.state.config_digest = 'two'; server.state.config = config; return {ok: true, saved: true, config_digest: 'two'}; };
            fire('pointerdown', {pointerType: 'touch'}); slider.value = '3'; fire('input'); const saving = saveAll(); await wait(10); fire('pointercancel');
            setDeviceMaxRate('02:00:00:00:00:0a', '96000'); await saving; await wait(20);
            seen.push([STATE.config.presets.p.effects.pass_h2.level_pct, STATE.config.device_max_rates, DIRTY, server.state.config.presets.p.effects.pass_h2.level_pct]); return seen;
        }""", CONFIG, {})
        self.assertEqual(got, [[1, "1", False, True], [3, "3", True, False], [3, "3", True, False], [1, "1", True, False], [1, "1", False, True], 1, [1, {A: 96000}, True, 3]])

    def test_errors_stay_long_enough_to_be_read(self):
        self.assertEqual(page("""() => { const times = []; globalThis.setTimeout = (f, ms) => times.push(ms); toast('a'); toast('b', true); return times; }"""), [3600, 10000])

    def test_monitor_tells_a_state_in_one_badge(self):
        got = page("""() => {
            STATE = {config: {presets: {p: {effects: {}}}}}; ACTIVE_PRESET = 'p'; updateSignalChainDom = renderCurveSvg = () => {};
            const pl = {id: 'a', name: 'A', connected: true, mode: 'play', preset_id: 'p', preset_name: 'P', track: {id: '1', title: 'T', type: 'mp3'}, fresh: true, freshness_reason: 'live'};
            const wet = {route: {kind: 'hyper', format: 'wav', out_rate: 96000, dec_rate: 48000, preset_id: 'p'}, telemetry: {}}, dry = {route: {native_passthrough: true, format: 'flc', out_rate: 44100}};
            const at = id => elements[id].innerHTML;
            const see = more => { patchLiveDom({players: [{...pl, ...more}, {id: 'b', name: 'B', connected: true, mode: 'stop'}]});
                return [elements['live-state'].textContent, elements['live-state'].className, (at('live-path').match(/live-preset">(.*)<\\/span>/) || [])[1] ?? '', LIVE_PRESET]; };
            const paused = {mode: 'pause', freshness_reason: 'paused'};
            const seen = [see(wet), see({...wet, freshness_reason: 'buffered_final'}), see({...wet, ...paused}), see(dry), see({...dry, ...paused, fresh: false}),
                see({fresh: false, freshness_reason: 'no_live_route'}), see({mode: 'pause', fresh: false, freshness_reason: 'no_live_route'}), see({mode: 'stop', freshness_reason: 'stopped'})];
            seen.push(see({...wet, sync_master: 'a'})[2], see({...wet, sync_master: 'b'})[2].replace(/<[^>]+>/g, ' ').trim());
            for (const volume of [null, 100, 62, -40]) { see({...wet, volume}); seen.push(at('live-notes').replace(/<[^>]+>/g, '')); }
            for (const volume of [100, 55, -55]) { see({...dry, volume}); seen.push([elements['live-levels'].hidden, at('live-notes').replace(/<[^>]+>/g, '')]); }
            // Nothing below moves when the figures of a new track arrive a moment after its name.
            const figures = more => { see(more); return [elements['live-levels'].hidden, ...['gain', 'peak', 'rt'].map(k => at('live-' + k))]; };
            const waits = {fresh: false, telemetry: null};
            const figured = [figures({...wet, telemetry: {headroom_db: -3, peak_dbfs: -1, dsp_realtime_factor: 9}}), figures({...wet, ...waits, freshness_reason: 'awaiting_sidecar'}),
                figures({...waits, route: null, freshness_reason: 'switching'}), figures({...waits, route: {...wet.route, kind: 'starting'}, freshness_reason: 'starting'}), figures(dry), figures({...waits, freshness_reason: 'no_live_route'}),
                figures({...wet, telemetry: null, route: {...wet.route, kind: 'transcode_external'}, freshness_reason: 'transcode_external'})]; // a part of a track without effects
            patchLiveDom({players: [], partial: true}); seen.push(elements['live-state'].textContent + at('live-track-sub'));
            const tel = {loudness_match_active: true, loudness_track_mode: 'album', loudness_track_gain_db: -3};
            for (const more of [{loudness_cache: 'hit'}, {loudness_cache: 'miss', loudness_clip_capped: true}, {loudness_cache: 'unavailable'}, {loudness_track_mode: 'off', loudness_cache: 'miss'}])
                seen.push([liveGainText({...tel, ...more}).replace('\\u00a0', ' '), liveGainBadges({...tel, ...more})]);
            const why = ['track_miss', 'db_missing', 'album_incomplete', 'track_unavailable', 'db_error:DatabaseError', 'cue_slice', 'declip_unmeasured'].map(reason => liveGainBadges({...tel, loudness_cache: 'miss', loudness_miss_reason: reason}));
            return [...seen, why, figured];
        }""")
        self.assertEqual([figures[:1] if figures[0] else figures for figures in got.pop()], [[False, "-3.0\u00a0dB", "-1.0\u00a0dBFS", "9.0×"], *[[False, "—", "—", "—"]] * 3, *[[True]] * 3])
        self.assertEqual([re.sub(r'<span class="badge "(?:[^>]*title="([^"]*)")?[^>]*>([^<]+)</span>', r"\2: \1", badges) for badges in got.pop()],
                         [*["缺少响度数据: 此曲目的响度尚未测量"] * 2, "缺少响度数据: 此专辑的响度数据不完整", "缺少响度数据: 此曲目无法测出响度", "缺少响度数据: 未能读取响度数据",
                          "未对齐: CUE 分轨不进行响度对齐", "削波重建后未测量: "])
        # Playing through the DSP is the usual state, of which nothing is said.
        self.assertEqual([x[:2] + x[3:] for x in got[:8]], [["", "badge ok", "p"]] * 2 + [["已暂停", "badge ", "p"], ["原码直通", "badge ok", "p"], ["已暂停", "badge ", "p"]]
                         + [["未处理", "badge ", ""]] * 2 + [["待机", "badge ", ""]])
        self.assertEqual([x[2] for x in got[:8]], ["P"] * 5 + [""] * 3)
        self.assertEqual(got[8:14], ["P", "P 同步 · B", "", "", "音量 62%", "已静音"])
        self.assertEqual([got[14][0], *got[15:18]], [True, [False, "音量 55%"], [False, "已静音"], '<span class="is-warn">无法连接音乐服务，正在重试</span>'])
        self.assertEqual([[text, re.sub(r'<span class="badge (\w*)"[^>]*>([^<]+)</span>', r"\1:\2", badges)] for text, badges in got[18:]],
                         [["专辑 -3.0 dB", ""], ["", ":缺少响度数据 on:增益受限"], ["", "warn:测量无效"], ["", ""]])


if __name__ == "__main__":
    unittest.main()
