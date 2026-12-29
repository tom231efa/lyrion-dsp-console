#!/usr/bin/env python3
"""What the page keeps and follows by itself: unsaved edits, the players, settings saved elsewhere, and what it says of them. Needs aiohttp and Node.

    python3 -m unittest tests.test_page_state
"""

import json
import re
import shutil
import unittest

from tests.test_live_text import live_api, page

A, B = "02:00:00:00:00:0a", "02:00:00:00:00:0b"
CONFIG = {"version": 15, "default_preset": "p", "device_bindings": {A: "q"}, "device_max_rates": {}, "custom_devices": [], "presets": {
    "p": {"name": "P", "headroom_db": 0, "effects": {"pass_h2": {"enabled": False}}},
    "q": {"name": "Q", "headroom_db": 0, "effects": {"pass_h2": {"enabled": False}}}}}
# Opens the page on what `server` holds: `state` is the answer of api/state, `kept` the storage of this tab, `said` every message.
OPEN = """
    const kept = {...stored}, said = [], server = {state: {config: JSON.parse(JSON.stringify(config)), config_digest: 'one', players: [], player_caps: {}, effects_catalog: []}};
    Object.defineProperty(globalThis, 'sessionStorage', {configurable: true, value: {getItem: k => kept[k] ?? null, setItem(k, v) { kept[k] = v; }, removeItem(k) { delete kept[k]; }}});
    for (const name of ['renderAll', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab', 'updateTabIndicator', 'startLiveMonitor', 'fetchBrirFiles', 'fetchLufsStatus']) globalThis[name] = () => {};
    globalThis.toast = (msg, bad = false) => said.push([msg, bad]);
    globalThis.CSS = {escape: x => x};
    globalThis.fetch = async (url, request) => {
        if (server.down) throw new Error('down');
        if (request) await wait(server.slow ?? 0);
        return {ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(request ? server.save(JSON.parse(request.body).config) : server.state))};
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
        reopen = "async (config, stored, change) => {" + OPEN + """
            const own = STATE => [STATE.config.presets.p.effects.pass_h2.enabled, STATE.config.presets.p.headroom_db, Object.keys(STATE.config.device_bindings).length];
            (0, eval)('(' + change + ')')(server);
            load('app_controller.js'); await wait(10);
            if (server.down) { server.down = false; await refreshState(false); }
            const seen = [own(STATE), ACTIVE_PRESET, PRESET_HEADROOM_MODE.get('p')?.mode ?? '', DIRTY, said.map(x => x[0])];
            await wait(330);
            seen.push(Boolean(draft())); await refreshState(false); seen.push(draft(), own(STATE), DIRTY);
            return seen;
        }"""
        edited, plain, lost = [True, -4.5, 2], [False, 0, 1], "设置在此期间已更改，未保存的更改无法恢复。"
        gone = [None, plain, False]
        for change, wanted in (
                ("server => {}", [edited, "p", "auto", True, [], True, *gone]),
                # The first answer never came; "Recheck" opens the page.
                ("server => { server.down = true; }", [edited, "p", "auto", True, None, True, *gone]),
                ("server => { server.state.config_digest = 'two'; }", [plain, "p", "", False, [lost], False, *gone])):
            with self.subTest(change):
                got = page(reopen, CONFIG, stored, change)
                if wanted[4] is None:
                    self.assertNotIn(lost, got[4])
                    got[4] = None
                self.assertEqual(got, wanted)
        # Closed while it saved: the server has it all, and has completed the effect.
        done = "server => { server.state.config_digest = 'two'; server.state.config = %s; server.state.config.presets.p.effects.pass_h2.level_pct = 1; }"
        saved = json.loads(stored["hifi_dsp_draft_v1"])["config"]
        self.assertEqual(page(reopen, CONFIG, stored, done % json.dumps(saved))[:6], [edited, "p", "auto", False, [], False])
        for part, key in (("device_bindings", B), ("presets", "x")):  # one entry more on the server, which the draft had removed
            more = {**saved, part: {**saved[part], "02:00:00:00:00:0c" if part == "device_bindings" else key: saved[part][key if key == B else "p"]}}
            self.assertEqual(page(reopen, CONFIG, stored, done % json.dumps(more))[4], [lost], part)
        self.assertEqual(page(reopen, CONFIG, {"hifi_dsp_draft_v1": "{ broken"}, "server => {}")[3:5], [False, []])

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
        self.assertEqual(got, ["one", None, "已同步", ["three", {A: 96000}, "有未保存更改"]])

    def test_edits_made_while_the_page_saved_outlive_it(self):
        kept = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10);
            server.slow = 5000; setAsDefaultPreset('q'); saveAll(); setDeviceMaxRate('02:00:00:00:00:0a', '96000'); await wait(330);
            return kept;
        }""", CONFIG, {})
        reopen = "async (config, stored, change) => {" + OPEN + """
            (0, eval)('(' + change + ')')(server);
            load('app_controller.js'); await wait(10);
            const seen = [STATE.config.default_preset, STATE.config.device_max_rates, STATE.config_digest, DIRTY, said.map(x => x[0])];
            await refreshState(false); return [...seen, DIRTY];
        }"""
        both, lost = ["q", {A: 96000}], "设置在此期间已更改，未保存的更改无法恢复。"
        for change, wanted in (("server => {}", [*both, "one", True, []]),  # the save never came through
                               ("server => { server.state.config_digest = 'two'; server.state.config.default_preset = 'q'; }", [*both, "two", True, []]),
                               ("server => { server.state.config_digest = 'two'; server.state.config.device_max_rates = {x: 48000}; }",
                                ["p", {"x": 48000}, "two", False, [lost]])):
            self.assertEqual(page(reopen, CONFIG, kept, change), [*wanted, False], change)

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
        self.assertEqual(got, ["有未保存更改", "设置已保存 [未生效]", "有未保存更改", "已同步", "设置已保存 [未生效]", "已同步"])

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
        self.assertEqual(got[8:], [["q", True, "有未保存更改"], ["q", True, "有未保存更改 [已在别处更改]"], {B: 96000}, ["q", True, "有未保存更改"]])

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
        self.assertRegex(got[7][3], r'title="使用 Room 的方案播放".*>同步 · Room<')
        self.assertEqual(got[8][1:], ["Room,false,,192000", "Study,false,,0"])

    def test_scrolling_with_the_finger_on_a_slider_changes_nothing(self):
        got = page("async (config, stored) => {" + OPEN + """
            load('app_controller.js'); await wait(10); ACTIVE_PRESET = 'p';
            const st = STATE.config.presets.p.effects.pass_h2 = {enabled: true, level_pct: 1}, seen = [];
            updateSignalChainDom = renderCurveSvg = () => {};
            const slider = {value: '1', dataset: {input: 'fx-float-slide', fx: 'pass_h2', key: 'level_pct', fmt: 'pct2'}, closest: s => (s === '.mojo-row' ? null : slider),
                dispatchEvent: () => fire('input')};
            const fire = (name, more) => on[name].forEach(f => f({target: slider, ...more}));
            for (const [pointerType, end, dirty] of [['touch', 'pointercancel', false], ['touch', 'pointerup', false], ['mouse', 'pointercancel', false], ['touch', 'pointercancel', true]]) {
                st.level_pct = 1; slider.value = '1'; setDirty(dirty); const rev = EDIT_REV;
                fire('pointerdown', {pointerType}); slider.value = '3'; fire('input'); fire(end); seen.push([st.level_pct, slider.value, DIRTY, EDIT_REV === rev]);
            }
            fire('pointercancel'); seen.push(st.level_pct); return seen;
        }""", CONFIG, {})
        self.assertEqual(got, [[1, "1", False, True], [3, "3", True, False], [3, "3", True, False], [1, "1", True, False], 1])

    def test_errors_stay_long_enough_to_be_read(self):
        self.assertEqual(page("""() => { const times = []; globalThis.setTimeout = (f, ms) => times.push(ms); toast('a'); toast('b', true); return times; }"""), [3600, 10000])

    def test_monitor_tells_a_state_in_one_badge(self):
        got = page("""() => {
            STATE = {config: {presets: {p: {effects: {}}}}}; ACTIVE_PRESET = 'p'; updateSignalChainDom = renderCurveSvg = () => {};
            const pl = {id: 'a', name: 'A', connected: true, mode: 'play', preset_id: 'p', preset_name: 'P', track: {id: '1', title: 'T', type: 'mp3'}, fresh: true, freshness_reason: 'live'};
            const wet = {route: {kind: 'hyper', format: 'wav', out_rate: 96000, dec_rate: 48000, preset_id: 'p'}, telemetry: {}}, dry = {route: {native_passthrough: true, format: 'flc', out_rate: 44100}};
            const see = more => { patchLiveDom({players: [{...pl, ...more}, {id: 'b', name: 'B', connected: true, mode: 'stop'}]});
                const at = id => elements[id].innerHTML; return [elements['live-state'].textContent, elements['live-state'].className, at('live-preset'), at('live-fx-spec'), LIVE_PRESET]; };
            const paused = {mode: 'pause', freshness_reason: 'paused'};
            const seen = [see(wet), see({...wet, freshness_reason: 'buffered_final'}), see({...wet, ...paused}), see(dry), see({...dry, ...paused, fresh: false}),
                see({fresh: false, freshness_reason: 'no_live_route'}), see({mode: 'pause', fresh: false, freshness_reason: 'no_live_route'}), see({mode: 'stop', freshness_reason: 'stopped'})];
            seen.push(see({...wet, sync_master: 'a'})[2], see({...wet, sync_master: 'b'})[2].replace(/<[^>]+>/g, ''), elements['live-vol'].textContent);
            patchLiveDom({players: [], partial: true}); seen.push(elements['live-state'].className);
            const tel = {loudness_match_active: true, loudness_track_mode: 'album', loudness_track_gain_db: -3};
            for (const more of [{loudness_cache: 'hit'}, {loudness_cache: 'miss', loudness_clip_capped: true}, {loudness_cache: 'unavailable'}, {loudness_track_mode: 'off', loudness_cache: 'miss'}])
                seen.push([liveGainText({...tel, ...more}).replace('\\u00a0', ' '), liveGainBadges({...tel, ...more})]);
            return seen;
        }""")
        self.assertEqual([x[:2] + x[4:] for x in got[:8]], [["DSP 实时", "badge ok", "p"]] * 2 + [["已暂停", "badge ", "p"], ["原码直通", "badge ok", "p"], ["已暂停", "badge ", "p"]]
                         + [["未处理", "badge ", ""]] * 2 + [["待机", "badge ", ""]])
        self.assertEqual([x[2] for x in got[:8]], ["P"] * 5 + ["", "", "P"])
        self.assertEqual([got[3][3], got[8], got[9], got[10], got[11]], ["", "P", "P 同步 · B", "音量 —", "badge warn"])
        self.assertEqual([[text, re.sub(r'<span class="badge (\w*)"[^>]*>([^<]+)</span>', r"\1:\2", badges)] for text, badges in got[12:]],
                         [["专辑 -3.0 dB", ""], ["", ":未缓存 on:已限峰"], ["", "warn:测量无效"], ["", ""]])


if __name__ == "__main__":
    unittest.main()
