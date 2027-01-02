#!/usr/bin/env python3
"""What the panel says is being done to the sound, from the pipeline and the engine through the panel's server to the page:
every effect by itself and without upsampling, and the signal chain of the preset against what is played. Needs aiohttp, numpy, FFmpeg, Node and the binaries, as test_pipeline does.

    HYPER_SINC=/path/to/hyper-sinc DSD_PLUS=/path/to/dsd-plus SOX_DSD=/path/to/sox-dsd python3 -m unittest tests.test_live_text
"""

import asyncio
import contextvars
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from tests import test_pipeline
from tests.test_effect_schema import USUAL, web_constants
from tests.test_engine import DSD_READY, np, one_bit, write_dsf

try:
    from dsp_app import api, i18n, live_api, lms_bridge, presets
    from hifi_pipeline import headphones, modulators
except ImportError:
    live_api = None

STATIC = Path(__file__).resolve().parents[1] / "web/dsp_app/static"
BUTTON = STATIC.parents[2] / "lms-plugin/HiFiDSPCaps/HTML/EN/plugins/HiFiDSPCaps/html/dsp-button.js"
# Runs a function within the page's own scripts on the data that follows. The document has every element asked for, all empty.
PAGE = """const fs = require('fs'), vm = require('vm'), elements = global.elements = {}, heard = global.heard = {};
const addEventListener = (name, f) => { (heard[name] ??= []).push(f); };
global.window = {location: {search: '', hostname: 'localhost', href: 'http://localhost/'}, addEventListener};
window.self = window.top = window;
const blank = () => ({dataset: {}, style: {}, classList: {add() {}, toggle() {}}, querySelectorAll: () => [], addEventListener() {}, setAttribute() {}, removeAttribute() {}});
global.document = {...blank(), addEventListener, body: blank(), getElementById: id => elements[id] ??= blank()};
global.load = name => vm.runInThisContext(fs.readFileSync(`${process.argv[1]}/${name}`, 'utf8'));
vm.runInThisContext(`const RULES = ${process.argv[4]}`);
process.argv[3].split(' ').forEach(load);
const run = vm.runInThisContext(`(${process.argv[2]})`);
(async () => console.log(JSON.stringify(await run(...JSON.parse(fs.readFileSync(0, 'utf8'))))))();"""


def page(function, *data, lang="zh_CN"):
    scripts = (*([f"{lang}.js"] if lang != "en" else []), *api.JS_BUNDLE_ORDER[:-1])
    rules = contextvars.copy_context().run(lambda: (i18n.use(lang), api.page_rules())[1])
    done = subprocess.run(["node", "-e", PAGE, str(STATIC), function, " ".join(scripts), rules], input=json.dumps(data).encode(), capture_output=True)
    if done.returncode:
        raise AssertionError(done.stderr.decode())
    return json.loads(done.stdout)


class UploadTest(unittest.TestCase):
    @unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
    def test_no_part_of_an_upload_holds_up_the_server(self):
        """Receiving a part takes about a tenth of a second, whatever the connection."""
        send = """async (speeds, wait, total) => {
            let now = 0; const sent = [];
            performance.now = () => now;
            fetch = async (url, options) => {
                const took = options.body.size / speeds[Math.min(sent.length, speeds.length - 1)];
                sent.push([Number(new URLSearchParams(url.split('?')[1]).get('offset')), options.body.size, took]);
                now += wait + took; return {ok: true}; };
            const id = await sendInParts({size: total, slice: (from, to) => ({size: Math.min(to, total) - from})});
            return {id, sent, now}; }"""
        total = 9_000_001
        # Bytes a millisecond, the milliseconds that any answer takes, and the largest part expected.
        for speed, wait, largest in ((60, 30, 8192), (125, 30, 12500), (500, 5, 50000), (10000, 2, 1000000), (100000, 100, 1048576)):
            with self.subTest(speed=speed, wait=wait):
                got = page(send, [speed], wait, total)
                self.assertRegex(got["id"], r"\A[0-9a-f]{32}\Z")
                at = 0
                for offset, size, _ in got["sent"]:
                    self.assertEqual(offset, at)
                    at += size
                self.assertEqual(at, total)
                self.assertAlmostEqual(max(size for _, size, _ in got["sent"][2:]) / largest, 1, delta=0.1)
                self.assertLess(max(took for *_, took in got["sent"][2:]), 140)
                self.assertLess(got["now"], 1.6 * total / speed + 25 * wait)  # little of it is spent on waiting
        # When the connection slows down, one part is too large at most.
        got = page(send, [10000] * 9 + [500], 2, total)
        self.assertEqual(sum(took > 140 for *_, took in got["sent"]), 1)
        # The panel gets to see an empty file as well, and says what is wrong with it.
        self.assertEqual(page(send, [1000], 1, 0)["sent"], [[0, 0, 0]])


def catalog_in(lang):
    """The effects as the panel's server hands them to a page. Most of these tests look at the Chinese one."""
    i18n.use(lang)
    try:
        return [lms_bridge.summarize_effect_status(e) for e in web_constants.DEFAULT_EFFECTS_CATALOG["effects"]]
    finally:
        i18n.use("en")


CATALOG = catalog_in("zh_CN") if live_api else []


def shipped_headphones():
    """The target curves as the page has them from /api/state."""
    out = []
    for model, curves in headphones.curves().items():
        told = dict(re.findall(r"^(name|short|order) (.+)$", Path(next(iter(curves.values())).path).read_text("utf-8"), re.M))
        out.append((int(told.pop("order")), {"id": model, **told, "group": "", "own": False, "curves": {t: curve.bands for t, curve in curves.items()}}))
    return [h for _, h in sorted(out, key=lambda entry: entry[0])]


HEADPHONES = shipped_headphones() if live_api else []
# Settings that are heard, and what the page says when that is not the name of the effect.
EFFECTS = {
    "wta_upsampler": ({"taps": 1048576}, "1M P20"), "chord_voicing": ({}, None), "dsd_plus": ({}, None), "declip_restore": ({}, "削波重建"),
    "tube_300b": ({}, None), "pass_h2": ({}, None), "pultec_eqp1a": ({"hf_boost": 3.0}, None), "neve_1073": ({}, None), "otl_hd820": ({}, None),
    "rme_loudness": ({"source": "manual", "manual_vol_db": -40.0}, None), "linkwitz_transform": ({}, None), "analog_tape": ({}, None),
    "r2r_dac": ({}, "R-2R TDA1541A NOS"), "turntable_vinyl": ({}, "Linn Sondek LP12 黑胶"), "shellac_78": ({}, "虫胶唱片（1926 留声机）"), "quartet_eq": ({"lf": "10"}, None), "mojo2_uhd_dsp": ({"g20k": 2}, None),
    "crossfeed": ({"level": "high"}, None), "brir": ({"room": "studio_nearfield"}, "BRIR 近场监听 100%"), "headphone_target": ({}, "声场处理"),
    "speaker_xtc": ({}, "声场处理"), "stereo_field": ({}, "声场处理"), "speaker_phase": ({}, "声场处理"),
    "loudness_match": ({}, ""),  # other lines tell of it
    "deemphasis": ({"mode": "minimum"}, None), "phase_invert": ({}, None), "peq": ({}, None), "room_fir": ({}, None), "sox_chain": ({}, "外部效果器"),
}


