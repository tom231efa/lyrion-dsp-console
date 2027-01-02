#!/usr/bin/env python3
"""The conversion pipeline as LMS starts it, on private files. Needs numpy, FFmpeg and the binaries (HYPER_SINC and
DSD_PLUS, else the installed ones).

    HYPER_SINC=/path/to/hyper-sinc DSD_PLUS=/path/to/dsd-plus python3 -m unittest tests.test_pipeline
"""

import base64
from contextlib import nullcontext
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:
    np = None

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "web"), str(REPO / "scripts")]

from dsp_app import constants as web_constants, presets  # noqa: E402
from hifi_pipeline import constants, decode_stages  # noqa: E402
from hifi_pipeline.decode_stages import ffmpeg_cmd, read_part  # noqa: E402
from hifi_pipeline.flac_seek import find_frame  # noqa: E402
from hifi_pipeline.probe import pcm_range, probe_audio_meta  # noqa: E402
from tests.test_engine import DSD_PLUS, DSD_READY, ENGINE, one_bit, write_dsf  # noqa: E402

SOX_DSD = os.environ.get("SOX_DSD", constants.SOX_DSD)
READY = np is not None and shutil.which("ffmpeg") and os.access(ENGINE, os.X_OK)

DRIVER = """
import os, sys
sys.path.insert(0, sys.argv[1]); box, engine = sys.argv[2:4]
from hifi_pipeline import constants, runner
constants.HYPER_SINC, constants.DSD_PLUS, constants.SOX_DSD = engine, sys.argv.pop(4), sys.argv.pop(4)
for name, path in (("CONFIG_PATH", "profiles.json"), ("EFFECTS_PATH", "effects.json"), ("CACHE_DIR", "cache"), ("TELEMETRY_DIR", "."),
                   ("LUFS_DB_PATH", "lufs.sqlite"), ("LUFS_SCAN_STATUS", "scan.json"), ("PLAYER_CAPS_PATH", "caps.json")):
    assert hasattr(constants, name); setattr(constants, name, os.path.join(box, path))
sys.argv = ["hifi-pipeline", *sys.argv[4:]]
sys.exit(runner.main())
"""


