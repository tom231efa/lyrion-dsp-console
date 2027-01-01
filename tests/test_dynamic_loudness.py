#!/usr/bin/env python3
"""The two curves of dynamic loudness: what the engine plays, what the page draws, and what is stored and told of them. Needs
numpy and the binary (HYPER_SINC, else the installed one); the page needs aiohttp and Node.

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_dynamic_loudness
"""

import json
import shutil
import subprocess
import tempfile
import time
import unittest

from tests import test_engine
from tests.test_effect_schema import ON, effect_defaults, effect_resolver, resolve, validation, web_constants
from tests.test_engine import ENGINE, FULL, np
from tests.test_live_text import CATALOG, live_api, page

REF = -40.0  # volume of the full boost; there is none from 20 dB above it
RATES = (44100, 96000, 192000, 352800)
CATALOG_EN = web_constants.DEFAULT_EFFECTS_CATALOG["effects"]


def told(**st):
    """What the engine is told of these settings."""
    return resolve({"rme_loudness": {**ON, "source": "manual", **st}}).rme_arg


def shelf_db(hz, rate, corner, gain, q):
    """An analogue low shelf, bent to the sample rate at its corner."""
    a, s = 10 ** (gain / 40), 1j * np.tan(np.pi * np.asarray(hz) / rate) / np.tan(np.pi * corner / rate)
    return 20 * np.log10(np.abs(a * (s * s + np.sqrt(a) / q * s + a) / (a * s * s + np.sqrt(a) / q * s + 1)))


def iso226_db(hz, rate, below):
    """The second curve at a volume so far below the reference. A high shelf is a boost of everything and a low one that takes it back."""
    share = min(below, 20) / 20
    treble = 4 * share + shelf_db(hz, rate, 10000, -4 * share, 0.85) if rate > 20000 else 0
    return shelf_db(hz, rate, 130, 11.5 * share, 0.35) + treble


