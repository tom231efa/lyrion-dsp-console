#!/usr/bin/env python3
"""The tab of the loudness scan: what it makes of an answer of the server, and when it asks. Needs aiohttp and Node.

    python3 -m unittest tests.test_loudness_tab
"""

import shutil
import unittest

from tests.test_live_text import live_api, page

PLAN = {"after_update": True, "repeat": "12h", "time": "03:00", "weekday": 0, "parallel": 2}
REST = {
    "state": "done", "active": False, "tracks": {"queued": 12, "done": 12, "measured": 12, "failed": 0}, "current": [], "eta_sec": None, "clock": "2027-01-02T14:05:10",
    "cache": {"tracks": 926, "albums": 65, "missing": 0, "median_lufs": -10.24, "range_lufs": [-24.8, -5.1]},
    "last": {"state": "done", "force": False, "started": "2027-01-02T03:00:00", "seconds": 245, "measured": 12, "failed": 0, "error": ""},
    "failures": [], "next": "2027-01-03T03:00", "waiting_for_use": False, "schedule": PLAN,
}
# The page as far as this tab needs it, with a server that answers as `tell` says and notes what it is sent. It does not ask again by
# itself, but notes when it would.
TAB = """
    const sent = [], said = [], waits = [], timer = setTimeout, later = ms => new Promise(done => timer(done, ms));
    globalThis.setTimeout = (f, ms) => (f === followLoudness ? void waits.push(ms) : timer(f, ms));
    document.documentElement = {lang: 'zh-CN'};
    Object.assign(document.getElementById('pane-scan').classList, {contains: () => globalThis.looking ?? true});
    for (const id of ['scan-facts', 'scan-plan', 'scan-failures', 'scan-state']) document.getElementById(id).querySelector = () => null;
    globalThis.toast = (text, fault = false) => said.push([text, fault]); globalThis.confirm = () => true;
    const serve = tell => { globalThis.fetch = async (url, options) => {
        const what = url.split('/').pop(), body = options?.body ? JSON.parse(options.body) : null;
        if (body) sent.push([what, body]);
        const [status, answer, wait = 0] = await tell(what, body); await later(wait);
        return {ok: status < 300, status, json: async () => structuredClone(answer)}; }; };
    const plain = html => html.replace(/<span class="badge ([a-z]*)"[^>]*>/g, ' $1:').replace(/<[^>]+>/g, ' ').replace(/\\s+/g, ' ').trim();
"""


@unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
class LoudnessTabTest(unittest.TestCase):
    def facts(self, **other):
        return dict(page("st => {" + TAB + "return loudnessFacts(st).map(([name, value]) => [name, plain(value)]); }", {**REST, **other}))

    def test_what_it_shows(self):
        last = REST["last"]
        self.assertEqual(self.facts(), {"曲库": "曲目 ok:926 专辑 ok:65 中位响度 :−10.2 LUFS", "上次扫描": "今天 03:00 · 用时 4 分钟 新增 ok:12", "下次扫描": "明天 03:00"})
        busy = self.facts(active=True, state="running", tracks={"queued": 926, "done": 583, "measured": 581, "failed": 2}, eta_sec=845, current=["A/B/01 x.flac", "y.dsf"])
        self.assertEqual((busy["进度"], busy["正在测量"]), ("583 / 926 · 约剩 14 分钟 失败 warn:2", "01 x.flac A/B y.dsf"))
        self.assertEqual(self.facts(active=True, state="running", tracks={"queued": 9, "done": 1, "measured": 1, "failed": 0})["进度"], "1 / 9")
        for tracks in ({"queued": 0, "done": 0, "measured": 0, "failed": 1}, {"queued": 4, "done": 4, "measured": 4, "failed": 0}):  # of the first of two folders
            self.assertNotIn("进度", self.facts(active=True, state="discovering", tracks=tracks))
        # One that could not even be opened was never waiting its turn.
        self.assertEqual(self.facts(active=True, state="running", tracks={"queued": 6, "done": 6, "measured": 4, "failed": 5})["进度"], "6 / 6 失败 warn:2")
        for given, want in (({"state": "stopped", "seconds": 20}, "今天 03:00 · 用时 20 秒 :已停止 新增 ok:12"), ({"state": "failed", "error": "root_unavailable", "measured": 0}, "今天 03:00 · 用时 4 分钟 warn:音乐文件夹不可用"),
                            ({"state": "failed", "error": "x", "measured": 0}, "今天 03:00 · 用时 4 分钟 warn:失败"), ({"state": "failed", "error": "interrupted"}, "今天 03:00 warn:已中断 新增 ok:12"), ({"force": True, "measured": 900, "failed": 3, "seconds": 7260}, "今天 03:00 · 用时 2 小时 1 分钟 已扫描 ok:900 失败 warn:3")):
            self.assertEqual(self.facts(last={**last, **given})["上次扫描"], want)
        empty = {"tracks": 0, "albums": 0, "missing": 0, "median_lufs": None, "range_lufs": None}
        self.assertEqual(self.facts(cache=empty, last=None, next=None, waiting_for_use=True), {"曲库": "曲目 :0 专辑 :0", "上次扫描": "尚未扫描", "下次扫描": "启用曲目响度对齐后开始"})
        self.assertEqual(self.facts(cache={**empty, "missing": 31})["曲库"], "曲目 :0 专辑 :0 不在曲库 warn:31 清除")
        self.assertNotIn("上次扫描", self.facts(last=None))  # of a version that left no note of it
        for plan, want in (({}, "曲库下次更新后"), ({"after_update": False}, "仅手动")):
            self.assertEqual(self.facts(next=None, schedule={**PLAN, "repeat": "off", **plan})["下次扫描"], want)

    def test_a_list_that_ends_early_says_so(self):
        shown = lambda failed: page("""async rest => {""" + TAB + """
            serve(() => [200, rest]); await followLoudness();
            return plain(document.getElementById('scan-failures').innerHTML).replace(/ 无法测量( |$)/g, '$1').trim(); }""",
                                    {**REST, "last": {**REST["last"], "failed": failed}, "failures": [{"path": f"a/{n}.flac", "reason": "x"} for n in range(3)]})
        self.assertEqual([" ".join(shown(n).split()[-3:]) for n in (3, 250)][1], "仅列出前 3 首")
        self.assertNotIn("仅列出", shown(3))

    def test_times_are_those_of_the_server(self):
        told = page("""at => ['zh-CN', 'en'].map(lang => { document.documentElement = {lang}; return at.map(t => scanTime(t, '2027-01-01T00:30:00')); })""",
                    ["2026-12-31T23:59:00", "2027-01-01T03:00", "2027-01-02T03:00", "2027-01-03T03:00", "2026-12-25T13:00:00"])
        self.assertEqual(told, [["昨天 23:59", "今天 03:00", "明天 03:00", "1月3日 03:00", "12月25日 13:00"], ["昨天 23:59", "今天 03:00", "明天 03:00", "Jan 3 03:00", "Dec 25 13:00"]])

    def test_it_asks_only_while_somebody_looks(self):
        """And more often while a scan runs. An answer that comes after a later one counts for nothing."""
        self.assertEqual(page("async rest => {" + TAB + """
            let asked = 0, answer = [200, rest];
            serve(() => { asked += 1; return answer; });
            globalThis.looking = false; await followLoudness(); const unseen = asked;
            globalThis.looking = true; await followLoudness();
            answer = [200, {...rest, active: true, tracks: {queued: 9, done: 4, measured: 4, failed: 0}}]; await followLoudness();
            answer = [500, {}]; await followLoudness();
            answer = [200, {...rest, clock: 'late'}, 30]; const first = followLoudness();
            answer = [200, {...rest, cache: {error: true, tracks: 0}}]; await followLoudness(); await first;
            return [unseen, asked, waits, LOUDNESS.clock, LOUDNESS.cache.tracks]; }""", REST), [0, 5, [15000, 2000, 2000, 15000], REST["clock"], 926])

    def test_the_schedule_is_saved_as_it_is_changed(self):
        """Once for changes that follow each other, in their order, and an answer from before does not take them back."""
        self.assertEqual(page("async rest => {" + TAB + """
            let now = rest.schedule, slow = 0;
            serve(async (what, body) => { const before = {...rest, schedule: now}; if (what !== 'schedule') return [200, before, slow]; now = body; return [200, {ok: true, schedule: body}, 20]; });
            await followLoudness();
            slow = 60; const old = followLoudness(); setScanPlan('repeat', 'week'); setScanPlan('weekday', 6); setScanPlan('weekday', 6); setScanPlan('time', '');
            await old; const meanwhile = {...LOUDNESS.schedule};
            slow = 0; await later(60); const first = sent.splice(0);
            for (const t of ['04:00', '04:03', '04:30']) setScanPlan('time', t);
            await later(500); const typing = sent.length; await later(600);
            serve(what => [what === 'schedule' ? 400 : 200, what === 'schedule' ? {ok: false, message: 'no'} : {...rest, schedule: now}]);
            setScanPlan('parallel', 4); await later(30);
            return [meanwhile, first.map(s => s[1]), typing, sent.map(s => s[1].time), LOUDNESS.schedule.parallel, said]; }""", REST),
            [{**PLAN, "repeat": "week", "weekday": 6}, [{**PLAN, "repeat": "week", "weekday": 6}], 0, ["04:30", "04:30"], 2, [["已保存扫描日程", False], ["已保存扫描日程", False], ["no", True]]])

    def test_what_the_buttons_do(self):
        self.assertEqual(page("async rest => {" + TAB + """
            serve(what => [what === 'scan' ? 202 : 200, {ok: true, ...rest, cache: {...rest.cache, missing: 31}}]);
            await followLoudness(); await startLoudnessScan('missing', false); await startLoudnessScan('library', true); await stopLoudnessScan();
            let asked = ''; globalThis.confirm = text => { asked = text; return false; };
            await forgetLoudness(); await startLoudnessScan('library', true); const refused = sent.length;
            globalThis.confirm = () => true; await forgetLoudness();
            serve(() => [409, {ok: false, message: 'busy'}]); await stopLoudnessScan();
            serve(() => { throw new Error('gone'); }); await stopLoudnessScan();
            return [sent, refused, asked, said]; }""", REST),
            [[["scan", {"scope": "missing", "force": False}], ["scan", {"scope": "library", "force": True}], ["stop", {}], ["forget", {}], ["stop", {}], ["stop", {}]], 3, "重新扫描整个曲库？",
             [["已开始扫描", False], ["已开始扫描", False], ["已停止扫描", False], ["已清除扫描结果", False], ["busy", True], ["gone", True]]])


if __name__ == "__main__":
    unittest.main()
