#!/usr/bin/env python3
"""Music with more than two channels for a player that takes them all, converted as LMS has it done. Needs numpy, FFmpeg and hyper-sinc.

    HYPER_SINC=/path/to/hyper-sinc SOX_DSD=/path/to/sox-dsd python3 -m unittest tests.test_discrete
"""

import base64
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:
    np = None

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "web"), str(REPO / "scripts")]

from dsp_app import constants as web_constants  # noqa: E402
from hifi_pipeline import config_routing, constants, discrete, effect_rules, surround  # noqa: E402
from hifi_pipeline.effect_resolver import resolve_active_effects  # noqa: E402
from tests.test_pipeline import DRIVER, DSD_PLUS, ENGINE, READY, SOX_DSD, write_dsf  # noqa: E402

CLIENT = "02:00:00:00:00:01"
UP = {"wta_upsampler": {"enabled": True, "mode": "pcm192", "taps": 262144}}
SIX, EIGHT = "FL FR FC LFE BL BR".split(), "FL FR FC LFE BL BR SL SR".split()
# What is heard in FC LFE BL BR and, with eight loudspeakers, SL SR. What comes from BC has half of its power on either side.
LAYOUTS = {
    "2.1": ("FL FR LFE", "- LFE - -"), "3.0": ("FL FR FC", "FC - - -"), "3.0(back)": ("FL FR BC", "- - BC BC"), "3.1": ("FL FR FC LFE", "FC LFE - -"),
    "4.0": ("FL FR FC BC", "FC - BC BC"), "4.1": ("FL FR FC LFE BC", "FC LFE BC BC"), "quad": ("FL FR BL BR", "- - BL BR"),
    "quad(side)": ("FL FR SL SR", "- - SL SR"), "5.0": ("FL FR FC BL BR", "FC - BL BR"), "5.0(side)": ("FL FR FC SL SR", "FC - SL SR"),
    "5.1": (" ".join(SIX), "FC LFE BL BR"), "5.1(side)": ("FL FR FC LFE SL SR", "FC LFE SL SR"),
    "6.0": ("FL FR FC BC SL SR", "FC - SL+BC SR+BC", "FC - BC BC SL SR"), "hexagonal": ("FL FR FC BL BR BC", "FC - BL+BC BR+BC", "FC - BC BC BL BR"),
    "6.1": ("FL FR FC LFE BC SL SR", "FC LFE SL+BC SR+BC", "FC LFE BC BC SL SR"), "6.1(back)": ("FL FR FC LFE BL BR BC", "FC LFE BL+BC BR+BC", "FC LFE BC BC BL BR"),
    "7.0": ("FL FR FC BL BR SL SR", "FC - BL+SL BR+SR", "FC - BL BR SL SR"), "7.1": (" ".join(EIGHT), "FC LFE BL+SL BR+SR", "FC LFE BL BR SL SR"),
    "octagonal": ("FL FR FC BL BR BC SL SR", "FC - BL+SL+BC BR+SR+BC", "FC - BL+BC BR+BC SL SR"),
}
HALF = 2**-0.5


