#!/usr/bin/env python3
"""Room-correction files with one, two and more channels, in the engine, the pipeline and the panel. Needs numpy and the binary
(HYPER_SINC, else the installed one); the pipeline needs FFmpeg as well, the panel aiohttp.

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_room_file
"""

import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests import test_effect_schema as schema, test_engine, test_pipeline
from tests.test_effect_schema import web_constants
from hifi_pipeline import room_file
from tests.test_engine import FULL, np
from tests.test_live_text import live_api, lms_bridge

ASKS = mock.patch.object(schema.pipe_constants, "HYPER_SINC", test_engine.ENGINE)


def wav(path, samples, rate=44100, lead=b"", riff=b"RIFF"):
    """Samples as [frame, channel] in 32-bit floating point, with the chunks of `lead` in front of the format."""
    body, channels = np.asarray(samples, "<f4").tobytes(), np.shape(samples)[1]
    form = struct.pack("<IHHIIHH", 16, 3, channels, rate, rate * channels * 4, channels * 4, 32)
    size = 36 + len(lead) + len(body) if riff == b"RIFF" else 0xFFFFFFFF
    path.write_bytes(riff + struct.pack("<I", size) + b"WAVE" + lead + b"fmt " + form + b"data" + struct.pack("<I", len(body)) + body)
    return path


def response(channels, frames=500):
    out = np.random.default_rng(6).standard_normal((frames, channels)) * np.exp(-np.arange(frames) / 60)[:, None] * 0.05
    out[0] += 0.5
    return out


