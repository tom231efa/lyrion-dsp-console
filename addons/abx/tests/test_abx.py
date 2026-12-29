"""Run with: python3 -m unittest discover -s addons/abx/tests   (needs numpy; encoding tests need flac and ffmpeg)."""

import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import wave

import numpy as np

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hifi_abx import audio, catalog, config, lms as lms_module, pipeline_shim, render_job, server, session, stats, transport  # noqa: E402
from hifi_abx.lms import Lms, LmsError  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
MAC = "aa:bb:cc:00:00:01"


class FakeLms:
    """Keeps a play queue the way Lyrion does, for one player."""

    def __init__(self, urls, index=1, mode="play", repeat=0, position=42.0):
        self.urls, self.index, self.mode, self.repeat, self.position = list(urls), index, mode, repeat, position
        self.power, self.down, self.calls = 1, False, []
        self.missing, self.limit, self.synced, self.fail, self.late = set(), 2500, False, "", 0

    online = True

    def call(self, _player, *cmd):
        if self.down or self.fail and self.fail in cmd:
            raise LmsError("down")
        self.calls.append(cmd)
        match cmd:
            case ("playlist", "insert", url, _title):
                for _ in range(max(0, len(self.urls) + 1 - self.limit)):  # what LMS does to a full queue
                    del self.urls[0]
                    self.index -= 1
                self.urls.insert(self.index + 1, url)
            case ("playlist", "repeat", value):
                self.repeat = value
            case ("playlist", "index", n, *rest):
                quiet = len(rest) > 1 and rest[1] and self.mode == "stop"
                self.index, self.power = n, 1
                self.position = rest[2]["timeOffset"] if len(rest) > 2 else 0.0
                self.mode = "stop" if quiet else "play"
            case ("playlist", "delete", n):
                del self.urls[n]
                self.index -= n < self.index
            case ("stop",):
                self.mode = "stop"
            case ("power", value):
                self.power = value
            case _:
                raise AssertionError(cmd)
        return {}

    def status(self, _player):
        if self.down:
            raise LmsError("down")
        track = {"url": self.urls[self.index]} if self.urls else {}
        return {
            "mode": self.mode, "playlist_cur_index": str(self.index), "time": self.position,
            "playlist repeat": self.repeat, "power": self.power, "track": track, "playlist_tracks": len(self.urls),
            **({"sync_master": "other"} if self.synced else {}),
            **self._lag(),
        }

    def _lag(self):
        """Right after a jump LMS repeats the old elapsed time until the player answers."""
        if not self.late:
            return {}
        self.late -= 1
        return {"time": 42.0, "waitingToPlay": 1}

    def players(self):
        if self.down:
            raise LmsError("down")
        return [{"playerid": MAC, "connected": int(self.online)}]

    def queue(self, _player):
        if self.down:
            raise LmsError("down")
        return [u for u in self.urls if u not in self.missing]

    def path_at(self, _player, index):
        return self.urls[index] if 0 <= index < len(self.urls) else ""

    def queue_limit(self):
        return self.limit


