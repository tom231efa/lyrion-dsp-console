#!/usr/bin/env python3
"""Music with more than two channels, from the file to what the player gets. Needs numpy, FFmpeg and the binaries (see test_pipeline).

    HYPER_SINC=/path/to/hyper-sinc DSD_PLUS=/path/to/dsd-plus python3 -m unittest tests.test_surround
"""

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "web"), str(REPO / "scripts")]

from hifi_lufs import measure, scanner, store  # noqa: E402
from hifi_pipeline import constants, room_file, settings, surround  # noqa: E402
from hifi_pipeline.gapless import _edge_cmd  # noqa: E402
from tests import test_join_plan, test_pipeline  # noqa: E402
from tests.test_dsd_decoder import dsdiff, dsf  # noqa: E402
from tests.test_engine import DSD_PLUS, ENGINE, np, one_bit  # noqa: E402

Q = 2 ** -0.5
QUIETER = 1 / (1 + 2 * Q)  # all of it, if there are more than two channels
# How much of a channel goes to the left and to the right before that.
SHARES = {"FL": (1, 0), "FR": (0, 1), "FC": (Q, Q), "LFE": (0.5, 0.5), "BL": (Q, 0), "BR": (0, Q), "SL": (Q, 0), "SR": (0, Q), "BC": (0.5, 0.5)}
LAYOUTS = {
    "3.0": "FL FR FC", "3.1": "FL FR FC LFE", "4.0": "FL FR FC BC", "quad": "FL FR BL BR", "quad(side)": "FL FR SL SR", "5.0": "FL FR FC BL BR",
    "5.0(side)": "FL FR FC SL SR", "5.1": "FL FR FC LFE BL BR", "5.1(side)": "FL FR FC LFE SL SR", "6.1": "FL FR FC LFE BC SL SR",
    "7.0": "FL FR FC BL BR SL SR", "7.1": "FL FR FC LFE BL BR SL SR",
}
BEHIND = {"3.0(back)": "FL FR BC", "6.0": "FL FR FC BC SL SR", "hexagonal": "FL FR FC BL BR BC", "octagonal": "FL FR FC BL BR BC SL SR"}
FREQS = np.array([500, 700, 1100, 300, 1300, 1700, 1900, 2300]) if np else None
DSDIFF_NAMES = {"FL": b"MLFT", "FR": b"MRGT", "FC": b"C   ", "LFE": b"LFE ", "BL": b"LS  ", "BR": b"RS  "}