class EngineTest(test_engine.EngineTest):
    def played(self, path, *more, rate=44100):
        done = self.engine("--ratio", 1, "--headroom", 0, *(["--conv", path] if path else []), *more, data=self.noise(0.2, rate, 0.2), rate=rate)
        told = json.loads((self.tmp / "telemetry.json").read_text())
        return done.stdout, (told["room_conv_active"], told["room_conv_taps"]), done.stderr.decode()

    @staticmethod
    def asked(path):
        return test_engine.subprocess.run([test_engine.ENGINE, "--check-room", path], capture_output=True, timeout=10)

    def test_one_filter_for_both_speakers_or_one_each(self):
        ir = response(2)
        x = np.frombuffer(self.noise(0.2, level=0.2), "<i4").reshape(-1, 2) / FULL
        for channels in (1, 2):
            heard, active, said = self.played(wav(self.tmp / "room.wav", ir[:, :channels]))
            got = np.frombuffer(heard, "<i4").reshape(-1, 2) / FULL
            want = np.stack([np.convolve(x[:, ch], np.float32(ir[:, ch % channels])) for ch in range(2)], 1)[:len(got)]
            gain = (got * want).sum() / (want * want).sum()  # the reserve for the peak of the filter
            self.assertLess(np.abs(got - gain * want).max(), 1e-8)
            self.assertEqual((active, said), ((True, 500), ""))

    def test_files_for_more_than_two_channels_are_ignored(self):
        """Channels 1 and 2 alone of LL, LR, RL and RR would be the left speaker at both ears."""
        for rate in (44100, 96000):  # as it is and resampled
            plain = self.played(None, rate=rate)
            for channels in (3, 4, 6):
                with self.subTest(rate=rate, channels=channels):
                    heard, active, said = self.played(wav(self.tmp / "room.wav", response(channels)), rate=rate)
                    self.assertTrue(heard == plain[0])
                    self.assertEqual(active, plain[1])
                    self.assertIn(f"has {channels} channels, not one or two, ignoring the file", said)
        four = wav(self.tmp / "room.wav", response(4))
        peq = self.tmp / "peq.txt"
        peq.write_text("Filter 1: ON PK Fc 100 Hz Gain -3 dB Q 1\n")
        chain = ("--peq", peq, "--peq-mode", "linear")  # which shares the stage
        self.assertTrue(self.played(four, *chain)[0] == self.played(None, *chain)[0])

    def test_music_goes_on_without_a_file_that_cannot_be_read(self):
        plain, chain = self.played(None), ("--linkwitz", "50,0.7,30,0.7")
        behind = self.played(None, *chain)[0]
        whole = wav(self.tmp / "room.wav", response(2)).read_bytes()
        def spoilt(value):
            broken = response(2)
            broken[7, 1] = value
            return wav(self.tmp / "spoilt.wav", broken).read_bytes()
        short = np.zeros((19, 1))
        short[0], short[9] = 1e-9, 0.5
        short = wav(self.tmp / "short.wav", short).read_bytes()
        for name, content, why in (
                ("empty", b"", "cannot be read"), ("text", b"no sound at all\n" * 9, "cannot be read"), ("cut in the header", whole[:30], "cannot be read"),
                ("no samples", whole[:44], "cannot be read"), ("half", whole[:len(whole) // 2], "is cut short"), ("not quite all", whole[:-100], "is cut short"),
                ("not a number", spoilt(np.nan), "contains values that are not numbers"), ("infinite", spoilt(-np.inf), "contains values that are not numbers"), ("far too large", spoilt(1e38), "contains values that are not numbers"),
                ("silence", whole[:44] + bytes(len(whole) - 44), "is silent"), ("without the peak of a short one", short[:-40], "is cut short"),
                ("kHz for Hz", whole[:24] + struct.pack("<I", 48) + whole[28:], "has a sample rate of 48 Hz"),
                ("one wrong bit", whole[:24] + struct.pack("<I", 48000 + 2**30) + whole[28:], "has a sample rate of 1073789824 Hz")):
            with self.subTest(name):
                room = self.tmp / "room.wav"
                room.write_bytes(content)
                heard, active, said = self.played(room)
                self.assertTrue(heard == plain[0])
                self.assertEqual((active, said), (plain[1], f"hyper-sinc: room-correction WAV {why}, ignoring the file\n"))
                self.assertTrue(self.played(room, *chain)[0] == behind)
                self.assertEqual(int(self.engine("--ratio", 1, "--conv", room, "--tail").stdout), 0)
                self.assertEqual((asked := self.asked(room)).returncode, 1)
                self.assertEqual(asked.stderr.decode(), why + "\n")
        # A program that wrote into a pipe did not know the length, and others got it wrong. The samples are all there.
        for size in (0xFFFFFFFF, 0, 2 * len(whole)):
            with self.subTest(size=size):
                room.write_bytes(whole[:4] + struct.pack("<I", size) + whole[8:])
                self.assertEqual(self.played(room)[1], (True, 500))
                self.assertEqual((self.asked(room).returncode, self.asked(room).stderr), (0, b""))
        for lost in (1, 4, 8):  # what was there last can be all that a channel has
            room.write_bytes(whole[:-lost])
            self.assertEqual(self.asked(room).stderr, b"is cut short\n")
        for unknown in (0xFFFFFFFF, 0x80000000, 0x7FFFF000, 0x7FFFEFFC, 0x7FFFEFFF):  # the last two are of SoX, for whole frames of 24 bits
            room.write_bytes(whole[:40] + struct.pack("<I", unknown) + whole[44:])
            self.assertEqual((self.asked(room).returncode, self.played(room)[1]), (0, (True, 500)), hex(unknown))
        os.mkfifo(self.tmp / "pipe")  # that nobody writes into
        (self.tmp / "loop").symlink_to("loop")
        for path in (self.tmp / "pipe", self.tmp, self.tmp / "nothing", self.tmp / "loop", self.tmp / ("long" * 99)):
            self.assertEqual(self.asked(path).returncode, 1)
            self.assertTrue(self.played(path)[0] == plain[0])
            self.assertEqual(int(self.engine("--ratio", 1, "--conv", path, "--tail").stdout), 0)
        for path in (self.tmp / "loop", self.tmp / ("long" * 99)):
            self.assertTrue(self.played(None, "--peq", path)[0] == plain[0])

    @unittest.skipUnless(hasattr(signal, "SIGIO"), "needs Linux")
    def test_a_file_that_a_server_holds_is_waited_for(self):
        import fcntl  # not on Windows

        path = wav(self.tmp / "room.wav", response(2))
        with open(path, "r+b") as held:
            self.addCleanup(signal.signal, signal.SIGIO, signal.signal(signal.SIGIO, lambda *_: fcntl.fcntl(held, fcntl.F_SETLEASE, fcntl.F_UNLCK)))
            fcntl.fcntl(held, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            self.assertEqual(self.asked(path).returncode, 0)

    def test_length_of_the_output_is_known_beforehand(self):
        for channels, tail in ((1, 499), (2, 499), (4, 0)):
            room = wav(self.tmp / "room.wav", response(channels))
            self.assertEqual(int(self.engine("--ratio", 1, "--conv", room, "--tail").stdout), tail)
            self.assertEqual(len(self.played(room)[0]) // 8, 8820 + tail)


@unittest.skipUnless(test_pipeline.READY, "needs numpy, ffmpeg and a hyper-sinc binary")
class PipelineTest(unittest.TestCase):
    RATE = 44100
    preset, track, command, convert = (vars(test_pipeline.PipelineJoinTest)[name] for name in ("preset", "track", "command", "convert"))

    def test_music_goes_on_without_the_file(self):
        test_pipeline.PipelineJoinTest.setUp(self)
        self.preset(False)
        path = self.track("song", test_pipeline.PipelineJoinTest.recording(0.5))
        heard = []
        for channels in (None, 4, 0, 2):
            profiles, effects = (json.loads((self.box / name).read_text()) for name in ("profiles.json", "effects.json"))
            profiles["presets"]["p"]["effects"]["room_fir"] = {"enabled": channels is not None}
            if channels is not None:
                room = wav(self.box / "room.wav", response(channels or 2))
                if not channels:
                    room.write_bytes(room.read_bytes()[:30])
                next(e for e in effects["effects"] if e["id"] == "room_fir")["config"]["wav"] = str(room)
            (self.box / "profiles.json").write_text(json.dumps(profiles))
            (self.box / "effects.json").write_text(json.dumps(effects))
            heard.append(self.convert(path))
        np.testing.assert_array_equal(heard[0], heard[1])
        np.testing.assert_array_equal(heard[0], heard[2])
        self.assertGreater(len(heard[3]), len(heard[0]))

    def test_music_goes_on_without_the_room_for_headphones(self):
        test_pipeline.PipelineJoinTest.setUp(self)
        self.preset(False)
        path = self.track("song", test_pipeline.PipelineJoinTest.recording(0.5))
        plain = self.convert(path)
        profiles = json.loads((self.box / "profiles.json").read_text())
        profiles["presets"]["p"]["effects"]["brir"] = {"enabled": True, "room": "custom", "wav_file": "own.wav"}
        (self.box / "profiles.json").write_text(json.dumps(profiles))
        room = self.box / "own.wav"
        for channels, played in ((None, False), (3, False), (0, False), (2, True)):
            if channels is not None:
                room.write_bytes(b"no sound") if not channels else wav(room, response(channels), 48000)
            call = self.command(path, "wav")
            call["env"]["HIFI_BRIR_DIR"] = str(self.box)
            done = subprocess.run(**call, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual((done.returncode, b"playing without it" in done.stderr), (0, not played), channels)
            with mock.patch.dict(os.environ, HIFI_BRIR_DIR=str(self.box)):
                heard = self.convert(path)
            self.assertEqual(len(heard) == len(plain) and np.array_equal(heard, plain), not played, channels)


class LogTest(unittest.TestCase):
    """A line for the log, as about such a file, never ends the track or holds it up."""

    def test_a_line_that_cannot_be_written_is_left_out(self):
        tell = schema.pipe_constants.tell
        with mock.patch("os.write", side_effect=OSError) as write, mock.patch("select.select", return_value=([], [2], [])):
            for text in ("a", "a", "b"):  # and it is said once, however often the settings are looked at
                tell(f"{self.id()} {text}")
        self.assertEqual(write.call_count, 2)

    def test_nobody_reads_it_any_more(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); from hifi_pipeline.constants import tell; [tell(f'{n} ' + 'x' * 9999) for n in range(99)]; print('on')"
        ours, theirs = socket.socketpair()
        ends = [os.pipe(), (ours.detach(), theirs.detach())]
        for reads, writes in ends:
            with open(reads, "rb") as log, open(writes, "wb"):
                out = subprocess.run([sys.executable, "-c", code, schema.REPO / "scripts"], stdout=subprocess.PIPE, stderr=writes, timeout=20).stdout
                self.assertEqual(out, b"on\n")
                self.assertRegex(os.read(log.fileno(), 4096), rb"\Ahifi-pipeline: 0 x+\n\Z")


@unittest.skipUnless(test_pipeline.READY, "needs numpy, ffmpeg and a hyper-sinc binary")
class UnreadLogTest(unittest.TestCase):
    preset, token, recording, track, command, RATE = (vars(test_pipeline.PipelineJoinTest)[name] for name in ("preset", "token", "recording", "track", "command", "RATE"))

    def test_the_engine_neither_waits_for_it_nor_ends(self):
        """It says itself what is wrong with a file that the user made."""
        test_pipeline.PipelineJoinTest.setUp(self)
        self.preset(False)
        profiles, catalog = (json.loads((self.box / name).read_text()) for name in ("profiles.json", "effects.json"))
        profiles["presets"]["p"]["effects"]["peq"] = {"enabled": True, "mode": "minimum"}
        next(e for e in catalog["effects"] if e["id"] == "peq")["config"]["file"] = str(self.box / "peq.txt")
        (self.box / "peq.txt").write_text("Filter 1: ON PK Fc 100 Hz Gain -3 dB Q 1\nFilter 2: ON XX Fc 100 Hz\n")
        for name, data in (("profiles.json", profiles), ("effects.json", catalog)):
            (self.box / name).write_text(json.dumps(data))
        call = self.command(self.track("song", self.recording(0.3, self.RATE)), "wav")
        told = subprocess.run(**call, stderr=subprocess.PIPE, timeout=60)
        self.assertIn(b"hyper-sinc: ", told.stderr)
        reads, writes = os.pipe()
        with open(reads, "rb"), open(writes, "wb", buffering=0) as log:
            os.set_blocking(writes, False)
            while log.write(bytes(4096)):
                pass
            os.set_blocking(writes, True)
            self.assertEqual(subprocess.run(**call, stderr=log, timeout=60).stdout, told.stdout)
        reads, writes = os.pipe()
        os.close(reads)
        with open(writes, "wb", buffering=0) as log:
            self.assertEqual(subprocess.run(**call, stderr=log, timeout=60).stdout, told.stdout)


@unittest.skipUnless(test_engine.READY, "needs numpy and a hyper-sinc binary")
@ASKS
class SettingsTest(unittest.TestCase):
    def test_a_file_that_is_left_out_is_no_effect(self):
        """Or a track without any other would no longer be passed on as it is."""
        with tempfile.TemporaryDirectory() as box:
            catalog = [{"id": "room_fir", "name": "Room", "engine": "builtin_fir", "config": {"wav": f"{box}/room.wav"}}]
            for channels, used in ((None, False), (1, True), (2, True), (3, False), (4, False)):
                if channels:
                    wav(Path(box) / "room.wav", response(channels))
                fx = schema.effect_resolver.resolve_active_effects({"room_fir": {"enabled": True}}, catalog, "", "", False, 44100, False)
                self.assertEqual((bool(fx.conv_wav), fx.needs_auto_headroom()), (used, used), channels)
            rules = Path(box) / "peq.txt"
            rules.write_text("Filter 1: ON PK Fc 100 Hz Gain 6 dB Q 2\n")
            catalog = [{"id": "peq", "name": "PEQ", "engine": "builtin_peq", "config": {"file": str(rules)}}]
            for mode, used in ((0o600, True), *[(0, False)] * (os.getuid() != 0)):
                rules.chmod(mode)
                fx = schema.effect_resolver.resolve_active_effects({"peq": {"enabled": True}}, catalog, "", "", False, 44100, False)
                self.assertEqual((bool(fx.peq_file), fx.needs_auto_headroom()), (used, used), mode)


@unittest.skipUnless(test_engine.READY, "needs numpy and a hyper-sinc binary")
@ASKS
class OwnRoomTest(unittest.TestCase):
    """The room for headphones that the user has put into the folder."""

    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.room = Path(box.name) / "own.wav"

    def plays(self):
        return subprocess.run([test_engine.ENGINE, "--in-rate", "44100", "--ratio", "1", "--brir", "custom,1,1,30", "--brir-dir", self.room.parent, "--brir-wav", "own.wav",
                               "--cache-dir", self.room.parent, "--telemetry", self.room.parent / "t"], input=bytes(8000), capture_output=True).returncode == 0

    def test_the_engine_says_beforehand_what_it_would_not_play(self):
        ir, spoilt = response(4), response(4)
        spoilt[7, 1] = np.nan
        whole = wav(self.room, ir, 48000).read_bytes()
        for name, content, why in (
                ("whole", whole, ""), ("of unknown length", whole[:40] + b"\xff" * 4 + whole[44:], ""), ("half", whole[:len(whole) // 2], ""),
                ("empty", b"", "not regular"), ("text", b"no sound at all\n" * 9, "header"), ("cut in the header", whole[:30], "header"), ("low rate", whole[:24] + struct.pack("<I", 32000) + whole[28:], "unsupported"),
                ("silence", whole[:44] + bytes(len(whole) - 44), "silent"), ("not a number", wav(self.room, spoilt, 48000).read_bytes(), "non-finite"),
                ("three channels", wav(self.room, response(3), 48000).read_bytes(), "unsupported"), ("too long", wav(self.room, response(2, 130000), 48000).read_bytes(), "unsupported")):
            with self.subTest(name):
                self.room.write_bytes(content)
                said = room_file.why_no_room(str(self.room.parent), "own.wav")
                self.assertEqual((said == "", self.plays()), (not why,) * 2)
                self.assertIn(why, said)
        other = wav(self.room.with_name("other.wav"), ir, 48000)
        self.room.unlink()
        self.assertEqual((room_file.why_no_room(str(self.room.parent), "own.wav"), self.plays()), ("is not there", False))
        self.room.symlink_to(other)
        self.assertEqual((room_file.why_no_room(str(self.room.parent), "own.wav"), self.plays()), ("is not a file", False))

    def test_without_an_answer_it_is_tried(self):
        wav(self.room, response(2))
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("hyper-sinc", 10)):
            self.assertEqual(room_file.why_no_room(str(self.room.parent), "own.wav"), "")
        with mock.patch.object(schema.pipe_constants, "HYPER_SINC", "/nothing"):
            self.assertEqual(room_file.why_no_room(str(self.room.parent), "own.wav"), "")

    def test_what_does_not_go_with_a_room_is_refused_without_its_file_too(self):
        """The plug-in does not look for the file."""
        on = {"enabled": True}
        room = {"brir": {**on, "room": "custom", "wav_file": "own.wav"}}
        with mock.patch.dict(os.environ, HIFI_BRIR_DIR=str(self.room.parent)):
            fx = schema.resolve({**room, "tube_300b": on})
            cmd = schema.effect_resolver.build_hyper_sinc_cmd(fx, "p", 44100, 44100, 1, 24, "flc", 0.0)
            self.assertEqual(("--brir" in cmd, "--tube-300b" in cmd), (False, True))
            self.assertFalse(schema.resolve(room).needs_auto_headroom())
            self.assertFalse(schema.accepted(schema.resolve, {**room, "crossfeed": on}))


@unittest.skipUnless(live_api and test_engine.READY, "needs aiohttp, numpy and a hyper-sinc binary")
@ASKS
class PanelTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.path = Path(box.name) / "room.wav"

    def set_up(self):
        item = next(e for e in web_constants.DEFAULT_EFFECTS_CATALOG["effects"] if e["id"] == "room_fir")
        out = lms_bridge.summarize_effect_status({**item, "config": {"wav": str(self.path)}})
        self.assertEqual(out["config_hint"], str(self.path) if out["configured"] else "")
        return out["configured"]

    def test_channels_come_from_the_header(self):
        self.assertFalse(self.set_up())
        bext = b"bext" + struct.pack("<I", 5) + b"abcde\0"
        for channels in (1, 2, 3, 4, 14):
            for more in ({}, {"lead": bext}, {"riff": b"RF64", "lead": b"ds64" + struct.pack("<IQQQI", 28, 72 + 2000 * channels, 2000 * channels, 500, 0)}):
                with self.subTest(channels=channels, more=more):
                    wav(self.path, response(channels), **more)
                    self.assertEqual(self.set_up(), channels < 3)

    def test_a_file_that_the_engine_leaves_out_is_not_set_up(self):
        whole = wav(self.path, response(2)).read_bytes()
        unknown = whole[:4] + b"\xff" * 4 + whole[8:40] + b"\xff" * 4 + whole[44:]
        for case, content, good in (("empty", b"", False), ("a few bytes", b"RIFF", False), ("a stub", whole[:24], False), ("no samples", whole[:44], False), ("half", whole[:len(whole) // 2], False),
                                    ("a bit less", whole[:-100], False), ("48 Hz", whole[:24] + struct.pack("<I", 48) + whole[28:], False), ("another", b"RIFF" + whole[4:8] + b"AVI " + whole[12:], False),
                                    ("whole", whole, True), ("of unknown length", unknown, True), ("wrong length of all", whole[:4] + struct.pack("<I", 2 * len(whole)) + whole[8:], True),
                                    ("more behind it", whole + b"LIST\4\0\0\0abcd", True)):
            with self.subTest(case):
                self.path.write_bytes(content)
                self.assertEqual(self.set_up(), good)

    def test_what_is_no_room_file_at_all_is_not_set_up(self):
        for content in (b"bad", b"fLaC" + bytes(60), b"RIFF\0\0\0\0WAVE" + b"junk\xff\xff\xff\xff" * 5):
            with self.subTest(content[:16]):
                self.path.write_bytes(content)
                self.assertFalse(self.set_up())
        self.path.unlink()
        os.mkfifo(self.path)  # that nobody writes into
        self.assertFalse(self.set_up())
        self.path.unlink()
        self.path.mkdir()
        self.assertFalse(self.set_up())

    def test_a_file_is_read_again_only_when_it_changes(self):
        wav(self.path, response(2))
        later = time.time() + 5
        with mock.patch("subprocess.run", wraps=test_engine.subprocess.run) as run, mock.patch("time.time", lambda: later):
            self.assertEqual([self.set_up() for _ in range(3)], [True] * 3)
            wav(self.path, response(4))
            self.assertEqual([self.set_up() for _ in range(3)], [False] * 3)
            self.assertEqual(run.call_count, 2)
        with mock.patch.object(schema.pipe_constants, "HYPER_SINC", "/nothing"):  # which says nothing about the file
            wav(self.path, response(1))  # of a new length, as time stamps move in steps of 4 ms and this is soon after the first
            self.assertFalse(self.set_up())
        self.assertTrue(self.set_up())

    def test_an_engine_that_gives_no_answer_says_nothing_about_the_file(self):
        wav(self.path, response(2))
        later = time.time() + 5
        with mock.patch("time.time", lambda: later):
            with mock.patch("subprocess.run", side_effect=test_engine.subprocess.TimeoutExpired("hyper-sinc", 10)):
                self.assertEqual(room_file.why_not(str(self.path)), "cannot be checked")
            engine = self.path.with_name("engine")
            with mock.patch.object(schema.pipe_constants, "HYPER_SINC", str(engine)):
                for code, why in ((2, "cannot be checked"), (1, "cannot be used"), (0, "cannot be used")):  # the last two know it by then
                    engine.write_text(f"#!/bin/sh\nexit {code}\n")
                    engine.chmod(0o755)
                    self.assertEqual(room_file.why_not(str(self.path)), why)


if __name__ == "__main__":
    unittest.main()
