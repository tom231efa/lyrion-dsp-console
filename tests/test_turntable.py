"""The record players against published measurements of the real ones. Sources and reading errors stand beside the data."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import numpy as np

from tests import texts
from tests.test_engine import FULL, EngineTest

STATIC = Path(__file__).resolve().parents[1] / "web/dsp_app/static"
FS = 192000
AT_127_MM = 19 / 86  # groove radius of the test records
FULL_SCALE = 0.30    # m/s of groove velocity for 1 kHz at 0 dBFS

# Pivot to tip, pivot to spindle (mm) and offset. Linn Ekos SE / Krane specifications, SL-1200G manual,
# Ortofon's RS/AS-309 SPU alignment sheet, EMT Service 997 short shell (inferred from the nulls in Stereophile, Listening #67).
ARMS = {"lp12_mc": (229, 211, 24), "sl1200_mm": (230, 215, 22),
        "garrard_spu": (329, 314, 19), "emt_927": (307, 297, 15.5)}


def arm_error(model, r):
    length, pivot, offset = ARMS[model]
    # Put the stylus at (r, 0) and intersect the two circles to find the pivot.
    x = (pivot**2 + r**2 - length**2) / (2 * r)
    return np.arctan2(r - x, np.sqrt(pivot**2 - x**2)) - np.deg2rad(offset)

# Hi-Fi News, Sept 2013: Linn Kandid, lateral cut, left and right, and vertical. Read off the graph to 0.05 dB.
KANDID_LEFT = {20: -0.11, 48: 0.02, 107: 0.03, 337: 0.08, 743: 0.08, 2142: -0.02, 3477: 0.23, 5069: 0.30, 6286: 0.57, 7388: 0.88,
               9163: 1.14, 9970: 1.18, 11993: 1.34, 14095: 1.62, 15697: 1.47, 17481: 0.66, 19468: 0.13}
KANDID_RIGHT = {20: -0.11, 107: 0.03, 743: 0.08, 1727: -0.11, 2517: 0.06, 3477: 0.68, 5069: 1.28, 7001: 1.72, 8683: 1.98,
                9970: 2.33, 11993: 3.03, 14095: 3.85, 16700: 3.62, 18448: 3.35, 19468: 3.55}
# The same report: second to fourth harmonic at -8 dB re 5 cm/s [%], lateral and vertical cut. Read off the original
# picture to 0.1 %, vertical between 6 and 9 kHz to 0.3 %.
KANDID_LATERAL = {1000: 0.57, 2000: 0.69, 3000: 1.18, 3900: 1.62, 5000: 2.52, 6000: 3.38, 8000: 5.5, 10000: 7.35, 12000: 8.55, 13000: 8.8,
                  14000: 8.85, 15000: 8.8, 16000: 8.45, 17000: 8.2, 18000: 7.83}
KANDID_VERTICAL = {1000: 1.40, 2000: 1.46, 3000: 1.97, 3900: 2.6, 5000: 3.4, 6000: 4.1, 8000: 5.25, 10000: 6.2, 12000: 6.8, 13000: 6.9,
                   14000: 6.87, 15000: 6.75, 16000: 6.45, 17000: 6.2, 18000: 5.9}
# Hi-Fi News, Aug 2021: Ortofon SPU of the Thorens TD 124 DD, lateral. Read to 0.05 dB.
SPU = {21: 1.55, 32: 0.89, 54: 0.40, 99: 0.45, 217: 0.14, 520: 0.10, 1763: -0.14, 2976: -0.51, 3867: -0.58, 5024: -1.20, 6527: -1.24,
       7771: -1.15, 9253: -1.43, 9900: -1.68, 12022: -2.96, 14314: -4.90}
# B. V. Pisha, Audio, Nov 1982: Shure V15 Type V into 47 kOhm and 262 pF. Read to 0.15 dB.
V15 = {44: 0.03, 55: 0.35, 98: -0.20, 346: -0.07, 1735: 0.0, 3085: 0.24, 4890: -0.42, 6156: -0.21, 9756: 0.0, 15463: 0.07, 19466: 0.10}
SEPARATION = {
    "lp12_mc": {1000: 34, 20000: 21},
    "sl1200_mm": {100: 20.9, 1000: 28.5, 4000: 29.25, 10000: 25.25, 12000: 27.25, 15000: 23.75, 20000: 21.75},
    "garrard_spu": {1000: 25},
    "emt_927": {1000: 29, 20000: 22},  # JSD 6, Hi-Fi News, Aug 2019; the data sheet of the TSD 15 promises 25 dB at 1 kHz
}
# Teldec, Audio April 1987 Fig. 4. Third octaves of DMM TP467 above the rumble band,
# relative to 10 cm/s, read to about 0.5 dB. The other trace is lacquer DIN 45544.
DISC_NOISE = {888: -84.6, 1119: -84.5, 1403: -84.5, 1768: -84.0, 2215: -83.6,
              2808: -83.6, 3561: -82.6, 4515: -82.6, 5657: -82.1, 7088: -82.1, 8934: -82.1}
# Hi-Fi News silent groove, DIN B and unweighted (bandwidth inferred), re 5 cm/s.
# Majik LP12, SL-1300G (same drive family), 301 Advanced. EMT inferred from the other idler.
SILENT_GROOVE = {"lp12_mc": (-70.1, -55.0), "sl1200_mm": (-75.9, -65.2),
                 "garrard_spu": (-70.9, -57.0), "emt_927": (-70.9, -57.0)}


def db(x):
    return 20 * np.log10(np.abs(x))


def recorded(hz):
    """Recording characteristic (IEC 60098), 1 at 1 kHz."""
    def h(f):
        s = 2j * np.pi * np.asarray(f, float)
        return (1 + 3180e-6 * s) * (1 + 75e-6 * s) / (1 + 318e-6 * s)
    return h(hz) / abs(h(1000))


def cut(hz):
    return abs(recorded(hz))


def a_weight(f):
    f2 = np.square(f)
    return 12194**2 * f2**2 / ((f2 + 20.6**2) * (f2 + 12194**2) * np.sqrt((f2 + 107.7**2) * (f2 + 737.9**2))) * 1.2589


def wow_weight(f):
    hz = [0.1, 0.2, 0.315, 0.4, 0.63, 0.8, 1, 1.6, 2, 4, 6.3, 10, 20, 40, 63, 100, 200]
    level = [-48, -30.6, -19.7, -15, -8.4, -6, -4.2, -1.8, -0.9, 0, -0.9, -2.1, -5.9, -10.4, -14.2, -17.3, -23]
    return np.where((f >= 0.1) & (f <= 200), 10 ** (np.interp(np.log(np.maximum(f, 1e-9)), np.log(hz), level) / 20), 0)


class TurntableTest(EngineTest):
    def play(self, x, model, mix=1, groove=AT_127_MM, crosstalk=0, subsonic=0, defects=0, wow=0, rate=FS, seed=1, more=()):
        chain = ("--ratio", 1, "--headroom", 0, *more, "--turntable",
                 f"{model},{mix},{groove},{crosstalk},{subsonic},{defects},{wow}", "--turntable-seed", seed)
        return self.frames(*chain, data=self.pcm(x), rate=rate) / FULL

    def test_surface_noise_and_modulation_are_independent_of_thread_count(self):
        # A single worker generates the wear after reading both walls. Four can do all four jobs together.
        data = self.noise(0.35)
        args = ("--ratio", 4, "--taps", 65536, "--turntable", "garrard_spu,1,0.45,1,0,0.35,0.30",
                "--turntable-seed", 812431)
        serial = self.engine(*args, "--threads", 1, data=data).stdout
        self.assertEqual(len(serial), 4 * len(data))
        for threads in (2, 3, 4, 8):
            with self.subTest(threads=threads):
                self.assertEqual(self.engine(*args, "--threads", threads, data=data).stdout, serial)

    def response(self, model, sides=(1, 1), rate=FS, **kw):
        """Level and phase of each output for a small impulse on the inputs, as a function of frequency."""
        x = np.zeros((rate, 2))
        x[rate // 10] = np.array(sides) * 0.002
        y = np.fft.rfft(np.roll(self.play(x, model, rate=rate, **kw), -(rate // 10), axis=0), axis=0) / 0.002
        hz = np.fft.rfftfreq(rate, 1 / rate)
        return lambda f, side: np.interp(f, hz, y[:, side].real) + 1j * np.interp(f, hz, y[:, side].imag)

    def on_test_disc(self, model, y, angles, frequencies, groove=AT_127_MM):
        """Change only the vertical angle in a settled tone or two-tone IM measurement.
        Inferred test disc angle. Differentiate the extra displacement (vertical travel
        times wall speed times delta tan / linear speed) and apply the playback EQ.
        Recover the two cut velocities from the fundamentals to include separation.
        """
        h = self.response(model, groove=groove)
        hz = np.fft.rfftfreq(len(y), 1 / FS)
        spectrum = np.zeros((len(hz), 2), complex)
        bins = np.rint(np.array(frequencies) * len(y) / FS).astype(int)
        response = np.column_stack([h(hz, ch) for ch in (0, 1)])
        spectrum[bins] = np.fft.rfft(y, axis=0)[bins] / response[bins] * recorded(hz[bins, None]) * FULL_SCALE
        velocity = np.fft.irfft(spectrum, axis=0)
        omega = 2j * np.pi * hz
        vertical = np.fft.irfft((spectrum[:, 0] - spectrum[:, 1]) / (omega + 2 * np.pi * 5)) / np.sqrt(2)
        speed = 2 * np.pi * (146 - 86 * groove) / 1800
        delta = np.diff(np.tan(np.deg2rad(angles)))[0] / speed
        extra = np.fft.rfft(vertical[:, None] * velocity * delta, axis=0)
        return y + np.fft.irfft(extra * (omega / recorded(hz))[:, None] * response, axis=0) / FULL_SCALE

    def harmonics(self, model, hz, velocity, sides, upto=3, equalised=False, angles=None, **kw):
        """Harmonics of each modulated wall in percent. Only undo RIAA for unequalised measurements."""
        t = np.arange(FS // 2) / FS
        x = velocity / FULL_SCALE / cut(hz) * np.sin(2 * np.pi * hz * t)[:, None] * np.array(sides)
        y = self.play(x, model, **kw)[FS // 4:]
        if angles:
            y = self.on_test_disc(model, y, angles, [hz], kw.get("groove", AT_127_MM))
        w = np.blackman(len(y))
        t = t[:len(y)]
        level = [abs(np.exp(-2j * np.pi * hz * k * t) * w @ y) * (1 if equalised else cut(hz * k)) for k in range(1, upto + 1)]
        return [[100 * level[k][side] / level[0][side] for k in range(1, upto)] for side in range(2) if sides[side]]

    def assertWithin(self, got, want, limit, what=""):
        self.assertLessEqual(abs(db(got / want)), limit, f"{what}: {got:.3g} instead of {want:.3g}")

    # --- linear response

    def test_cartridges_measure_like_the_real_ones(self):
        for model, side, points in (("lp12_mc", 0, KANDID_LEFT), ("lp12_mc", 1, KANDID_RIGHT), ("garrard_spu", 0, SPU), ("sl1200_mm", 1, V15)):
            for rate in (44100, FS):
                h = self.response(model, rate=rate)
                for hz, want in points.items():
                    error = db(h(hz, side)) - db(h(1000, side)) - want
                    self.assertLessEqual(abs(error), 0.2 if 100 <= hz <= 10000 else 0.3, (model, side, rate, hz))

    def test_balance_and_separation(self):
        for model, balance in (("lp12_mc", 0.46), ("sl1200_mm", 0.54), ("garrard_spu", 0), ("emt_927", 0)):
            for rate in (44100, FS):
                h = self.response(model, crosstalk=1, rate=rate)
                self.assertAlmostEqual(db(h(1000, 1)) - db(h(1000, 0)), balance, delta=0.05)
                left, right = (self.response(model, sides, crosstalk=1, rate=rate) for sides in ((1, 0), (0, 1)))
                for hz, want in SEPARATION[model].items():
                    got = (db(left(hz, 0)) - db(left(hz, 1)) + db(right(hz, 1)) - db(right(hz, 0))) / 2
                    self.assertAlmostEqual(got, want, delta=3, msg=(model, rate, hz))

    def test_strength_scales_the_effect_without_notches(self):
        hz = np.geomspace(20, 20000, 200)
        for model in ("lp12_mc", "sl1200_mm", "garrard_spu", "emt_927"):
            whole, part = self.response(model), self.response(model, mix=0.4)
            for side in range(2):
                full, share = (db(h(hz, side)) - db(h(1000, side)) for h in (whole, part))
                np.testing.assert_allclose(share, 0.4 * full, atol=0.25, err_msg=model)

    def test_level_does_not_depend_on_the_sample_rate(self):
        for model in ("lp12_mc", "sl1200_mm", "garrard_spu", "emt_927"):
            level = [db(self.response(model, subsonic=1, rate=rate)(1000, 0)) for rate in (44100, 192000, 384000)]
            self.assertLess(max(level) - min(level), 0.25, (model, level))

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_panel_draws_what_the_engine_plays(self):
        hz = np.geomspace(20, 19000, 60)
        cases = [("lp12_mc", 1, 0.35, 0), ("sl1200_mm", 0.7, 1, 1), ("garrard_spu", 0.75, 0.45, 1), ("emt_927", 1, 0, 0)]
        code = (STATIC / "dsp_preview_math.js").read_text() + """
            const [hz, cases] = JSON.parse(require('fs').readFileSync(0));
            console.log(JSON.stringify(cases.map(([F, model, mix, groove, subsonic]) => {
                const db = turntablePrepare(F, { enabled: true, model, mix, groove, subsonic });
                return hz.map(db);
            })));"""
        asked = [(rate, *case) for rate in (44100, FS) for case in cases]
        drawn = json.loads(subprocess.run(["node", "-e", code], input=json.dumps([list(hz), asked]).encode(), capture_output=True, check=True).stdout)
        for (rate, model, mix, groove, subsonic), curve in zip(asked, drawn):
            h = self.response(model, mix=mix, groove=groove, subsonic=subsonic, crosstalk=1, rate=rate)
            played = (db(h(hz, 0)) - db(h(1000, 0)) + db(h(hz, 1)) - db(h(1000, 1))) / 2
            np.testing.assert_allclose(curve, played, atol=0.02, err_msg=f"{model} {rate}")

        cases = [("lp12_mc", 0.2, 0.35), ("sl1200_mm", 1, 0), ("garrard_spu", 0.5, 0.45), ("emt_927", 0.75, 1)]
        rules = (STATIC / "models_rules.js").read_text()
        code = (STATIC / "i18n.js").read_text() + "".join(re.search(part, rules, re.M | re.S)[0] for part in (r"^const TURNTABLE_MODELS.*?^\];\n", r"^function turntableWrmsPctJs.*?^}\n"))
        code += f"console.log(JSON.stringify({json.dumps(cases)}.map(c => turntableWrmsPctJs(...c))))"
        for (model, wow, groove), shown in zip(cases, json.loads(subprocess.run(["node", "-e", code], capture_output=True, check=True).stdout)):
            self.play(np.zeros((4410, 2)), model, wow=wow, groove=groove, rate=44100)
            told = json.loads((self.tmp / "telemetry.json").read_text())["turntable_wow_target_wrms_pct"]
            self.assertAlmostEqual(shown, told, delta=0.0005)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_arm_alignment_at_both_nulls_and_across_the_record(self):
        # Published EMT nulls imply slightly inconsistent lengths. Allow for their rounding.
        self.assertLess(max(abs(np.rad2deg(arm_error("emt_927", r))) for r in (57.5, 107)), 0.17)
        # Include the two playable nulls of the Ekos SE and the SPU's 64.5 mm alignment mark.
        cases = [(m, r) for m in ARMS for r in (146, 103, 60)]
        cases += [("lp12_mc", 65.65522), ("lp12_mc", 120.63016), ("garrard_spu", 64.5)]
        rules = (STATIC / "models_rules.js").read_text()
        code = (STATIC / "i18n.js").read_text() + "".join(re.search(part, rules, re.M | re.S)[0] for part in (r"^const TURNTABLE_MODELS.*?^\];\n", r"^function turntableTrackingDeg.*?^}\n"))
        code += f"\nconsole.log(JSON.stringify({json.dumps(cases)}.map(([m, r]) => turntableTrackingDeg(m, (146-r)/86))))"
        angles = json.loads(subprocess.run(["node", "-e", code], capture_output=True, check=True).stdout)
        for (model, r), angle in zip(cases, angles):
            self.play(np.zeros((1024, 2)), model, groove=(146-r)/86)
            actual = json.loads((self.tmp / "telemetry.json").read_text())["turntable_tracking_error_deg"]
            self.assertAlmostEqual(actual, np.rad2deg(arm_error(model, r)), places=7)
            self.assertAlmostEqual(actual, angle, places=7)
        self.assertLess(max(abs(x) for x in angles[-3:]), 0.03)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_panel_reading_of_the_flutter_follows_the_groove_slider(self):
        code = """
            const fs = require('fs'), vm = require('vm'), [controller, catalog, page] = JSON.parse(fs.readFileSync(0)), shown = {};
            global.window = { location: { search: '', hostname: 'localhost', href: 'http://localhost/' } };
            global.document = {
                getElementById: id => shown[id] ??= { style: {}, classList: { toggle() {}, add() {} }, setAttribute() {}, removeAttribute() {} },
                querySelectorAll: () => [],
            };
            vm.runInThisContext(page);
            for (const name of ['syncAutoHeadroom', 'isEditableState']) vm.runInThisContext(controller.match(new RegExp(`^function ${name}\\\\(.*?^}`, 'ms'))[0]);
            global.setDirty = () => {};
            global.st = { enabled: true, model: 'lp12_mc', groove: 0 };
            global.effects_catalog = JSON.parse(catalog).effects;
            vm.runInThisContext("STATE = { effects_catalog, config: { presets: { [ACTIVE_PRESET]: { headroom_db: -4.5, effects: { turntable_vinyl: st } } } } }");
            const read = (wow, groove) => {
                st.wow = wow;
                onFxFloatSlide('turntable_vinyl', 'groove', groove, 'groove');
                return [document.getElementById('fv-turntable_vinyl-wow').textContent ?? '', wow > 0 ? turntableWrmsPctJs(st.model, wow, groove).toFixed(3) + '%' : '关闭',
                        document.getElementById('fv-turntable_vinyl-tracking').textContent];
            };
            console.log(JSON.stringify([read(0.5, 1), read(0.5, 0), read(0, 0.4)]));"""
        read = [(STATIC / "app_controller.js").read_text(), (STATIC.parents[2] / "configs/effects.json").read_text(),
                texts.page_code("zh_CN", "i18n", "effect_rules", "field_effects", "models_rules", "dsp_preview_math", "shellac", "brir_preview", "curve_view", "effect_actions", "effect_bodies")]
        out = subprocess.run(["node", "-e", code], input=json.dumps(read), capture_output=True, text=True, check=True).stdout
        readings = json.loads(out)
        for shown, meant, _ in readings:
            self.assertEqual(shown, meant)
        self.assertEqual([r[0] for r in readings], ["0.042%", "0.026%", "关闭"])
        self.assertEqual([r[2] for r in readings], [f"{np.rad2deg(arm_error('lp12_mc', 146 - 86*g)):.2f}°" for g in (1, 0, 0.4)])

    # --- distortion

    def test_signed_lateral_tracking_harmonic(self):
        # Baerwald / Löfgren: H2 / fundamental = peak lateral velocity * tan(error) / groove speed.
        # Undo playback EQ and average the two walls to cancel pinch. A difference between radii
        # also cancels the generator's fixed asymmetry. Use complex levels to check polarity.
        t = np.arange(FS // 2) / FS
        speed = 0.05
        amplitude = speed / np.sqrt(2) / FULL_SCALE
        x = amplitude * np.cos(2 * np.pi * 1000 * t)[:, None] * np.ones(2)
        for model in ARMS:
            measured, predicted = [], []
            for radius in (146, 103, 60):
                g = (146 - radius) / 86
                # A short impulse excites unequal pinch products, biasing the wall average.
                # Measure the linear reference with a weak tone at the actual harmonic.
                ref = 0.002 * np.cos(2 * np.pi * 2000 * t)[:, None] * np.ones(2)
                def component(signal):
                    y = self.play(signal, model, groove=g)[FS // 4:]
                    return np.fft.rfft(y * np.blackman(len(y))[:, None], axis=0)[500]
                h2 = component(x) * 0.002 / component(ref)
                measured.append(h2.mean() / amplitude * recorded(2000) / recorded(1000)**2)
                predicted.append(speed * np.tan(arm_error(model, radius)) / (2 * np.pi * radius / 1800))
            np.testing.assert_allclose(np.diff(measured), np.diff(predicted), atol=0.00012, rtol=0.04, err_msg=model)

    def test_both_tracking_angles_read_the_same_instant_on_each_wall(self):
        # With one frequency per wall, the tip alone cannot produce their sum. The SPU
        # has no vertical angle error on this cut, so only the lateral shift remains.
        model, velocity = "garrard_spu", 0.04
        t = np.arange(FS // 2) / FS
        hz = np.array([1000, 2500])
        x = np.cos(2 * np.pi * t[:, None] * hz) * velocity / cut(hz) / FULL_SCALE
        for r, mix in ((146, 1), (103, 1), (60, 0.75)):
            g = (146 - r) / 86
            linear = self.response(model, groove=g, mix=mix)
            y = self.play(x, model, groove=g, mix=mix)[FS // 4:]
            w = np.blackman(len(y))
            im = np.fft.rfft(y * w[:, None], axis=0)[875] * 2 / w.sum() / [linear(3500, c) for c in (0, 1)]
            got = im * FULL_SCALE * recorded(3500) / np.prod(recorded(hz) / cut(hz))
            tilt = np.tan(arm_error(model, r))  # SPU 124 spec 20°, matching the ordinary cut
            want = mix * velocity**2 * tilt / (2 * np.pi * r / 1800) / np.sqrt(2) * 3500 / (2 * hz[::-1])
            np.testing.assert_allclose(got, want, rtol=0.03)
            # Pure vertical motion has no lateral time shift.
            vertical = self.play(np.column_stack((x[:, 0], -x[:, 0])), model, groove=g, mix=mix)
            np.testing.assert_array_equal(vertical[:, 0], -vertical[:, 1])

    def test_v15_distorts_like_the_real_one(self):
        # Pisha measured 24.5°. Inferred CBS cut 15° (STR-112, assumed also for STR-100).
        angles = (24.5 - 20, 24.5 - 15)
        # 1 kHz at 3.54 cm/s rms on one channel: 1.8 % second and 0.5 % third harmonic.
        for sides in ((1, 0), (0, 1)):
            (second, third), = self.harmonics("sl1200_mm", 1000, 0.05, sides, angles=angles)
            self.assertWithin(second, 1.8, 3, "H2")
            self.assertWithin(third, 0.5, 3, "H3")
        # 200 and 4000 Hz, 4:1, 0 dB = 11.2 um peak: lateral at 9 dB 1.2 and 3.1 %, vertical at 6 dB 1.5 and 2.9 %.
        t = np.arange(FS // 2) / FS
        for level, polarity, wanted in ((9, 1, (1.2, 3.1)), (6, -1, (1.5, 2.9))):
            v = 11.2e-6 * 10 ** (level / 20) * 2 * np.pi * 200 / np.sqrt(2) / FULL_SCALE
            x = v / cut(200) * np.sin(2 * np.pi * 200 * t) + v / 4 / cut(4000) * np.sin(2 * np.pi * 4000 * t)
            played = self.play(np.column_stack([x, polarity * x]), "sl1200_mm", crosstalk=1)
            if polarity < 0:
                played = self.on_test_disc("sl1200_mm", played, angles, [200, 4000])
            y = np.fft.fft(played * np.hanning(len(t))[:, None], axis=0)
            hz = np.fft.fftfreq(len(t), 1 / FS)
            y[(hz < 2000) | (hz > 6000)] = 0
            envelope = np.abs(np.fft.ifft(y, axis=0))[FS // 8:-FS // 8] / np.hanning(len(t))[FS // 8:-FS // 8, None]
            for got, want in zip(100 * envelope.std(0) / envelope.mean(0), wanted):
                self.assertWithin(got, want, 3, f"intermodulation at {level} dB")

    def test_v15_frequency_intermodulation_on_a_standard_cut(self):
        # stereoplay 6/1982, DIN 45549 at 10.5 mN. Band radius inferred (outer half).
        t = np.arange(FS // 2) / FS
        for speed, want in ((0.04, 0.80), (0.08, 1.31), (0.10, 1.70)):
            tone = np.sin(2 * np.pi * 300 * t) / cut(300) + 0.25 * np.sin(2 * np.pi * 3000 * t) / cut(3000)
            for side in (0, 1):
                x = speed / FULL_SCALE * tone[:, None] * np.eye(2)[side]
                y = self.play(x, "sl1200_mm", groove=(146 - 115) / 86, crosstalk=1)[FS // 4:, side]
                spec = np.fft.fft(y)
                spec[:500] = spec[1000:] = 0
                phase = np.unwrap(np.angle(np.fft.ifft(spec)))
                deviation = np.diff(phase)[FS // 16:3 * FS // 16] * FS / (2 * np.pi) - 3000
                fm = abs(np.exp(-2j * np.pi * 300 * t[:len(deviation)]) @ deviation) * 2 / len(deviation)
                self.assertWithin(100 * fm / 3000, want, 3, (speed, side))

    def test_kandid_reference_tone_and_vertical_cut(self):
        # HFN Sept 2013. Inferred single-wall 5 cm/s peak in text, 8.1° test pressing
        # (fitted jointly to the vertical trace and the single-wall/vertical ratio).
        angles = (-(24 - 20), -(24 - 8.1))
        def distortion(sides, *, sweep=False, disc=True):
            harmonics = self.harmonics("lp12_mc", 1000, 0.05 * (10**-0.4 if sweep else 1), sides,
                                       upto=4, crosstalk=1, equalised=sweep, angles=angles if disc else None)
            return np.mean(np.linalg.norm(harmonics, axis=1))
        vertical = distortion((1, -1), sweep=True)
        self.assertAlmostEqual(vertical, 1.40, delta=0.10)
        walls = [(1, 0), (0, 1)]
        for wall in walls:
            self.assertWithin(distortion(wall), 2.5, 3)
        ratio = np.mean([distortion(wall, sweep=True) for wall in walls]) / vertical
        self.assertTrue(0.37 <= ratio <= 0.53, ratio)
        self.assertLess(distortion((1, -1), sweep=True, disc=False), 0.55)

    def test_kandid_distorts_like_the_real_one(self):
        # Fig. 2 is H2-H4 AFTER playback EQ, inferred right channel (table 0.57-8.8%).
        # Inferred sample-specific lateral residual from the low-frequency plateau.
        # Unknown sweep radius: test the range from 127 mm to 90 mm, not a fitted radius per point.
        for hz, want in KANDID_LATERAL.items():
            observed = []
            for radius in (127, 90):
                harmonics = self.harmonics("lp12_mc", hz, 0.05 * 10**-0.4 * cut(hz), (1, 1), upto=4,
                                           crosstalk=1, groove=(146 - radius) / 86, equalised=True)
                observed.append(np.hypot(np.linalg.norm(harmonics[1]), 0.55))
            self.assertWithin(np.clip(want, min(observed), max(observed)), want, 3, hz)
        # The vertical trace includes the angle of the test record. It is an upper bound
        # for the smaller error on ordinary records, not a target for that error.
        for hz, want in KANDID_VERTICAL.items():
            h = self.harmonics("lp12_mc", hz, 0.05 * 10**-0.4 * cut(hz), (1, -1), upto=4, crosstalk=1, equalised=True)
            self.assertLessEqual(np.linalg.norm(h[1]), want + 0.1)
        # What the tip moves less vertically it also distorts less.
        for hz in (5000, 10000):
            whole, apart = (np.mean(self.harmonics("lp12_mc", hz, 0.0199 * cut(hz), (1, -1), crosstalk=c), axis=0)[0] for c in (0, 1))
            self.assertLess(apart, whole)
        # 300 Hz at 15 dB re 11.2 um lateral: 0.8 % left and 1.7 % right.
        v = 11.2e-6 * 10 ** 0.75 * 2 * np.pi * 300 / np.sqrt(2)
        for (second, _), want in zip(self.harmonics("lp12_mc", 300, v, (1, 1)), (0.8, 1.7)):
            self.assertWithin(second, want, 3, "300 Hz")

    def test_tracing_distortion_follows_its_law(self):
        """Second harmonic as frequency times radius of the tip times velocity over the square of the groove speed."""
        def tracing(model, hz, velocity, groove):
            return np.mean([h[0] for h in self.harmonics(model, hz, velocity, (1, 1), groove=groove)])
        self.assertAlmostEqual(tracing("garrard_spu", 3000, 0.02, 0) / tracing("garrard_spu", 3000, 0.01, 0), 2, delta=0.1)
        self.assertAlmostEqual(tracing("garrard_spu", 3000, 0.01, 1) / tracing("garrard_spu", 3000, 0.01, 0), (146 / 60) ** 2, delta=0.6)
        self.assertEqual(json.loads((self.tmp / "telemetry.json").read_text())["turntable_tip_radius_um"], 8)
        # SPU 124, 8/18 um. Inferred effective radius 8 * 11.9/18, allowing for compliance.
        speed = 2 * np.pi * 0.127 / 1.8
        self.assertWithin(tracing("garrard_spu", 3000, 0.02, AT_127_MM), 100 * np.pi * 3000 * 5.3e-6 * 0.02 / speed**2, 2)

    def test_the_tip_never_enters_the_groove_wall(self):
        """The centre of a round tip runs along the upper envelope of the circles around every point of the wall."""
        rng = np.random.default_rng(3)
        band = np.unique(np.geomspace(1, 160, 40).astype(int)) * 100
        music = {hz: 0.05 * min(1, (500 / hz) ** 0.8) * np.exp(2j * np.pi * rng.random()) for hz in band}
        # Up to the level that a groove of this radius can hold at all, and beyond it.
        cases = [(0, {1000: 1}), (0, {9000: 0.1, 13100: 0.1}), (0, music), (AT_127_MM, {3000: 0.5}), (0.45, {9000: 0.1, 13100: 0.1}),
                 (0.45, {7000: 0.06, 9000: 0.06}), (0.45, music), (1, {3000: 0.5}), (1, {9000: 0.03162, 13100: 0.03162}),
                 (1, {9000: 0.1, 13100: 0.1}), (1, music)]
        times, n = 16, FS // 100  # one period of 10 ms; the reference runs at 3.1 MHz
        hz = np.fft.rfftfreq(n * times, 1 / FS / times)
        s = 2j * np.pi * np.maximum(hz, 1)
        linear = {groove: self.response("garrard_spu", groove=groove) for groove in {c[0] for c in cases}}
        for groove, tones in cases:
            t = np.arange(FS // 2) / FS
            x = sum((abs(a) * np.sin(2 * np.pi * f * t + np.angle(a)) for f, a in tones.items()), np.zeros(len(t)))
            y = np.fft.rfft(self.play(np.column_stack([x, x]), "garrard_spu", groove=groove)[FS // 4:FS // 4 + n], axis=0) * 2 / n
            speed, radius = 2 * np.pi * (0.146 - 0.086 * groove) / 1.8, 5.3e-6
            wall = np.zeros(len(hz), complex)
            for f, a in tones.items():
                w = 1j * f / 28000  # what the cutter leaves out
                wall[f // 100] = -1j * a * FULL_SCALE * recorded(f) / s[f // 100] / (1 + np.sqrt(2) * w + w * w) / (1 + 1j * f / 23000)
            depth = np.fft.irfft(wall * n * times / 2, n * times)
            step = speed / FS / times
            top = np.zeros(len(depth))
            for d in range(int(radius / step) + 1):
                rise = np.sqrt(radius**2 - (d * step) ** 2) - radius
                top = np.maximum(top, np.maximum(np.roll(depth, d), np.roll(depth, -d)) + rise - depth)
            # In addition to the circular contact, a tilted arm reads both walls at the same shifted
            # point. Invert the projected time axis on the fine reference grid, independently of the engine.
            shift = np.sqrt(2) * np.tan(arm_error("garrard_spu", 146 - 86 * groove)) * depth / step
            grid = np.arange(len(depth))
            lateral = np.interp(grid, grid - shift, depth, period=len(depth)) - depth
            real = np.fft.rfft(top + lateral) * 2 / n / times * s / recorded(np.maximum(hz, 1)) / FULL_SCALE
            for f in range(100, 20001, 100):
                if f in tones:
                    continue
                got, want = abs(y[f // 100, 0]), abs(real[f // 100] * linear[groove](f, 0))
                what = f"{tones if len(tones) < 3 else 'music'} at {groove}: {f} Hz"
                if want > 1e-4:
                    self.assertWithin(got, want, 1, what)
                else:
                    self.assertLess(got, 1.2e-4, what)  # nothing folds back from the kinks where the tip jumps

    def test_quiet_music_stays_clean_and_loud_music_stays_stable(self):
        rng = np.random.default_rng(2)
        for model in ("lp12_mc", "sl1200_mm", "garrard_spu", "emt_927"):
            (second, third), = self.harmonics(model, 1000, 0.05 / 100, (1, 0))
            self.assertLess(max(second, third), 0.05)
            for rate in (44100, 96000):
                for groove in (0, 1):
                    y = self.play(np.sign(rng.standard_normal((rate // 4, 2))), model, groove=groove, crosstalk=1, rate=rate, more=("--headroom", -12))
                    self.assertLess(np.abs(y).max(), 1)
                    self.assertGreater(y.std(), 0.02)
        self.assertEqual(json.loads((self.tmp / "telemetry.json").read_text())["turntable_recoveries"], 0)

    # --- noise and speed

    def test_silent_groove_levels_and_wear(self):
        rate = 44100
        silence = np.zeros((rate * 9, 2))
        for model, (din, flat) in SILENT_GROOVE.items():
            ref = self.response(model, rate=rate, groove=0.35)
            reference = np.array([abs(ref(1000, c)) for c in (0, 1)]) / 6 / np.sqrt(2)
            bass, hiss = [], []
            for defects in (0.25, 0.35, 1):
                y = self.play(silence, model, defects=defects, groove=0.35, rate=rate, seed=3)[rate * 2:]
                f = np.fft.rfftfreq(len(y), 1 / rate)
                w = np.hanning(len(y))
                power = abs(np.fft.rfft(y * w[:, None], axis=0))**2 * 2 / (len(y) * (w @ w) * reference**2)
                audible = (f >= 20) & (f < 20000)
                def level(p):
                    return 10 * np.log10(p.sum(0))
                bass.append(level(power[(f >= 20) & (f < 100)]))
                hiss.append(level(power[(f >= 1000) & (f < 9000)]))
                if defects == 1:
                    continue
                # Inferred DIN B approximation used for both versions: 12 dB/octave either side of 315 Hz.
                x = np.maximum(f[:, None], 1) / 315
                weighted = level(power * np.minimum(x**4, x**-4))
                np.testing.assert_allclose(weighted, din, atol=2, err_msg=model)
                np.testing.assert_allclose(level(power[audible]), flat, atol=2, err_msg=model)
                if defects == 0.25:
                    a = level(power[audible] * a_weight(f[audible, None])**2)
                    # Teldec DMM third octaves summed with A weighting, referenced to 5 cm/s.
                    np.testing.assert_allclose(a, -65.36, atol=2, err_msg=model)
                    for hz, want in DISC_NOISE.items():
                        band = (f > hz / 2**(1/6)) & (f < hz * 2**(1/6))
                        # Compare ahead of the cartridge's own treble rise or rolloff.
                        loss = db([ref(hz, c) / ref(1000, c) for c in (0, 1)])
                        np.testing.assert_allclose(level(power[band]) - loss - db(2), want, atol=3, err_msg=f"{model} {hz}")
            self.assertLess(np.max(np.ptp(bass, axis=0)), 1)
            self.assertTrue(np.all(hiss[2] - hiss[0] > 15))

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_hiss_target_on_panel_and_in_telemetry(self):
        rules = (STATIC / "models_rules.js").read_text()
        samples = [0, 0.1, 0.25, 0.35, 0.55, 0.85, 1]
        code = re.search(r"^function turntablePvcDbJs.*?^}\n", rules, re.M | re.S)[0]
        code += f"console.log(JSON.stringify({samples}.map(turntablePvcDbJs)))"
        shown = json.loads(subprocess.run(["node", "-e", code], capture_output=True, check=True).stdout)
        for d, target in zip(samples, shown):
            self.play(np.zeros((1024, 2)), "lp12_mc", defects=d, rate=44100)
            told = json.loads((self.tmp / "telemetry.json").read_text())["turntable_surface_target_dbfs_a"]
            self.assertAlmostEqual(told, target)

    def test_headroom_across_processing_rates(self):
        pultec = ("--pultec", "60,3,3,8000,4,5,10000,2")
        for model, extra in (("garrard_spu", ()), ("lp12_mc", pultec), ("garrard_spu", ("--otl-hd820", "30,50")),
                             ("lp12_mc", (*pultec, "--neve-1073", "0.45,1", "--tube-300b", "0.35,1"))):
            levels = []
            for rate in (44100, 96000, 176400, 192000, 352800, 768000):
                x = 0.05 * np.sin(2 * np.pi * 1000 * np.arange(rate // 4) / rate)
                y = self.play(np.column_stack([x, x]), model, rate=rate, groove=0.45, crosstalk=1,
                              subsonic=1, more=("--headroom", -4.5, *extra))[rate // 8:]
                w = np.hanning(len(y))
                levels.append(db((w * np.exp(-2j * np.pi * 1000 * np.arange(len(y)) / rate)) @ y * 2 / w.sum() / 0.05))
                tel = json.loads((self.tmp / "telemetry.json").read_text())
                self.assertEqual(tel["turntable_peak_method"], "joint")
                if not extra:
                    self.assertAlmostEqual(tel["turntable_peak_db"], tel["coloration_peak_db"], places=6)
                    self.assertAlmostEqual(levels[-1][0], -4.5 - tel["coloration_peak_db"], delta=0.01)
            self.assertLess(np.max(np.ptp(levels, axis=0)), 0.05, (model, extra, levels))

    def test_rumble_and_warp_move_the_stylus_up_and_down(self):
        y = self.play(np.zeros((44100 * 8, 2)), "garrard_spu", defects=0.35, rate=44100)[44100 * 2:]
        hz = np.fft.rfftfreq(len(y), 1 / 44100)
        spectrum = np.fft.rfft(y * np.hanning(len(y))[:, None], axis=0)
        low, hiss = (hz > 5) & (hz < 40), (hz > 1000) & (hz < 5000)
        vertical, lateral = np.abs(spectrum[:, 0] - spectrum[:, 1]) ** 2, np.abs(spectrum.sum(1)) ** 2
        self.assertGreater(10 * np.log10(vertical[low].sum() / lateral[low].sum()), 15)
        self.assertAlmostEqual(10 * np.log10(vertical[hiss].sum() / lateral[hiss].sum()), 0, delta=1)  # the walls are apart

    def test_rumble_has_faded_out_where_the_side_ends(self):
        """Mean of the last millisecond against that of any other one."""
        ends, others = [], []
        for seed in range(1, 6):
            y = self.play(np.zeros((48000, 2)), "garrard_spu", subsonic=1, defects=1, rate=48000, seed=seed).reshape(-1, 48, 2).mean(1)
            ends.append(y[-1])
            others.append(y[200:-100])
        self.assertLess(np.std(ends), 0.4 * np.std(others))

    def test_every_record_is_bent_and_centred_in_its_own_way(self):
        t = np.arange(44100 * 3) / 44100
        tone = np.column_stack([0.2 * np.sin(2 * np.pi * 3150 * t)] * 2)
        first, again, other = (self.play(tone, "emt_927", wow=0.5, defects=0.3, rate=44100, seed=s) for s in (1, 1, 2))
        self.assertTrue(np.array_equal(first, again))
        self.assertGreater(np.abs(first - other).max(), 0.01)

    def test_speed_varies_as_measured(self):
        seconds, rate = 24, 44100
        t = np.arange(seconds * rate) / rate
        tone = np.column_stack([0.05 * np.sin(2 * np.pi * 3150 * t)] * 2)
        # Peak weighted flutter of the player alone at half strength [%], and lines [Hz: % peak]: Hi-Fi News on the LP12,
        # SL-1300G and Garrard 301, EMT on the 927. The report of the Garrard keeps the wow of its idler, 0.03 % at 2.2 Hz,
        # apart from 0.04 % of flutter. A record off its centre by 0.1 mm adds 0.1 mm / radius at 0.56 Hz.
        real = {
            "lp12_mc": (0.04, {12: 0.009, 100: 0.02}), "sl1200_mm": (0.02, {11: 0.008}),
            "garrard_spu": (0.04, {2.2: 0.03}), "emt_927": (0.05, {}),
        }
        for model, (flutter, lines) in real.items():
            for groove in (0, 1):
                y = self.play(tone, model, wow=0.5, groove=groove, rate=rate, seed=5)[:, 0]
                spectrum = np.fft.fft(y)
                hz = np.fft.fftfreq(len(y), 1 / rate)
                spectrum[(hz < 2600) | (hz > 3700)] = 0
                phase = np.unwrap(np.angle(np.fft.ifft(spectrum)))[::20]
                speed = 100 * (np.diff(phase) * rate / 20 / (2 * np.pi) / 3150 - 1)[rate // 20: -rate // 20]
                n = len(speed)
                w = np.hanning(n)
                f = np.fft.rfftfreq(n, 20 / rate)
                level = np.abs(np.fft.rfft(speed * w)) * 2 / w.sum()
                line = lambda q, span=0.1: level[(f > q - span) & (f < q + span)].max()
                off_centre = line(5 / 9)
                self.assertWithin(off_centre, 100 * 0.1 / (146 - 86 * groove), 1.5, f"{model} off centre")
                for q, want in lines.items():
                    self.assertWithin(line(q), want, 3, f"{model} {q} Hz")
                power = level**2 / 2 / 1.5 * wow_weight(f) ** 2
                wow = (f < 1.5) | (abs(f - 2.2) < 0.15) if 2.2 in lines else f < 1.5
                self.assertWithin(2 * np.sqrt(power[~wow].sum()), flutter, 20 * np.log10(1.25), f"{model} flutter")
                told = json.loads((self.tmp / "telemetry.json").read_text())["turntable_wow_target_wrms_pct"]
                self.assertWithin(np.sqrt(power.sum()), told, 1.6, f"{model} told")


if __name__ == "__main__":
    unittest.main()