def knows(program, option):
    """Whether it is new enough."""
    try:
        said = subprocess.run([program, "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except OSError:
        return False
    return option in (said.stdout + said.stderr).decode(errors="replace")


DSD_MIX, ROOM = Path(DSD_PLUS).exists() and b"--channels" in Path(DSD_PLUS).read_bytes(), knows(ENGINE, "--in-layout")


def tones(channels, rate, seconds=0.5, level=0.05):
    return level * np.sin(2 * np.pi * np.arange(round(rate * seconds))[:, None] / rate * FREQS[:channels])


# What a preset can say about such music, and how much is left then of each channel but the front ones.
OWN = {"center_db": -4.0, "surround_db": 3.0, "lfe_db": -12.5}
LEFT = {"FC": 10 ** -0.2, "LFE": 0.0, **dict.fromkeys(("BL", "BR", "SL", "SR", "BC"), 10 ** 0.15)}


def mixed(sound, names, levels={}):
    return sound @ np.array([np.multiply(SHARES[name], levels.get(name, 1)) for name in names]) * (QUIETER if len(names) > 2 else 1)


class WayTest(unittest.TestCase):
    """Whether several channels are mixed or played by loudspeakers in a room."""

    def way(self, layout, count, fmt="wav", own_room="", before=None, rate=48000, on=("brir",), only_mix=False):
        fx = mock.Mock(on=dict.fromkeys(on, {}), own_room=own_room, pre_stages_spec=before)
        with mock.patch.object(surround, "probe_layout", lambda path: layout):
            return surround.way_of(fx, "/x." + fmt, fmt, count, rate, only_mix)

    def test_the_room_has_a_loudspeaker_for_each_channel(self):
        for layout, count, want in (
            ("5.1", 6, "FL FR FC LFE BL BR"), ("5.1(side)", 6, "FL FR FC LFE BL BR"), ("7.1", 8, "FL FR FC LFE BL BR SL SR"), ("6.1", 7, "FL FR FC LFE BC BL BR"),
            ("", 4, "FL FR FC BC"), ("", 6, "FL FR FC LFE BL BR"), ("quad(side)", 4, "FL FR BL BR"),
        ):
            with self.subTest(layout, count=count):
                self.assertEqual(self.way(layout, count), ("room", tuple(want.split())))

    def test_else_they_are_mixed(self):
        self.assertEqual(self.way("stereo", 2), ("", ()))
        for what in ({"on": ()}, {"before": ["sox"]}, {"rate": 32000}, {"layout": "5.1.2", "count": 8}, {"layout": "", "count": 12}, {"only_mix": True}):
            with self.subTest(what):
                self.assertEqual(self.way(**{"layout": "5.1", "count": 6, **what}), ("mix", ()))

    def test_dsd_has_up_to_six_channels(self):
        names = [b"MLFT", b"MRGT", b"LFE ", b"C   ", b"LS  ", b"RS  "]
        four = bytearray(dsf(2822400, [bytes(64)] * 4))
        with tempfile.TemporaryDirectory() as box:
            for data, count, want in (
                (dsdiff(2822400, [bytes(64)] * 6, names), 6, "FL FR FC LFE BL BR"), (dsdiff(2822400, [bytes(64)] * 4, names[:3] + [b"C000"]), 4, "FL FR BL BR"),
                (dsf(2822400, [bytes(64)] * 3), 3, "FL FR FC"), (bytes(four[:48]) + b"\5" + bytes(four[49:]), 4, "FL FR FC LFE"), (bytes(four), 4, "FL FR BL BR"),
                (dsdiff(2822400, [bytes(64)] * 7, names + [b"C000"]), 7, ""),
            ):
                fmt = "dsf" if data[:4] == b"DSD " else "dff"
                path = Path(box, "x")
                path.write_bytes(data)
                with self.subTest(want, fmt=fmt):
                    self.assertEqual(" ".join(surround.layout_of(str(path), fmt, count)), want)

    def test_a_room_of_ones_own_needs_surrounds(self):
        """The engine is asked about the very loudspeakers, as one may be missing in the file. It is not asked about files for two."""
        later = mock.patch.object(room_file.time, "time", lambda: 1e10)  # for the answers to be kept
        with tempfile.TemporaryDirectory() as box, mock.patch.object(room_file.subprocess, "run") as run, later:
            for count, code, want in ((2, 0, "mix"), (4, 0, "mix"), (7, 0, "room"), (14, 0, "room"), (14, 2, "mix")):
                path = Path(box, f"{count} {code}.wav")
                path.write_bytes(b"RIFF" + bytes(4) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 3, count, 48000, 0, 0, 32) + bytes(64))
                run.return_value = mock.Mock(returncode=0, stderr=b"")
                self.assertEqual(room_file.why_no_room(box, path.name), "")  # with two channels it plays
                run.reset_mock()
                run.return_value = mock.Mock(returncode=code, stderr=b"")
                with self.subTest(count=count, code=code):
                    self.assertEqual(self.way("5.1", 6, own_room=str(path))[0], want)
                    self.assertEqual([call.args[0][-2:] for call in run.call_args_list], [["--in-layout", "FL,FR,FC,LFE,BL,BR"]] if count > 4 else [])


@unittest.skipUnless(test_pipeline.READY, "needs numpy, FFmpeg and a hyper-sinc binary")
class SurroundTest(unittest.TestCase):
    setUp, command, convert, token, assertClose = (vars(test_pipeline.PipelineJoinTest)[name] for name in ("setUp", "command", "convert", "token", "assertClose"))

    def profile(self, headroom_db=0.0, own={}, **effects):
        preset = {"name": "p", "headroom_db": headroom_db, "headroom_auto": False, **own, "effects": {name: {"enabled": True, **given} for name, given in effects.items()}}
        version = test_pipeline.web_constants.CURRENT_PROFILE_VERSION
        (self.box / "profiles.json").write_text(json.dumps({"version": version, "default_preset": "p", "presets": {"p": preset}}))

    def write(self, name, sound, rate, layout="", *options):
        path = self.box / f"{name} [专辑]"
        path = path.with_name(path.name + Path(name).suffix)
        path.unlink(missing_ok=True)
        flac = ["-sample_fmt", "s32"] if path.suffix == ".flac" else []
        subprocess.run(["ffmpeg", "-v", "error", "-f", "f64le", "-ar", str(rate), "-ac", str(sound.shape[1]), *(["-ch_layout", layout] if layout else []),
                        "-i", "-", *flac, *options, path], input=sound.tobytes(), check=True)
        return path

    @staticmethod
    def bits(sound):
        """DSD of the same level at 64 times the rate"""
        at = np.arange(len(sound) * 64) / 64
        return one_bit(np.stack([np.interp(at, np.arange(len(sound)), one) for one in sound.T], 1) / 2)

    def write_dsd(self, name, bits, names):
        is_dsf = name.endswith(".dsf")
        channels = [np.packbits(one, bitorder="little" if is_dsf else "big").tobytes() for one in bits.T]
        data = bytearray(dsf(2822400, channels) if is_dsf else dsdiff(2822400, channels, [DSDIFF_NAMES[n] for n in names]))
        if is_dsf and len(names) == 6:
            data[48] = 7  # the channel type, which FFmpeg compares with their number
        path = self.box / name
        path.write_bytes(data)
        return path

    def assertHeard(self, got, names, rate, level=0.05, tolerance=2e-5, levels={}):
        """Every tone on both sides, as much of it as its channel contributes."""
        part = got[round(rate * 0.1):round(rate * 0.4)]
        waves = np.exp(-2j * np.pi * np.arange(len(part))[:, None] / rate * FREQS[:len(names)])
        heard = 2 * np.abs(part.T @ waves) / len(part) / level
        np.testing.assert_allclose(heard, mixed(np.eye(len(names)), names, levels).T, atol=tolerance / level, err_msg=str(names))

    def test_each_channel_is_heard_on_its_side(self):
        self.profile()
        for rate, (layout, names) in zip((44100, 48000, 96000) * 4, LAYOUTS.items()):
            names = names.split()
            with self.subTest(layout):
                path = self.write("song.flac", tones(len(names), rate), rate, layout)
                got = self.convert(path)
                self.assertEqual(len(got), rate // 2)
                self.assertHeard(got, names, rate)

    def test_other_files_and_what_they_do_not_tell(self):
        """FFmpeg makes a guess at files that do not name their channels."""
        self.profile()
        for name, layout, told, options in (
            ("a.wav", "5.1", True, ("-c:a", "pcm_s24le")), ("b.wav", "7.1", True, ("-c:a", "pcm_f32le")), ("c.m4a", "5.1", True, ("-c:a", "alac", "-sample_fmt", "s32p")),
            ("d.wv", "5.1(side)", True, ()), ("e.aiff", "5.1", True, ("-c:a", "pcm_s24be")), ("f.wav", "4.0", False, ("-c:a", "pcm_s16le")), ("g.wav", "5.1", False, ("-c:a", "pcm_s16le")),
        ):
            with self.subTest(name, layout=layout):
                names = LAYOUTS[layout].split()
                path = self.write(name, tones(len(names), 48000), 48000, layout, *options)
                if not told:  # as old programs write it, with the short kind of header
                    sound = path.read_bytes()
                    sound = sound[sound.index(b"data") + 8:]
                    fmt = struct.pack("<HHIIHH", 1, len(names), 48000, 96000 * len(names), 2 * len(names), 16)
                    path.write_bytes(b"RIFF" + struct.pack("<I", 36 + len(sound)) + b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(sound)) + sound)
                self.assertEqual(bool(surround.probe_layout(str(path))), told)
                self.assertHeard(self.convert(path, "--in-fmt", name.split(".")[1].replace("m4a", "alc").replace("aiff", "aif"), "--in-channels", str(len(names))), names, 48000)

    def test_programs_before_the_engine_get_the_mix(self):
        """In whole numbers, which is all that they take."""
        names = LAYOUTS["5.1"].split()
        (self.box / "twice.py").write_text("import sys\nfor block in iter(lambda: sys.stdin.buffer.read(65536), b''):\n    sys.stdout.buffer.write(block)\n")
        (self.box / "effects.json").write_text(json.dumps({"effects": [
            {"id": "sox_chain", "engine": "sox", "config": {"args": "vol 0.5"}}, {"id": "mine", "engine": "cmd", "config": {"command": [sys.executable, str(self.box / "twice.py")]}}]}))
        songs = [(self.write("song.flac", tones(6, 48000), 48000, "5.1"), {}, 48000, 1)]
        if DSD_MIX:
            path = self.write_dsd("song.dsf", self.bits(tones(6, 44100)), names)
            songs += [(path, {"dsd_plus": {}}, 176400, 2), (path, {}, 176400, 2 * 10 ** -0.3)]
        for path, effects, rate, level in songs:
            for chain, part in (({"sox_chain": {}}, 0.5), ({"mine": {}}, 1), ({"sox_chain": {}, "mine": {}}, 0.5)):
                self.profile(**chain, **effects)
                with self.subTest(path.suffix, effects=effects, chain=list(chain)):
                    got = self.convert(path, "--in-fmt", path.suffix[1:].replace("flac", "flc"), "--in-channels", "6", "--max-rate", "192000")
                    self.assertHeard(got / (level * part), names, rate, tolerance=2e-4)

    @unittest.skipUnless(DSD_MIX, "needs a dsd-plus binary that takes --channels")
    def test_each_channel_of_a_dsd_file_is_heard_on_its_side(self):
        """Only 1.6 dB quieter than with two channels, and also by way of FFmpeg if there is no dsd-plus."""
        names = LAYOUTS["5.1"].split()
        bits = self.bits(tones(6, 44100))
        for effects, own, levels in (({"dsd_plus": {}}, {}, {}), ({}, {}, {}), ({"dsd_plus": {}}, OWN, LEFT), ({}, OWN, LEFT)):
            self.profile(own=own, **effects)
            for name, decoder, most in (("a.dsf", DSD_PLUS, 768000), ("b.dff", DSD_PLUS, 768000), ("a.dsf", DSD_PLUS, 96000), ("a.dsf", "/none", 768000)):
                with self.subTest(name, effects=effects, own=own, decoder=decoder, most=most), mock.patch.object(test_pipeline, "DSD_PLUS", decoder):
                    path = self.write_dsd(name, bits, names)
                    got = self.convert(path, "--in-fmt", name[-3:], "--in-channels", "6", "--max-rate", str(most))
                    rate = 176400 if most > 96000 else 88200
                    self.assertEqual(len(got), rate // 2)
                    level = 2 if effects and decoder == DSD_PLUS and rate == 176400 else 2 * 10 ** -0.3  # DSD+ is off below
                    self.assertHeard(got / level, names, rate, tolerance=5e-4, levels=levels)

    def test_the_preset_says_how_loud_they_are(self):
        """The same as if each channel had been recorded at that level, in the mix and in a room, where "stereo" is the mix in front
        of the listener."""
        room = {"brir": {"room": "studio_nearfield"}}
        for layout in ("5.1", "6.1", "7.1"):
            names = LAYOUTS[layout].split()
            sound = self.noise(len(names), 20000)
            path = self.write("song.wav", sound, 48000, layout, "-c:a", "pcm_f64le")
            lowered = self.write("lowered.wav", sound * [LEFT.get(name, 1) for name in names], 48000, layout, "-c:a", "pcm_f64le")
            mix = self.write("mix.wav", mixed(sound, names, LEFT), 48000, "stereo", "-c:a", "pcm_f64le")
            for effects, own, same in (({}, {}, lowered), ({}, {"channels": "stereo"}, mix), ({}, {"channels": "5.1"}, lowered), (room, {"channels": "stereo"}, mix), *([(room, {}, lowered)] if ROOM else [])):
                with self.subTest(layout, effects=effects, own=own):
                    self.profile(-6, own={**OWN, **own}, **effects)
                    got = self.convert(path, "--in-fmt", "wav")
                    self.profile(-6, **effects)
                    self.assertClose(got, self.convert(same, "--in-fmt", "wav"), -88)  # 24 bits

    def test_these_settings_are_no_part_of_the_sound_of_other_music(self):
        """So a change of them leaves the next track joined to this one."""
        with test_join_plan.JoinPlanTest.installed() as box:
            def sound(count, own={}):
                profile = {**test_join_plan.JoinPlanTest.profile(), **own}
                (box / "profiles.json").write_text(json.dumps({"version": 15, "default_preset": "p", "presets": {"p": profile}}))
                now = settings.Settings.read(settings.Order("aa:bb", "", "", "flc", 16, 0))
                return settings.sound_of(now, str(box / "track.flac"), (44100, "flc", False, False, count))

            for key, value in OWN.items():
                self.assertEqual([sound(n, {key: value}) == sound(n) for n in (1, 2, 6)], [True, True, False])
            self.assertEqual(sound(2, {"channels": "stereo"}), sound(2))

    def test_a_loud_sum_is_held_back_and_not_clipped(self):
        """All channels together are 6 dB above full scale here."""
        loudest = dict.fromkeys(("center_db", "surround_db", "lfe_db"), 6.0)
        self.profile(own=loudest)
        t = np.arange(48000) / 48000
        sound = np.repeat(0.999 * np.sin(2 * np.pi * 100 * t)[:, None], 6, 1)
        got = self.convert(self.write("loud.flac", sound, 48000, "5.1"))[24000:43200]
        self.assertLess(np.abs(got).max(), 1)
        tone = np.exp(-2j * np.pi * 100 * t[:len(got)])
        fundamental, third = (2 * abs(np.mean(got[:, 0] * tone ** n)) for n in (1, 3))
        self.assertGreater(fundamental, 0.8)
        self.assertLess(third / fundamental, 0.01)  # clipping makes 0.22 of it
        quiet = self.convert(self.write("quiet.flac", sound / 100, 48000, "5.1"))
        names = LAYOUTS["5.1"].split()
        np.testing.assert_allclose(quiet, mixed(sound / 100, names, dict.fromkeys(names[2:], 10 ** 0.3)), atol=1e-6)  # which goes through untouched

    def test_the_converter_has_room_for_the_sum(self):
        """Otherwise it would overload and clip like a real one."""
        self.profile(r2r_dac={"mode": "os"})
        x = 0.9 * np.sin(np.arange(24000) * 0.05)[:, None]
        for layout in ("3.0", "quad", "5.1", "6.1", "7.1"):
            with self.subTest(layout):
                self.convert(self.write("loud.flac", np.repeat(x, len(LAYOUTS[layout].split()), 1), 48000, layout))
                told = json.loads((self.box / "telemetry_p.json").read_text())
                self.assertEqual((told["r2r_model"], told["r2r_overloads"]), ("tda1541a", 0))
        # Nor does it when the preset leaves out a channel that the file does not have.
        self.profile(own={"center_db": -12.5, "surround_db": 6.0, "lfe_db": -12.5}, r2r_dac={"mode": "nos"})
        for layout, names in BEHIND.items():
            with self.subTest(layout):
                self.convert(self.write("loud.wav", np.repeat(x, len(names.split()), 1), 48000, layout))
                self.assertEqual(json.loads((self.box / "telemetry_p.json").read_text())["r2r_overloads"], 0)
        for layout, names in {**LAYOUTS, **BEHIND}.items():
            names = names.split()
            for centre, sides, lfe in (surround.STANDARD, (2.0, 0.5, 0.0), (0.0, 2.0, 1.0)):
                most = mixed(np.ones((1, len(names))), names, {**dict.fromkeys(names[2:], sides), "FC": centre, "LFE": lfe}).max()
                self.assertAlmostEqual(surround.peak_of("mix", tuple(names), (centre, sides, lfe)), most, msg=(layout, centre, sides, lfe))
                self.assertGreaterEqual(surround.peak_of("mix", (), (centre, sides, lfe)), most)

    def test_a_rate_that_flac_cannot_hold_becomes_a_usual_one(self):
        self.profile()
        for rate in (88112, 95904):
            made = subprocess.run(**self.command(self.write("song.wav", tones(6, rate), rate, "5.1"), "flc"), check=True).stdout
            self.assertEqual(int.from_bytes(made[18:21], "big") >> 4, 96000)
            self.assertHeard(np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "f64le", "-"], input=made, stdout=subprocess.PIPE, check=True).stdout).reshape(-1, 2), LAYOUTS["5.1"].split(), 96000)

    def test_two_and_one_channels_stay_as_they_are(self):
        self.profile()
        for channels in (1, 2):
            path = self.write("song.flac", tones(channels, 48000), 48000)
            self.assertEqual(subprocess.run(**self.command(path, "flc"), check=True).stdout, path.read_bytes())

    def joined(self, first, second, *options):
        """Both tracks one after the other, as LMS has them converted."""
        return np.vstack([self.convert(first, *options, "--next-track", self.token(second)), self.convert(second, *options, "--prev-track", self.token(first))])

    UPSAMPLED = {"wta_upsampler": {"mode": "pcm192", "taps": 65536}}

    def noise(self, channels, frames=66150):
        return np.random.default_rng(channels).standard_normal((frames, channels)) * 0.03

    def test_one_recording_in_several_tracks_stays_one(self):
        sound, cut = self.noise(6), 33297
        whole, first, second = (self.write(f"{name}.flac", part, 44100, "5.1(side)") for name, part in (("whole", sound), ("first", sound[:cut]), ("second", sound[cut:])))
        at = f"{cut / 44100:.6f}"
        for room in (False, True)[:1 + ROOM]:
            self.profile(-4.5, **self.UPSAMPLED, **({"brir": {"room": "studio_nearfield"}} if room else {}))
            want = self.convert(whole)
            with self.subTest("files", room=room):
                self.assertClose(self.joined(first, second), want, -50)
            with self.subTest("CUE sheet", room=room):
                got = [self.convert(whole, "--start=0", f"--end={at}", "--next-track", f"{self.token(whole)}:{at}-1.5"),
                       self.convert(whole, f"--start={at}", "--end=1.5", "--prev-track", f"{self.token(whole)}:0-{at}")]
                self.assertClose(np.vstack(got), want, -50)
            with self.subTest("seek", room=room):
                seek = self.convert(whole, "--start", "0.5")
                self.assertClose(seek[40000:], want[-len(seek) + 40000:], -50)

    def test_tracks_with_other_channels_follow_each_other_without_a_gap(self):
        """The same as if the mix of each had been the track."""
        self.profile(-4.5, own=OWN, **self.UPSAMPLED)
        tracks = []
        for channels, layout in ((2, "stereo"), (6, "5.1"), (8, "7.1"), (1, "mono"), (3, "3.0")):
            sound = self.noise(channels, 30000 + channels)
            names = {1: ["FC"], 2: ["FL", "FR"]}.get(channels) or LAYOUTS[layout].split()
            tracks.append((self.write(f"{channels}.flac", sound, 44100, layout), mixed(sound, names, LEFT if channels > 1 else {})))
        for (a, mix_a), (b, mix_b) in ((tracks[0], tracks[1]), (tracks[1], tracks[0]), (tracks[1], tracks[2]), (tracks[2], tracks[3]), (tracks[3], tracks[4])):
            with self.subTest(f"{a.name} {b.name}"):
                whole = self.write("whole.wav", np.vstack([mix_a, mix_b]), 44100, "stereo", "-c:a", "pcm_f32le")
                self.assertClose(self.joined(a, b), self.convert(whole, "--in-fmt", "wav"), -50)

    @unittest.skipUnless(ROOM, "needs an engine that takes --in-layout")
    def test_loudspeakers_ring_on_in_a_track_with_others(self):
        """Nothing is lost where the loudspeakers of one track give way to those of the next: the sum is that of both played alone."""
        self.profile(-4.5, **self.UPSAMPLED, brir={"room": "studio_nearfield"})
        frames = 30000
        fade = np.clip(np.minimum(np.arange(frames), np.arange(frames)[::-1]) / 400 - 0.5, 0, 1)[:, None]
        tracks = {n: self.write(f"{n}.flac", self.noise(n, frames) * fade, 44100, layout) for n, layout in ((2, "stereo"), (6, "5.1"), (8, "7.1"), (1, "mono"))}
        tracks["mixed"] = self.write("other.wav", self.noise(6, frames) * fade, 44100, "6.0(front)", "-c:a", "pcm_f32le")
        alone = {n: self.convert(path) for n, path in tracks.items()}
        for a, b in ((2, 6), (6, 2), (6, 8), (8, 1), (6, "mixed")):
            with self.subTest(channels=(a, b)):
                got, at = self.joined(tracks[a], tracks[b]), frames * 4
                want = np.zeros((at + len(alone[b]), 2))
                want[:len(alone[a])] += alone[a]
                want[at:] += alone[b]
                self.assertGreater(np.abs(alone[a][at:]).max(), 1e-3)
                self.assertClose(got, want, -40)  # a little of a stereo track comes before its first sample, which only the one before it can play

    def test_a_stereo_track_without_effects_stays_as_it_is_beside_one_with_more_channels(self):
        self.profile()
        stereo, more = self.write("stereo.flac", self.noise(2), 44100), self.write("more.flac", self.noise(6), 44100, "5.1")
        for first, second, ticket in ((stereo, more, "3" * 32), (more, stereo, "4" * 32)):
            (self.box / f"join_{ticket}").touch()
            got = subprocess.run(**self.command(first, "flc", "--next-track", self.token(second), "--join-ticket", ticket), check=True).stdout
            self.assertEqual(got == first.read_bytes(), first is stereo)
            self.assertFalse((self.box / f"join_{ticket}.done").exists())  # so the next one begins by itself

    @unittest.skipUnless(DSD_MIX, "needs a dsd-plus binary that takes --channels")
    def test_dsd_tracks_follow_each_other_without_a_gap(self):
        """A recording that goes on is one only with the same channels. Others fade here, as dsd-plus does not look across, and each is
        as loud as alone."""
        names, cut = LAYOUTS["5.1"].split(), 20000 * 64
        sound = 0.3 * tones(6, 44100, 1) + 0.1 * self.noise(6, 44100)
        through, bits = (self.bits(sound * fade) for fade in (1, np.clip(abs(np.arange(44100) - 20000) / 400 - 0.5, 0, 1)[:, None]))
        silence = bits[cut:cut + 2][np.arange(len(bits)) % 2]  # which goes on where the two meet
        sides = np.s_[:cut], np.s_[cut:]

        def files(of, *counts):
            return [self.write_dsd(f"{k}.dsf", of[side][:, :count], names[:count]) for k, (side, count) in enumerate(zip(sides, counts))]

        for room in (False, True)[:1 + ROOM]:
            self.profile(-4.5, dsd_plus={}, **self.UPSAMPLED, **({"brir": {"room": "studio_nearfield"}} if room else {}))
            with self.subTest(room=room, channels=(6, 6)):
                self.assertClose(self.joined(*files(through, 6, 6)), self.convert(self.write_dsd("whole.dsf", through, names)), -50)
            for counts in ((6, 2), (2, 6)):
                with self.subTest(room=room, channels=counts):
                    want = 0
                    for side, count in zip(sides, counts):
                        only = silence.copy()
                        only[side][:, :count] = bits[side][:, :count]
                        want = want + self.convert(self.write_dsd("whole.dsf", only, names)) / (1 if count > 2 else 2 * QUIETER)
                    self.assertClose(self.joined(*files(bits, *counts)), want, -50)

    def test_what_the_player_gets(self):
        """Always two channels, in each format and at its highest rate."""
        names = LAYOUTS["5.1"].split()
        path = self.write("song.flac", tones(6, 96000), 96000, "5.1")
        more = "--in-channels", "6", "--in-bits", "24"
        for effects, out, options, rate in (
            ({}, "flc", (), 96000), (self.UPSAMPLED, "flc", (), 192000), (self.UPSAMPLED, "flc", ("--max-rate", "48000"), 48000), ({}, "mp3", (), 48000), ({}, "wav", ("--max-rate", "44100"), 44100),
        ):
            self.profile(**effects)
            with self.subTest(out=out, options=options):
                sound = subprocess.run(**self.command(path, out, *more, *options), check=True).stdout
                told = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=channels,sample_rate", "-of", "json", "-"], input=sound, capture_output=True, check=True).stdout)["streams"][0]
                self.assertEqual((told["channels"], int(told["sample_rate"])), (2, rate))
                got = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "f64le", "-"], input=sound, capture_output=True, check=True).stdout
                self.assertHeard(np.frombuffer(got).reshape(-1, 2), names, rate, tolerance=5e-3 if out == "mp3" else 2e-5)
        got = subprocess.run(**self.command(path, "pcm", *more), check=True).stdout
        self.assertEqual(len(got), 48000 * 6)

    def test_the_length_of_dsd_is_known_beforehand(self):
        for room in (False, True)[:1 + ROOM]:
            self.profile(wta_upsampler={"mode": "dsd256", "taps": 65536}, **({"brir": {"room": "studio_nearfield"}} if room else {}))
            for name, options in (("song.flac", ()), ("song.m4a", ("-c:a", "aac", "-b:a", "300k"))):
                path = self.write(name, self.noise(6, 44100), 44100, "5.1", *options)
                frames = len(subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-"], capture_output=True, check=True).stdout) // 12
                with self.subTest(name, room=room):
                    got = subprocess.run(**self.command(path, "dsf", "--in-channels", "6"), check=True).stdout
                    bits = int.from_bytes(got[64:72], "little")
                    self.assertEqual(len(got), 92 + -(-bits // 32768) * 8192)
                    self.assertTrue(bits > frames * 256 if room else bits == frames * 256, (bits, frames))
        if DSD_MIX:  # in both ways in which dsd-plus decodes it, with a last sample that is not complete
            path = self.write_dsd("song.dsf", self.bits(tones(6, 44100)), LAYOUTS["5.1"].split())
            with path.open("r+b") as f:
                f.seek(64)
                f.write(struct.pack("<Q", 88137 * 16 + 3))
            for effects in ({}, {"dsd_plus": {}}):
                self.profile(-4.5, wta_upsampler={"mode": "dsd256", "taps": 65536}, **effects)
                got = subprocess.run(**self.command(path, "dsf", "--in-channels", "6"), check=True).stdout
                bits = int.from_bytes(got[64:72], "little")
                self.assertEqual((len(got), bits), (92 + -(-bits // 32768) * 8192, (88137 * 2 + 1) * 32))  # rounded up at 352.8 kHz

    @unittest.skipUnless(DSD_MIX, "needs a dsd-plus binary that takes --channels")
    def test_the_edge_of_a_dsd_track_is_as_loud_by_way_of_ffmpeg(self):
        """Which decodes it for an engine that takes other channels than the track has."""
        path = self.write_dsd("song.dsf", self.bits(tones(6, 44100)), LAYOUTS["5.1"].split())
        fx = mock.Mock(of=lambda *_: "dsd-30k")
        plan = mock.Mock(is_dsd_input=True, dsd_plus_active=True, declip_active=False, use_f32_input=True, dec_rate=176400, surround="mix", in_layout=(), levels=surround.STANDARD)
        with mock.patch.object(constants, "DSD_PLUS", DSD_PLUS):
            commands = [_edge_cmd(fx, plan, str(path), 2822400, True, "", "", channels=6, alike=alike) for alike in (True, False)]
        for command, program in zip(commands, (DSD_PLUS, "ffmpeg")):
            self.assertEqual(command[0], program)
            got = np.frombuffer(subprocess.run(command, capture_output=True, check=True).stdout, "<f4").reshape(-1, 2)
            self.assertHeard(got.astype(float) / 2, LAYOUTS["5.1"].split(), 176400, tolerance=3e-4)

    def measured(self, path, method):
        got = measure.measure_file_lufs(str(path), method, dsd_plus_bin=DSD_PLUS, sox_dsd_bin=test_pipeline.SOX_DSD)
        self.assertTrue(got.ok, got.error)
        return got

    def test_the_loudness_is_that_of_the_mix(self):
        """Measured in every way in which the mix is decoded, and as loud as it is then."""
        names = LAYOUTS["5.1"].split()
        sound = tones(6, 96000, 2, 1.7)
        path, mix = (self.write(name, of, 96000, layout, "-c:a", "pcm_f32le") for name, of, layout in (("song.wav", sound, "5.1"), ("mix.wav", mixed(sound, names) / 4, "stereo")))
        for way in ("pcm_v2_native", "pcm_v2_ar48000"):
            with self.subTest(way):
                got, want = self.measured(path, way + "_mix"), self.measured(mix, way)
                self.assertAlmostEqual(got.track_lufs, want.track_lufs + 12.04, delta=0.01)
                self.assertAlmostEqual(got.track_tp_dbtp, want.track_tp_dbtp + 12.04, delta=0.11)
                self.assertGreater(got.track_tp_dbtp, 1)  # nothing was clipped
        if not DSD_MIX:
            return
        bits = self.bits(tones(6, 44100, 2, 0.15))
        path, pcm = self.write_dsd("song.dsf", bits, names), self.write("song.wav", tones(6, 44100, 2, 0.15), 44100, "5.1", "-c:a", "pcm_f32le")
        want = self.measured(pcm, "pcm_v2_native_mix").track_lufs
        for way, louder in (("dsd_plus_v2_dsd-30k_176400", 6), ("dsd_plus_v2_dsd-50k_352800", 6), ("dsd_sox_v2_176400", 0), ("dsd_sox_v2_88200", 0), ("dsd_ffmpeg_v2_176400", 0)):
            with self.subTest(way):
                self.assertAlmostEqual(self.measured(path, way + "_mix").track_lufs, want + louder, delta=0.06)

    def test_two_channels_beside_a_mix_are_as_loud_as_by_themselves(self):
        """An album that has both is computed from the mixes, and a track with two channels is not played at the lower level of a mix."""
        sound = tones(6, 44100, 2, 0.3)
        found = [(self.write("two.flac", sound[:, :2], 44100), ("pcm_v2_native", "pcm_v2_ar48000")), (self.write("one.flac", sound[:, :1], 44100, "mono"), ("pcm_v2_native",))]
        if DSD_MIX:
            found.append((self.write_dsd("two.dsf", self.bits(sound[:, :2] / 2), ["FL", "FR"]), ("dsd_plus_v2_dsd-30k_176400", "dsd_sox_v2_176400", "dsd_ffmpeg_v2_176400")))
        for path, ways in found:
            for way in ways:
                with self.subTest(Path(path).name, way=way):
                    self.assertEqual(self.measured(path, way + "_mix"), self.measured(path, way))

    def test_an_album_is_played_at_its_loudness(self):
        """From the track that was not measured yet to the gain, and what the page is told of it. A track with two channels in the same
        folder has the value of the album, too."""
        self.profile(-4.5, loudness_match={"dsp_auto_gain": False, "track_mode": "album", "target_lufs": -23.0, "prevent_clipping": False})
        files = [self.write(f"{n}.flac", tones(n, 48000, 1, 0.1), 48000, layout) for n, layout in ((6, "5.1"), (8, "7.1"), (2, "stereo"))]
        route = "a" * 32, "b" * 32

        def played(path, channels):
            sound = self.convert(path, "--route-id", route[0], "--stream-id", route[1], "--in-channels", str(channels))
            return sound, json.loads(next(self.box.glob("route_*.json")).read_text())

        quiet, told = played(files[0], 6)
        self.assertEqual((told["loudness_cache"], told["loudness_method"]), ("miss", "pcm_v2_native_mix"))
        for scope, measured in (("misses", 3), ("library", 1)):  # the one with two channels also by itself
            done = scanner.scan_folders([str(self.box)], workers=2, scope=scope, db_path=str(self.box / "lufs.sqlite"), status_path=str(self.box / "scan.json"), miss_queue_path=str(self.box / "queue"))
            self.assertEqual((done["measured"], done["failed"]), (measured, 0))
        loudness = set()
        for path, channels in zip(files, (6, 8, 2)):
            sound, told = played(path, channels)
            with self.subTest(channels=channels):
                self.assertEqual((told["loudness_cache"], told["loudness_method"]), ("hit", "pcm_v2_native_mix"))
                loudness.add(told["album_lufs"])
                self.assertEqual((told.get("surround"), told.get("source_channels")), ("mix", channels) if channels > 2 else (None, None))
        self.assertEqual(len(loudness), 1)
        sound, _ = played(files[0], 6)
        self.assertClose(sound, quiet * 10 ** ((-23 - loudness.pop()) / 20), -60)

    def test_an_album_at_rates_that_flac_cannot_hold_is_played_at_its_loudness(self):
        """They are changed for FLAC only, and measured like all others."""
        for channels, layout, way in ((2, "stereo", "pcm_v2_native"), (6, "5.1", "pcm_v2_native_mix")):
            with self.subTest(channels=channels), tempfile.TemporaryDirectory(dir=self.box) as album:
                self.profile(-4.5, phase_invert={}, loudness_match={"dsp_auto_gain": False, "track_mode": "album", "target_lufs": -23.0, "prevent_clipping": False})
                files = [self.write(f"{Path(album).name}/{rate}.wav", tones(channels, rate, 1, 0.1), rate, layout) for rate in (88112, 95904, 96000)]
                done = scanner.scan_folders([album], workers=2, db_path=str(self.box / "lufs.sqlite"), status_path=str(self.box / "scan.json"), miss_queue_path=str(self.box / "queue"))
                self.assertEqual((done["measured"], done["failed"]), (3, 0))
                for path in files:
                    subprocess.run(**self.command(path, "flc", "--route-id", "a" * 32, "--stream-id", "b" * 32, "--in-channels", str(channels)), check=True)
                    told = json.loads(next(self.box.glob("route_*.json")).read_text())
                    self.assertEqual([told[key] for key in ("dec_rate", "loudness_cache", "loudness_method")], [96000, "hit", way])


if __name__ == "__main__":
    unittest.main()