@unittest.skipUnless(READY, "needs numpy, ffmpeg and a hyper-sinc binary")
class PipelineJoinTest(unittest.TestCase):
    RATE, CUT = 44100, 66297

    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)
        (self.box / "cache").mkdir()
        (self.box / "effects.json").write_text(json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG))

    def preset(self, room):
        preset = copy.deepcopy(presets.DEFAULT_CONFIG["presets"]["pcm_768k"])
        preset["effects"]["wta_upsampler"].update(mode="pcm192", taps=1048576)
        preset["effects"]["brir"].update(enabled=room, room="studio_nearfield")
        (self.box / "profiles.json").write_text(json.dumps({"version": web_constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": preset}}))

    def track(self, name, samples):
        path = self.box / f"{name} [专辑] $x$ 'q'.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(self.RATE), "-ac", "2", "-i", "-", str(path)],
                       input=samples.tobytes(), check=True)
        return path

    def command(self, path, out, *options):
        env = {**os.environ, "HIFI_TELEMETRY_DIR": str(self.box), "HIFI_LUFS_MISS_QUEUE": str(self.box / "queue"),
               "HIFI_LUFS_DB": str(self.box / "lufs.sqlite"), "HIFI_PLAYER_CAPS": str(self.box / "caps.json")}
        return {"args": [sys.executable, "-c", DRIVER, REPO / "scripts", self.box, ENGINE, DSD_PLUS, SOX_DSD, "--client", "02:00:00:00:00:01", "--player", "squeezelite",
                         "--in-fmt", "dsf" if path.suffix == ".dsf" else "flc", "--out-fmt", out, "--in-bits", "16", "--in-channels", "2", "--max-rate", "768",
                         "--file", path, *options],
                "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "env": env}

    def convert(self, path, *options, meanwhile=None):
        """Samples of the conversion. `meanwhile` runs once it has begun to deliver, when its end is still far away; the
        name of a program there is stopped instead."""
        with tempfile.TemporaryFile() as said, subprocess.Popen(**self.command(path, "wav", *options), stderr=said) as pipeline:
            out = pipeline.stdout.read(4096)
            if isinstance(meanwhile, str):
                subprocess.run(["pkill", "-P", str(pipeline.pid), "-x", meanwhile], check=True)
            elif meanwhile:
                meanwhile()
            out += pipeline.stdout.read()
            code = pipeline.wait(60)
            said.seek(0)
            self.assertEqual(code != 0, isinstance(meanwhile, str), said.read().decode())
        body = np.frombuffer(out[out.index(b"data") + 8:], np.uint8).reshape(-1, 2, 3).astype(np.int32)
        return (body[..., 0] << 8 | body[..., 1] << 16 | body[..., 2] << 24) / 2.0**31

    @staticmethod
    def token(path):
        return base64.urlsafe_b64encode(str(path).encode()).decode().rstrip("=")

    @staticmethod
    def recording(seconds, rate=44100):
        noise = np.random.default_rng(4).standard_normal((int(seconds * rate), 2))
        return np.round(3000 * noise).clip(-32768, 32767).astype("<i2")

    def assertClose(self, got, want, limit_db):
        self.assertEqual(len(got), len(want))
        self.assertLess(20 * np.log10(np.abs(got - want).max() / want.std() + 1e-20), limit_db)

    def test_a_profile_without_effects_changes_nothing(self):
        self.preset(False)
        profiles = json.loads((self.box / "profiles.json").read_text())
        profiles["presets"]["p"].update(effects={}, headroom_db=0.0)
        (self.box / "profiles.json").write_text(json.dumps(profiles))
        path = self.track("plain", self.recording(1))
        for options in ((), ("--next-track", self.token(path), "--join-ticket", "0" * 32)):
            self.assertEqual(subprocess.run(**self.command(path, "flc", *options), check=True).stdout, path.read_bytes())

    def test_rates_that_flac_cannot_hold_when_they_are_multiplied(self):
        self.preset(False)
        for self.RATE, want in ((44056, 44056), (47952, 47952), (44100, 176400), (80005, 160010), (88115, 176230)):
            made = subprocess.run(**self.command(self.track("song", self.recording(0.5, self.RATE)), "flc"), check=True).stdout
            heard = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "s32le", "-"], input=made, stdout=subprocess.PIPE, check=True).stdout
            self.assertEqual((int.from_bytes(made[18:21], "big") >> 4, len(heard) // 8), (want, self.RATE // 2 * (want // self.RATE)))
        for self.RATE in (88112, 95904):  # not even as they are
            made = subprocess.run(**self.command(self.track("song", self.recording(0.5, self.RATE)), "flc"), check=True).stdout
            self.assertEqual(int.from_bytes(made[18:21], "big") >> 4, 192000)

    def test_a_name_that_is_not_utf_8_plays(self):
        self.preset(False)
        profiles = json.loads((self.box / "profiles.json").read_text())
        profiles["presets"]["p"]["effects"]["loudness_match"] = {"enabled": True, "track_mode": "album"}
        (self.box / "profiles.json").write_text(json.dumps(profiles))
        plain, old = self.track("plain", self.recording(1)), Path(os.fsdecode(os.fsencode(self.box) + "/月神.flac".encode("gbk")))
        try:
            shutil.copyfile(plain, old)
        except OSError:
            self.skipTest("the file system takes no such names")
        self.assertEqual(self.convert(old).tobytes(), self.convert(plain).tobytes())
        self.assertEqual([json.loads(line)["path"] for line in (self.box / "queue").read_text().splitlines()], [str(old), str(plain)])

    def test_seek_within_a_cue_track_is_not_a_track_boundary(self):
        self.preset(False)
        path = self.track("song", self.recording(3))
        cut = self.convert(path, "--start", "1", "--end", "2")
        seek = self.convert(path, "--start", "1", "--end", "2", "--cue-seek")
        self.assertLess(seek[:40].std(), 0.1 * cut[:40].std())
        self.assertClose(seek[4000:], cut[4000:], -50)

    def test_705600_seek_uses_the_nearest_sample_not_a_truncated_microsecond(self):
        rate = 705600
        x = np.random.default_rng(3).integers(-20000, 20000, (rate // 10, 2)) * 2**16
        path = self.write("seek.wav", x, rate, "-c:a", "pcm_s16le")
        got = self.part_of(path, rate, "0.0000009", "0.01")[0]
        self.assertTrue(np.array_equal(got, x[1:7056]))

    def test_ticket_without_space_for_the_level_keeps_the_end(self):
        self.preset(False)
        path = self.track("music", self.recording(2))
        expected = self.convert(path)
        ticket_id = "4" * 32
        (self.box / f"join_{ticket_id}").touch()
        call = self.command(path, "wav", "--next-track", self.token(path), "--join-ticket", ticket_id)
        call["args"][2] = DRIVER.replace("sys.exit(runner.main())", "runner.write_level = lambda *_: False; sys.exit(runner.main())")
        out = subprocess.run(**call, check=True).stdout
        self.assertEqual(len(out) - out.index(b"data") - 8, len(expected) * 6)
        self.assertFalse((self.box / f"join_{ticket_id}.done").exists())

    @unittest.skipUnless(os.access(SOX_DSD, os.X_OK) and Path("/proc/self/fd").exists(), "needs Linux and sox-dsd")
    def test_whole_dsf_is_unlinked_while_the_player_takes_it(self):
        self.preset(False)
        path = self.track("input", self.recording(0.3))
        profile = self.box / "profiles.json"
        data = json.loads(profile.read_text())
        fx = data["presets"]["p"]["effects"]
        fx["wta_upsampler"].update(mode="dsd256", taps=65536)
        fx["sox_chain"] = {"enabled": True}
        profile.write_text(json.dumps(data))
        catalog = json.loads((self.box / "effects.json").read_bytes())
        next(it for it in catalog["effects"] if it["id"] == "sox_chain")["config"]["args"] = "gain -3"
        (self.box / "effects.json").write_text(json.dumps(catalog))
        command = self.command(path, "dsf")
        command["env"]["TMPDIR"] = str(self.box)
        with subprocess.Popen(**command) as pipeline:
            head = pipeline.stdout.read(92)
            partial = list(self.box.glob("hifi_dsf_*.dsf"))
            sound = pipeline.stdout.read()
        self.assertEqual((pipeline.returncode, head[:4]), (0, b"DSD "))
        self.assertEqual(len(sound) + 92, int.from_bytes(head[12:20], "little"))
        self.assertEqual(partial, [])

    def test_a_seek_begins_softly(self):
        """Not a stretch of a file: that may be a track of a CUE sheet, which follows the one before."""
        self.preset(False)
        path = self.track("song", self.recording(3))
        seek, stretch = self.convert(path, "--start", "1"), self.convert(path, "--start", "1", "--end", "3")
        self.assertLess(seek[:40].std(), 0.1 * stretch[:40].std())
        self.assertClose(seek[4000:], stretch[4000:], -50)

    def test_album_cut_from_one_recording_stays_one(self):
        samples = self.recording(3)
        whole = self.track("whole", samples)
        first, second = self.track("first", samples[:self.CUT]), self.track("second", samples[self.CUT:])
        at, end = f"{self.CUT / self.RATE:.6f}", "3"
        for room in (False, True):
            self.preset(room)
            want = self.convert(whole)
            with self.subTest("files", room=room):
                self.assertClose(np.vstack([self.convert(first, "--next-track", self.token(second)),
                                            self.convert(second, "--prev-track", self.token(first))]), want, -50)
            with self.subTest("CUE sheet", room=room):
                self.assertClose(np.vstack([self.convert(whole, "--start=0", f"--end={at}", "--next-track", f"{self.token(whole)}:{at}-{end}"),
                                            self.convert(whole, f"--start={at}", f"--end={end}", "--prev-track", f"{self.token(whole)}:0-{at}")]), want, -50)
        self.assertEqual([p.name for p in self.box.iterdir() if ".tmp." in p.name], [])

    def test_a_long_room_correction_goes_on_across_a_join(self):
        """Six seconds long with its peak in the middle, it then plays what it has heard more than three seconds before."""
        taps = np.sinc(0.5 * (np.arange(6 * 44100) - 3.1 * 44100)) * np.hanning(6 * 44100)
        room = self.write("room.wav", np.stack([taps, taps], 1) * 2**30, 44100, "-c:a", "pcm_s32le")
        catalog = json.loads((self.box / "effects.json").read_bytes())
        next(it for it in catalog["effects"] if it["id"] == "room_fir")["config"]["wav"] = str(room)
        (self.box / "effects.json").write_text(json.dumps(catalog))
        self.preset(False)
        profiles = json.loads((self.box / "profiles.json").read_text())
        profiles["presets"]["p"]["effects"]["room_fir"] = {"enabled": True}
        (self.box / "profiles.json").write_text(json.dumps(profiles))
        samples, cut = self.recording(5), 4 * 44100
        whole, first, second = (self.track(*one) for one in (("whole", samples), ("first", samples[:cut]), ("second", samples[cut:])))
        self.assertClose(np.vstack([self.convert(first, "--next-track", self.token(second)), self.convert(second, "--prev-track", self.token(first))]), self.convert(whole), -50)

    @unittest.skipUnless(DSD_READY, "needs a dsd-plus binary")
    def test_dsd_album_cut_from_one_recording_stays_one(self):
        rate, cut = 2822400, 2822400 + 8 * 1234
        x = np.random.default_rng(4).standard_normal((2 * 44100, 2)) * 0.05
        x = np.stack([np.interp(np.arange(2 * rate) / 64, np.arange(len(x)), x[:, ch]) for ch in range(2)], 1)
        bits = one_bit(x + 0.1 * np.sin(2 * np.pi * 440 * np.arange(2 * rate) / rate)[:, None])
        whole, first, second = (write_dsf(self.box / f"{name} [专辑].dsf", part, rate) for name, part in (("whole", bits), ("first", bits[:cut]), ("second", bits[cut:])))
        self.preset(True)
        want = self.convert(whole)
        with self.subTest("files"):
            self.assertClose(np.vstack([self.convert(first, "--next-track", self.token(second)),
                                        self.convert(second, "--prev-track", self.token(first))]), want, -50)
        with self.subTest("CUE sheet"):  # with as many decimals as LMS gives
            at = f"{cut / rate:.14f}"
            self.assertClose(np.vstack([self.convert(whole, "--start=0", f"--end={at}", "--next-track", f"{self.token(whole)}:{at}-2"),
                                        self.convert(whole, f"--start={at}", "--end=2", "--prev-track", f"{self.token(whole)}:0-{at}")]), want, -50)

    @unittest.skipUnless(DSD_READY and os.access(SOX_DSD, os.X_OK), "needs dsd-plus and sox-dsd")
    def test_dsd1024_plays_on_every_player(self):
        """It stays as it is where a preset without effects meets a player that takes it. Otherwise dsd-plus goes first, as sox-dsd is not fast enough."""
        rate = 45158400
        t = np.arange(rate // 5) / rate
        path = write_dsf(self.box / "song.dsf", one_bit(0.3 * np.sin(2 * np.pi * t[:, None] * [1000, 7000])), rate)
        self.preset(False)
        profiles = json.loads((self.box / "profiles.json").read_text())
        profiles["presets"]["p"].update(effects={}, headroom_db=0.0)
        (self.box / "profiles.json").write_text(json.dumps(profiles))
        self.assertEqual(subprocess.run(**self.command(path, "dsf", "--max-rate", "1536000"), check=True).stdout, path.read_bytes())
        part = ("--start", "0.05", "--end", "0.15")
        for most, out in ((768000, 176400), (192000, 176400), (96000, 88200), (44100, 44100)):
            for options, begin, end in (((), 0, 0.2), (part, 0.05, 0.15)):
                got = self.convert(path, "--max-rate", str(most), *options)
                self.assertEqual(len(got), round((end - begin) * out), (most, options))
                t = np.arange(len(got))[:, None] / out + begin
                off = got - 10 ** (-6 / 20) * 0.6 * np.sin(2 * np.pi * t * [1000, 7000])  # as loud as with sox-dsd alone
                self.assertLess(np.abs(off)[out // 100:-out // 100].max(), 2e-3, (most, options))

    @unittest.skipUnless(os.access(SOX_DSD, os.X_OK), "needs sox-dsd")
    def test_a_dsf_file_with_a_wrong_header_plays(self):
        """Here nobody has filled in how long it has become, which most players and sox-dsd take for silence."""
        path, rate = self.box / "song.dsf", 2822400
        whole = write_dsf(path, one_bit(0.3 * np.sin(2 * np.pi * np.arange(rate // 2)[:, None] / rate * [1000, 7000])), rate).read_bytes()
        for effects in ({}, {"dsd_plus": {"enabled": True}}):
            self.preset(False)
            profiles = json.loads((self.box / "profiles.json").read_text())
            profiles["presets"]["p"].update(effects=effects, headroom_db=0.0)
            (self.box / "profiles.json").write_text(json.dumps(profiles))
            sound = []
            for count in (whole[64:72], bytes(8)):
                path.write_bytes(whole[:64] + count + whole[72:])
                sound.append(self.convert(path, "--max-rate", "192000"))
                if not effects:
                    got = subprocess.run(**self.command(path, "dsf", "--max-rate", "192000"), check=True).stdout
                    self.assertEqual((got[:64], got[72:-8192]), (whole[:64], whole[72:-8192]))  # only what fills up the last block is not the same
                    self.assertAlmostEqual(int.from_bytes(got[64:72], "little"), rate // 2, delta=7)
            self.assertClose(sound[1][:len(sound[0])], sound[0], -60)

    def test_decay_is_played_when_nothing_follows_after_all(self):
        """The plugin takes the ticket away when the queue changes, at any time before the track has been decoded."""
        samples = self.recording(30)
        first, second = self.track("first", samples), self.track("second", samples[:self.RATE])
        self.preset(True)
        sid = "0123456789abcdef" * 2
        ticket, taken, claimed = (self.box / f"join_{sid}{end}" for end in ("", ".off", ".done"))
        joined = ("--stream-id", sid, "--join-ticket", sid, "--next-track", self.token(second))
        alone = self.convert(first)

        ticket.touch()
        second_of_audio = 176400 * 8
        got = self.convert(first, *joined, "--player-buffer", str(second_of_audio - 8))  # the next conversion might come too late
        self.assertTrue(np.array_equal(got, alone) and ticket.exists())
        got = self.convert(first, *joined, "--player-buffer", str(second_of_audio))
        self.assertEqual(len(got), 30 * 176400 - 3528)
        self.assertGreater(len(alone), len(got) + 17640)
        self.assertTrue(claimed.exists() and not ticket.exists())

        claimed.rename(ticket)
        got = self.convert(first, *joined, meanwhile=lambda: ticket.rename(taken))
        self.assertTrue(np.array_equal(got, alone))
        self.assertTrue(taken.exists() and not claimed.exists())

        # The next track cannot be decoded after all, or the profile has been saved: the same.
        with self.subTest("unreadable"):
            taken.rename(ticket)
            self.assertTrue(np.array_equal(self.convert(first, *joined, meanwhile=second.unlink), alone))
            self.assertTrue(taken.exists() and not claimed.exists())
        with self.subTest("profile"):
            taken.rename(ticket)
            self.track("second", samples[:self.RATE])
            self.assertTrue(np.array_equal(self.convert(first, *joined, meanwhile=lambda: self.preset(False)), alone))
            self.assertFalse(claimed.exists())
        with self.subTest("broken off"):  # what was never played must not ring on in the next track
            self.preset(True)
            ticket.touch()
            taken.unlink(missing_ok=True)
            self.convert(first, *joined, meanwhile="ffmpeg")
            self.assertTrue(taken.exists() and not claimed.exists())

    @unittest.skipUnless(DSD_READY, "needs a dsd-plus binary")
    def test_decay_of_a_dsd_track_is_as_loud_before_a_track_of_another_kind(self):
        rate = 2822400
        t = np.arange(rate) / rate
        x = 0.2 * np.stack([np.sin(2 * np.pi * 300 * t), np.sin(2 * np.pi * 440 * t)], 1)
        before = write_dsf(self.box / "before.dsf", one_bit(x), rate)
        self.preset(True)
        decay = self.convert(before)[176400:]
        silence = self.track("silence", np.zeros((self.RATE, 2), "<i2"))
        got = self.convert(silence, "--prev-track", self.token(before))[3528:][:len(decay)]
        level = [np.sqrt(np.mean(y[2000:35280] ** 2)) for y in (decay, got)]
        self.assertGreater(level[0], 1e-4)
        self.assertAlmostEqual(20 * np.log10(level[1] / level[0]), 0, delta=0.3)

    @staticmethod
    def part_of(path, rate, start, end, channels=2):
        given, filters = read_part(str(path), rate, start, end)
        done = subprocess.run(ffmpeg_cmd(given, filters, ["-f", "s32le", "-"]), capture_output=True, check=True)
        return np.frombuffer(done.stdout, "<i4").reshape(-1, channels), done.stderr

    def write(self, name, sound, rate, *options, **more):
        path = self.box / name
        with path.open("wb") if "to" in more else nullcontext() as out:
            subprocess.run(["ffmpeg", "-v", "error", "-f", "s32le", "-ar", str(rate), "-ac", str(sound.shape[1]), "-i", "-", *options, more.get("to", path)],
                           input=sound.astype("<i4").tobytes(), check=True, stdout=out)
        return path

    def test_parts_of_a_flac_file_are_exact(self):
        """FFmpeg's own search finds nothing where frames are large, where little is left, or in long silence."""
        rng = np.random.default_rng(1)
        for rate, fmt in ((11025, "s16"), (44100, "s16"), (384000, "s32"), (705600, "s32")):
            total = 4 * rate + 77
            sound = np.rint(rng.standard_normal((total, 2)) * 2.0**11) * 2**16
            sound[rate // 9:2 * rate] = 0
            path = self.write(f"{rate}.flac", sound, rate, "-sample_fmt", fmt)
            for start, end in ((0.5, ""), (1, "2"), (1.5133333, "1.52"), (2.5, "99"), (0, "0.3"), *((4 - k / 100, "") for k in (0.1, 2, 8, 20, 40, 150, 160))):
                with self.subTest(rate=rate, start=start, end=end):
                    got, said = self.part_of(path, rate, str(start or ""), end)
                    first, frames = pcm_range(rate, total, str(start or ""), end)
                    self.assertTrue(np.array_equal(got, sound[first:first + frames]))
                    self.assertEqual(said, b"")

    def test_parts_of_a_surround_file_are_exact(self):
        """Which channels they are is only told at the start of the file. They have large frames as well."""
        for rate, fmt in ((48000, "s16"), (192000, "s32")):
            sound = np.rint(np.random.default_rng(3).standard_normal((3 * rate, 6)) * 2.0**11) * 2**16
            path = self.write(f"surround | [专辑], 'q'\\ {rate}.flac", sound, rate, "-ch_layout", "5.1(side)", "-sample_fmt", fmt)
            whole, folded = ["-i", str(path)], ["-ac", "2", "-f", "s32le", "-"]
            stereo = np.frombuffer(subprocess.check_output(ffmpeg_cmd(["-raw_packet_size", "65536", *whole], [], folded)), "<i4").reshape(-1, 2)
            self.assertEqual(len(stereo), len(sound))
            for start, end in (("", ""), ("", "0.7"), ("1.25", "1.88"), ("2.9", "")):
                with self.subTest(rate=rate, start=start, end=end):
                    first, frames = pcm_range(rate, len(sound), start, end)
                    self.assertTrue(np.array_equal(self.part_of(path, rate, start, end, 6)[0], sound[first:first + frames]))
                    given, filters = read_part(str(path), rate, start, end)
                    self.assertEqual("-protocol_whitelist" in given, bool(start))
                    got = np.frombuffer(subprocess.check_output(ffmpeg_cmd(given, filters, folded)), "<i4").reshape(-1, 2)
                    self.assertTrue(np.array_equal(got, stereo[first:first + frames]))

    def test_a_surround_seek_keeps_the_path_used_to_read_the_header(self):
        rate = 48000
        sound = np.random.default_rng(4).integers(-20000, 20000, (rate * 2, 6), dtype="<i4") * 65536
        (self.box / "album" / "disc").mkdir(parents=True)
        (self.box / "link").symlink_to("album/disc", target_is_directory=True)
        self.write("album/one.flac", sound, rate, "-sample_fmt", "s16")
        path = self.box / "link" / ".." / "one.flac"
        for name in (path, os.path.relpath(self.box) + "/link/../one.flac"):
            with self.subTest(name=name):
                got, _ = self.part_of(name, rate, "1", "1.5", 6)
                np.testing.assert_array_equal(got, sound[rate:rate * 3 // 2])

    def test_a_file_of_unknown_length_can_be_searched(self):
        """As FFmpeg writes it to a pipe, or with frames that do not tell where they are."""
        rate, total = 48000, 3 * 48000 + 11
        sound = np.rint(np.random.default_rng(3).standard_normal((total, 2)) * 2.0**11) * 2**16
        piped = self.write("piped.flac", sound, rate, "-sample_fmt", "s16", "-f", "flac", to="-")
        self.assertEqual(probe_audio_meta(str(piped), "flc")[4], 0)
        self.assertIsNotNone(find_frame(str(piped), rate))
        for start, end in (("0.5", ""), ("1.2345", "2.5"), ("2.9999", ""), ("", "1")):
            first, frames = pcm_range(rate, total, start, end)
            for name, found in (("frames", find_frame), ("none", lambda *_: None)):
                with self.subTest(start=start, end=end, by=name), mock.patch.object(decode_stages, "find_frame", found):
                    self.assertTrue(np.array_equal(self.part_of(piped, rate, start, end)[0], sound[first:first + frames]))

    def test_tracks_of_a_cue_sheet_follow_each_other_to_the_sample(self):
        """Also at rates where the times of the sheet fall between two samples."""
        for rate, name, options in ((32000, "a.flac", ("-sample_fmt", "s16")), (32000, "b.wav", ("-c:a", "pcm_s16le")), (44100, "c.wv", ("-sample_fmt", "s16p")), (32000, "d.aiff", ("-c:a", "pcm_s16be"))):
            total = 3 * rate
            sound = np.rint(np.random.default_rng(5).standard_normal((total, 2)) * 2.0**11) * 2**16
            path = self.write(name, sound, rate, *options)
            cuts = ["", *(f"{frame / 75:.6f}" for frame in (34, 77, 78, 100, 151, 200)), ""]
            parts = [self.part_of(path, rate, start, end)[0] for start, end in zip(cuts, cuts[1:])]
            with self.subTest(name):
                self.assertTrue(np.array_equal(np.vstack(parts), sound))
                self.assertEqual([len(part) for part in parts], [pcm_range(rate, total, start, end)[1] for start, end in zip(cuts, cuts[1:])])

    def test_parts_begin_at_the_very_sample_at_the_highest_rates(self):
        """A microsecond, which is all that FFmpeg looks at, is nearly a sample there."""
        for rate in (705600, 768000):
            sound = np.random.default_rng(2).integers(-20000, 20000, (rate * 3 // 2, 2)) * 2**16
            for name, codec in (("high.wav", "pcm_s16le"), ("high.flac", "flac"), ("high.aiff", "pcm_s16be")):
                path = self.write(f"{rate}{name}", sound, rate, "-c:a", codec, *(("-sample_fmt", "s16") if codec == "flac" else ()))
                frames = (1, 17, 77, 94, 112)
                for a, b in zip(frames, frames[1:]):
                    with self.subTest(rate=rate, name=name, frame=a):
                        got = self.part_of(path, rate, f"{a / 75:.15g}", f"{b / 75:.15g}")[0]
                        self.assertTrue(np.array_equal(got, sound[a * rate // 75:b * rate // 75]))

    @unittest.skipUnless(DSD_READY and os.access(SOX_DSD, os.X_OK), "needs the DSD binaries")
    def test_dsd_output_does_not_wait_for_the_whole_track(self):
        """Not even where the file does not tell how long it is, and the header is right nevertheless."""
        flac = self.track("song", self.recording(2))
        lossy = self.box / "song.m4a"
        subprocess.run(["ffmpeg", "-v", "error", "-i", flac, "-b:a", "192k", lossy], check=True)
        dsf = write_dsf(self.box / "song.dsf", one_bit(np.zeros((2 * 2822400, 2)) + 0.1), 2822400)
        decoded = len(subprocess.run(["ffmpeg", "-v", "error", "-i", lossy, "-f", "s16le", "-"], capture_output=True, check=True).stdout) // 4
        self.preset(True)
        profiles = json.loads((self.box / "profiles.json").read_text())
        profiles["presets"]["p"]["effects"]["wta_upsampler"].update(taps=65536, mode="dsd256")
        for room in (False, True):
            profiles["presets"]["p"]["effects"]["brir"]["enabled"] = room
            (self.box / "profiles.json").write_text(json.dumps(profiles))
            for path, options, frames in ((flac, ("--start", "0.5"), 66150), (flac, ("--start", "0.25", "--end", "1.75"), 66150), (lossy, (), decoded),
                                          (dsf, (), 88200), (dsf, ("--start", "0.123456789012345", "--end", "1.5"), 60705.5)):
                with self.subTest(path=path.name, options=options, room=room):
                    command = self.command(path, "dsf", *options)
                    command["env"]["TMPDIR"] = str(self.box)
                    with subprocess.Popen(**command) as pipeline:
                        out = pipeline.stdout.read(65536)
                        waiting = list(self.box.glob("hifi_dsf_*.dsf"))
                        out += pipeline.stdout.read()
                    self.assertEqual((pipeline.returncode, waiting), (0, []))
                    bits = int.from_bytes(out[64:72], "little")
                    self.assertEqual(len(out), 92 + -(-bits // 32768) * 8192)
                    self.assertTrue(bits > frames * 256 if room else bits == frames * 256, (bits, frames))

    @unittest.skipUnless(os.access(SOX_DSD, os.X_OK), "needs sox-dsd")
    def test_dsf_bytes_at_the_twenty_millisecond_boundary(self):
        self.preset(False)
        cfg = self.box / "profiles.json"
        data = json.loads(cfg.read_text())
        data["presets"]["p"]["effects"]["wta_upsampler"].update(taps=65536, mode="dsd256")
        cfg.write_text(json.dumps(data))
        noise = self.recording(1)
        other = self.track("other", noise[:4410])
        for frames in (881, 882, 883):
            first = self.track("first", noise[:frames])
            moved = 882 if frames > 882 else 0
            for path, side, neighbour, want in ((first, "next", other, frames - moved), (other, "prev", first, 4410 + moved)):
                with self.subTest(frames=frames, side=side):
                    cmd = self.command(path, "dsf", "--" + side + "-track", self.token(neighbour))
                    got = subprocess.run(**cmd, timeout=20, check=True).stdout
                    self.assertEqual(int.from_bytes(got[64:72], "little"), want * 256)
                    self.assertEqual(len(got), 92 + -(-want * 256 // 32768) * 8192)

    @unittest.skipUnless(os.access(SOX_DSD, os.X_OK), "needs sox-dsd")
    def test_dsd_streaming_for_half_and_quarter_cd_rates(self):
        self.preset(False)
        cfg = self.box / "profiles.json"
        data = json.loads(cfg.read_text())
        data["presets"]["p"]["effects"]["wta_upsampler"].update(taps=65536, mode="dsd256")
        cfg.write_text(json.dumps(data))
        for rate, expected in ((11025, 11289600), (22050, 11289600), (44100, 11289600), (32000, 12288000), (48000, 12288000)):
            with self.subTest(rate=rate):
                self.RATE = rate
                song = self.track("song", self.recording(1, rate))
                command = self.command(song, "dsf", "--next-track", self.token(song))
                command["env"]["TMPDIR"] = str(self.box)
                with subprocess.Popen(**command) as pipeline:
                    data = pipeline.stdout.read(65536)
                    temporary = list(self.box.glob("hifi_dsf_*.dsf"))
                    data += pipeline.stdout.read()
                self.assertEqual((pipeline.returncode, temporary), (0, []))
                self.assertEqual(int.from_bytes(data[56:60], "little"), expected)
                self.assertEqual(int.from_bytes(data[64:72], "little"), expected * 98 // 100)
                self.assertEqual(int.from_bytes(data[12:20], "little"), len(data))

    def test_the_engine_makes_dsd_with_a_modulator_that_is_a_file(self):
        """By the pipe and by a file, alone and between others, with and without the modulator: there is always music, all of it, and
        sox-dsd is not even there."""
        self.preset(True)
        profiles = json.loads((self.box / "profiles.json").read_text())
        effects = profiles["presets"]["p"]["effects"]
        effects["wta_upsampler"].update(taps=65536, mode="dsd256", dsd_modulator="mine")
        profiles["presets"]["p"]["headroom_db"] = -6.0
        catalog = json.loads((self.box / "effects.json").read_text())
        catalog["effects"].append({"id": "own", "name": "own", "engine": "cmd", "config": {"command": "cat"}})
        (self.box / "effects.json").write_text(json.dumps(catalog))
        folder = self.box / "data/filters/modulators"
        folder.mkdir(parents=True)
        forgetful = self.box / "forgetful"  # nobody knows how long the room rings
        forgetful.write_text(f"""#!/bin/sh\nfor a; do [ "$a" != --tail ] || exit 1; done\nexec '{ENGINE}' "$@"\n""")
        forgetful.chmod(0o755)
        noise = self.recording(0.6)
        sound = np.cumsum(noise - noise.mean(0), 0)  # mostly below 1 kHz
        sound = np.round(sound * 12000 / np.abs(sound).max()).astype("<i2")
        first, song, last = self.track("first", sound[:8820]), self.track("song", sound[8820:17640]), self.track("last", sound[17640:])
        joined = "--prev-track", self.token(first)
        both = *joined, "--next-track", self.token(last)
        text = "dsd 1\nname Mine\n{}rate 256\nsum 1 0.327739 0.0623251 0.00639903 0.000268499 4.09564e-06 4.03511e-09\nzeros 9607 19768 36284\nadapt -0.181826 0.0323156\ndrive 1.13874\ndither 0.00442242\n"
        good, bad = text.format(""), text.format("gain 3\n")
        other = text.format("").replace("rate 256", "rate 512")
        for case, options, engine, room, own, modulator, frames in (
            ("alone", (), ENGINE, False, False, good, 8820), ("after another", joined, ENGINE, False, False, good, 9702), ("between", both, ENGINE, False, False, good, 8820),
            ("whole at first", (), ENGINE, False, True, good, 8820), ("whole at first, with a room between others", both, forgetful, True, False, good, 8820),
            ("bad", (), ENGINE, False, False, bad, 8820), ("for another rate", (), ENGINE, False, False, other, 8820), ("gone", (), ENGINE, False, True, None, 8820),
        ):
            with self.subTest(case):
                for old in (*self.box.glob("route_*"), *self.box.glob("telemetry_*"), *folder.iterdir()):
                    old.unlink()
                if modulator:
                    (folder / "mine.txt").write_text(modulator)
                effects["brir"]["enabled"], effects["own"] = room, {"enabled": own}
                (self.box / "profiles.json").write_text(json.dumps(profiles))
                command = self.command(song, "dsf", *options)
                command["args"][5], command["args"][7] = engine, "/nonexistent/sox-dsd"
                command["env"] |= {"HIFI_DSP_DATA": str(self.box / "data"), "TMPDIR": str(self.box)}
                done = subprocess.run(**command, stderr=subprocess.PIPE, timeout=60)
                said = done.stderr.decode()
                self.assertEqual((done.returncode, len(said.splitlines())), (0, modulator != good), said)
                size, bits, rate = (int.from_bytes(done.stdout[a:a + n], "little") for a, n in ((12, 8), (64, 8), (56, 4)))
                self.assertEqual((rate, bits, size), (11289600, frames * 256, len(done.stdout)))
                self.assertEqual(list(self.box.glob("hifi_dsf_*")), [])
                ones = np.bitwise_count(np.frombuffer(done.stdout[92:], np.uint8).reshape(-1, 2, 4096).transpose(1, 0, 2).reshape(2, -1, 32)).sum(2)[:, :frames]
                begin = 8820 - 882 * bool(options)  # with the last 20 ms of the track before
                want = sound[begin:begin + frames].T
                if not room:
                    for levels in zip(ones, want):  # a millisecond at a time, where some bits at its ends are 40 dB below the music
                        a, b = (x[:len(x) // 49 * 49].reshape(-1, 49).mean(1) for x in levels)
                        self.assertGreater(np.corrcoef(a, b)[0, 1], 0.999)
                route, tel = (json.loads(next(self.box.glob(name)).read_text()) for name in ("route_*", "telemetry_client_*"))
                self.assertEqual((route["dsd_modulator"], route["modulator_names"]), ("mine", {"name": "Mine"}) if modulator else ("", {}))
                self.assertEqual((tel["dsd_rate"], tel["dsd_damped"], tel["shaper_overloads"]), (11289600, 0, 0))
                self.assertEqual("modulator_error" in tel, modulator in (bad, other))

    def test_room_at_low_rates(self):
        """A room needs 44.1 kHz. Where a track does not get there, it plays without one."""
        usual = ((88200, 44100, True), (96000, 88200, True), (176400, 88200, True), (192000, 176400, True))
        for rate, caps in ((11025, usual), (22050, usual), (32000, ((48000, 32000, False), (96000, 64000, True)))):
            self.RATE = rate
            song = self.track("song", self.recording(1, rate))
            for cap, expected, room in caps:
                with self.subTest(rate=rate, cap=cap):
                    sizes = []
                    for enabled in (False, True):
                        self.preset(enabled)
                        cmd = self.command(song, "wav")
                        argv = cmd["args"]
                        argv[argv.index("--max-rate") + 1] = str(cap)
                        data = subprocess.run(**cmd, check=True, timeout=30).stdout
                        self.assertEqual(int.from_bytes(data[24:28], "little"), expected)
                        sizes.append(len(data))
                    self.assertEqual(sizes[1] > sizes[0], room)

    def test_decay_of_a_track_of_another_rate_is_heard(self):
        """Put into the queue so late that the track before had already gone out without its decay."""
        self.preset(True)
        silence = self.track("silence", np.zeros((2 * self.RATE, 2), "<i2"))
        before = self.track("before", self.recording(2))
        other = self.box / "other.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-i", before, "-ar", "96000", "-sample_fmt", "s32", other], check=True)
        want, got = (self.convert(silence, "--prev-track", self.token(p)) for p in (before, other))
        self.assertGreater(np.abs(want[3528:17640]).max(), 1e-3)
        level = [np.sqrt(np.mean(x[4528:35280] ** 2)) for x in (want, got)]
        self.assertAlmostEqual(20 * np.log10(level[1] / level[0]), 0, delta=1)

    @staticmethod
    def fading(rate, frames, freq, quiet=0.0):
        """Two tones that differ in phase and fade out in the 10 ms before so many quiet seconds at the end."""
        t = np.arange(frames) / rate
        fade = np.clip((frames / rate - quiet - t) / 0.01, 0, 1)
        tone = np.exp(2j * np.pi * freq * t) * (0.25 - 0.25 * np.cos(np.pi * fade))
        return np.rint(np.stack([tone.real, tone.imag], 1) * 2.0**31)

    def test_a_resampler_goes_on_where_it_has_been(self):
        """A player that cannot take the rate of the tracks: the end of the one before is decoded once more, from later on."""
        self.preset(False)
        for rate, frames in ((88200, 116865), (96000, 127201)):
            sound, silence = self.fading(rate, frames, 2000, 0.005), np.zeros((rate // 2, 2))
            whole, first, second = (self.write(f"{name}{rate}.flac", part, rate, "-sample_fmt", "s32")
                                    for name, part in (("whole", np.vstack([sound, silence])), ("first", sound), ("second", silence)))
            limit = "--max-rate", "48000"
            got = [self.convert(path, *limit, side, self.token(other)) for path, side, other in ((first, "--next-track", second), (second, "--prev-track", first))]
            want = self.convert(whole, *limit)
            at = len(got[0])
            with self.subTest(rate=rate):
                self.assertLess(np.abs(np.vstack(got)[at - 500:at + 500] - want[at - 500:at + 500]).max(), 1e-5)

    def test_a_track_played_from_later_on_is_continued_there(self):
        """Its resampler has begun at that sample, which may be an odd one."""
        self.preset(False)
        rate = 88200
        sound, silence = self.fading(rate, 2 * rate, 2000, 0.005), np.zeros((rate // 2, 2))
        whole, first, second = (self.write(f"{name}.flac", part, rate, "-sample_fmt", "s32") for name, part in (("whole", np.vstack([sound, silence])), ("first", sound), ("second", silence)))
        limit, start = ("--max-rate", "48000"), "1.123"
        a = self.convert(first, *limit, "--start", start, "--next-track", self.token(second))
        b = self.convert(second, *limit, "--prev-track", f"{self.token(first)}:{start}-")
        want = self.convert(whole, *limit, "--start", start)
        self.assertLess(np.abs(np.vstack([a, b])[len(a) - 500:len(a) + 500] - want[len(a) - 500:len(a) + 500]).max(), 1e-5)

    @unittest.skipUnless(shutil.which("flac"), "needs flac")
    def test_a_track_without_effects_takes_over_the_end_of_one_with_effects(self):
        """Such a track is normally played as it is, and the ones after it still are."""
        self.preset(False)
        profiles = json.loads((self.box / "profiles.json").read_text())
        profiles["presets"]["p"].update(headroom_db=0.0, headroom_auto=False)
        effects = profiles["presets"]["p"]["effects"]
        for effect in effects.values():
            effect["enabled"] = False
        effects["deemphasis"] = {"enabled": True, "mode": "auto_min"}
        (self.box / "profiles.json").write_text(json.dumps(profiles))

        def played(path, *options):
            flac = subprocess.run(**self.command(path, "flc", *options), check=True).stdout
            return np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "s32le", "-"], input=flac, stdout=subprocess.PIPE, check=True).stdout, "<i4").reshape(-1, 2) / 2.0**31

        rate, mark = self.RATE, ("-metadata", "PRE_EMPHASIS=1")
        sound, own = self.fading(rate, rate, 5003) * 0.5, np.rint(self.fading(rate, rate, 700) / 2.0**18) * 2.0**16
        whole, first = (self.write(f"{n}.flac", part, rate, "-sample_fmt", "s32", *mark) for n, part in (("whole", np.vstack([sound, np.zeros_like(sound)])), ("first", sound)))
        second = self.write("second.flac", own, rate, "-sample_fmt", "s16")
        self.assertTrue(np.array_equal(played(second), own / 2.0**31))
        sid = "1" * 32
        (self.box / f"join_{sid}").touch()
        got = played(second, "--prev-track", self.token(first), "--next-track", self.token(second), "--stream-id", sid, "--join-ticket", sid)
        want = played(whole)[rate - 882:]
        want[882:] += own / 2.0**31
        self.assertEqual(len(got), len(want))
        self.assertLess(np.abs(got - want).max(), 1e-6)
        self.assertFalse((self.box / f"join_{sid}.done").exists())

        samples = np.resize(own, (rate, 1))  # the player puts a single channel on both sides
        track = self.write("mono.flac", samples, rate, "-sample_fmt", "s16")
        got = played(track, "--prev-track", self.token(first))
        self.assertEqual(len(got), len(want))
        np.testing.assert_allclose(got[:882], want[:882], atol=1e-6)
        np.testing.assert_allclose(got[882 + rate // 10:], samples[rate // 10:, [0, 0]] / 2.0**31, atol=1e-6)
        self.assertEqual(subprocess.run(**self.command(track, "flc"), check=True).stdout, track.read_bytes())

    def test_effects_that_only_the_track_before_can_have_go_on(self):
        """At a low rate some are left out, and others do not work at every ratio of the rates."""
        self.preset(False)
        profiles = json.loads((self.box / "profiles.json").read_text())
        plain = profiles["presets"]["p"]["effects"]
        plain["wta_upsampler"].update(taps=131072)
        for name, change, rate, other, freq in (
            ("low-pass", {"quartet_eq": {"enabled": True, "hf": "18k", "strict": True}}, 44100, 22050, 18503),
            ("low-pass", {"quartet_eq": {"enabled": True, "hf": "40k"}}, 88200, 44100, 39503),
            ("room", {"brir": {**plain["brir"], "enabled": True}}, 32000, 96000, 5003),
            ("room", {"brir": {**plain["brir"], "enabled": True}}, 44100, 48000, 5003),
        ):
            profiles["presets"]["p"]["effects"] = {**plain, **change}
            (self.box / "profiles.json").write_text(json.dumps(profiles))
            sound = self.fading(rate, rate, freq)
            whole, first = (self.write(f"{n}.flac", part, rate, "-y", "-sample_fmt", "s32") for n, part in (("whole", np.vstack([sound, np.zeros_like(sound)])), ("first", sound)))
            second = self.write("second.flac", np.zeros((other, 2)), other, "-y", "-sample_fmt", "s16")
            want, got = self.convert(whole), self.convert(second, "--prev-track", self.token(first))
            its, own = (r << (192000 // r).bit_length() - 1 for r in (rate, other))
            want = want[:2 * its]
            if its != own:  # the player goes on at another rate
                want = np.fft.irfft(np.fft.rfft(want, axis=0)[:min(its, own)], 2 * own, axis=0) * own / its
            with self.subTest(name, rate=rate, other=other):
                self.assertGreater(np.abs(want[own - own // 50:own]).max(), 0.05)
                self.assertLess(np.abs(got[:own // 10] - want[own - own // 50:][:own // 10]).max(), 1e-5)

    def test_deemphasis_of_a_track_of_another_rate_goes_on(self):
        """The phase of the filter depends on the rate, and the track before has already been played with its own."""
        self.preset(False)
        profiles = json.loads((self.box / "profiles.json").read_text())
        effects = profiles["presets"]["p"]["effects"]
        effects["wta_upsampler"].update(taps=131072)
        for mode in ("auto_min", "auto_lin"):
            effects["deemphasis"] = {"enabled": True, "mode": mode}
            (self.box / "profiles.json").write_text(json.dumps(profiles))
            for rate, other, marked in ((44100, 88200, False), (44100, 88200, True), (88200, 44100, True)):
                mark = "-metadata", "PRE_EMPHASIS=1"
                sound, silence = self.fading(rate, rate, 5003), np.zeros((rate, 2))
                whole, first = (self.write(f"{name}.flac", part, rate, "-y", "-sample_fmt", "s32", *mark) for name, part in (("whole", np.vstack([sound, silence])), ("first", sound)))
                second = self.write("second.flac", np.zeros((other, 2)), other, "-y", "-sample_fmt", "s16", *(mark if marked else ()))
                want = self.convert(whole)[176400 - 3528:176400 + 3528]
                got = self.convert(second, "--prev-track", self.token(first))[:7056]
                with self.subTest(mode=mode, rate=rate, other=other, marked=marked):
                    self.assertLess(np.abs(got - want).max(), 1e-5)


if __name__ == "__main__":
    unittest.main()