class Sandbox(unittest.TestCase):
    """Points every path the add-on uses at a temporary directory."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="abx_test_"))
        self.addCleanup(shutil.rmtree, self.tmp)
        for name in ("CACHE_ROOT", "STATE_ROOT", "WORK_DIR", "PLAY_DIR"):
            patcher = mock.patch.object(config, name, self.tmp / name.lower())
            patcher.start()
            self.addCleanup(patcher.stop)
            getattr(config, name).mkdir()
        self.lms = FakeLms(["file:///m/1.flac", "file:///m/2.flac", "file:///m/3.flac"])
        self.queue = list(self.lms.urls)
        for patcher in (mock.patch.object(config, "MIN_LISTEN_SEC", 0.0), mock.patch.object(transport, "SPACER_HEARD_SEC", 0.0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def transport(self):
        return transport.Transport(self.lms)


class StatsTest(unittest.TestCase):
    def test_exact_values(self):
        self.assertEqual(stats.guess_probability(16, 16), 1 / 65536)
        self.assertEqual(stats.guess_probability(0, 10), 1.0)
        self.assertAlmostEqual(stats.guess_probability(12, 16), 2517 / 65536)
        self.assertEqual([stats.needed(n) for n in (10, 16, 20)], [9, 12, 15])


class TransportTest(Sandbox):
    def test_play_and_give_back(self):
        t = self.transport()
        t.begin(MAC)
        for name in ("a.ogf", "b.ogf"):
            t.play(name)
            self.assertTrue(t.on_clip())
            self.assertEqual([u for u in self.lms.urls if t.is_clip(u)], [t.url_for(name)])
            self.assertEqual(self.lms.repeat, transport.REPEAT_ONE)
        t.restore(resume=True)
        self.assertEqual((self.lms.urls, self.lms.index, self.lms.repeat), (self.queue, 1, 0))
        self.assertEqual((self.lms.mode, self.lms.position), ("play", 42.0))
        self.assertEqual(list(config.STATE_ROOT.iterdir()), [])

    def test_player_that_was_not_playing_stays_silent(self):
        for mode in ("stop", "pause"):
            self.lms = FakeLms(self.queue, mode=mode, repeat=2)
            t = self.transport()
            t.begin(MAC)
            t.play("a.ogf")
            t.restore(resume=True)
            self.assertEqual((self.lms.urls, self.lms.index, self.lms.mode, self.lms.repeat), (self.queue, 1, "stop", 2))

    def test_music_the_user_started_is_left_alone(self):
        t = self.transport()
        t.begin(MAC)
        t.play("a.ogf")
        self.lms.call(MAC, "playlist", "index", 0)
        self.lms.calls.clear()
        t.restore(resume=True)
        self.assertEqual((self.lms.urls, self.lms.index, self.lms.mode), (self.queue, 0, "play"))
        self.assertEqual({c[1] for c in self.lms.calls}, {"delete", "repeat"})

    def test_queue_with_a_track_missing_from_the_library(self):
        self.lms = FakeLms([f"file:///m/{n}.flac" for n in range(8)], index=4)
        self.lms.missing = {"file:///m/1.flac"}
        queue = list(self.lms.urls)
        t = self.transport()
        t.begin(MAC)
        for name in ("a.ogf", "b.ogf"):
            t.play(name)
            self.assertEqual(self.lms.urls[self.lms.index], t.url_for(name))
        t.restore(resume=True)
        self.assertEqual((self.lms.urls, self.lms.index, self.lms.position), (queue, 4, 42.0))

    def test_queue_rearranged_during_the_test(self):
        t = self.transport()
        t.begin(MAC)
        t.play("a.ogf")
        clip = self.lms.urls.pop(2)
        self.lms.urls, self.lms.index = [clip, "file:///m/3.flac", "file:///m/2.flac", "file:///m/1.flac"], 0  # shuffled
        t.restore(resume=True)
        self.assertEqual((self.lms.urls[self.lms.index], self.lms.position, self.lms.mode), ("file:///m/2.flac", 42.0, "play"))
        t.begin(MAC)
        t.play("a.ogf")
        self.lms.urls.remove("file:///m/2.flac")
        self.lms.index -= 1
        t.restore(resume=True)
        self.assertEqual((self.lms.urls, self.lms.mode), (["file:///m/3.flac", "file:///m/1.flac"], "stop"))

    def test_spacer_is_waited_for_until_the_player_answers(self):
        t = self.transport()
        t.begin(MAC)
        with mock.patch.object(transport, "SPACER_LIMIT_SEC", 5.0), mock.patch.object(transport.time, "sleep") as sleep:
            jump = t._jump
            t._jump = lambda name: (jump(name), setattr(self.lms, "late", 3), setattr(self.lms, "position", 1.0))
            t.play("a.ogf", "spacer.ogf")
        self.assertEqual(sleep.call_count, 3)

    def test_previous_clip_is_not_the_silent_transition(self):
        t = self.transport()
        t.begin(MAC)
        t.play("a.ogf")
        previous = self.lms.status(MAC)
        previous["time"] = 2.5
        status = self.lms.status
        with mock.patch.object(self.lms, "status", side_effect=[previous, previous, mock.DEFAULT, mock.DEFAULT], wraps=status), \
                mock.patch.object(transport.time, "sleep") as sleep:
            t.play("b.ogf", "spacer.ogf")
        sleep.assert_called_once()

    def test_full_queue_is_never_touched(self):
        t = self.transport()
        self.lms.limit = 3
        t.begin(MAC)
        with self.assertRaises(LmsError):
            t.play("a.ogf")
        self.assertEqual(self.lms.urls, self.queue)

    def test_joining_a_sync_group_counts_as_taken(self):
        t = self.transport()
        t.begin(MAC)
        t.play("a.ogf")
        self.lms.synced = True
        self.assertFalse(t.on_clip())

    def test_sync_group_is_never_changed_by_start_or_recovery(self):
        t = self.transport()
        self.lms.synced = True
        with self.assertRaises(LmsError):
            t.begin(MAC)
        self.lms.synced = False
        t.begin(MAC)
        t.play("a.ogf")
        self.lms.synced = True
        self.lms.calls.clear()
        with self.assertRaises(LmsError):
            t.play("b.ogf")
        self.assertFalse(transport.recover(self.lms))
        self.assertEqual(self.lms.calls, [])
        self.lms.synced = False
        self.assertTrue(transport.recover(self.lms))
        self.assertEqual(self.lms.urls, self.queue)

    def test_unacknowledged_commands_do_not_count_as_success(self):
        with mock.patch.object(http.client, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            for result in ({"error": "busy", "result": {}}, {}, {"result": None}):
                response.read.return_value = json.dumps(result).encode()
                with self.assertRaises(LmsError):
                    Lms().call(MAC, "playlist", "repeat", 0)

    def test_switched_off_player_stays_off(self):
        t = self.transport()
        t.begin(MAC)
        t.play("a.ogf")
        self.lms.power, self.lms.mode = 0, "stop"
        t.restore(resume=True)
        self.assertEqual((self.lms.power, self.lms.mode, self.lms.urls), (0, "stop", self.queue))

    def test_recovery_after_a_crash_and_an_outage(self):
        t = self.transport()
        t.begin(MAC)
        t.play("a.ogf")
        self.lms.down = True
        self.assertFalse(transport.recover(self.lms))
        self.assertEqual([o.player for o in transport.pending()], [MAC])
        self.lms.down, self.lms.online = False, False
        self.lms.calls.clear()
        self.assertFalse(transport.recover(self.lms))
        self.assertEqual(self.lms.calls, [])
        self.lms.online = True
        self.assertTrue(transport.recover(self.lms))
        self.assertEqual(transport.pending(), [])
        self.assertEqual((self.lms.urls, self.lms.mode), (self.queue, "stop"))

    def test_damaged_restore_file_is_dropped(self):
        path = transport.origin_file(MAC)
        for text in ("", "[]", '{"player": 1}', "\x00"):
            path.write_text(text)
            self.assertIsNone(transport.load_origin(path))
            self.assertFalse(path.exists())


class PipelineEntryTest(unittest.TestCase):
    def test_follows_what_lms_runs_then_known_places(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with mock.patch.object(config, "DSP_ROOT", root), mock.patch.object(config, "LMS_PIPELINE", root / "link"):
                self.assertIsNone(config.pipeline_entry())
                for place, name in (("scripts", "hifi-pipeline.py"), ("bin", "hifi-pipeline"), ("elsewhere", "p")):
                    (root / place / "hifi_pipeline").mkdir(parents=True)
                    (root / place / "hifi_pipeline" / "runner.py").touch()
                    (root / place / name).touch()
                    if place == "elsewhere":
                        (root / "link").symlink_to(root / place / name)
                    self.assertEqual(config.pipeline_entry(), root / place / name)


class CatalogTest(unittest.TestCase):
    def preset(self, mode, on=True):
        return {"effects": {"wta_upsampler": {"enabled": on, "mode": mode}}}

    def test_same_container_as_the_console(self):
        sys.path.insert(0, str(REPO / "web"))
        sys.path.insert(0, str(REPO / "scripts"))
        try:
            from dsp_app.effective_rules import preset_output_container
        except ImportError as exc:
            self.skipTest(str(exc))
        for mode in ("pcm192", "pcm384", "pcm768"):
            for on in (True, False):
                p = self.preset(mode, on)
                self.assertEqual(catalog.container_for(p, 768000), preset_output_container(p))

    def test_dsd_presets_are_marked(self):
        rows = catalog.list_presets({"presets": {"d": self.preset("dsd512"), "p": self.preset("pcm768"), "bad": 3}})
        self.assertEqual([(r["id"], bool(r["why"])) for r in rows], [("d", True), ("p", False)])

    def test_dsd_track_that_would_play_natively(self):
        for mode, on, native, refused in (("pcm768", True, True, False), ("pcm192", False, True, True), ("pcm192", False, False, False)):
            self.assertEqual(catalog.plays_native_dsd(self.preset(mode, on), {"native_dsd": native}), refused)

    def test_only_library_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "lib"
            folders = [f"{tmp}/not mounted", str(lib)]
            lib.mkdir()
            (lib / "月 #1.flac").write_bytes(b"x")
            (Path(tmp) / "secret").write_bytes(b"x")
            (lib / "link.flac").symlink_to(Path(tmp) / "secret")
            path, start, end = catalog.local_file(f"file://{tmp}/lib/%E6%9C%88%20%231.flac#12.5-90", folders)
            self.assertEqual((path.name, start, end), ("月 #1.flac", 12.5, 90.0))
            for url in (f"file://{tmp}/lib/../secret", f"file://{tmp}/lib/link.flac", f"file://{tmp}/lib/no.flac", "http://x/a.flac"):
                with self.assertRaises(catalog.NotReady):
                    catalog.local_file(url, folders)


class MusicFoldersTest(unittest.TestCase):
    def setUp(self):
        self.lms = Lms()
        self.lms.call = mock.Mock(side_effect=lambda *cmd: {"_p2": ["/music", "/音乐 2"] if "mediadirs" in cmd else ""})

    def test_those_that_lms_looks_for_music_in(self):
        for answer, ignored, folders in (
            (["/music", "", None, "/音乐 2"], "", ["/music", "/音乐 2"]), (["/music", "/pictures"], ["/pictures"], ["/music"]),
            ([], [], []), (None, None, []), ("/a", [], []),
        ):
            lms = Lms()
            lms.call = mock.Mock(side_effect=lambda _player, _pref, name, _ask: {"_p2": {"mediadirs": answer, "ignoreInAudioScan": ignored}[name]})
            self.assertEqual(lms.music_folders(), folders)

    def test_asked_once_in_a_while(self):
        with mock.patch.object(lms_module.time, "monotonic", return_value=1000.0) as clock:
            for asked in (1, 2):
                for _ in range(20):
                    self.assertEqual(self.lms.music_folders(), ["/music", "/音乐 2"])
                self.assertEqual(self.lms.call.call_count, 2 * asked)
                clock.return_value += config.LMS_KEEP_SEC

    def test_set_by_hand(self):
        with mock.patch.object(config, "MUSIC_ROOT", "/mnt/mine"):
            self.assertEqual(self.lms.music_folders(), ["/mnt/mine"])
        self.lms.call.assert_not_called()


class ConsoleTest(unittest.TestCase):
    def test_a_page_of_lms_when_it_is_a_plug_in(self):
        code = "from hifi_abx import config; print(config.CONSOLE, config.CONSOLE_PORT)"
        plain = {k: v for k, v in os.environ.items() if not k.startswith("HIFI_")}
        for given, want in (({}, "/dsp/ 80"), ({"HIFI_DSP_SCRIPTS": "/x", "HIFI_ABX_LMS_PORT": "9001"}, "/plugins/HiFiDSPCaps/panel/ 9001")):
            env = dict(plain, PYTHONPATH=str(Path(config.__file__).parents[1]), PYTHONDONTWRITEBYTECODE="1", **given)
            done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(done.stdout.strip(), want)


class ShimTest(unittest.TestCase):
    def test_every_moved_path_exists_in_the_pipeline(self):
        code = (
            "import sys, runpy; sys.argv = ['x', '/nonexistent/private', '--help'];"
            "runpy.run_module('hifi_abx.pipeline_shim', run_name='__main__')"
        )
        env = dict(os.environ, HIFI_DSP_DATA=str(REPO), HIFI_DSP_SCRIPTS=str(REPO / "scripts"), PYTHONPATH=str(Path(pipeline_shim.__file__).parents[1]), PYTHONDONTWRITEBYTECODE="1")
        done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--preset", done.stdout)


@unittest.skipUnless(shutil.which("flac") and shutil.which("ffmpeg"), "needs flac and ffmpeg")
class AudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="abx_test_"))
        self.addCleanup(shutil.rmtree, self.tmp)

    def clip(self, x, rate, name="in.wav", start=0.0, seconds=1.0):
        path = self.tmp / name
        ints = np.rint(x * 2**23).astype("<i4")
        with wave.open(str(path), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(3)
            w.setframerate(rate)
            w.writeframes(ints.view(np.uint8).reshape(-1, 2, 4)[:, :, :3].tobytes())
        return audio.Clip(path, start, seconds), ints

    def decode(self, path):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s32le", "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, "<i4").reshape(-1, 2) >> 8

    def test_full_scale_997_hz_reads_minus_3_lkfs_per_channel(self):
        for rate in (44100, 192000, 768000):
            t = np.arange(rate * 2) / rate
            x = np.stack([np.sin(2 * np.pi * 997 * t) * (1 - 2**-23), np.zeros_like(t)], 1)
            clip, _ = self.clip(x, rate, seconds=2.0)
            self.assertAlmostEqual(clip.loudness_db(), -3.01, delta=0.01)

    def test_matching_levels_and_equal_files(self):
        rng = np.random.default_rng(3)
        rate = 192000
        noise = rng.normal(0, 0.05, (rate * 2, 2))
        loud, quiet = self.clip(noise * 1.7, rate, "l.wav", seconds=2)[0], self.clip(noise[:, ::-1] * 0.9, rate, "q.wav", seconds=2)[0]
        gains = audio.matching_gains(loud.loudness_db(), quiet.loudness_db())
        self.assertLess(gains[0], 0)
        self.assertEqual(gains[1], 0)
        self.assertEqual(audio.matching_gains(-20.0, -14.0), (0.0, -6.0))
        out = []
        for clip, gain in ((loud, gains[0]), (quiet, gains[1])):
            path = self.tmp / f"{gain}.ogf"
            audio.encode(clip, path, gain, 0.03)
            out.append((path.stat().st_size, 10 * np.log10(np.mean(self.decode(path).astype(float) ** 2))))
        self.assertEqual(out[0][0], out[1][0])
        self.assertAlmostEqual(out[0][1], out[1][1], delta=0.05)

    def test_sixteen_bit_side_is_not_smaller(self):
        rng = np.random.default_rng(5)
        rate, sizes = 44100, []
        coarse = np.rint(rng.normal(0, 0.05, (rate, 2)) * 2**15) / 2**15
        for name, x in (("16", coarse), ("24", rng.normal(0, 0.05, (rate, 2)))):
            clip, _ = self.clip(x, rate, name + ".wav")
            clip.loudness_db()
            audio.encode(clip, self.tmp / (name + ".ogf"), 0.0, 0.03)
            sizes.append((self.tmp / (name + ".ogf")).stat().st_size)
        self.assertEqual(*sizes)
        audio.encode(clip, self.tmp / "lead.ogf", 0.0, 0.03, 0.5)
        got = self.decode(self.tmp / "lead.ogf")
        self.assertEqual((len(got), int(np.abs(got[: rate // 2]).max())), (rate + rate // 2, 0))
        audio.encode_silence(self.tmp / "s.ogf", 96000, 1.0)
        self.assertEqual(self.decode(self.tmp / "s.ogf").shape, (96000, 2))

    def test_spacer_rate_is_never_one_of_the_two(self):
        for rates, limit, want in (({44100, 705600}, 768000, 96000), ({48000, 768000}, 768000, 88200), ({96000, 192000}, 192000, 88200), ({44100, 88200}, 88200, 48000)):
            self.assertEqual(render_job._spacer_rate(rates, limit), want)

    def test_unchanged_side_is_bit_exact_between_the_fades(self):
        rng = np.random.default_rng(4)
        rate = 44100
        clip, ints = self.clip(rng.uniform(-0.99, 0.99, (rate * 2, 2)), rate, start=0.5, seconds=1.0)
        clip.loudness_db()
        audio.encode(clip, self.tmp / "o.ogf", 0.0, 0.03)
        got, want, fade = self.decode(self.tmp / "o.ogf"), ints[rate // 2:rate // 2 + rate], round(0.03 * rate)
        self.assertEqual(len(got), rate)
        np.testing.assert_array_equal(got[fade:-fade], want[fade:-fade])
        self.assertEqual(int(np.abs(got[[0, -1]]).max()), 0)

    def test_silence_and_short_audio_are_refused(self):
        clip, _ = self.clip(np.zeros((44100, 2)), 44100)
        with self.assertRaises(audio.ClipError):
            clip.loudness_db()
        with self.assertRaises(audio.ClipError):
            audio.Clip(self.tmp / "in.wav", 0.5, 1.0)


class SessionTest(Sandbox):
    def test_short_track_only_accepts_clips_that_fit(self):
        manager = session.Manager(self.lms)
        profiles = {"presets": {"a": {}, "b": {}}}
        player = {"id": MAC, "name": "P", "why": "", "track": {"title": "T", "duration": 12, "position": 7},
                  "job": {"native_dsd": False, "max_rate": 192000}}
        with mock.patch.object(catalog, "read_json", return_value=profiles), \
                mock.patch.object(catalog, "list_players", return_value=[player]), \
                mock.patch.object(manager, "_prepare_files") as prepare, mock.patch.object(threading.Thread, "start"):
            with self.assertRaises(catalog.NotReady):
                manager.start(MAC, "a", "b", 15, 10, None)
            prepare.assert_not_called()
            self.assertEqual(manager.view()["phase"], "idle")
            manager.start(MAC, "a", "b", 10, 10, None)
            self.assertEqual(prepare.call_args.args[0]["start"], 1.4)

    def begin(self, trials=10, rates=(1, 1)):
        m = session.Manager(self.lms)
        for name in ("a", "b", "spacer"):
            (config.WORK_DIR / f"{name}.ogf").write_text(name)
        m._test = session.Test(MAC, "P", "T", {"a": "A", "b": "B"}, 10, trials, 0.0, phase="testing", rates=dict(zip("ab", rates)), gains={"a": 0, "b": 0})
        m._next_trial(m._test)
        return m

    def playing(self):
        return (config.PLAY_DIR / self.lms.urls[self.lms.index].rsplit("/", 1)[1]).read_text()

    def test_full_run_scores_and_never_leaks(self):
        m = self.begin()
        names = set()
        for n in range(10):
            if n == 0:
                with self.assertRaises(catalog.NotReady):
                    m.answer("a", 1)
            m.play("x")
            names.add(self.lms.urls[self.lms.index])
            x = self.playing()
            self.assertEqual(x, m._test.truth)
            seen = m.view()
            self.assertEqual(set(seen), {"phase", "notice", "player", "track", "names", "seconds", "start", "trials", "trial", "heard_x", "now", "rates"})
            m.answer(x if n else ("b" if x == "a" else "a"), n + 1)
        done = m.view()
        self.assertEqual((done["phase"], done["result"]["correct"]), ("done", 9))
        self.assertEqual(len(names), 10)
        self.assertEqual((self.lms.urls, self.lms.mode, self.lms.repeat), (self.queue, "play", 0))
        self.assertFalse(config.WORK_DIR.exists() or config.PLAY_DIR.exists())

    def test_x_is_a_fair_coin_each_time(self):
        m = self.begin()
        draws = "".join((m._next_trial(m._test), m._test.truth)[1] for _ in range(4000))
        self.assertLess(abs(draws.count("a") - 2000), 200)
        self.assertLess(abs(sum(a == b for a, b in zip(draws, draws[1:])) - 2000), 200)

    def test_stopping_early_gives_no_score(self):
        m = self.begin()
        m.play("x")
        m.answer("a", 1)
        m.finish()
        self.assertEqual((m.view()["result"]["complete"], "correct" in m.view()["result"]), (False, False))
        m.finish()
        self.assertEqual(m.view()["phase"], "idle")

    def test_double_click_counts_once(self):
        m = self.begin()
        m.play("x")
        m.answer("a", 1)
        with self.assertRaises(catalog.NotReady):
            m.answer("a", 1)
        with mock.patch.object(config, "MIN_LISTEN_SEC", 1.0), self.assertRaises(catalog.NotReady):
            m.answer("a", 2)
        self.assertEqual(m.view()["trial"], 2)

    def test_uneven_rates_always_go_through_the_spacer(self):
        for rates, extra in (((1, 1), 0), ((1, 2), 1)):
            m = self.begin(rates=rates)
            for which in "aabx":
                self.lms.calls.clear()
                m.play(which)
                self.assertEqual(sum(c[1] == "insert" for c in self.lms.calls), 1 + extra)
                self.assertEqual(self.playing(), m._test.truth if which == "x" else which)
                self.assertEqual(len(self.lms.urls), len(self.queue) + 1)
            m.finish()
            self.assertEqual(self.lms.urls, self.queue)
            for d in (config.WORK_DIR, config.PLAY_DIR):
                d.mkdir()

    def test_unheard_spacer_does_not_start_x_or_count_it_as_heard(self):
        m = self.begin(rates=(44100, 176400))
        self.lms.late = 10
        with mock.patch.object(transport, "SPACER_LIMIT_SEC", 4), mock.patch("sys.stderr"), \
                mock.patch.object(transport.time, "monotonic", side_effect=[0, 1, 5, 6]), \
                mock.patch.object(transport.time, "sleep"), self.assertRaises(catalog.NotReady):
            m.play("x")
        self.assertEqual(self.playing(), "spacer")
        self.assertFalse(m.view()["heard_x"])
        self.lms.late = 0
        m.play("x")
        self.assertTrue(m.view()["heard_x"])
        m.finish()
        self.assertEqual((self.lms.urls, self.lms.index, self.lms.position), (self.queue, 1, 42.0))

    def test_failed_renderer_releases_session_without_touching_player(self):
        m = self.begin()
        m._test.phase = "preparing"
        with mock.patch.object(subprocess, "Popen", side_effect=OSError("no process")), mock.patch("sys.stderr"):
            m._run_render(m._test)
        self.assertEqual(m.view()["phase"], "idle")
        self.assertTrue(m.view()["notice"])
        self.assertEqual(self.lms.calls, [])

    def test_failed_play_can_be_repeated(self):
        for step in ("insert", "index", "delete"):
            self.lms.repeat = 2
            m = self.begin()
            if step == "delete":
                m.play("a")
            self.lms.fail = step
            with mock.patch("sys.stderr"), self.assertRaises(catalog.NotReady):
                m.play("b")
            self.lms.fail = ""
            m.tick()
            self.assertEqual((m.view()["phase"], m.view()["now"]), ("testing", ""))
            m.play("b")
            self.assertEqual(self.playing(), "b")
            m.finish()
            self.assertEqual((self.lms.urls, self.lms.mode, self.lms.position, self.lms.repeat), (self.queue, "play", 42.0, 2))
            for d in (config.WORK_DIR, config.PLAY_DIR):
                d.mkdir()

    def test_service_stays_until_a_lost_player_is_handed_back(self):
        m = self.begin()
        m.play("a")
        self.lms.down = True
        m._acted -= config.SESSION_IDLE_SEC + 1
        with mock.patch("sys.stderr"):
            m.tick()
        m._seen -= 10 * config.SERVICE_IDLE_SEC
        self.assertEqual((m.view()["phase"], m.idle_for()), ("idle", 0.0))
        self.lms.down = False
        m.tick()
        self.assertEqual((self.lms.urls, self.lms.mode, self.lms.repeat), (self.queue, "stop", 0))
        self.assertGreater(m.idle_for(), config.SERVICE_IDLE_SEC)

    def test_player_taken_over_or_abandoned(self):
        m = self.begin()
        m.play("a")
        self.lms.call(MAC, "playlist", "index", 3)
        m.tick()
        self.assertEqual((m.view()["phase"], self.lms.mode), ("idle", "play"))
        self.assertTrue(m.view()["notice"])
        self.assertEqual(self.lms.urls, self.queue)
        for d in (config.WORK_DIR, config.PLAY_DIR):
            d.mkdir()
        m = self.begin()
        m.play("a")
        m._acted -= config.SESSION_IDLE_SEC + 1
        m.tick()
        self.assertEqual((m.view()["phase"], self.lms.mode, self.lms.urls), ("idle", "stop", self.queue))


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.manager = mock.Mock()
        self.manager.view.return_value = {"phase": "idle"}
        language = mock.Mock(**{"now.return_value": "en"})
        handler = type("H", (server.Handler,), {"manager": self.manager, "language": language})
        self.httpd = server.Server(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def ask(self, method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        conn.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def test_page_and_unknown_paths(self):
        for path in ("/", "/abx.css", "/abx.js"):
            resp, data = self.ask("GET", path)
            self.assertEqual((resp.status, bool(data)), (200, True))
            self.assertIn("default-src 'none'", resp.getheader("Content-Security-Policy"))
        for path in ("/../server.py", "/static/abx.js", "//etc/passwd"):
            self.assertEqual(self.ask("GET", path)[0].status, 404)

    def test_foreign_and_malformed_posts_do_nothing(self):
        kind = "application/json"
        bad = [
            (dict(Content_Type="text/plain"), "{}", 403), (dict(Content_Type=kind, Sec_Fetch_Site="cross-site"), "{}", 403),
            (dict(Content_Type=kind), "[]", 400), (dict(Content_Type=kind), "{", 400), (dict(Content_Type=kind), "x" * 5000, 403),
        ]
        for headers, body, code in bad:
            self.assertEqual(self.ask("POST", "/api/finish", body, **headers)[0].status, code)
        self.manager.finish.assert_not_called()
        self.assertEqual(self.ask("POST", "/api/finish", "{}", Content_Type=kind)[0].status, 200)
        self.manager.finish.assert_called_once()

    def test_faults_become_messages(self):
        for exc, code in ((catalog.NotReady("x"), 409), (LmsError("x"), 502), (RuntimeError("x"), 500)):
            self.manager.options.side_effect = exc
            with mock.patch.object(server.traceback, "print_exc"), mock.patch("sys.stderr"):
                resp, data = self.ask("GET", "/api/options")
            self.assertEqual((resp.status, "error" in json.loads(data)), (code, True))


if __name__ == "__main__":
    unittest.main()