class SettingsTest(unittest.TestCase):
    OLD = {"enabled": True, "bass_db": 6.0, "treble_db": 5.0, "ref_db": -35.0, "source": "auto", "manual_vol_db": -25.0}

    @staticmethod
    def signature(st):
        return validation.effective_dsp_signature({"default_preset": "p", "presets": {"p": {"effects": {"rme_loudness": st}}}}, "")["effects"]

    @staticmethod
    def stored(st, **more):
        config = {"version": web_constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": -4.5, "effects": {"rme_loudness": st}}}}
        return validation.validate_and_sanitize_config(config, CATALOG_EN, **more)["presets"]["p"]["effects"]["rme_loudness"]

    def test_a_preset_from_before_stays_what_it_was(self):
        """To the panel, which starts a track anew when this changes, to the engine, and on disk, where 1.3.3 can still read it."""
        for st in (self.OLD, {**self.OLD, "style": "rme"}):
            self.assertEqual(self.signature(st), {"rme_loudness": self.OLD})
            self.assertEqual(resolve({"rme_loudness": st}).rme_arg, "6.00,5.00,-35.00,-25.00")
            for kept in (False, True):
                self.assertEqual(self.stored(st, preserve_existing=kept), self.OLD)
        usual = {**effect_defaults.EFFECT_DEFAULTS["rme_loudness"], "enabled": False}
        del usual["style"]
        self.assertEqual(self.stored({"enabled": False}), usual)

    def test_the_second_curve_has_no_boosts_to_set(self):
        new = {**self.OLD, "style": "iso226"}
        self.assertEqual(self.stored(new), new)  # they stay for the way back
        self.assertEqual(told(**new), "iso226,-35.00,-25.00")
        self.assertEqual(self.signature(new), {"rme_loudness": {k: v for k, v in new.items() if k not in ("bass_db", "treble_db")}})
        self.assertEqual(self.signature({**new, "bass_db": 0.0, "treble_db": 0.0}), self.signature(new))
        self.assertNotEqual(self.signature({**new, "ref_db": -36.0}), self.signature(new))
        self.assertIsNone(told(style="iso226", ref_db=REF, manual_vol_db=REF + 20))


class CurveTest(test_engine.EngineTest):
    AT = (10, 20, 31.5, 63, 100, 200, 400, 1000, 4000, 10000, 12500, 16000, 20000, 7900, 15900, 21900, 23900)
    # Worked out apart from this program, at 44.1 kHz: dB at 20 Hz to 10 kHz of AT for each distance below the reference.
    ISO_226 = {5: (2.6901, 2.4861, 1.9803, 1.6246, 1.1250, 0.5823, 0.1343, -0.0147, 0.5010), 10: (5.3769, 4.9682, 3.9608, 3.2504, 2.2486, 1.1672, 0.2714, -0.0291, 1.0021),
               15: (8.0569, 7.4425, 5.9418, 4.8782, 3.3697, 1.7576, 0.4140, -0.0429, 1.5032), 20: (10.7270, 9.9053, 7.9232, 6.5090, 4.4874, 2.3557, 0.5650, -0.0558, 2.0044)}

    def report(self):
        return json.loads((self.tmp / "telemetry.json").read_text())

    def boost(self, rate, below, **st):
        """What the effect adds at AT, in dB, when the volume is this far below the one that has no boost."""
        x = np.zeros((2 * rate, 2))
        x[rate] = 0.05
        arg = told(ref_db=REF, manual_vol_db=REF + 20 - below, **st)
        out = self.frames("--ratio", 1, "--headroom", 0, *(["--rme-loudness", arg] if arg else []), data=self.pcm(x), rate=rate) / FULL / 0.05
        np.testing.assert_array_equal(out[:, 0], out[:, 1])
        at = [round(2 * hz) for hz in self.AT if hz < rate / 2]
        return 20 * np.log10(np.abs(np.fft.rfft(out[:, 0]))[at]) - self.report()["headroom_db"]

    def test_the_second_curve_follows_the_level(self):
        for rate in RATES:
            for below in (5, 10, 15, 20, 45):
                with self.subTest(rate=rate, below=below):
                    got = self.boost(rate, below, style="iso226")
                    np.testing.assert_allclose(got, iso226_db([f for f in self.AT if f < rate / 2], rate, below), atol=0.002)
                    if rate == 44100:
                        np.testing.assert_allclose(got[1:10], self.ISO_226[min(below, 20)], atol=0.002)
                    self.assertAlmostEqual(self.report()["headroom_db"], -11.5 * min(below, 20) / 20, delta=0.001)

    def test_the_treble_stays_out_where_the_rate_has_no_room_for_it(self):
        for rate in (16000, 20000, 22050):
            hz = [f for f in self.AT if f < rate / 2]
            np.testing.assert_allclose(self.boost(rate, 20, style="iso226"), iso226_db(hz, rate, 20), atol=0.002)

    def test_nothing_happens_from_the_reference_on(self):
        data, volume = self.noise(0.3), self.tmp / "volume"
        plain = self.frames("--ratio", 1, "--headroom", 0, data=data)
        for db in (REF + 20, REF + 25, 0):
            np.testing.assert_array_equal(self.frames("--ratio", 1, "--headroom", 0, "--rme-loudness", f"iso226,{REF},{db}", data=data), plain)
        # With a player to follow, the room for the boost is kept, but there is none.
        volume.write_text("100")
        got = self.frames("--ratio", 1, "--headroom", 0, "--rme-loudness", f"iso226,{REF},{REF}", "--volume-file", volume, data=data) / FULL
        self.assertAlmostEqual(self.report()["headroom_db"], -11.5, delta=0.001)
        np.testing.assert_allclose(got * 10 ** (11.5 / 20), plain / FULL, atol=1e-6)

    def test_loud_music_fits_whatever_the_volume(self):
        """The strongest bass, and the worst that full scale can do to a filter: each sample at the limit, with the sign that its response asks for."""
        impulse = np.zeros((44100, 2))
        impulse[0] = 0.01
        for below in (0.6, 7, 13.1, 20):  # of which most are between two banks
            chain = ("--ratio", 1, "--rme-loudness", f"iso226,{REF},{REF + 20 - below}")
            worst = np.sign(self.frames(*chain, "--headroom", 0, data=self.pcm(impulse))[:22050][::-1] + 0.5)
            for name, data, headroom, held in (("bass", np.full((22050, 2), 1 - 1e-6), 0, False), ("worst", worst, 0, True), ("worst", worst, -4.5, False)):
                with self.subTest(below=below, signal=name, headroom=headroom):
                    peak = np.abs(self.frames(*chain, "--headroom", headroom, data=self.pcm(data))).max() / FULL
                    told = self.report()
                    self.assertEqual((told["clipped_samples"], told["limiter_active_frames"] > 0), (0, held))
                    self.assertLessEqual(peak, 1)
                    if name == "bass":  # no more is kept free than it takes
                        self.assertGreater(peak, 0.99999)

    def test_a_moving_volume_makes_no_click(self):
        """The volume of the player goes from full to silent in the middle of a low tone, as far as it can go at once."""
        rate, volume = 48000, self.tmp / "volume"
        tone = 0.2 * np.sin(2 * np.pi * 60 * np.arange(2 * rate) / rate)
        data = self.pcm(np.column_stack([tone, tone]))
        for curve, rise in ((f"iso226,{REF},{REF}", iso226_db(60, rate, 20)), (f"10,0,{REF},{REF}", shelf_db(60, rate, 70, 10, 0.7))):
            volume.write_text("100")
            with self.subTest(curve), tempfile.TemporaryFile() as heard:
                engine = subprocess.Popen([ENGINE, "--in-rate", str(rate), "--out-bits", "32", "--threads", "1", "--ratio", "1", "--headroom", "0", "--block", "1024",
                                           "--cache-dir", self.tmp, "--telemetry", self.tmp / "telemetry.json", "--rme-loudness", curve, "--volume-file", volume],
                                          stdin=subprocess.PIPE, stdout=heard)
                engine.stdin.write(data[:len(data) // 2])
                engine.stdin.flush()
                time.sleep(0.3)
                volume.write_text("0")
                time.sleep(0.3)
                engine.communicate(data[len(data) // 2:])
                self.assertEqual(engine.returncode, 0)
                heard.seek(0)
                x = np.frombuffer(heard.read(), "<i4").reshape(-1, 2)[:, 0] / FULL
                before, after = (np.abs(x[at:at + rate // 4]).max() for at in (rate // 2, 3 * rate // 2))
                self.assertAlmostEqual(20 * np.log10(after / before), rise, delta=0.002)
                self.assertLess(np.abs(np.diff(x)).max(), 1.001 * after * 2 * np.pi * 60 / rate)  # no step that the tone does not have
                self.assertLess(np.abs(np.diff(x, 2)).max(), 0.001 * after)

    @unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
    def test_the_page_draws_what_is_played(self):
        cases = [(rate, below, st) for rate in (16000, *RATES) for below in (0, 3.3, 10, 15, 20, 30) for st in ({"style": "iso226"}, {"style": "rme", "bass_db": 6.0, "treble_db": 3.0}, {})]
        drawn = page("(cases, at) => cases.map(([rate, st]) => at.filter(f => f < rate / 2).map(f => rmeLoudnessMagDb(f, st, rate)))",
                     [(rate, {**ON, "source": "manual", "ref_db": REF, "manual_vol_db": REF + 20 - below, **st}) for rate, below, st in cases], self.AT)
        for (rate, below, st), curve in zip(cases, drawn):
            with self.subTest(rate=rate, below=below, st=st):
                np.testing.assert_allclose(curve, self.boost(rate, below, **st), atol=0.01)


@unittest.skipUnless(live_api and shutil.which("node"), "needs aiohttp and Node")
class CardTest(unittest.TestCase):
    def test_the_card_offers_what_the_curve_has(self):
        cards = page("""catalog => {
            const item = catalog.find(e => e.id === 'rme_loudness');
            return [{}, {style: 'rme'}, {style: 'iso226'}, {style: 'iso226', source: 'manual'}].map(st => {
                const html = renderEffectBody(item, {enabled: true, ...st});
                return [html.match(/<option value="(\\w+)" selected>[^<]*/g).map(x => x.split('>')[1]), [...html.matchAll(/type="range"[^>]*data-key="(\\w+)"/g)].map(m => m[1])];
            });
        }""", CATALOG)
        both = ["bass_db", "treble_db", "ref_db"]
        self.assertEqual(cards, [[["RME ADI-2", "跟随播放器音量"], both]] * 2 + [
            [["等响曲线（ISO 226）", "跟随播放器音量"], ["ref_db"]], [["等响曲线（ISO 226）", "手动指定（固定音量）"], ["ref_db", "manual_vol_db"]]])

    def test_the_signal_chain_names_the_curve(self):
        off = {"bass_db": 0, "treble_db": 0}
        chains = page("""(catalog, all) => all.map(st => {
            const p = {effects: {rme_loudness: {enabled: true, ...st}}};
            STATE = {config: {presets: {p}}, effects_catalog: catalog}; ACTIVE_PRESET = 'p';
            return [computeActiveChain(p), needsHeadroomProtection(p)];
        })""", CATALOG, [{}, {"style": "iso226"}, off, {**off, "style": "iso226"}, {"style": "iso226", "source": "manual", "manual_vol_db": -10}])
        self.assertEqual(chains, [[["RME 响度（+7.0/+7.0 dB）"], True], [["ISO 226 响度"], True], [[], False], [["ISO 226 响度"], True], [[], False]])


if __name__ == "__main__":
    unittest.main()