@unittest.skipUnless(test_pipeline.READY and live_api and shutil.which("node"), "needs aiohttp, numpy, FFmpeg, Node and a hyper-sinc binary")
class LiveTextTest(unittest.TestCase):
    RATE = 44100
    track, command = (vars(test_pipeline.PipelineJoinTest)[name] for name in ("track", "command"))

    def setUp(self):
        test_pipeline.PipelineJoinTest.setUp(self)
        i18n.use("zh_CN")
        self.addCleanup(i18n.use, "en")

    def played(self, effects, *options, out="flc", path=None, max_rate=768000, headroom_db=-4.5, stdout=subprocess.DEVNULL, mode="play", player="02:00:00:00:00:01"):
        """Route and telemetry of a conversion as the panel's server passes them on."""
        path = path or self.track("song", test_pipeline.PipelineJoinTest.recording(0.3, self.RATE))
        effects = {fid: {**USUAL.get(fid, {}), **st, "enabled": True} for fid, st in effects.items()}
        preset = {"name": "p", "headroom_db": headroom_db, "headroom_auto": headroom_db == -4.5, "effects": effects}
        (self.box / "profiles.json").write_text(json.dumps({"version": web_constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": preset}}))
        route_id, stream_id = os.urandom(16).hex(), os.urandom(16).hex()
        call = self.command(path, out, "--route-id", route_id, "--stream-id", stream_id, "--max-rate", str(max_rate), *options)
        subprocess.run(**{**call, "stdout": stdout}, stderr=subprocess.PIPE, check=True)
        kind = "dsf" if path.suffix == ".dsf" else "flc"
        song = {"id": "1", "url_sha": "", "type": kind, "samplerate": 0, "samplesize": 16, "index": 0}
        self.told = told = {"client": "02:00:00:00:00:01", "epoch": "e", "generation": 1, "track_id": "1", "kind": "hyper", "format": out, "in_type": kind, "preset_id": "p", "route_id": route_id, "stream_id": stream_id}
        with mock.patch.object(web_constants, "PLAYER_CAPS_FILE", self.box / "caps.json"):
            route, telemetry, _fresh, _age, reason = live_api._merge_live_telemetry(
                player, mode, song, {"live_route": told}, None, int(time.time() * 1000), int(time.monotonic() * 1000))
        self.assertIsNotNone(telemetry, reason)
        return route, telemetry

    def texts(self, cases, catalog=CATALOG):
        return page("(catalog, cases) => { if (catalog) STATE = {effects_catalog: catalog}; return cases.map(c => liveProcessingText(...c)); }", catalog, cases)

    def dsd_track(self):
        path = self.box / "song.dsf"
        return write_dsf(path, one_bit(np.random.default_rng(4).standard_normal((1411200, 2)) * 0.05), 2822400)

    @unittest.skipUnless(DSD_READY, "needs a dsd-plus binary")
    def test_every_effect_is_named(self):
        catalog = {e["id"]: e for e in json.loads((self.box / "effects.json").read_text())["effects"]}
        self.assertEqual(set(EFFECTS), set(catalog) - {"camilladsp"})  # for which a program has to be installed
        (self.box / "peq.txt").write_text("Filter 1: ON PK Fc 100 Hz Gain -3 dB Q 1\n")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=r=44100:a=0.1:d=0.02", "-ac", "2", str(self.box / "room.wav")], check=True)
        catalog["peq"]["config"]["file"], catalog["room_fir"]["config"]["wav"] = str(self.box / "peq.txt"), str(self.box / "room.wav")
        catalog["sox_chain"]["config"]["args"] = "gain -3"
        (self.box / "effects.json").write_text(json.dumps({"effects": list(catalog.values())}))
        cases = [self.played({fid: st}, path=self.dsd_track() if fid == "dsd_plus" else None) for fid, (st, _) in EFFECTS.items()]
        for (fid, (_, text)), said in zip(EFFECTS.items(), self.texts(cases)):
            with self.subTest(fid):
                self.assertTrue(said.startswith(text) if text else said == ("" if text == "" else i18n.shipped(catalog[fid]["name"])), said)
        several = self.played({"crossfeed": {"level": "high"}, "neve_1073": {}, "pultec_eqp1a": {"lf_boost": 2.0}, "loudness_match": {}})
        self.assertEqual(self.texts([several]), ["Neve 1073 变压器 · Pultec EQP-1A 均衡 · 耳机交叉馈送"])
        dip = {"headphone_target": {"target": "chamber"}}  # runs where the OTL card does, and is told by its own name
        self.assertEqual(self.texts([self.played(dip), self.played({**dip, "otl_hd820": {}})]), ["耳机目标曲线", "OTL 胆机耳放 · 耳机目标曲线"])
        self.assertEqual(self.texts([several], catalog=None), [""])  # until the page has the names

    def test_a_stream_is_found_when_another_player_goes_on_with_it(self):
        second = "02:00:00:00:00:02"
        self.assertEqual(self.texts([self.played({"tube_300b": {}}, player=second)]), ["WE 300B 单端三极管"])
        with mock.patch.object(web_constants, "PLAYER_CAPS_FILE", self.box / "caps.json"):
            read = live_api._read_live_disk_bundle({second: {"live_route": self.told}}, self.box)[0]
            self.assertEqual([(key, bool(files[0]), bool(files[2])) for key, files in read.items()], [(("020000000001", self.told["stream_id"]), True, True)])
            self.assertEqual(lms_bridge._running_route(second, {"live_route": self.told})["route_id"], self.told["route_id"])
            self.assertEqual(lms_bridge._running_route(second, {"live_route": {**self.told, "client": ""}}), {})

    def test_the_engine_takes_camilladsp_for_a_room_correction(self):
        room = {"room_conv_active": True}
        self.assertEqual(self.texts([({"unreported_effects": more}, room) for more in ([], ["camilladsp"])]), ["房间声学校准", "CamillaDSP 扩展"])

    def test_filters_of_a_fixed_length(self):
        windows = ("nos", "fluency", "apodizing", "gauss150", "gauss180")
        self.assertEqual(self.texts([self.played({"wta_upsampler": {"window": w}}) for w in windows]), ["NOS", "Fluency", "Apodizing", "Gauss-150", "Gauss-180"])

    def test_a_filter_from_a_file_keeps_the_name_that_it_had_when_the_track_began(self):
        route, telemetry = self.played({"wta_upsampler": {"window": "style:lucid"}})
        file = test_pipeline.REPO / "filter-styles/lucid.txt"
        want = next(line.split(None, 1)[1] for key in ("short.zh ", "short ", "name.zh ", "name ") for line in file.read_text(encoding="utf-8").splitlines() if line.startswith(key))
        with mock.patch("dsp_app.filter_styles.about", side_effect=AssertionError):
            self.assertEqual(live_api.filter_styles.with_title(telemetry, route)["window_name"], want)
            asked = {"players": {"players_loop": [{"playerid": "02:00:00:00:00:01", "connected": 1}]}, "status": {"mode": "play"}}
            with (mock.patch.object(live_api, "_rpc_call", mock.AsyncMock(side_effect=lambda _sess, _who, cmd, **_: asked[cmd[0]])),
                  mock.patch.object(live_api, "_read_live_disk_bundle", return_value=({}, {}, "", {}, False)),
                  mock.patch.object(live_api, "_merge_live_telemetry", return_value=(route, telemetry, True, 0, "ok"))):
                self.assertEqual(asyncio.run(live_api._collect_live_snapshot(None))["players"][0]["telemetry"]["window_name"], want)

    @unittest.skipUnless(DSD_READY, "needs a dsd-plus binary")
    def test_everything_is_told_whatever_the_track(self):
        """A room or a turntable hides nothing else, and neither do the filters, which some tracks need and others do not."""
        effects = {"wta_upsampler": {"mode": "pcm768", "taps": 16777216}, "dsd_plus": {}, "turntable_vinyl": {}, "tube_300b": {}, "crossfeed": {"level": "high"}}
        names = "Linn Sondek LP12 黑胶 · WE 300B 单端三极管 · 耳机交叉馈送"
        cases = [self.played(effects, out="wav", path=path, max_rate=cap) for path in (None, self.dsd_track()) for cap in (768000, 192000)]
        self.assertEqual(self.texts(cases), [f"16M P20 · {names}", f"4M P20 · {names}", f"DSD+ 原生解调 · 2M P20 · {names}", f"DSD+ 原生解调 · {names}"])

    def test_signal_chain_is_that_of_the_player(self):
        """The filter and the output rate in the signal chain are those that the engine reports, for every track and player."""
        presets = [{"wta_upsampler": {"mode": mode, "taps": taps}, **more} for mode, taps, more in (
            ("pcm768", 16777216, {}), ("pcm768", 16777216, {"turntable_vinyl": {}}), ("pcm768", 1048576, {}), ("pcm768", 98304, {"tube_300b": {}}),
            ("pcm192", 4194304, {}), ("pcm192", 164000, {"brir": {}}))]
        for rate in (44100, 48000, 96000, 192000):
            path = self.box / f"{rate}.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"anoisesrc=r={rate}:a=0.1:d=0.1", "-ac", "2", str(path)], check=True)
            for effects in presets:
                for cap in (768000, 192000):
                    with self.subTest(rate=rate, cap=cap, effects=effects):
                        route, telemetry = self.played(effects, out="wav", path=path, max_rate=cap)
                        own = {fid: {**USUAL.get(fid, {}), **st, "enabled": True} for fid, st in effects.items()}
                        said, chain, capped = page("""(catalog, effects, cap, route, tel) => {
                            STATE = {effects_catalog: catalog, player_caps: {m: {max_rate: cap}}, config: {}};
                            ACTIVE_PRESET = 'p'; PLAYING_SOURCE = {preset: 'p', mac: 'm', rate: route.dec_rate};
                            const node = computeActiveChain({effects}).find(x => /k(（播放器上限 192k）)?$/.test(x));
                            return [liveProcessingText(route, tel).split(' · ')[0], node.split('（')[0], node.includes('（')];
                        }""", CATALOG, own, cap, route, telemetry)
                        out = f"{telemetry['out_rate'] / 1000:g}k"
                        self.assertEqual(chain, f"{said} · {out}" if telemetry["actual_taps"] > 1 else out)
                        self.assertEqual(capped, cap == 192000 and effects["wta_upsampler"]["mode"] == "pcm768")
            # Kernels for the previous rate cannot be reused; together the four rates would keep about 1 GiB.
            with tempfile.TemporaryDirectory(dir=self.box) as expired:
                (self.box / "cache").rename(Path(expired) / "cache")
                (self.box / "cache").mkdir()

    def test_signal_chain_of_all_channels(self):
        """They are sent as FLAC, which ends at 384 kHz, whatever the preset asks for. Clipping is repaired in stereo tracks only."""
        mac = "02:00:00:00:00:01"
        (self.box / "caps.json").write_text(json.dumps({mac: {"max_rate": 768000, "group_max_rate": 768000, "channels": 8, "group_channels": 8, "sync_members": [mac]}}))
        for rate in (44100, 48000, 47952):  # no multiple of the last one fits into FLAC
            path = self.box / f"{rate}.flac"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"anoisesrc=r={rate}:a=0.1:d=0.1", "-ac", "6", str(path)], check=True)
            for mode, cap in itertools.product(("pcm192", "pcm768", "dsd256", "dsd512"), (768000, 192000)):
                with self.subTest(rate=rate, mode=mode, cap=cap):
                    effects = {"wta_upsampler": {**USUAL["wta_upsampler"], "mode": mode, "taps": 262144, "enabled": True}, "declip_restore": {"enabled": True}}
                    route, _telemetry = self.played(effects, path=path, max_rate=cap)
                    chain = page("""(catalog, effects, cap, route, samplerate) => {
                        STATE = {effects_catalog: catalog, player_caps: {m: {max_rate: cap}}, config: {}}; ACTIVE_PRESET = 'p'; updateSignalChainDom = renderCurveSvg = () => {};
                        patchLiveDom({players: [{id: 'm', name: 'P', mode: 'play', connected: true, track: {id: 1, type: 'flc', samplerate, channels: 6}, route}]});
                        return computeActiveChain({effects});
                    }""", CATALOG, effects, cap, route, rate)
                    limit = "（播放器上限 192k）" if cap == 192000 and mode != "pcm192" else ""
                    made = f"262k P20 · {route['out_rate'] / 1000:g}k" if route["out_rate"] > rate else "48.0k"
                    self.assertEqual([route["surround"], chain], ["discrete", [made + limit]])

    def test_gain_and_what_it_is_made_of(self):
        """The total is the level of the output against that of the file where the chart has 0 dB."""
        path = self.box / "tone.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=1000:r=44100:d=2", "-af", "volume=0.1", "-ac", "2", "-c:a", "pcm_s24le", str(path)], check=True)
        level = lambda wav: float(subprocess.run(["ffmpeg", "-i", wav, "-af", "atrim=0.5:1.5,volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr.split("mean_volume:")[1].split()[0])
        for effects, made in (({}, ""), ({"turntable_vinyl": {}}, "余量 -4.5 dB · 效果器余量 -"), ({"speaker_xtc": {}}, "余量 -4.5 dB · 效果器余量 -"),
                              ({"turntable_vinyl": {}, "loudness_match": {}}, "余量 -4.5 dB · 效果器余量 -")):
            with self.subTest(effects):
                with (self.box / "out.wav").open("wb") as heard:
                    _route, telemetry = self.played(effects, out="wav", path=path, stdout=heard)
                own = {fid: {**USUAL.get(fid, {}), "enabled": True} for fid in effects}
                total, text = page("""(tel, effects) => [liveTotalGain(tel) + fieldPrepareCurve({effects}, 44100)(1000),
                    liveGainText(tel).replaceAll('\\u00a0', ' ')]""", telemetry, own)
                self.assertAlmostEqual(total, level(self.box / "out.wav") - level(path), delta=0.25)
                self.assertTrue(text.startswith(made) if made else text == "", text)
                self.assertEqual("响度匹配 +" in text, "loudness_match" in effects, text)

    def test_a_shellac_record_gives_its_reserve_back(self):
        _route, telemetry = self.played({"shellac_78": {}})
        self.assertGreater(telemetry["shellac_makeup_db"], 1)
        total, text = page("tel => [liveTotalGain(tel), liveGainText(tel)]", telemetry)
        self.assertAlmostEqual(total, -4.5, delta=0.02)
        self.assertEqual(text, "")

    def test_chart_uses_the_decoded_band_and_equaliser_rate(self):
        data = page("""() => {
            const effects = {wta_upsampler: {enabled: true, mode: 'pcm192'}, peq: {enabled: true}, turntable_vinyl: {enabled: false}};
            STATE = {config: {presets: {p: {effects}}}, peq_text: 'Filter 1: ON PK Fc 16000 Hz Gain -6 dB BW Oct 1'};
            ACTIVE_PRESET = 'p';
            document.getElementById('active-svg').setAttribute = () => {};
            return [[44100, ''], [96000, ''], [176400, 'dsd_plus_v2_dsd-30k_176400'], [176400, 'dsd_plus_v2_dsd-50k_176400']]
              .map(([dec_rate, decode_method]) => {
                patchLiveDom({players: [{id: 'm', name: 'M', connected: true, mode: 'play', track: {title: 'T'},
                    route: {preset_id: 'p', dec_rate, decode_method, out_rate: 192000, format: 'wav'}}]});
                return [LAST_CURVE_CTX.fMax, LAST_CURVE_CTX.evalDb(10000)];
              });
        }""")
        self.assertAlmostEqual(data[1][1], -2.28, delta=0.02)  # 96 kHz engine, either phase mode
        self.assertEqual([row[0] for row in data], [22050, 48000, 30000, 50000])

    def test_the_chart_says_for_which_rate_it_is_only_where_that_matters(self):
        """A converter without oversampling takes the rate of the track; its value under the pointer stands in the same place."""
        notes = page("""() => {
            const note = () => document.getElementById('chart-note').textContent, seen = [];
            document.getElementById('active-svg').setAttribute = () => {};
            for (const [effects, source] of [[{pass_h2: {enabled: true}}, null], [{r2r_dac: {enabled: true, mode: 'nos'}}, null], [{r2r_dac: {enabled: true, mode: 'nos'}}, {preset: 'p', mac: 'm', rate: 96000}]]) {
                STATE = {config: {presets: {p: {effects}}}, effects_catalog: []}; ACTIVE_PRESET = 'p'; PLAYING_SOURCE = source;
                renderCurveSvg(); seen.push(note());
                setCurveReadout('1 kHz'); seen.push(note()); setCurveReadout(''); seen.push(note());
            }
            return seen;
        }""")
        self.assertEqual(notes, ["", "1 kHz", "", "44.1k 预览", "1 kHz", "44.1k 预览", "", "1 kHz", ""])

    def test_ie900_replaces_the_hd820_dip_with_the_automatic_target(self):
        target, card, chain, models, notes, notice = page("""async (catalog, headphones) => {
            const hp = {enabled: true, model: 'hd820', target: 'chamber', strength: 0.5};
            const p = {headroom_db: -4.5, effects: {headphone_target: hp}};
            const config = {default_preset: 'p', presets: {p}};
            for (const name of ['renderAll', 'renderPresetBar', 'renderPresetEditor', 'renderDevicesTab', 'toast',
                                'hideRecoveryBanner', 'updateTabIndicator', 'startLiveMonitor', 'fetchBrirFiles'])
                globalThis[name] = () => {};
            globalThis.fetch = async () => ({ok: true, json: async () => ({config, effects_catalog: catalog, headphones})});
            load('app_controller.js');
            await new Promise(done => setImmediate(done));
            const item = catalog.find(c => c.id === 'headphone_target');
            let notice;
            globalThis.toast = msg => { notice = msg; };
            setEffectField('headphone_target', 'model', 'ie900');
            const card = renderEffectBody(item, hp);
            const notes = [item.vendor, item.official_desc];
            return [hp, card, computeActiveChain(p), headphones.map(h => h.short), notes, notice];
        }""", CATALOG, HEADPHONES)
        self.assertEqual(target, {"enabled": True, "model": "ie900", "target": "auto", "strength": 0.5})
        self.assertIn('value="ie900" selected', card)
        self.assertNotIn('value="chamber"', card)
        self.assertNotIn("仅修正凹陷", card)
        self.assertIn("IE 900 目标曲线", chain)
        self.assertIn("仅修正凹陷", notice)
        for model in models:
            for text in [*notes, notice]:
                self.assertNotIn(model, text)

    def test_whole_page_in_both_languages(self):
        config = json.loads(json.dumps(presets.DEFAULT_CONFIG))
        for preset in config["presets"].values():
            preset["effects"] = {fid: {**USUAL.get(fid, {}), **st} for fid, st in preset["effects"].items()}
        for lang in ("en", "zh_CN"):
            i18n.use(lang)
            names = {n: i18n.shipped(n) for n in (p["name"] for p in config["presets"].values())}
            shown, chains = page("""(config, catalog, names, headphones) => {
                STATE = {config, runtime_config: config, effects_catalog: catalog, headphones, shipped_names: names, players: [], brir_files: [], player_caps: {}};
                document.getElementById('active-svg').setAttribute = () => {};
                document.getElementById('preset-bar').querySelector = () => null;
                const out = [], chains = [];
                for (const [id, p] of Object.entries(config.presets)) {
                    ACTIVE_PRESET = id;
                    out.push(renderRackHtml(p), renderPresetPanelHtml(p), ...catalog.map(it => renderEffectBody(it, p.effects[it.id] || {})));
                    chains.push(computeActiveChain(p).join(' · '));
                }
                renderPresetBar(); renderDevicesTab();
                out.push(...Object.values(elements).map(e => e.innerHTML ?? ''), ...Object.values(elements).map(e => e.textContent ?? ''));
                return [[...out, ...Object.values(names)].join(' '), chains];
            }""", config, catalog_in(lang), names, HEADPHONES, lang=lang)
            i18n.use("en")
            self.assertGreater(len(shown), 100000)
            for text in (shown, *chains):
                self.assertNotRegex(text, r"undefined|\[object|NaN|\{\w+\}")
            if lang == "en":
                self.assertEqual(sorted(set(re.findall(r"[^<>]*[\u3000-\u9fff\uff00-\uffef][^<>]*", shown + " ".join(chains)))), [])

    def test_preview_hides_the_bypassed_room_and_uses_the_actual_target(self):
        at = page("""(catalog, headphones) => {
            const brir = {enabled: true, room: 'custom', wav_file: 'test.wav'};
            const target = {enabled: true, model: 'hd820', target: 'auto'};
            const p = {effects: {brir, headphone_target: target}};
            STATE = {config: {presets: {p}}, effects_catalog: catalog, headphones};
            ACTIVE_PRESET = 'p';
            document.getElementById('active-svg').setAttribute = () => {};
            const asked = []; requestBrirPreview = (st, rate) => asked.push(rate);
            const values = ['reference_room', 'custom'].map(room => {
                brir.room = room;
                PLAYING_SOURCE = {preset: 'p', rate: 32000, mac: 'm'};
                renderCurveSvg();
                return [computeActiveChain(p).some(t => t.startsWith('BRIR')), LAST_CURVE_CTX.evalDb(300)];
            });
            return [asked, values];
        }""", CATALOG, HEADPHONES)
        self.assertEqual(at[0], [])
        self.assertEqual(at[1][0][0], False)
        self.assertEqual(at[1][0], at[1][1])

    def test_chart_ignores_rejected_peq_only_while_previewing_that_setting(self):
        values = page("""() => {
            const effects = {peq: {enabled:true, mode:'minimum'}};
            const config = {presets: {p: {effects}}};
            STATE = {config, runtime_config: JSON.parse(JSON.stringify(config)), peq_text: 'PK 1000 6 1',
                effects_catalog: [{id:'peq', engine:'builtin_peq', configured:true, name:'PEQ'}]};
            ACTIVE_PRESET = 'p';
            document.getElementById('active-svg').setAttribute = () => {};
            patchLiveDom({players: [{id:'m',name:'M',connected:true,mode:'play',track:{title:'T'},
              route:{kind:'hyper',preset_id:'p',dec_rate:44100,out_rate:44100,format:'flc'}, fresh:true, telemetry:{peq_bands:0}}]});
            const chain = () => computeActiveChain(config.presets.p);
            const skipped = LAST_CURVE_CTX.evalDb(1000), before = chain();
            effects.peq.mode = 'linear'; renderCurveSvg();
            return [skipped, LAST_CURVE_CTX.evalDb(1000), before, chain()];
        }""")
        self.assertAlmostEqual(values[0], 0, places=3)
        self.assertAlmostEqual(values[1], 6, places=3)
        self.assertEqual(values[2:], [[], ['PEQ']])

    def test_chart_names_its_lines_when_the_channels_differ(self):
        letters = page(r"""() => ['Channel: L\nPK 1000 -6 2', 'PK 1000 -6 2'].map(text => {
            STATE = {config:{presets:{p:{effects:{peq:{enabled:true}}}}}, peq_text:text};
            ACTIVE_PRESET='p';
            const svg = document.getElementById('active-svg');
            svg.setAttribute = () => {};
            renderCurveSvg();
            return [...svg.innerHTML.matchAll(/y="([\d.]+)" text-anchor="middle">([LR])</g)].map(m => [m[2], +m[1]]);
        })""")
        (left, low), (right, high) = letters[0]
        self.assertEqual([left, right], ["L", "R"])
        self.assertGreater(low, high)  # the cut is on the left, further down in the picture
        self.assertEqual(letters[1], [])

    def test_chart_shows_how_deep_a_narrow_filter_goes(self):
        misses = page(r"""() => [['PK 13000 -9 10', []], ['Channel: R\nPK 13000 -9 10', []], ['', [['P', 13000, -9, 10]]]].map(([text, bands]) => {
            STATE = {config:{presets:{p:{effects:{peq:{enabled:true}, headphone_target:{enabled:true, model:'m', strength:1}}}}}, peq_text:text,
                headphones:[{id:'m', name:'M', short:'M', group:'', own:true, curves:{'':bands}}]};
            ACTIVE_PRESET='p';
            const svg = document.getElementById('active-svg');
            svg.setAttribute = () => {};
            renderCurveSvg();
            const line = [...svg.innerHTML.matchAll(/<polyline class="c-line[^"]*" points="([^"]+)"/g)].pop()[1].split(' ').map(at => +at.split(',')[1]);
            return Math.max(...line) - LAST_CURVE_CTX.yOf(-9);
        })""")
        for missing in misses:
            self.assertAlmostEqual(missing, 0, delta=0.1)

    def test_chart_draws_a_notch_to_the_bottom(self):
        """At 44.1 kHz exactly nothing is left of 60 Hz, which is no number in decibels. The last rule gives none at some places."""
        got = page(r"""() => ['NOTCH 60 0 30', 'Channel: L\nNOTCH 60 0 30', 'Channel: R\nNOTCH 60 0 30', 'Channel: R\nLP 15000 0 0.7', 'Channel: R\nPK 1000 6200 1'].map(text => {
            STATE = {config:{presets:{p:{effects:{peq:{enabled:true}}}}}, peq_text:text};
            ACTIVE_PRESET='p';
            const svg = document.getElementById('active-svg');
            svg.setAttribute = () => {};
            renderCurveSvg();
            const lines = [...svg.innerHTML.matchAll(/<polyline class="c-line[^"]*" points="([^"]*)"/g)].map(m => m[1].split(' ').map(at => at.split(',')));
            return [new Set(lines.map(line => line.map(([x]) => x).join())).size, Math.max(...lines.flat().map(([, y]) => y)) - LAST_CURVE_CTX.yOf(-20)];
        })""")
        self.assertEqual([places for places, _ in got], [1] * 5)  # the two lines have the same points
        self.assertEqual([missing for _, missing in got[:4]], [0] * 4)

    def test_chart_keeps_its_course_to_the_end(self):
        """Which is half the sample rate of a track that is not upsampled. Before one plays, an upsampled preset is drawn beyond that of a CD."""
        drawn = page(r"""headphones => {
            const curve = (text, effects) => {
                STATE = {config:{presets:{p:{effects:{peq:{enabled:true}, ...effects}}}}, peq_text:text, headphones};
                ACTIVE_PRESET='p';
                document.getElementById('active-svg').setAttribute = () => {};
                renderCurveSvg();
                const {evalDb, fMax} = LAST_CURVE_CTX;
                return [fMax, [22030, 22050, 22070, fMax].map(f => evalDb(Math.min(f, fMax)))];
            };
            const own = [['HSC 8000 -5 0.7', {}], ['', {headphone_target:{enabled:true, model:'hd800s', target:'harman'}}], ['', {rme_loudness:{enabled:true, source:'manual', manual_vol_db:-50}}]];
            const crossfeed = ['mid', 'bs2b-default'].map(level => ['', {crossfeed:{enabled:true, level}}]);
            return [[...own, ...crossfeed].map(([text, fx]) => curve(text, fx)), own.map(([text, fx]) => curve(text, {...fx, wta_upsampler:{enabled:true, mode:'pcm768'}}))];
        }""", HEADPHONES)
        for curves, end in zip(drawn, (22050, 80000)):
            for last, levels in curves:
                self.assertEqual(last, end)
                self.assertGreater(abs(levels[0]), 1)
                self.assertLess(max(levels) - min(levels), 0.05)

    def test_letters_of_the_two_lines_stand_still(self):
        """Above the band of the track the lines keep their distance, whatever else is drawn there."""
        places = page(r"""() => [1, 2, 3, 4, 5, 6, 7, 8, 9].map(g20k => {
            STATE = {config:{presets:{p:{effects:{peq:{enabled:true}, wta_upsampler:{enabled:true, mode:'pcm768'}, mojo2_uhd_dsp:{enabled:true, g20k}}}}}, peq_text:'Channel: R\nHSC 8000 -3 0.7'};
            ACTIVE_PRESET='p';
            const svg = document.getElementById('active-svg');
            svg.setAttribute = () => {};
            renderCurveSvg();
            return svg.innerHTML.match(/x="([\d.]+)"[^>]*>L</)[1];
        })""")
        self.assertEqual(len(set(places)), 1)

    def test_letters_of_the_two_lines_can_be_read(self):
        """Also where the lines are farthest apart beyond the edge of the chart, as at the ends of a shellac record."""
        heights = page(r"""() => ['PK 20 -1 1', 'PK 13000 -12 20', 'LP 15000 0 0.7', 'PK 1000 30 1', 'HSC 2000 30 0.7', 'PK 1000 2 1\nChannel: all\nPK 1000 30 1'].flatMap(rule => ['L', 'R'].flatMap(side => ['', 'wta_upsampler', 'shellac_78'].map(fx => {
            STATE = {config:{presets:{p:{effects:{peq:{enabled:true}, [fx]:{enabled:true}}}}}, peq_text:`Channel: ${side}\n${rule}`};
            ACTIVE_PRESET='p';
            const svg = document.getElementById('active-svg');
            svg.setAttribute = () => {};
            renderCurveSvg();
            const of = name => Number(svg.innerHTML.match(new RegExp(`y="([\\d.]+)"[^>]*>${name}<`))[1]);
            return [side, rule, fx, (of('R') - of('L')) * (rule.includes(' 30 ') ? -1 : 1) * (side === 'R' ? 1 : -1), Math.min(of('L'), of('R')) >= 16 && Math.max(of('L'), of('R')) <= 145]; // the line that is lower has its letter below
        })))""")
        self.assertEqual([h for h in heights if h[3] < (50 if h[1] == 'HSC 2000 30 0.7' else 11.99) or not h[4]], [])

    def test_chart_has_room_for_the_whole_curve(self):
        tops = page(r"""() => ['PK 1000 6 2', 'LSC 105 6.5 0.7'].map(text => {
            STATE = {config:{presets:{p:{effects:{peq:{enabled:true}}}}}, peq_text:text};
            ACTIVE_PRESET='p';
            const svg = document.getElementById('active-svg');
            svg.setAttribute = () => {};
            renderCurveSvg();
            return [svg.innerHTML.match(/text-anchor="end">([^<]+)</)[1], LAST_CURVE_CTX.evalDb(20)];
        })""")
        self.assertEqual([t[0] for t in tops], ["+6", "+18"])
        self.assertGreater(tops[1][1], 6.3)

    def test_presets_change_places_and_keep_their_contents(self):
        got = page("""() => {
            STATE = {config: {default_preset: 'b', device_bindings: {}, presets: {a: {name: 'A'}, b: {name: 'B'}, c: {name: 'C'}}}};
            ACTIVE_PRESET = 'c'; globalThis.renderPresetBar = globalThis.renderDevicesTab = () => {};
            const seen = [], names = () => Object.values(STATE.config.presets).map(p => p.name).join('');
            for (const [id, step] of [['a', -1], ['c', 1], ['x', 1], ['c', -1], ['a', 1]]) {
                setDirty(false); movePreset(id, step); seen.push([names(), DIRTY]);
            }
            return [seen, ACTIVE_PRESET];
        }""")
        self.assertEqual(got, [[["ABC", False]] * 3 + [["ACB", True], ["CAB", True]], "c"])

    def test_mojo_below_cd_rate_uses_the_processing_rate(self):
        # Magnitudes against 1 kHz, measured from the engine's impulse response with 3, -2, 4, 7 dB.
        curves = page("""() => [8000,22050,32000].flatMap(rate => [0,1,2].map(fit => {
            const db = f => mojo2MagDb(f, 3,-2,4,7, rate, fit);
            return [20,125,3000,Math.floor(rate * 0.45)].map(f => db(f) - db(1000));
        }))""")
        expected = [
            [0.84993,-0.31056,2.09605,2.80498], [0.97379,-0.91391,2.12310,2.83275], [0.88552,-1.09271,2.56472,3.32372],
            [0.84927,-0.31150,2.05550,8.19436], [0.97581,-0.91169,2.08294,8.22486], [0.88548,-1.09246,2.48285,7.28553],
            [0.84920,-0.31159,2.06380,10.02074], [0.97596,-0.91152,2.09125,10.05147], [0.88582,-1.09211,2.48659,9.49303],
        ]
        for index, (drawn, measured) in enumerate(zip(curves, expected, strict=True)):
            np.testing.assert_allclose(drawn, measured, atol=0.15 if index % 3 == 2 else 0.001)

    def test_page_warns_before_restart_and_preserves_pasted_keys(self):
        got = page("""async () => {
            const preset = mode => ({effects:{wta_upsampler:{enabled:true, mode}}});
            const cfg = mode => ({default_preset:'p',presets:{p:preset(mode)}});
            STATE = {config:cfg('pcm768'),runtime_config:cfg('pcm192')};
            const html = require('fs').readFileSync(process.argv[1] + '/index.html', 'utf8');
            document.getElementById('save-btn').textContent = tr(html.match(/id="save-btn"[^>]*>[{]{2}([^<}]+)/)[1]);
            const label = () => {setDirty(true); return document.getElementById('save-btn').textContent;};
            const first = label(); STATE.config = cfg('dsd256'); STATE.restart_pending = true;
            const calls = [];
            globalThis.fetch = async (_, request) => {
                calls.push(request.body);
                return {status:409,json:async () => ({conflict_reason:'restart_required',message:'中断播放'})};
            };
            globalThis.confirm = () => false;
            const response = await postConfig({recovery:true}, '{"name":"a","name":"b"}');
            return [first, label(), response, calls];
        }""")
        self.assertEqual(got[:3], ["保存生效", "保存生效", None])
        self.assertEqual(len(got[3]), 1)
        self.assertIn('"name":"a","name":"b"', got[3][0])

    def test_formats_and_numbers(self):
        self.assertEqual(page("() => liveFmtType('alcx')"), "ALAC")
        said = page("""() => [[{type: 'flc', samplerate: 96000, samplesize: 24, channels: 2}], [{type: 'flc', samplerate: 96000, samplesize: 24, channels: 2}, true], [{type: 'mp3', samplerate: 44100, samplesize: 16, channels: 1}, true]].map(([track, brief]) => liveInputText({track}, brief)).concat(
            [[{format: 'wav', out_rate: 768000, out_bits: 24}, {shaper: 'ns768'}], [{format: 'flc', out_rate: 44100, native_passthrough: true}], [{format: 'dsf', out_rate: 352800, dsd_out_rate: 11289600, dsd_modulator: 'clans-7'}]].flatMap(([route, tel]) => [liveOutputText(route, tel), liveOutputText(route, tel, true)]),
            liveFmtDb(-0.04, 1), liveFmtDb(0.05, 1), signedNum(-0.004, 2), tapShortLabel(2097152), tapShortLabel(3145728 / 2), [44100, 48000].flatMap(base => [64, 128, 256, 512, 1024, 2048].map(times => liveFmtRate(times * base))))""")
        self.assertEqual([x.replace("\u00a0", " ") for x in said],
                         ["FLAC · 96 kHz · 24-bit · 2ch", "96 kHz · 24-bit", "MP3 · 44.1 kHz · 1ch", "WAV · 768 kHz · 24-bit · 15 阶噪声整形", "768 kHz · 24-bit", "FLAC · 44.1 kHz · 原码直通", "",
                          "DSD256 DSF · CLANS-7 (PCM 352.8 kHz)".replace(" (", "（").replace(")", "）"), "DSD256", "0.0 dB", "+0.1 dB", "0.00", "2M", "1.5M", *[f"DSD{times}" for times in (64, 128, 256, 512, 1024, 2048)] * 2])

    def test_lms_is_asked_for_all_that_is_shown(self):
        """It tells only what it is asked for, each thing by a letter."""
        known = {"r": ("bitrate", "900kbps VBR"), "T": ("samplerate", "96000"), "I": ("samplesize", "24"), "H": ("channels", "6"), "o": ("type", "flc"),
                 "a": ("artist", "A"), "l": ("album", "B"), "u": ("url", "file:///a.flac"), "c": ("coverid", "0a1b"), "K": ("artwork_url", "")}

        async def lms(_sess, _who, cmd, **_):
            if cmd[0] == "players":
                return {"players_loop": [{"playerid": "02:00:00:00:00:01", "connected": 1, "name": "P"}]}
            return {"mode": "play", "playlist_loop": [{"id": 1, "title": "T", **dict(known[letter] for letter in cmd[3].removeprefix("tags:"))}]}

        with mock.patch.object(live_api, "_rpc_call", lms):
            track = asyncio.run(live_api._collect_live_snapshot(None))["players"][0]["track"]
        self.assertEqual([track[key] for key in ("type", "samplerate", "samplesize", "channels", "artist", "album")], ["flc", 96000, 24, 6, "A", "B"])

    def test_what_becomes_of_more_than_two_channels(self):
        said = page("""(counts, ways) => [
            counts.map(channels => liveInputText({track: {type: 'flc', samplerate: 96000, samplesize: 24, channels}}, true)),
            ways.flatMap(surround => [[{format: 'flc', out_rate: 384000, out_bits: 24}], [{format: 'dsf', out_rate: 352800, dsd_out_rate: 11289600}]].map(
                ([route]) => liveOutputText({...route, surround, source_channels: 8, channels: 6}, null, true)))]""", [3, 5, 6, 8], [None, "mix", "room", "discrete"])
        heard = [f"{made}{how}" for how in ("", " · 立体声", " · 双耳", " · 5.1") for made in ("384 kHz · 24-bit", "DSD256")]
        self.assertEqual([[text.replace("\u00a0", " ") for text in texts] for texts in said],
                         [[f"96 kHz · 24-bit · {channels}" for channels in ("3ch", "5ch", "5.1", "7.1")], heard])

    @unittest.skipUnless(os.access(test_pipeline.SOX_DSD, os.X_OK) and Path("/proc/self/schedstat").exists(), "needs sox-dsd and the figures of the Linux scheduler")
    def test_speed_of_dsd_output_is_that_of_the_slower_part(self):
        """With DSD output, the modulator takes longer than the engine. Through a file (with an external program) and through the pipe."""
        song = self.track("long", test_pipeline.PipelineJoinTest.recording(12.0, self.RATE))
        up = {"wta_upsampler": {"mode": "dsd256", "taps": 1048576}}
        for more in ({}, {"sox_chain": {}}):
            if more:
                catalog = json.loads((self.box / "effects.json").read_text())
                next(e for e in catalog["effects"] if e["id"] == "sox_chain")["config"]["args"] = "gain -3"
                (self.box / "effects.json").write_text(json.dumps(catalog))
            begun = time.monotonic()
            route, _ = self.played({**up, **more}, out="dsf", path=song)
            with self.subTest(more):
                self.assertGreater(route["dsd_speed"], 12.0 / (time.monotonic() - begun))  # which includes the start of everything
                self.assertLess(route["dsd_speed"], 50)
        self.assertIsNone(self.played({"wta_upsampler": {}}, path=song)[0]["dsd_speed"])
        shown = page("""cases => cases.map(([engine, dsd_speed, dsd_out_rate, dsd_rate]) => {
            livePatchLevels({volume: 100}, {dsp_realtime_factor: engine, dsd_rate}, {dsd_out_rate, dsd_speed}, '—');
            return [elements['live-rt'].textContent || elements['live-rt'].innerHTML, elements['live-rt'].parentElement?.hidden];
        })""", [[12.3, 1.084, 22579200], [1.2, 3.3, 11289600], [12.3, None, 11289600], [12.3, None, 0], [None, 3.3, 11289600], [4.4, None, 22579200, 22579200]])
        self.assertEqual([text for text, _ in shown], ["1.08×", "1.20×", "—", "12.3×", "—", "4.4×"])  # the last one is made in the engine

    def test_the_modulator_that_plays_is_named(self):
        """One that is a file by what the file said, or the engine's own one where that could not be used."""
        folder, shipped = self.box / "data/filters/modulators", self.box / "shipped"
        folder.mkdir(parents=True), shipped.mkdir()
        (shipped / "low-noise.txt").write_text("name Low noise\nname.zh 低噪声\n", encoding="utf-8")
        text = "dsd 1\nname Mine\nrate 256\nsum 1 0.327739 0.0623251 0.00639903 0.000268499 4.09564e-06 4.03511e-09\nzeros 9607 19768 36284\nadapt -0.181826 0.0323156\ndrive 1.13874\ndither 0.00442242\n"
        song = self.track("song", test_pipeline.PipelineJoinTest.recording(0.3, self.RATE))
        for written, shown in ((text, ("mine", "Mine")), (text + "gain 1\n", ("low-noise", "低噪声")), (None, ("low-noise", "低噪声"))):
            (folder / "mine.txt").unlink(missing_ok=True)
            if written:
                (folder / "mine.txt").write_text(written)
            with self.subTest(written), mock.patch.dict(os.environ, {"HIFI_DSP_DATA": str(self.box / "data")}), mock.patch.object(modulators.FILES, "shipped_dir", str(shipped)):
                route, tel = self.played({"wta_upsampler": {"mode": "dsd256", "taps": 65536, "dsd_modulator": "mine"}}, out="dsf", path=song)
                self.assertEqual((route["dsd_modulator"], route["modulator_name"], tel["modulator"]), (*shown, shown[0]))
                self.assertEqual((route["dsd_speed"], tel["dsd_rate"], tel["dsd_damped"], tel["shaper_overloads"]), (None, 11289600, 0, 0))

    def test_it_is_told_how_more_than_two_channels_are_played(self):
        path = self.box / "six.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=r=44100:a=0.1:d=0.3", "-af", "aformat=channel_layouts=5.1", path], check=True)
        for effects, max_rate, method in (({}, 768000, "pcm_v2_native_mix"), ({"loudness_match": {}}, 22050, "pcm_v2_ar22050_mix")):
            route, telemetry = self.played(effects, "--in-channels", "6", path=path, max_rate=max_rate)
            self.assertEqual((route["surround"], route["source_channels"], telemetry["loudness_method"]), ("mix", 6, method))
        self.assertNotIn("surround", self.played({"crossfeed": {}})[0])
        told = live_api._surround_of
        self.assertEqual(told({"surround": "discrete", "source_channels": 6, "channels": 8}), {"surround": "discrete", "source_channels": 6, "channels": 8})
        for wrong in ({"surround": "discrete", "channels": 4}, {"surround": "<b>"}, {"surround": ["mix"]}, {"surround": "mix", "source_channels": 2}, {"surround": "mix", "source_channels": True}):
            self.assertEqual(told({"source_channels": 6, **wrong}), {})

    def test_cover_as_the_music_server_names_it(self):
        for item, cover in (({"coverid": "30504ea1"}, "30504ea1"), ({"coverid": "-9", "artwork_url": "/imageproxy/x/image.png"}, "/imageproxy/x/image.png"),
                            ({"artwork_url": "0"}, ""), ({"artwork_url": 0, "coverid": -93845}, "-93845"), ({"coverid": None}, ""),
                            ({"artwork_url": ["x"], "coverid": "7a"}, "7a"), ({"artwork_url": True}, ""), ({"artwork_url": "a\ud800b"}, "ab")):
            with self.subTest(item):
                self.assertEqual(live_api._extract_track_info({"playlist_loop": [item]})["cover"], cover)

    def test_readings_last_until_the_track_ends(self):
        """The engine reports nothing for up to 15 s while it hands over the end of a track, nothing at all once it is done,
        up to 1.5 minutes before the end is heard, and nothing while the player is paused."""
        real = live_api._read_bounded_json
        for state, age, mode, shown in (("running", 0, "play", True), ("running", 15, "play", True), ("running", 25, "play", False), ("final", 0, "play", True),
                                        ("final", 600, "play", True), ("running", 600, "pause", True), ("final", 600, "pause", True)):
            def read(path):
                told, written = real(path)
                if path.name.startswith("telemetry"):
                    told, written = {**told, "tel_state": state, "tel_mono_ms": told["tel_mono_ms"] - 1000 * age}, written - age
                else:
                    told = {**told, "state": "finished" if state == "final" else "running", "started_mono_ms": told["started_mono_ms"] - 1000 * age}
                return told, written

            with self.subTest(state=state, age=age, mode=mode), mock.patch.object(live_api, "_read_bounded_json", read):
                live_api._LAST_TEL_SEQ.clear()
                if shown:
                    self.played({"neve_1073": {}}, mode=mode)
                else:
                    self.assertRaisesRegex(AssertionError, "stale", self.played, {"neve_1073": {}}, mode=mode)

    def test_opens_with_the_preset_of_the_player_shown(self):
        players = [{"playerid": "02:00:00:00:00:0" + n, "connected": 1, "isplaying": 0} for n in "12"]
        playing = [players[0], {**players[1], "isplaying": 1}]
        config = {"default_preset": "d", "presets": {k: {} for k in "dab"}, "device_bindings": {players[0]["playerid"]: "a", players[1]["playerid"]: "b"}}
        paused = {players[1]["playerid"]: {"live_route": {"kind": "hyper"}}}
        first = [page("""async (players, player_caps, config) => {
            for (const name of ['renderAll', 'hideRecoveryBanner', 'updateTabIndicator', 'startLiveMonitor', 'pollLiveOnce']) globalThis[name] = () => {};
            globalThis.fetch = async () => ({ok: true, json: async () => ({config, players, player_caps})});
            load('app_controller.js');
            await new Promise(done => setTimeout(done, 20));
            return ACTIVE_PRESET;
        }""", found, caps, config) for found, caps in ((players, {}), (playing, {}), (players, paused), ([{**players[0], "connected": 0}], {}), ([], {}))]
        self.assertEqual(first, ["a", "b", "b", "d", "d"])

    def test_a_record_condition_is_marked_only_at_its_own_values(self):
        marked = page("""catalog => [[0, 0], [0.25, 0.2], [0.26, 0.2], [0.55, 0.45], [0.55, 0.46], [0.85, 0.75]].map(([defects, wow]) =>
            (renderEffectBody(catalog.find(c => c.id === 'turntable_vinyl'), {enabled: true, defects, wow}).match(/tt-cond-btn active".*?>([^<]+)/) || [])[1] ?? '')""",
                      CATALOG)
        self.assertEqual(marked, ["纯净（关闭）", "全新唱片", "", "经典唱片", "", "老旧唱片"])

    def test_custom_room_list_can_arrive_after_the_preset(self):
        results = page("""async () => {
            const brir = {enabled: true, room: 'custom', wav_file: 'a.wav'};
            const config = {default_preset: 'p', presets: {p: {effects: {brir}}}};
            let deliver, html;
            for (const name of ['hideRecoveryBanner', 'updateTabIndicator', 'startLiveMonitor'])
                globalThis[name] = () => {};
            renderAll = renderPresetEditor = () => { html = renderEffectBody({id: 'brir', engine: 'builtin_brir'}, brir); };
            globalThis.fetch = async url => ({ok: true, json: () => url.endsWith('/api/state') ? {config}
                : new Promise(done => { deliver = done; })});
            load('app_controller.js');
            await new Promise(done => setImmediate(done));
            const results = [];
            for (const other of ['b.wav', 'c.wav']) {
                if (other === 'c.wav') await refreshState();
                deliver?.({files: [brir.wav_file, other].map(name => ({name, channels:4, duration_ms:100}))});
                await new Promise(done => setImmediate(done));
                results.push([html.includes(other), brir.wav_file, DIRTY]);
            }
            return results;
        }""")
        self.assertEqual(results, [[True, "a.wav", False]] * 2)

    def test_page_follows_the_player(self):
        """The preset being played is drawn for the sample rate of its track, others for CDs; without LMS nobody is said to have no player."""
        said = page("""() => {
            const said = [], live = (rate, mode = 'play') => ({players: [{id: 'm', name: 'M', connected: true, mode, track: {title: 'T'}, fresh: false,
                route: rate && {preset_id: 'p', kind: 'hyper', format: 'wav', dec_rate: rate, out_rate: 768000, out_bits: 24}}]});
            const at = [];
            updateSignalChainDom = () => at.push(previewRate()); renderCurveSvg = () => at.push(resolvePreviewVolumeInfo().maxRate);
            STATE = {config: {presets: {p: {effects: {}}, q: {effects: {}}}}, player_caps: {m: {max_rate: 192000}}};
            ACTIVE_PRESET = 'p';
            for (const now of [live(96000), live(96000), live(null), live(44100), live(null, 'stop')]) patchLiveDom(now);
            said.push(at.splice(0));
            const copied = live(96000); Object.assign(copied.players[0].route, {native_passthrough: true, dec_rate: undefined, out_rate: 48000});
            patchLiveDom(copied); said.push(at.splice(0));
            copied.players[0].route.out_rate = 2822400; patchLiveDom(copied); said.push(at.splice(0));
            ACTIVE_PRESET = 'q'; patchLiveDom(live(96000)); said.push(at, previewRate());
            for (const partial of [true, false]) { patchLiveDom({players: [], partial}); said.push(document.getElementById('live-track-sub').innerHTML.replace(/<[^>]+>/g, '')); }
            return said;
        }""")
        self.assertEqual(said, [[96000, 192000, 44100, 192000, 44100, 0], [48000, 192000], [44100, 0], [], 44100, "无法连接音乐服务，正在重试", "暂无在线播放器"])

    def test_chart_drops_the_previous_player_and_track(self):
        rates = page("""() => {
            STATE = {config: {presets: {p: {effects: {}}}}}; ACTIVE_PRESET = 'p';
            updateSignalChainDom = renderCurveSvg = () => {};
            const p = {id:'m', name:'M', mode:'play', connected:true, track:{id:'1', title:'T'}};
            const routed = {...p, route:{preset_id:'p', dec_rate:96000, out_rate:192000, format:'wav'}};
            const at = players => {patchLiveDom({players}); return previewRate();};
            return [at([routed]), at([{...p, freshness_reason:'switching'}]), at([{...p, id:'n'}]),
                    at([routed]), at([{...p, track:{id:'2', type:'mp3'}, freshness_reason:'no_live_route'}]),
                    at([routed]), at([])];
        }""")
        self.assertEqual(rates, [96000, 96000, 44100, 96000, 44100, 96000, 44100])

    def test_chart_follows_the_volume_of_the_player_providing_the_stream(self):
        values = page("""() => {
            const effects = {rme_loudness: {enabled:true, source:'auto'}};
            STATE = {config:{presets:{p:{effects}}}, player_caps:{m:{volume:100}, n:{volume:90}}};
            ACTIVE_PRESET='p';
            document.getElementById('active-svg').setAttribute = () => {};
            const master = {id:'m', name:'M', mode:'play', connected:true, track:{id:'1'},
                route:{preset_id:'p', dec_rate:44100, out_rate:192000, format:'wav'}};
            const slave = {...master, id:'n', route:{...master.route, shared_from:'m'}, volume:90};
            return [100,30,-30,100].map(volume => {
                patchLiveDom({players:[slave, {...master,volume}]});
                return [resolvePreviewVolumeInfo().pct, LAST_CURVE_CTX.evalDb(20)];
            });
        }""")
        self.assertEqual([pct for pct, _ in values], [100, 30, 30, 100])
        self.assertGreater(values[1][1] - values[0][1], 6)
        self.assertEqual(values[1], values[2])
        self.assertEqual(values[0], values[3])

    def test_chart_keeps_the_room_when_the_sample_rate_changes(self):
        """The next track may need the response of the room at another rate, which takes the server up to two seconds."""
        said = page("""() => {
            const asked = [], room = {...usual('brir'), enabled: true, room: 'jazz_salon'}, at = (st, rate) => { const {fn, meta} = brirPrepareCurve(st, rate); return [fn(1000), Boolean(meta)]; };
            requestBrirPreview = (st, rate) => asked.push(rate);
            const first = at(room, 176400);
            BRIR_PREVIEW_CACHE.set(brirPreviewKey(room, 176400), {hz: [20, 20000], power: [[4, 0, 0, 0, 0], [4, 0, 0, 0, 0]], energy: [1, 0, 0]});
            return [first, at(room, 176400), at(room, 192000), at({...room, head: 'fabian'}, 192000), at({...room, room: 'concert_hall'}, 192000), asked];
        }""")
        self.assertEqual([[round(x[0], 2), x[1]] for x in said[:5]], [[0, False], [6.02, True], [6.02, True], [6.02, True], [0, False]])
        self.assertEqual(said[5], [176400, 192000, 192000, 192000])

    def button(self, players):
        """What the button that opens the panel says of each of these, and its tip."""
        return page("""async (script, players) => {
            globalThis.LMS_LANG = 'ZH_CN'; document.currentScript = {src: 'http://lms/x.js?panel=/dsp/'}; document.head = {insertBefore() {}}; document.createElement = () => ({});
            const said = [], part = {'.hifi-mode-label': {}}, chip = {querySelector: name => part[name]};
            document.getElementById = id => (id === 'hifi-dsp-chip' ? chip : null);
            window.innerWidth = 1000; window.localStorage = {getItem: () => '1', setItem() {}}; globalThis.localStorage = window.localStorage;
            globalThis.setTimeout = () => 0; globalThis.clearInterval = () => {}; globalThis.clearTimeout = () => {};
            for (const given of players) {
                const player = {id: '1', name: 'M', connected: true, mode: 'play', track: {type: 'flc'}, preset_name: '方案', ...given};
                globalThis.fetch = async () => ({ok: true, json: async () => ({players: [player]})});
                let ticks = 0; globalThis.setInterval = tick => { if (!ticks++) tick(); };
                (0, eval)(script);
                for (let i = 0; i < 20; i++) await null;
                said.push([part['.hifi-mode-label'].textContent, chip.title]);
            }
            return said;
        }""", BUTTON.read_text(), players)

    def test_button_when_the_music_library_plays_a_track_by_itself(self):
        """MP3, radio and streams do not pass through the effects, whatever the preset of the player."""
        alone = {"route": None, "telemetry": None, "fresh": False, "freshness_reason": "no_live_route"}
        said = self.button([{**alone, "track": {"type": "mp3", "samplerate": 44100}}, {**alone, "mode": "pause", "track": {"type": "aac", "samplerate": 0}},
                            {**alone, "track": {"type": "", "samplerate": 0}}, {**alone, "freshness_reason": "awaiting_sidecar"},
                            {"route": {"native_passthrough": True, "out_rate": 96000, "format": "flc"}, "telemetry": None, "fresh": False},
                            *({**alone, "track": {"type": "dsf", "samplerate": times * base}} for times in (64, 128, 256, 512, 1024, 2048) for base in (44100, 48000))])
        opens = "点击打开 DSP 控制台"
        self.assertEqual(said, [["未处理", f"音源：44.1k MP3，未经效果器处理 · {opens}"], ["未处理", f"音源：AAC，未经效果器处理 · {opens}"],
                                ["未处理", opens], ["方案", f"输出：FLAC → DSP\n方案：方案\n{opens}"], ["方案", f"输出：96k FLAC 原码直通\n方案：方案\n{opens}"],
                                *(["未处理", f"音源：DSD{times} DSF，未经效果器处理 · {opens}"] for times in (64, 128, 256, 512, 1024, 2048) for _ in range(2))])

    @unittest.skipUnless(DSD_READY, "needs a dsd-plus binary")
    def test_button_in_the_music_library(self):
        """The button names the preset, and its tip tells of the same sound as the panel, in the same words."""
        room, tube = {"brir": {}, "otl_hd820": {}, "loudness_match": {}}, {"tube_300b": {}, "wta_upsampler": {"mode": "pcm768", "taps": 16777216}}
        cases = [self.played(room), self.played(tube, out="wav"), self.played({"wta_upsampler": {}, "dsd_plus": {}}, path=self.dsd_track())]
        said = self.button([{"route": route, "telemetry": telemetry, "fresh": True} for route, telemetry in cases])
        gain = cases[0][1]["loudness_total_gain_db"]
        self.assertEqual([label for label, _ in said], ["方案"] * 3)
        for (_, tip), output in zip(said, ("44.1k FLAC", "705.6k WAV", "176.4k FLAC")):
            self.assertRegex(tip, rf"^输出：(.* → )?{output}\n方案：方案\n")
        self.assertIn(f"BRIR：参考听音室（100%）\n响度：自动 {gain:+.1f} dB\n", said[0][1])
        self.assertEqual([re.findall("滤波：(.*)", tip) for _, tip in said], [[], ["16M P20"], []])  # the last one is not upsampled
        told = [{"window": window, "requested_taps": taps, "actual_taps": 9, **more} for window, taps, more in (
            ("p20", 1015808, {}), ("q20", 163840, {}), ("kaiser", 2097152, {}), ("apodizing", 4194304, {}), ("style:lucid", 0, {"window_name": "清透"}), ("p20", 4194304, {"r2r_active": True}))]
        said = self.button([{"route": cases[1][0], "telemetry": tel, "fresh": True} for tel in told])
        self.assertEqual([re.findall("滤波：(.*)", tip) for _, tip in said], [["1.01M P20"], ["164k Q20"], ["2M Kaiser"], ["Apodizing"], ["清透"], []])

    def test_button_follows_the_player_of_its_page(self):
        """Two windows of a browser may show two players; the button tells of the one beside it, at once after a change, and only where there is room."""
        said = page("""async script => {
            globalThis.LMS_LANG = 'ZH_CN'; document.currentScript = {src: 'http://lms/x.js?panel=/dsp/'}; document.head = {insertBefore() {}};
            const label = {}, chip = {querySelector: name => (name === '.hifi-mode-label' ? label : null), addEventListener(on, f) { chip.click = f; }, remove() { shown = null; }};
            const bar = {querySelectorAll: () => [], appendChild(x) { shown = x; }}, on = {}, opened = [], said = []; let shown = null, tick;
            document.getElementById = id => (id === 'hifi-dsp-chip' ? shown : null); document.querySelector = () => bar; document.createElement = tag => (tag === 'button' ? chip : {});
            window.innerWidth = 1000; window.localStorage = {getItem: k => (k.endsWith('::player') ? 'b' : k.startsWith('hifi') ? '1' : null), setItem() {}};
            window.bus = {$store: {state: {player: {id: 'A'}, desktopLayout: true}}, $on: (name, f) => { on[name] = f; }, $emit: (...x) => opened.push(x[2])};
            globalThis.setInterval = f => { tick = f; }; globalThis.setTimeout = () => 0; globalThis.clearTimeout = () => {};
            const state = window.bus.$store.state; const all = ['a', 'b'].map(id => ({id, name: id, connected: true, mode: 'stop', preset_name: '方案 ' + id})); let live = {players: all}, asked = 0;
            globalThis.fetch = async () => (asked++, {ok: true, json: async () => live});
            const see = async () => { const before = label.textContent; for (let i = 0; i < 20; i++) await null; said.push([before, shown && label.textContent, asked]); };
            const store = window.bus.$store; delete window.bus.$store;  // the page is not up yet
            (0, eval)(script); window.bus.$store = store; on.playerChanged(); tick(); await see(); chip.click();
            state.player = {id: 'b'}; on.playerChanged(); await see(); chip.click();
            for (let i = 0; i < 5; i++) tick(); await see(); tick(); await see();
            live = {partial: true, players: []}; on.playerChanged(); await see();
            live = {players: []}; state.players = []; state.player = null; on.playerChanged(); chip.click(); await see(); chip.click();
            document.hidden = true; on.playerChanged(); for (let i = 0; i < 9; i++) tick(); await see(); document.hidden = false;
            state.players = all; state.player = {id: 'b'};
            state.desktopLayout = false; tick(); await see();
            state.desktopLayout = true; window.innerWidth = 600; tick(); await see();
            live = {players: all}; window.innerWidth = 1000; tick(); await see();
            return [said, opened];
        }""", BUTTON.read_text())
        self.assertEqual([x[1] for x in said[0]], ["方案 a", "方案 b", "方案 b", "方案 b", "实时数据不可用", "无播放器", "切换中", None, None, "方案 b"])
        self.assertEqual([said[0][1][0], [x[2] for x in said[0]]], ["切换中", [1, 2, 2, 3, 4, 5, 5, 5, 5, 6]])
        self.assertEqual(said[1], ["/dsp/?embed=1&mac=a", "/dsp/?embed=1&mac=b", "/dsp/?embed=1", "/dsp/?embed=1"])

    def test_untouched_is_said_only_when_nothing_is_done(self):
        path = self.track("song", test_pipeline.PipelineJoinTest.recording(0.3, self.RATE))
        joined = "--prev-track", test_pipeline.PipelineJoinTest.token(path)
        plain = self.played({}, *joined)
        idle = {"pultec_eqp1a": {}, "neve_1073": {"mix": 0.0}, "deemphasis": {}, "quartet_eq": {}}
        cases = [plain, self.played({}, out="wav"), self.played(idle, *joined), self.played({}, headroom_db=-6.0), self.played({}, out="mp3"),
                 self.played({}, *joined, max_rate=22050), self.played({}, out="dsf")]
        said = self.texts(cases)
        self.assertEqual(said, ["无生效的效果器"] * 3 + ["音量降低 6 dB", "MP3 编码", "采样率转换", "PCM 转 DSD"])
        self.assertEqual(self.texts([self.played({}, path=self.dsd_track())]), ["DSD 转 PCM"])
        # What an older engine or pipeline does not tell of is not taken for untouched.
        route, telemetry = plain
        less = [({**route, "unreported_effects": None}, telemetry)]
        less += [(route, {k: v for k, v in telemetry.items() if k != key}) for key in
                 ("neve_1073_active", "crossfeed", "peq_bands", "base_headroom_db", "r2r_active", "turntable_active", "brir_active", "field_active",
                  "actual_taps", "loudness_match_active")]
        self.assertEqual(self.texts(less), [""] * len(less))


if __name__ == "__main__":
    unittest.main()