@unittest.skipUnless(READY, "needs numpy, ffmpeg and a hyper-sinc binary")
class DiscreteTest(unittest.TestCase):
    RATE = 48000

    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)
        (self.box / "cache").mkdir()
        self.catalogue = json.loads(json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG))
        self.engine = ENGINE
        self.preset(**UP)
        self.player(8)

    def preset(self, headroom_db=-4.5, own={}, **effects):
        (self.box / "effects.json").write_text(json.dumps(self.catalogue))
        (self.box / "profiles.json").write_text(json.dumps({
            "version": web_constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": headroom_db, **own, "effects": effects}}}))

    def player(self, channels):
        told = {"channels": channels, "group_channels": channels} if channels else {}
        (self.box / "caps.json").write_text(json.dumps({CLIENT: {"max_rate": 768000, "group_max_rate": 768000, "sync_members": [CLIENT], **told}}))

    def with_file(self, effect, key, path):
        next(item for item in self.catalogue["effects"] if item["id"] == effect)["config"][key] = str(path)

    def room(self, filters):
        """The file of a room correction at the rate of the tracks, with a filter for each side."""
        path = self.box / "room.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f64le", "-ar", str(self.RATE), "-ac", "2", "-i", "-", "-c:a", "pcm_f64le", path], input=filters.tobytes(), check=True)
        self.with_file("room_fir", "wav", path)

    def noise(self, seconds, channels, seed=1):
        x = np.random.default_rng(seed).standard_normal((int(seconds * self.RATE), channels))
        return np.round(x * 2**20).clip(-2**23, 2**23 - 1).astype(np.int64) * 256

    def write(self, name, x, *options, rate=0, layout=""):
        path = self.box / f"{name} [专辑] $x$ 'q'.{'wav' if 'pcm_s24le' in options else 'flac'}"
        layout = layout or {3: "3.0", 4: "quad", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}.get(x.shape[1])
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s32le", "-ar", str(rate or self.RATE), "-ac", str(x.shape[1]),
                        *(["-channel_layout", layout] if layout else []), "-i", "-", *options, str(path)],
                       input=x.astype("<i4").tobytes(), check=True)
        return path

    def command(self, path, out, *options):
        env = {**os.environ, "HIFI_TELEMETRY_DIR": str(self.box), "HIFI_LUFS_MISS_QUEUE": str(self.box / "queue"),
               "HIFI_LUFS_DB": str(self.box / "lufs.sqlite"), "HIFI_PLAYER_CAPS": str(self.box / "caps.json")}
        return {"args": [sys.executable, "-c", DRIVER, REPO / "scripts", self.box, self.engine, DSD_PLUS, SOX_DSD, "--client", CLIENT, "--player", "squeezelite",
                         "--in-fmt", "dsf" if path.suffix == ".dsf" else "flc", "--out-fmt", out, "--max-rate", "768000", "--file", path, *options],
                "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "env": env}

    def convert(self, path, *options, out="flc"):
        done = subprocess.run(**self.command(path, out, *options), timeout=120)
        self.assertEqual((done.returncode, done.stderr.decode()), (0, ""))
        return done.stdout

    def heard(self, path, *options):
        """Samples of [time, channel] that the player gets."""
        flac = self.convert(path, *options)
        about = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=channels,channel_layout,bits_per_raw_sample", "-of", "json", "-"],
                                          input=flac, stdout=subprocess.PIPE, check=True).stdout)["streams"][0]
        self.assertEqual(about["channel_layout"], {2: "stereo", 6: "5.1", 8: "7.1"}[about["channels"]])
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "s32le", "-"], input=flac, stdout=subprocess.PIPE, check=True).stdout
        return np.frombuffer(raw, "<i4").reshape(-1, about["channels"])

    def in_stereo(self, x, *options, **more):
        """What a stereo track of these two channels sounds like."""
        out = self.convert(self.write("stereo", x, **more), *options, out="wav")
        body = np.frombuffer(out[out.index(b"data") + 8:], np.uint8).reshape(-1, 2, 3).astype(np.int32)
        return body[..., 0] << 8 | body[..., 1] << 16 | body[..., 2] << 24

    def running(self):
        """The programs that have something to do with this test."""
        return subprocess.run(["pgrep", "-f", str(self.box)], stdout=subprocess.PIPE, text=True).stdout.split()

    @staticmethod
    def token(path):
        return base64.urlsafe_b64encode(str(path).encode()).decode().rstrip("=")

    def route(self):
        return json.loads(max(self.box.glob("route_*.json"), key=lambda p: p.stat().st_mtime_ns).read_text())

    @staticmethod
    def sums(x, names, places):
        """What the loudspeakers play of a track, in whole numbers of 32 bits."""
        def one(place):
            return sum(x[:, names.index(name)] * (HALF if name == "BC" else 1) for name in place.split("+")) if place != "-" else 0 * x[:, 0]
        return np.stack([one(place) for place in places], 1)

    def test_every_channel_goes_to_its_loudspeaker(self):
        x = self.noise(0.25, 8) // 2048 * 256  # so quiet that the engine does nothing but add dither
        for player in (6, 8):
            self.player(player)
            for layout, (names, *places) in LAYOUTS.items():
                names, places = names.split(), ("FL FR " + places[-1 if player == 8 else 0]).split()
                # Without effects, a pair that plays nothing but channels of the file gets them as they are. The others get dither.
                self.preset(headroom_db=0.0)
                with self.subTest(layout, player=player):
                    song = self.write("song", x[:, :len(names)], *(("-c:a", "pcm_s24le") if len(names) % 2 else ()), layout=layout)
                    got, want = self.heard(song), self.sums(x, names, places)
                    self.assertEqual(got.shape, want.shape)
                    self.assertLess(np.abs(got - want).max(), 3 << 8)
                    alone = [k for k in range(0, len(places), 2) if not any("+" in place or place == "BC" for place in places[k:k + 2])]
                    for k in alone:
                        self.assertTrue(np.array_equal(got[:, k:k + 2], want[:, k:k + 2]), places[k])
                    route = self.route()
                    self.assertEqual([route[key] for key in ("surround", "source_channels", "channels", "state")], ["discrete", len(names), len(places), "finished"])

    def test_the_preset_says_how_many_and_how_loud_they_are(self):
        x = self.noise(0.25, 8) // 2048 * 256
        places = {2: None, 6: "FL FR FC LFE BL+SL BR+SR".split(), 8: EIGHT}
        for song in (self.write("song", x), self.write("song", x, "-c:a", "pcm_s24le")):  # a FLAC file goes out as it is when nothing is to be done
            for own, channels, (centre, surrounds, lfe) in (({"center_db": 6.0, "surround_db": -12.0}, 8, (10 ** 0.3, 10 ** -0.6, 1)), ({"lfe_db": -12.5}, 8, (1, 1, 0)),
                                                            ({"channels": "5.1", "surround_db": -6.0}, 6, (1, 10 ** -0.3, 1)),
                                                            ({"center_db": -12.5, "surround_db": -12.5, "lfe_db": -12.5}, 8, (0, 0, 0)), ({"channels": "stereo"}, 2, (1, 1, 1))):
                self.preset(headroom_db=0.0, own=own)
                with self.subTest(song.suffix, **own):
                    got = self.heard(song)
                    self.assertEqual(got.shape[1], channels)
                    if channels == 2:
                        continue
                    want = self.sums(x * np.array([1, 1, centre, lfe, *[surrounds] * 4]), EIGHT, places[channels])
                    self.assertLess(np.abs(got - want).max(), 3 << 8)
                    self.assertTrue(np.array_equal(got[:, :2], x[:, :2]))
                    self.assertEqual(got.any(axis=0).tolist(), want.any(axis=0).tolist())

    def test_all_channels_are_as_loud_as_their_mix(self):
        """Once the loudness is matched. Only the mix is measured, and it is played at a lower level than all channels by themselves."""
        from hifi_lufs import store
        conn = store.open_rw(str(self.box / "lufs.sqlite"))
        self.addCleanup(conn.close)
        x = self.noise(0.5, 6)
        song = self.write("song", x)
        of = song.stat()
        store.upsert_track_lufs(conn, str(song), of.st_size, of.st_mtime_ns, "pcm_v2_native_mix", -23.0, -20.0, str(self.box), dev=of.st_dev, ino=of.st_ino)
        self.preset(headroom_db=0.0, loudness_match={"enabled": True, "dsp_auto_gain": False, "track_mode": "track", "target_lufs": -20.0, "prevent_clipping": False})
        for channels, gain in ((6, 3 - 20 * np.log10(1 + 2 * HALF)), (2, 3)):
            self.player(channels)
            with self.subTest(channels=channels):
                got = self.heard(song)
                want = x if channels == 6 else x @ np.array([[1, 0], [0, 1], [HALF, HALF], [0.5, 0.5], [HALF, 0], [0, HALF]]) / (1 + 2 * HALF)
                self.assertAlmostEqual(20 * np.log10(np.std(got, axis=0) / np.std(want, axis=0)).mean(), gain, delta=0.01)
                self.assertEqual(self.route()["loudness_cache"], "hit")

    def test_each_pair_sounds_like_a_stereo_track(self):
        x = self.noise(0.5, 8)
        for player, layout, *part in ((8, "7.1"), (8, "5.1", "--start", "0.1", "--end", "0.3"), (8, "6.1"), (6, "7.1", "--start", "0.2"), (6, "5.1", "--start", "0.1", "--end", "0.4", "--cue-seek")):
            self.player(player)
            names, *places = LAYOUTS[layout]
            places = ("FL FR " + places[-1 if player == 8 else 0]).split()
            with self.subTest(layout, player=player, part=part):
                got = self.heard(self.write("song", x[:, :len(names.split())], layout=layout), *part)
                want = self.sums(x, names.split(), places)
                for k in range(0, len(places), 2):
                    alike = self.in_stereo(np.round(want[:, k:k + 2]).astype(np.int64), *part)
                    self.assertEqual(got.shape, (len(alike), len(places)))
                    if np.array_equal(want[:, k:k + 2], np.round(want[:, k:k + 2])) and "+" not in places[k]:
                        self.assertTrue(np.array_equal(got[:, k:k + 2], alike), places[k])
                    else:
                        self.assertLess(np.abs(got[:, k:k + 2].astype(float) - alike).max(), 1 << 10, places[k])

    def test_what_is_mixed_never_clips(self):
        t = np.arange(self.RATE) / self.RATE
        loud = np.round(0.98 * 2**23 * np.sin(2 * np.pi * 441 * t)).astype(np.int64)[:, None] * 256
        self.player(6)
        for name, effects in (("without effects", {"headroom_db": 0.0}), ("upsampled", {"headroom_db": -4.5, **UP}), ("converter", {"headroom_db": 0.0, "r2r_dac": {"enabled": True, "mode": "os"}})):
            self.preset(**effects)
            for layout in ("7.1", "6.1"):
                with self.subTest(name, layout=layout):
                    got = self.heard(self.write("loud", np.tile(loud, LAYOUTS[layout][0].count(" ") + 1), layout=layout)) / 2**31
                    middle = got[len(got) // 4:-len(got) // 4]
                    self.assertGreater(np.abs(middle[:, 4:]).max(), 0.9)
                    self.assertLess(np.abs(got[:, 4:]).max(), 10 ** (-0.49 / 20))
                    phase = 2 * np.pi * 441 * np.arange(len(middle)) / (len(got) / 1.0)
                    for channel in (4, 5):
                        sine = np.stack([np.sin(phase), np.cos(phase)], 1)
                        rest = middle[:, channel] - sine @ np.linalg.lstsq(sine, middle[:, channel], rcond=None)[0]
                        self.assertLess(20 * np.log10(rest.std() / middle[:, channel].std()), -50)  # clipped, it would be -10
                    self.assertEqual(json.loads((self.box / "telemetry_p.json").read_text())["r2r_overloads"], 0)

    def test_mixing_in_two_steps_is_mixing_at_once(self):
        x = self.noise(0.25, 8) // 2048 * 256
        self.player(6)
        self.preset(headroom_db=0.0)

        def mix(signal, layout):
            made = subprocess.run(["ffmpeg", "-v", "error", "-f", "s32le", "-ar", "48000", "-ac", str(signal.shape[1]), "-channel_layout", layout, "-i", "-",
                                   "-af", surround.mix(), "-f", "f64le", "-"], input=signal.astype("<i4").tobytes(), stdout=subprocess.PIPE, check=True).stdout
            return np.frombuffer(made, "<f8") * 2**31

        for layout in ("7.1", "6.1", "7.0", "octagonal"):
            with self.subTest(layout):
                track = x[:, :LAYOUTS[layout][0].count(" ") + 1]
                self.assertLess(np.abs(mix(self.heard(self.write("song", track, layout=layout)), "5.1") - mix(track, layout)).max(), 3 << 8)

    def test_loudspeakers_stay_together(self):
        x = np.tile(self.noise(0.5, 2), 4)
        late = np.zeros((3000, 2))
        late[700] = 0.5, 0.4
        self.room(late)
        for name, effects in (("tape and tubes", {"analog_tape": {"enabled": True}, "tube_300b": {"enabled": True}}), ("converter", {"r2r_dac": {"enabled": True}}),
                              ("room", {"room_fir": {"enabled": True}})):
            self.preset(**UP, **effects)
            with self.subTest(name):
                got = self.heard(self.write("same", x))
                self.assertTrue(got.any(axis=0).all())
                for k in (2, 4, 6):
                    if name == "room":  # which only the front is played more quietly by
                        quieter = got[:, k:k + 2] * (0.5, 0.4)
                        self.assertLess(np.abs(got[:, :2] - quieter).max(), 1 << 11)
                    else:
                        self.assertTrue(np.array_equal(got[:, k:k + 2], got[:, :2]))

    def test_corrections_of_the_front_are_for_the_front(self):
        x = self.noise(0.5, 6)
        rules = self.box / "peq.txt"
        for text, others in (("Channel: L\nFilter 1: ON PK Fc 1000 Hz Gain -6 dB Q 1\nChannel: ALL\nFilter 2: ON PK Fc 200 Hz Gain -3 dB Q 1\n", "Filter 2: ON PK Fc 200 Hz Gain -3 dB Q 1\n"),
                             ("Channel: L R\nFilter 1: ON PK Fc 1000 Hz Gain -6 dB Q 1\n", ""), ("Filter 1: ON PK Fc 1000 Hz Gain -6 dB Q 1\n", "Filter 1: ON PK Fc 1000 Hz Gain -6 dB Q 1\n")):
            for mode in ("minimum", "linear"):
                with self.subTest(text, mode=mode):
                    self.with_file("peq", "file", rules)
                    self.preset(**UP, peq={"enabled": True, "mode": mode})
                    rules.write_text(text)
                    got = self.heard(self.write("song", x))
                    self.assertTrue(np.array_equal(got[:, :2], self.in_stereo(x[:, :2])))
                    rules.write_text(others or "# nothing\n")
                    for k in (2, 4):
                        want = self.stereo_ignoring_warnings(x[:, k:k + 2])
                        self.assertTrue(np.array_equal(got[:, k:k + 2], want))

    def test_what_makes_the_front_quieter_makes_all_quieter(self):
        """A boost takes as much off the whole level, also where it is for the front alone, or where only the others have it."""
        x = np.tile(self.noise(1, 1) // 16, 6)
        t = np.arange(4096) - 2048
        bass = 10 ** (6 / 20) - 1  # so much more of what is below 300 Hz
        up = (t == 0) + bass * 600 / self.RATE * np.sinc(600 * t / self.RATE) * np.hanning(4096)
        down = 2 * (t == 0) - up  # roughly as much less
        rules = self.box / "peq.txt"
        self.with_file("peq", "file", rules)
        ten = [0, 0, *[6.0] * 2, *[0] * 6]  # Quartet: 80 and 160 Hz, for all
        cases = {
            "room": ({"room_fir": {"enabled": True}}, up, ""),
            "room cut, equaliser boost": ({"room_fir": {"enabled": True}, "quartet_eq": {"enabled": True, "gains": ten}}, down, ""),
            "rule for the front": ({"peq": {"enabled": True}}, None, "Channel: L R\nFilter 1: ON LS Fc 100 Hz Gain 6 dB Q 0.7\n"),
            "rule for all, undone in front": ({"peq": {"enabled": True}}, None, "Filter 1: ON LS Fc 100 Hz Gain 6 dB Q 0.7\nChannel: L R\nFilter 2: ON LS Fc 100 Hz Gain -6 dB Q 0.7\n"),
        }
        bins = np.fft.rfftfreq(192000, 1 / 192000)
        for name, (effects, taps, text) in cases.items():
            if taps is not None:
                self.room(np.stack([taps, taps], 1).astype(float))
            rules.write_text(text or "Filter 1: ON PK Fc 1000 Hz Gain 0.1 dB Q 1\n")
            for mode in ("minimum", "linear") if text else ("minimum",):
                for auto in (False, True):
                    gain = {"loudness_match": {"enabled": True, "dsp_auto_gain": True, "track_mode": "off"}} if auto else {}
                    self.preset(**UP, **{fid: {**of, **({"mode": mode} if fid == "peq" else {})} for fid, of in effects.items()}, **gain)
                    with self.subTest(name, mode=mode, auto=auto):
                        got = self.heard(self.write("same", x))[-192000:].astype(float)
                        loud = np.abs(np.fft.rfft(got * np.hanning(192000)[:, None], axis=0))
                        level = 20 * np.log10(np.sqrt((loud[(bins > 2000) & (bins < 10000)] ** 2).mean(0)))
                        self.assertLess(np.ptp(level), 0.1)
                        self.assertTrue(np.array_equal(got[:, 2:4], got[:, 4:6]))

    def stereo_ignoring_warnings(self, x):
        done = subprocess.run(**self.command(self.write("stereo", x), "wav"), check=True).stdout
        body = np.frombuffer(done[done.index(b"data") + 8:], np.uint8).reshape(-1, 2, 3).astype(np.int32)
        return body[..., 0] << 8 | body[..., 1] << 16 | body[..., 2] << 24

    def test_the_first_pair_speaks_for_all(self):
        self.engine = self.box / "engine"
        self.engine.write_text(f'#!/bin/sh\necho "$@" >> "{self.box}/asked"\nexec "{ENGINE}" "$@"\n')
        self.engine.chmod(0o755)
        self.convert(self.write("song", self.noise(0.25, 6)), "--stream-id", "a" * 32)
        route, = (json.loads(path.read_text()) for path in self.box.glob("route_*.json"))
        self.assertEqual([route[key] for key in ("kind", "state", "out_fmt", "surround", "source_channels", "channels", "out_rate", "out_bits")],
                         ["hyper", "finished", "flc", "discrete", 6, 6, 192000, 24])
        asked = (self.box / "asked").read_text().splitlines()
        self.assertEqual([len(asked), *(sum(option in line for line in asked) for option in ("--telemetry", "--stream-id", "--client-mac"))], [3, 1, 1, 1])
        told = [path.name for path in self.box.glob("telemetry_*.json")]
        self.assertEqual(sorted(told), [f"telemetry_client_{CLIENT.replace(':', '')}_{'a' * 32}.json", "telemetry_p.json"])

    def test_two_channels_stay_as_they_are(self):
        for channels in (1, 2):
            path = self.write(f"two {channels}", self.noise(0.25, channels))
            for out in ("wav", "flc") if channels == 1 else ("wav",):
                if out == "flc":
                    self.preset(headroom_db=0.0)  # which goes out as it is
                made = []
                for player in (None, 2, 6, 8):
                    self.player(player)
                    made.append(self.convert(path, out=out))
                self.preset(**UP)
                self.assertEqual(made[1:], made[:1] * 3)

    def test_who_gets_two(self):
        six = self.write("six", self.noise(0.25, 6))
        for player, effects in ((None, {}), (2, {}), (8, {"crossfeed": {"enabled": True}}), (8, {"sox_chain": {"enabled": True}})):
            self.catalogue = json.loads(json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG))
            if "sox_chain" in effects:
                self.with_file("sox_chain", "args", "bass 1")
            self.preset(**UP, **effects)
            self.player(player)
            with self.subTest(player=player, **effects):
                out = subprocess.run(**self.command(six, "wav"), check=True).stdout
                self.assertEqual(int.from_bytes(out[22:24], "little"), 2)
                self.assertNotIn("channels", self.route())
        self.preset(**UP)
        self.player(6)
        self.assertEqual(self.heard(six).shape[1], 6)

    def test_without_effects_the_music_goes_out_untouched(self):
        self.preset(headroom_db=0.0)
        x = self.noise(0.5, 8)
        six = self.write("six", x[:, :6])
        self.assertEqual(self.convert(six), six.read_bytes())
        five = self.write("five", x[:, :5])
        self.assertTrue(np.array_equal(self.heard(five), np.insert(x[:, :5], 3, 0, axis=1)))
        part = self.heard(six, "--start", "0.1", "--end", "0.3")
        self.assertTrue(np.array_equal(part, x[4800:14400, :6]))
        eight = self.write("eight", x, "-c:a", "pcm_s24le")
        self.assertTrue(np.array_equal(self.heard(eight), x))

    def test_album_cut_from_one_recording_stays_one(self):
        cut = 4 * self.RATE + 777
        late = np.zeros((9000, 2))
        late[300], late[4000:] = 0.5, 0.0005
        self.room(late)
        self.preset(**UP, room_fir={"enabled": True}, pultec_eqp1a={"enabled": True, "lf_boost": 3.0})
        one, two = "1" * 32, "2" * 32
        for player, before, after in ((8, 6, 6), (6, 8, 8), (6, 6, 8), (6, 8, 6)):  # the channels of the two tracks
            x = self.noise(7, max(before, after))
            x[:cut, before:] = x[cut:, after:] = 0
            self.player(player)
            with self.subTest(player=player, before=before, after=after):
                whole = self.heard(self.write("whole", x))
                self.assertEqual(whole.shape, ((len(x) + 8999) * 4, 6))
                a, b = self.write("a", x[:cut, :before]), self.write("b", x[cut:, :after])
                (self.box / f"join_{one}").touch()
                first = self.heard(a, "--stream-id", one, "--next-track", self.token(b), "--join-ticket", one)
                self.assertEqual([path.name for path in self.box.glob("join_*")], [f"join_{one}.done"])
                second = self.heard(b, "--stream-id", two, "--prev-track", self.token(a), "--prev-stream", one)
                (self.box / f"join_{one}.done").unlink(missing_ok=True)
                both = np.concatenate([first, second])
                self.assertEqual(len(first), (cut - self.RATE // 50) * 4)
                self.assertEqual(len(both), len(whole))
                for channel in range(6):
                    apart = np.abs(both[:, channel].astype(float) - whole[:, channel]).max() / whole[:, channel].std()
                    self.assertLess(20 * np.log10(apart + 1e-20), -75)  # a stereo track with these effects: -80

    def test_the_end_of_a_track_with_other_channels_is_heard(self):
        """It was given away to this track, which has come in its place."""
        x = self.noise(2, 6)
        for before, own in ((2, 6), (4, 6), (6, 4)):
            a, b = self.write(f"a{before}", x[:, :before]), self.write(f"b{own}", 0 * x[:, :own])
            one = str(before) * 32
            (self.box / f"join_{one}.done").write_bytes(np.array([-4.5]).tobytes())
            got = self.heard(b, "--prev-track", self.token(a), "--prev-stream", one)
            loud = np.abs(got[:3000]).max(axis=0) > 2**24
            self.assertEqual(list(loud), [True, True, before == 6, before == 6, before > 2, before > 2])
            self.assertEqual(len(got), (len(x) + self.RATE // 50) * 4)

    def test_the_player_begins_anew_for_another_number_of_channels(self):
        x = self.noise(4.1, 8)
        files = {n: self.write(f"n{n}", x[:, :n]) for n in (2, 5, 6, 8)}
        for player, own, other, joined in ((8, 2, 6, False), (8, 6, 2, False), (8, 6, 8, False), (6, 6, 8, True), (8, 6, 5, True), (8, 5, 6, True), (8, 8, 8, True), (8, 2, 2, True)):
            with self.subTest(player=player, own=own, other=other):
                self.player(player)
                ticket = self.box / f"join_{'3' * 32}"
                ticket.touch()
                options = "--next-track", self.token(files[other]), "--join-ticket", "3" * 32
                if own == 2:
                    out = self.convert(files[own], *options, out="wav")
                    got = (len(out) - out.index(b"data") - 8) // 6
                else:
                    got = len(self.heard(files[own], *options))
                self.assertEqual(got, (len(x) - self.RATE // 50 * joined) * 4)
                self.assertEqual(ticket.exists(), not joined)
                for path in self.box.glob("join_*"):
                    path.unlink()

    def test_a_limited_bit_rate_leaves_two_channels_of_every_track(self):
        """So that there is nothing to begin anew for."""
        x = self.noise(4.1, 6)
        files = {n: self.write(f"n{n}", x[:, :n]) for n in (2, 6)}
        ticket = self.box / f"join_{'6' * 32}"
        for own, other in ((2, 6), (6, 2), (6, 6)):
            with self.subTest(own=own, other=other):
                ticket.touch()
                self.convert(files[own], "--next-track", self.token(files[other]), "--join-ticket", "6" * 32, out="mp3")
                self.assertFalse(ticket.exists())
                Path(f"{ticket}.done").unlink()

    def test_a_track_without_effects_goes_on_when_the_one_before_is_gone(self):
        x = self.noise(0.5, 6)
        song = self.write("song", x)
        self.preset(headroom_db=0.0)
        for before in ("gone", "unreadable"):
            path = self.box / f"{before}.flac"
            if before == "unreadable":
                path.write_bytes(b"nothing")
            with self.subTest(before):
                self.assertTrue(np.array_equal(self.heard(song, "--prev-track", self.token(path), "--prev-stream", "7" * 32), x))

    def test_a_small_buffer_of_the_player_is_no_reason_for_a_hole(self):
        x = self.noise(4, 6)
        a, b = self.write("a", x), self.write("b", x)
        for seconds, joined in ((20, True), (2.5, False)):  # a stereo track needs one second
            ticket = self.box / f"join_{'4' * 32}"
            ticket.touch()
            self.heard(a, "--next-track", self.token(b), "--join-ticket", "4" * 32, "--player-buffer", str(int(seconds * 192000 * 6 * 4)))
            self.assertEqual(ticket.exists(), not joined)
            for path in self.box.glob("join_*"):
                path.unlink()

    def test_a_pair_that_breaks_off_ends_the_track(self):
        song = self.write("song", self.noise(60, 6))
        ticket = self.box / f"join_{'5' * 32}"
        engine = Path(self.engine).name
        for what, which, told in ((engine, 0, "BL and BR"), (engine, -1, "FL and FR"), ("ffmpeg", 0, "BL and BR"), ("ffmpeg", -1, "the output")):
            with self.subTest(what, which=which):
                ticket.touch()
                with subprocess.Popen(**self.command(song, "flc", "--stream-id", "5" * 32, "--next-track", self.token(song), "--join-ticket", "5" * 32)) as pipeline:
                    pipeline.stdout.read(65536)
                    started = subprocess.run(["pgrep", "-P", str(pipeline.pid), "-x", what], stdout=subprocess.PIPE, text=True, check=True).stdout.split()
                    started.sort(key=int)
                    # The pairs at the back are started first. The last FFmpeg puts the pairs together.
                    os.kill(int(started[which]), signal.SIGKILL)
                    begun = time.monotonic()
                    pipeline.stdout.read()
                    said = pipeline.stderr.read().decode()
                    self.assertNotEqual(pipeline.wait(20), 0)
                    self.assertLess(time.monotonic() - begun, 5)
                self.assertIn(f"{told} broke off: {what} ended with -9", said)
                self.assertEqual((self.running(), self.route()["state"]), ([], "error"))
                self.assertTrue(ticket.exists() or Path(f"{ticket}.off").exists())
                for path in self.box.glob("join_*"):
                    path.unlink()

    def test_a_player_that_leaves_ends_everything(self):
        song = self.write("song", self.noise(60, 8))
        for stop in ("close", "terminate"):
            with self.subTest(stop), subprocess.Popen(**self.command(song, "flc")) as pipeline:
                pipeline.stdout.read(65536)
                begun = time.monotonic()
                pipeline.stdout.close() if stop == "close" else pipeline.terminate()
                self.assertEqual(pipeline.wait(20), 0)
                self.assertLess(time.monotonic() - begun, 3)
                said = pipeline.stderr.read().decode()
                self.assertNotIn("broke off", said)
                self.assertNotIn("flac", said)  # FFmpeg tells of it in the decoders, as it does for a stereo track
                self.assertEqual((self.running(), self.route()["state"]), ([], "interrupted"))

    def test_a_player_that_leaves_before_it_begins_is_not_waited_for(self):
        """As when somebody skips through an album: the conversions would pile up."""
        song = self.write("song", self.noise(1, 6))
        self.engine = self.box / "slow"
        self.engine.write_text("#!/bin/sh\nexec sleep 60\n")
        self.engine.chmod(0o755)
        with subprocess.Popen(**self.command(song, "flc")) as pipeline:
            while len(subprocess.run(["pgrep", "-P", str(pipeline.pid), "-x", "sleep"], stdout=subprocess.PIPE).stdout.split()) < 3:
                time.sleep(0.05)
                self.assertIsNone(pipeline.poll())
            begun = time.monotonic()
            pipeline.stdout.close()
            self.assertEqual(pipeline.wait(20), 0)
            self.assertLess(time.monotonic() - begun, 3)
            self.assertNotIn("broke off", pipeline.stderr.read().decode())
        self.assertEqual((self.running(), self.route()["state"]), ([], "interrupted"))

    def six_of_dsd(self, name="song", seconds=0.5, channels=6, kind=7):
        """A DSF file with a tone of another frequency in each channel."""
        rate = 2822400
        n = int(seconds * rate) // 32768 * 32768
        t = np.arange(n) / rate
        tones = 0.2 * np.sin(2 * np.pi * (400 + 150 * np.arange(channels)) * t[:, None])
        bits = np.diff(np.floor(np.cumsum(tones + 0.5, 0)), axis=0, prepend=0).astype(np.uint8)
        path = self.box / f"{name}.dsf"
        write_dsf(path, bits[:, :2], rate)
        head = bytearray(path.read_bytes()[:92])
        body = np.stack([np.packbits(bits[:, c], bitorder="little").reshape(-1, 4096) for c in range(channels)], 1).tobytes()
        head[48:52], head[52:56] = kind.to_bytes(4, "little"), channels.to_bytes(4, "little")
        head[12:20], head[84:92] = (92 + len(body)).to_bytes(8, "little"), (12 + len(body)).to_bytes(8, "little")
        path.write_bytes(bytes(head) + body)
        return path

    def pitches(self, x, rate):
        """The loudest frequency of each channel, 0 for silence."""
        x = x[len(x) // 4:-len(x) // 4].astype(float)
        spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x))[:, None], axis=0))
        return [round(float(k * rate / len(x)) / 50) * 50 if x[:, c].any() else 0 for c, k in enumerate(spectrum.argmax(axis=0))]

    def test_dsd(self):
        knows = os.access(DSD_PLUS, os.X_OK) and "--channels" in subprocess.run([DSD_PLUS], capture_output=True, text=True).stderr
        for plus in (True, False):
            if not (knows if plus else os.access(SOX_DSD, os.X_OK)):
                continue
            self.preset(**UP, dsd_plus={"enabled": plus})
            for channels, kind, want in ((6, 7, [400, 550, 700, 850, 1000, 1150]), (5, 6, [400, 550, 700, 0, 850, 1000]), (4, 4, [400, 550, 0, 0, 700, 850]),
                                         (4, 5, [400, 550, 700, 850, 0, 0]), (3, 3, [400, 550, 700, 0, 0, 0])):
                with self.subTest(dsd_plus=plus, channels=channels, kind=kind):
                    path = self.six_of_dsd(channels=channels, kind=kind)
                    got = self.heard(path)
                    self.assertEqual((got.shape[1], self.pitches(got, 176400)), (6, want))
                    if channels == 6:
                        part = self.heard(path, "--start", "0.1", "--end", "0.4")
                        self.assertEqual((round(len(part) / 176400, 2), self.pitches(part, 176400)), (0.3, want))
                        self.preset(**UP, dsd_plus={"enabled": plus}, own={"center_db": -6.0, "surround_db": -12.0, "lfe_db": -12.5})
                        lower = self.heard(path)[9000:-9000].astype(float).std(axis=0) / got[9000:-9000].astype(float).std(axis=0)
                        np.testing.assert_allclose(lower, [1, 1, 10 ** -0.3, 0, 10 ** -0.6, 10 ** -0.6], atol=1e-3)
                        self.preset(**UP, dsd_plus={"enabled": plus})


class PlayerTest(unittest.TestCase):
    def test_channels_of_a_group(self):
        a, b, c = (f"02:00:00:00:00:0{i}" for i in (1, 2, 3))
        for caps, want in (
            ({}, 2), ({a: {}}, 2), ({a: {"channels": 8}}, 2), ({a: {"channels": 8, "group_channels": 8}}, 8), ({a: {"channels": 8, "group_channels": 2}}, 2),
            ({a: {"channels": "x", "group_channels": 8}}, 2), ({a: {"channels": 1, "group_channels": 1}}, 2),
            ({a: {"channels": 8, "group_channels": 8, "sync_members": [a, b]}, b: {"channels": 6, "group_channels": 8}, c: {"channels": 2}}, 6),
            ({a: {"channels": 8, "group_channels": 8, "sync_members": [a, b]}}, 2), ({a: {"channels": 8, "group_channels": 8}, b: {"channels": 2, "sync_members": [b, a]}}, 2),
            # One that is switched off names those that play without it.
            ({a: {"channels": 8, "group_channels": 8, "sync_members": [a]}, b: {"channels": 2, "group_channels": 2, "sync_members": [a]}}, 8),
        ):
            with self.subTest(caps), mock.patch.object(config_routing, "load_player_caps", lambda caps=caps: caps):
                self.assertEqual(config_routing.resolve_player_channels(a.upper()), want)
        self.assertEqual(config_routing.resolve_player_channels(""), 2)

    def test_effects_for_two_channels(self):
        def out(**effects):
            fx = resolve_active_effects(effects, constants.FALLBACK_EFFECTS, "", "", False, 44100, False)
            return discrete.channels_out(fx, tuple(SIX), 8)

        marked = {fid for fid, effect in effect_rules.EFFECTS.items() if effect.get("stereo")}
        self.assertEqual(marked, {"crossfeed", "brir", "speaker_xtc", "stereo_field", "turntable_vinyl", "shellac_78", "headphone_target", "otl_hd820", "sox_chain", "camilladsp"})
        for fid in effect_rules.EFFECTS.keys() - {"sox_chain", "camilladsp", "peq", "room_fir"}:
            with self.subTest(fid):
                self.assertEqual(out(**{fid: {"enabled": True}}), 0 if fid in marked else 6)
        self.assertEqual(out(brir={"enabled": True, "mix": 0.0}), 6)  # it does nothing then

    def test_which_players_take_which_channels(self):
        nothing = resolve_active_effects({}, constants.FALLBACK_EFFECTS, "", "", False, 44100, False)
        for names, player, want in (
            ("", 8, 0), ("FL FR", 8, 0), ("FL FR FC", 2, 0), ("FL FR FC", 5, 0), ("FL FR FC", 6, 6), ("FL FR FC", 8, 6), (" ".join(SIX), 7, 6), (" ".join(SIX), 8, 6),
            (" ".join(EIGHT), 6, 6), (" ".join(EIGHT), 8, 8), (" ".join(EIGHT), 32, 8), ("FL FR FC BC SL SR", 6, 6), ("FL FR FC BC SL SR", 8, 8),
            ("FL FR FC LFE BL BR FLC FRC", 8, 0), ("FC LFE BC", 8, 0),
        ):
            self.assertEqual(discrete.channels_out(nothing, tuple(names.split()), player), want, (names, player))


if __name__ == "__main__":
    unittest.main()
