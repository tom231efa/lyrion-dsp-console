#!/usr/bin/env python3
"""The CamillaDSP extension: with a stand-in for the program, and with the real one where it is installed, which also needs
PyYAML, numpy, FFmpeg and the engine (HYPER_SINC).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_camilla
"""

from array import array
import datetime
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from tests import test_effect_schema as schema, test_pipeline
from tests.test_effect_rules import PERL
from tests.test_effect_schema import web_constants
from hifi_pipeline import camilla, route_plan
from tests.test_engine import np
from tests.test_live_text import lms_bridge

constants = schema.pipe_constants
JSON_IS_YAML = types.SimpleNamespace(safe_load=json.load, safe_dump=lambda cfg, sort_keys: json.dumps(cfg))
# Its title says what comes out of it for a sample in a channel: [[frames later, channel, gain], ...] for each channel.
PROGRAM = """#!%(python)s
import array, json, sys
assert sys.argv[1:3] == ["-l", "error"]
text = open(sys.argv[3]).read()
with open(sys.argv[0] + ".asked", "a") as f:
    f.write(text + "\\n")
def error(what, code=101):
    sys.stderr.write(what)
    sys.exit(code)
if "%(broken)s":
    error("libasound.so.2: cannot open shared object file\\n", 127)
if '"format": "%(word)s"' not in text:
    error("2027-01-01 00:18:08.25 \\033[38;5;196mERROR\\033[0m [src/bin.rs:939] Invalid config file!\\ndevices: unknown variant `%(other)s`, expected one of `%(word)s`\\n")
if "wrong" in text:
    error("2027-01-01 00:18:08.25 \\033[38;5;196mERROR\\033[0m [camilladsp::engine] <src/engine.rs:338> filters: nothing is called wrong\\n")
plan = json.loads(text)
for one in plan.get("filters", {}).values():
    if one["parameters"].get("freq", 0) * 2 >= plan["devices"]["samplerate"]:
        error("2027-01-01 00:18:08.25 \\033[38;5;196mERROR\\033[0m [camilladsp::engine] <src/engine.rs:338> Frequency must be < samplerate/2\\n")
for step in plan.get("pipeline", []):
    for name in step["names"] if step["type"] == "Filter" else []:
        if name not in plan.get("filters", {}):
            error(f"2027-01-01 00:18:08.25 \\033[38;5;196mERROR\\033[0m [camilladsp::engine] <src/engine.rs:338> Use of missing filter '{name}'\\n")
if "crash" in text:
    error("\\nthread '<unnamed>' (51) panicked at src/fftconv.rs:154:14:\\nnot a number\\nnote: run with RUST_BACKTRACE=1\\n", 0)
sound = sys.stdin.buffer.read()
does = json.loads(plan.get("title") or "[[[0, 0, 1]], [[0, 1, 1]]]")
given, at = [], -1
while (at := sound.find(b"\x50\x3f", at + 1)) >= 0:  # where there is an impulse
    given.append((at // 8, 2.0**-10))
assert len(given) == 2
heard = array.array("d", bytes(len(sound)))
for at, value in given:
    for later, channel, gain in does[at %% 2]:
        if (at // 2 + later) * 2 + channel < len(heard):
            heard[(at // 2 + later) * 2 + channel] += value * gain
sys.stdout.buffer.write(heard.tobytes())
"""


def wave(rate, frames=8):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + frames * 2, b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16, b"data", frames * 2) + b"\1" * frames * 2


class CheckTest(unittest.TestCase):
    cases = 0

    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)
        self.path, self.program = self.box / "c.yml", self.box / "camilladsp"
        self.item = {"id": "camilladsp", "name": "C", "engine": "camilladsp", "config": {"config_yml": str(self.path)}}
        for patch in (mock.patch.dict("sys.modules", yaml=JSON_IS_YAML), mock.patch.object(constants, "CAMILLADSP", str(self.program)),
                      mock.patch.object(constants, "CACHE_DIR", str(self.box / "cache")), mock.patch.object(camilla, "why_not", lambda path: "is cut short" if "half" in path else "")):
            patch.start()
            self.addCleanup(patch.stop)
        self.install()

    def install(self, word="F64_LE", broken=""):
        self.program.write_text(PROGRAM % {"python": sys.executable, "word": word, "other": {"F64_LE": "FLOAT64LE", "FLOAT64LE": "F64_LE"}[word], "broken": broken})
        self.program.chmod(0o755)

    def asked(self):
        """The configurations that the program has been run with since the last look."""
        log = Path(f"{self.program}.asked")
        said = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        log.unlink(missing_ok=True)
        return said

    def effects(self, rate=96000, **more):
        fx = schema.effect_resolver.resolve_active_effects({"camilladsp": {"enabled": True}, **more}, [self.item, *(
            e for e in web_constants.DEFAULT_EFFECTS_CATALOG["effects"] if e["id"] in more)], "", "", False, rate, False)
        fx.apply_rate_eligibility(rate, rate)
        return fx

    def used(self, rate=96000):
        """Rate and channels of the filter that the engine is given, or what the log says; the page has to agree with it."""
        with mock.patch.object(constants, "tell") as said:
            fx = self.effects(rate)
        self.assertEqual((fx.needs_auto_headroom(), said.call_count), (bool(fx.conv_wav), not fx.conv_wav))
        if lms_bridge and rate == 96000:
            out = lms_bridge.summarize_effect_status(self.item)
            self.assertEqual((out["configured"], out["config_hint"]), (True, str(self.path)) if fx.conv_wav else (False, ""))
        if not fx.conv_wav:
            return said.call_args[0][0]
        data = Path(fx.conv_wav).read_bytes()
        self.assertEqual((data[:4], int.from_bytes(data[4:8], "little") + 8, int.from_bytes(data[40:44], "little") + 44), (b"RIFF", len(data), len(data)))
        frames = array("d", data[44:])
        return struct.unpack("<HHI", data[20:28]), frames[::2], frames[1::2]

    def test_a_configuration_that_cannot_be_used_is_no_effect(self):
        self.assertIn("is not there", self.used())
        for content in ("devices: [", "", "[]", "null", '{"devices": 5}', '{"pipeline": 5}', '{"pipeline": [{"type": "Filter", "names": ["a"]}], "filters": {"a": 1}}',
                        '{"pipeline": [{"type": "Filter", "names": ["a"]}], "filters": {"a": {"parameters": {"filename": 5}}}}'):
            with self.subTest(content):
                self.path.write_text(content)
                self.assertIn("cannot be used", self.used())
        for title, why in (("wrong", "is refused by CamillaDSP (filters: nothing is called wrong)"), ("crash", "is refused by CamillaDSP (not a number)"),
                           ("[[], []]", "makes no sound"), ("[[[0, 0, 1]], [[0, 0, 1]]]", "mixes the channels"), ("[[[0, 0, 1], [9, 1, 2e-6]], [[0, 1, 1]]]", "mixes the channels"),
                           (json.dumps([[[n * 30000, 0, 1] for n in range(50)], [[0, 1, 1]]]), "rings for more than twelve seconds")):
            for word in ("F64_LE", "FLOAT64LE"):
                with self.subTest(title, word=word):
                    self.install(word)
                    self.path.write_text(json.dumps({"title": title}))
                    self.assertIn(why, self.used())
        self.path.write_text('{"pipeline": [{"type": "Processor", "name": "c"}]}')
        self.assertIn("has a processor", self.used())
        self.path.write_text('{"pipeline": [{"type": "Processor", "name": "c", "bypassed": true}]}')
        self.assertIsInstance(self.used(), tuple)
        self.install(broken="yes")
        self.assertIn("cannot open shared object file", self.used())
        self.program.chmod(0o644)
        self.assertIn("cannot be used", self.used())
        self.install()
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("camilladsp", 20)):
            self.assertIn("cannot be used", self.used())
        (self.box / "cache").rename(self.box / "old")
        (self.box / "cache").write_text("in the way")
        self.assertIn("cannot be used", self.used())
        self.program.unlink()
        self.assertIn("needs CamillaDSP", self.used())
        self.path.unlink()
        os.mkfifo(self.path)  # that nobody writes into
        self.assertIn("is not there", self.used())

    def test_the_filter_is_what_comes_out(self):
        self.path.write_text(json.dumps({"title": "[[[0, 0, 0.5], [5, 0, -3]], [[700, 1, 0.1]]]"}))
        for word in ("F64_LE", "FLOAT64LE"):
            self.install(word)
            about, left, right = self.used()
            self.assertEqual(about, (3, 2, 96000))
            self.assertEqual([[(at, value) for at, value in enumerate(one) if value] for one in (left, right)], [[(0, 0.5), (5, -3.0)], [(700, 0.1)]])
            self.assertEqual(len(left), 701)  # no silence behind it, which every track would end with
        for late, tries in ((70000, 1), (90000, 2), (300000, 3), (600000, 4)):  # a second is enough for most
            self.asked()
            self.path.write_text(json.dumps({"devices": {"samplerate": 96000}, "title": json.dumps([[[n, 0, 1e-3] for n in range(late, 0, -30000)], [[0, 1, 1]]])}))
            self.assertEqual(self.used()[1][late], 1e-3)
            self.assertEqual(len(self.asked()), tries * 2)  # with the other name first

    def test_an_echo_that_comes_late(self):
        """A file tells how long to listen, or silence ahead of its last echo would pass for the end."""
        (self.box / "long.wav").write_bytes(wave(48000, 60000))
        self.path.write_text(json.dumps({"filters": {"a": {"type": "Conv", "parameters": {"type": "Wav", "filename": "long.wav"}}}, "pipeline": [{"type": "Filter", "names": ["a"]}],
                                         "title": "[[[0, 0, 1], [59000, 0, 0.5]], [[0, 1, 1], [59000, 1, 0.5]]]"}))
        about, left, right = self.used()
        self.assertEqual((about[2], left[59000], right[59000]), (48000, 0.5, 0.5))

    def test_what_is_kept_of_the_configuration(self):
        """The filters that play, and nothing that was meant for a sound card."""
        real = self.box / "real"
        real.mkdir()
        (self.box / "x.raw").write_bytes(b"x")
        (real / "c.yml").write_text(json.dumps({
            "description": "D", "devices": {"samplerate": 44100, "chunksize": 2048, "capture_samplerate": 44100, "resampler": {"type": "Synchronous"}, "silence_threshold": -60,
                                            "silence_timeout": 3, "stop_on_rate_change": True, "volume_limit": -6, "playback": {"type": "Alsa", "channels": 8}},
            "filters": {"b": {"type": "Conv", "parameters": {"type": "Raw", "filename": "../x.raw"}}, "d": {"type": "Gain", "parameters": {"gain": -6}}, "fader": {"type": "Volume", "parameters": {"fader": "Aux1", "limit": -10.0}},
                        "noise": {"type": "Dither", "parameters": {"bits": 16}}, "limit": {"type": "Limiter", "parameters": {"clip_limit": -65.0}}, "unused": {"type": "Conv", "parameters": {"filename": "gone.wav"}}},
            "pipeline": [{"type": "Filter", "names": ["b", "d", "noise", "limit", "fader"]}]}))
        self.path.symlink_to(real / "c.yml")
        for word in ("F64_LE", "FLOAT64LE"):
            self.install(word)
            self.used()
            got = self.asked()[-1]
            self.assertEqual(got.pop("devices"), {"samplerate": 44100, "chunksize": 8192, "capture": {"type": "Stdin", "channels": 2, "format": word}, "playback": {"type": "Stdout", "channels": 2, "format": word}})
            self.assertEqual(got.pop("filters"), {"b": {"type": "Conv", "parameters": {"type": "Raw", "filename": f"{real.resolve()}/../x.raw"}}, "d": {"type": "Gain", "parameters": {"gain": -6}},
                                                  **{name: {"type": "Gain", "parameters": {"gain": gain, "inverted": False, "mute": False}} for name, gain in (("noise", 0.0), ("limit", 0.0), ("fader", -10.0))}})
            self.assertEqual(got, {"description": "D", "pipeline": [{"type": "Filter", "names": ["b", "d", "noise", "limit", "fader"]}]})

    def test_the_rate_that_it_runs_at(self):
        long = wave(48000)
        for name, data in {"48.wav": wave(48000), "44.wav": wave(44100), "r96000.wav": wave(96000), "r44100.wav": wave(44100), "t96000.raw": b"1", "u44100.raw": b"1", "u96000.raw": b"1", "half.wav": long, "u44100.wav": wave(44100), "u48000.wav": wave(48000),
                           "khz.wav": wave(48, 48 * 61), "none.wav": wave(0), "bit.wav": wave(48000 + 2**24), "song.wav": wave(8000, 8000 * 61), "odd.wav": b"RIFF", "late.wav": long[:12] + b"bext" + struct.pack("<I", 5001) + bytes(5002) + long[12:]}.items():
            (self.box / name).write_bytes(data)
        wav, raw = (lambda *names, kind=kind: [{"type": "Conv", "parameters": {"type": kind, "filename": name}} for name in names] for kind in ("Wav", "Raw"))
        free, values, peak, high = ({"type": "Biquad", "parameters": {"type": "Free", "b0": 1}}, {"type": "Conv", "parameters": {"type": "Values", "values": [1]}},
                                    {"type": "Biquad", "parameters": {"type": "Peaking", "freq": 60}}, {"type": "Biquad", "parameters": {"type": "Lowpass", "freq": 22030}})
        samples = {"type": "Delay", "parameters": {"delay": 1, "unit": "samples"}}
        for filters, rate, want in (
            ([], 96000, 96000), ([], 352800, 352800), (wav("48.wav"), 96000, 48000), (wav("r$samplerate$.wav"), 96000, 96000), (wav("r$samplerate$.wav"), 48000, 44100),
            (raw("t$samplerate$.raw"), 96000, 96000), (raw("t96000.raw"), 96000, 44100), (wav("odd.wav"), 96000, 44100), (wav("none.wav"), 96000, 44100), (wav("late.wav"), 96000, 48000),
            (wav("48.wav", "r$samplerate$.wav"), 96000, "different sample rates"), (wav("48.wav") + [free], 48000, "different sample rates"), (wav("44.wav") + [free], 48000, 44100),
            (wav("gone.wav"), 96000, f"needs {self.box}/gone.wav"), (raw("t$samplerate$.raw"), 48000, f"needs {self.box}/t44100.raw"), (wav("half.wav"), 96000, "which is cut short"),
            (wav("khz.wav"), 96000, "rate of 48 Hz"), (wav("bit.wav"), 96000, "rate of 16825216 Hz"), (wav("song.wav"), 96000, "too long for a filter"),
            # What does not tell its rate was made for that of the configuration, and takes the other files along.
            *(([one, peak], 96000, 44100) for one in (free, values, {"type": "DiffEq", "parameters": {"b": [1]}})), (wav("48.wav") + [samples], 96000, 48000),
            (wav("r$samplerate$.wav") + raw("t96000.raw"), 96000, 44100), (raw("u$samplerate$.raw", "t96000.raw"), 96000, 44100),
            (raw("t$samplerate$.raw", "u96000.raw"), 96000, f"needs {self.box}/t44100.raw"),
            # A track may have no room for a frequency that the configuration has room for.
            ([high], 44100, 44100), ([high], 96000, 96000), ([high], 32000, 44100), ([{**high, "parameters": {"freq": 50000}}], 44100, "Frequency must be"),
        ):
            with self.subTest(filters, rate=rate):
                made, why = self.room({str(n): one for n, one in enumerate(filters)}, rate=rate)
                if isinstance(want, str):
                    self.assertIn(want, why)
                else:
                    last = self.asked()[-1]
                    self.assertEqual((struct.unpack("<I", Path(made).read_bytes()[24:28])[0], last["devices"]["samplerate"]), (want, want))
                    files = [one["parameters"]["filename"] for one in last["filters"].values() if "filename" in one["parameters"]]
                    self.assertEqual(files, [f"{self.box}/{one['parameters']['filename']}".replace("$samplerate$", str(want)) for one in filters if "filename" in one["parameters"]])
        os.mkfifo(self.box / "pipe.wav")  # that nobody writes into
        self.assertIn("pipe.wav", self.room({"a": wav("pipe.wav")[0]})[1])

    def room(self, filters, steps=(), rate=96000, made_for=44100):
        """The filter for these, and what the log says."""
        steps = steps or [{"type": "Filter", "names": list(filters)}]
        self.cases += 1  # none is in the cache
        self.path.write_text(json.dumps({"description": str(self.cases), "devices": {"samplerate": made_for}, "filters": filters, "pipeline": steps}))
        with mock.patch.object(constants, "tell") as said:
            return self.effects(rate).conv_wav, said.call_args[0][0] if said.called else ""

    def test_filters_that_are_named_after_a_rate(self):
        """Each is for its own rate, and tracks of another one have the one of the configuration."""
        (self.box / "a.raw").write_bytes(b"1")
        raw = {"type": "Conv", "parameters": {"type": "Raw", "filename": "a.raw"}}
        for one in (raw, {"type": "Gain", "parameters": {"gain": -1}}):
            for rate, want in ((44100, 44100), (96000, 96000), (192000, 44100)):
                with self.subTest(one["type"], rate=rate):
                    self.assertTrue(self.room({"f44100": one, "f96000": one}, [{"type": "Filter", "names": ["f$samplerate$"]}, {"type": "Mixer", "name": "m$channels$"}], rate)[0])
                    last = self.asked()[-1]
                    self.assertEqual((last["devices"]["samplerate"], list(last["filters"]), last["pipeline"][0]["names"], last["pipeline"][1]["name"]), (want, [f"f{want}"], [f"f{want}"], "m2"))
        self.assertIn("Use of missing filter 'f44100'", self.room({"f22050": raw}, [{"type": "Filter", "names": ["f$samplerate$"]}])[1])

    def test_a_step_that_is_switched_off_does_not_count(self):
        (self.box / "48.wav").write_bytes(wave(48000))
        gone, used = ({"type": "Conv", "parameters": {"type": "Wav", "filename": name}} for name in ("gone.wav", "48.wav"))
        off = [{"type": "Filter", "names": ["gone"], "bypassed": True}, {"type": "Processor", "name": "p", "bypassed": True}, {"type": "Filter", "names": ["used"], "bypassed": None}]
        self.assertTrue(self.room({"gone": gone, "used": used}, off)[0])
        last = self.asked()[-1]
        self.assertEqual((last["pipeline"], list(last["filters"]), last["devices"]["samplerate"]), ([off[2]], ["used"], 48000))

    def test_the_page_asks_whether_some_tracks_have_it(self):
        for name in ("t44100.raw", "s48000.raw"):
            (self.box / name).write_bytes(b"1")
        for name, made_for, want in (("t", 192000, True), ("s", 192000, True), ("t", "$samplerate$", True), ("t", 0, True), ("gone", 192000, False)):
            with self.subTest(name, made_for=made_for):  # and then all have it
                made = self.room({"a": {"type": "Conv", "parameters": {"type": "Raw", "filename": name + "$samplerate$.raw"}}}, made_for=made_for)[0]
                self.assertEqual((bool(camilla.room_of(str(self.path))[0]), bool(made)), (want, want))

    def test_a_time_in_samples_is_the_same_at_every_rate(self):
        """Those are of the configuration, or of the rate that the filter is named after. What is no number is left to CamillaDSP."""
        for given, want in (*(({**one, "delay": 441}, {**one, "delay": 960}) for one in ({"unit": "samples"}, {"delay_unit": "samples"}, {"unit": "samples", "subsample": True})),
                            ({"attack": 441, "attack_unit": "samples", "release": 3, "release_unit": "s"}, {"attack": 960, "attack_unit": "samples", "release": 3, "release_unit": "s"}),
                            *((one, one) for one in ({"delay": 2, "unit": "mm"}, {"unit": "samples"}, {"dely": 1, "unit": "samples"}, {"delay": "10,5", "unit": "samples"}, {"delay": True, "unit": "samples"}))):
            self.assertTrue(self.room({"a": {"type": "Delay", "parameters": given}})[0])
            self.assertEqual((last := self.asked()[-1])["filters"]["a"]["parameters"], want)
            self.assertEqual(last["devices"]["samplerate"], 96000)
        self.assertTrue(self.room({"d96000": {"type": "Delay", "parameters": {"delay": 960, "unit": "samples"}}}, [{"type": "Filter", "names": ["d$samplerate$"]}])[0])
        self.assertEqual(self.asked()[-1]["filters"]["d96000"]["parameters"]["delay"], 960)
        for made_for, want in ((0, 1), ("$samplerate$", 1), (48000, 2)):  # without one, it is that of the track
            self.room({"a": {"type": "Delay", "parameters": {"delay": 1, "unit": "samples"}}}, made_for=made_for)
            self.assertEqual(self.asked()[-1]["filters"]["a"]["parameters"]["delay"], want)

    def test_a_refusal_is_not_asked_for_again(self):
        """With the same filters at the same rate."""
        for one, runs in (({"type": "Biquad", "parameters": {"type": "Free", "freq": 90000}}, 1), ({"type": "Biquad", "parameters": {"type": "Lowpass", "freq": 90000}}, 3)):
            self.assertIn("Frequency must be", self.room({"a": one})[1])
            self.assertEqual(len(self.asked()), runs)

    def test_a_name_that_yaml_takes_for_a_date(self):
        day = datetime.date(2024, 1, 1)
        text = {"filters": {day: {"type": "Gain", "parameters": {"gain": -1}}}, "pipeline": [{"type": "Filter", "names": [day]}]}
        plan = camilla._plan(text, "/", 96000, 44100)
        self.assertEqual((list(plan[0]["filters"]), plan[0]["pipeline"][0]["names"], plan[1]), ([day], [day], 96000))

    def test_it_runs_once_for_the_same_files(self):
        (self.box / "a.wav").write_bytes(wave(48000))
        text = json.dumps({"filters": {"a": {"type": "Conv", "parameters": {"type": "Wav", "filename": "a.wav"}}}, "pipeline": [{"type": "Filter", "names": ["a"]}]})
        self.path.write_text(text)
        first = self.effects().conv_wav
        for rate in (44100, 96000):  # its own counts
            self.assertEqual(self.effects(rate).conv_wav, first)
        self.assertEqual(len(self.asked()), 1)
        (self.box / "a.wav").write_bytes(wave(48000, 9))
        second, then = self.effects().conv_wav, os.stat(self.box / "a.wav").st_mtime_ns
        time.sleep(0.02)
        (self.box / "a.wav").write_bytes(wave(44100, 9))
        os.utime(self.box / "a.wav", ns=(then, then))  # as some programs copy a file
        third = self.effects().conv_wav
        self.program.write_text(self.program.read_text() + "\n")
        self.assertEqual(len({first, second, third, self.effects().conv_wav}), 4)
        if os.geteuid():
            (self.box / "a.wav").chmod(0)
            self.assertIn(f"needs {self.box}/a.wav", self.used())
            (self.box / "a.wav").chmod(0o644)
        for n in range(20):
            os.utime(first, (2e9, 2e9))
            self.path.write_text(text.replace('"a.wav"', f'"a.wav", "n": {n}'))
            last = self.effects().conv_wav
        left = sorted(str(p) for p in (self.box / "cache").iterdir())
        self.assertEqual((len(left), first in left, second in left, last in left), (16, True, False, True))

    def test_a_cache_that_is_damaged_or_shared(self):
        self.path.write_text("{}")
        made = Path(self.effects().conv_wav)
        good = made.read_bytes()
        for bad in (b"", good[:30], good[:-1], bytes(len(good))):
            made.write_bytes(bad)
            self.assertEqual(self.effects().conv_wav, str(made))
            self.assertEqual(made.read_bytes(), good)
        self.asked()
        with mock.patch.object(os.path, "getmtime", side_effect=FileNotFoundError):  # cleared by another player
            self.path.write_text('{"n": 1}')
            self.assertTrue(self.effects().conv_wav)
        names, real = set(), os.replace
        with mock.patch.object(os, "replace", lambda a, b: (names.add(a), real(a, b))):
            both = [threading.Thread(target=camilla.keep, args=(str(made), camilla.wave_of(array("d", [0, 0]), 44100))) for _ in range(2)]
            for one in both:
                one.start()
            for one in both:
                one.join()
        self.assertEqual(sorted(p.name for p in made.parent.iterdir() if p.name.count(".") > 1), [])

    def test_what_it_goes_together_with(self):
        self.path.write_text("{}")
        with mock.patch.object(constants, "tell") as said:
            self.assertTrue(self.effects(declip_restore={"enabled": True}).conv_wav)
            self.assertFalse(said.called)
            for more in ({"brir": {"enabled": True}}, {"room_fir": {"enabled": True}}):
                fx = self.effects(**more)
                self.assertEqual((fx.conv_wav, fx.camilla_yml), ("", ""))
                self.assertIn("playing without it", said.call_args[0][0])
        plan = types.SimpleNamespace(dsd_plus_active=False)
        self.assertEqual([route_plan.unreported_effects(fx, plan) for fx in (self.effects(), schema.effect_resolver.ResolvedEffects(conv_wav="r.wav"))], [["camilladsp"], []])
        on = {"enabled": True}
        for fx, fatal in (({"camilladsp": on, "declip_restore": on}, False), ({"camilladsp": on, "brir": on}, False), ({"sox_chain": on, "declip_restore": on}, True)):
            self.assertEqual(bool(schema.run_perl("", [fx], PERL)[0]["fatal"]), fatal)

    @unittest.skipUnless(lms_bridge, "needs aiohttp")
    def test_the_page_says_where_to_fill_it_in(self):
        shipped = next(e for e in web_constants.DEFAULT_EFFECTS_CATALOG["effects"] if e["id"] == "camilladsp")
        with mock.patch.object(lms_bridge, "_SHIPPED_YML", str(self.path)):
            for there, says in ((False, True), (True, False)):  # a file that cannot be used is a matter for the log
                if there:
                    self.path.write_text('{"title": "wrong"}')
                out = lms_bridge.summarize_effect_status({**shipped, "config": {"config_yml": str(self.path)}})
                self.assertEqual((out["configured"], "config.config_yml" in out["config_hint"]), (False, says))


@unittest.skipUnless(test_pipeline.READY and os.access(constants.CAMILLADSP, os.X_OK) and importlib.util.find_spec("yaml"), "needs CamillaDSP, PyYAML, numpy, ffmpeg and a hyper-sinc binary")
class RealTest(unittest.TestCase):
    """What was made for a sound card, as the examples of CamillaDSP are."""
    OWN = """
devices: {samplerate: 44100, chunksize: 1024, silence_threshold: -60, silence_timeout: 0.5, capture_samplerate: 44100, stop_on_rate_change: true, rate_measure_interval: 0.1,
  resampler: {type: Synchronous}, capture: {type: Alsa, channels: 2, device: hw}, playback: {type: Alsa, channels: 2, device: hw}}
filters:
  half: {type: Gain, parameters: {gain: %s, inverted: false, mute: false}}
  own: {type: Conv, parameters: {type: Wav, filename: ../room.wav, channel: 0}}
  low: {type: Biquad, parameters: {type: Peaking, freq: 63, gain: 9, q: 3.5}}
  nothing: {type: Conv, parameters: {type: Values, values: []}}
  noise: {type: Dither, parameters: {type: Simple, bits: 16}}
mixers:
  four:
    channels: {in: 2, out: 4}
    mapping: [{dest: 0, sources: [{channel: 0, gain: 0, inverted: false}]}, {dest: 2, sources: [{channel: 1, gain: 0, inverted: false}]}]
pipeline:
"""
    preset, token, recording = (vars(test_pipeline.PipelineJoinTest)[name] for name in ("preset", "token", "recording"))
    command, convert = (vars(test_pipeline.PipelineJoinTest)[name] for name in ("command", "convert"))

    def setUp(self):
        test_pipeline.PipelineJoinTest.setUp(self)
        self.preset(False)
        (self.box / "configs").mkdir()
        self.yml = self.box / "configs/c.yml"
        old = subprocess.run([constants.CAMILLADSP, "--version"], capture_output=True, text=True).stdout.split()[1] < "3"
        self.both = lambda *names: "".join(f"- {{type: Filter, {f'channel: {ch}' if old else f'channels: [{ch}]'}, names: [{', '.join(names)}]}}\n" for ch in (0, 1))
        self.profiles, self.catalog = (json.loads((self.box / name).read_text()) for name in ("profiles.json", "effects.json"))

    def track(self, song, rate):
        path = self.box / "song.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(rate), "-ac", "2", "-i", "-", path], input=song.astype("<i2").tobytes(), check=True)
        return path

    def room(self, response, rate=44100):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", "-", "-c:a", "pcm_f32le", self.box / "room.wav"], input=np.asarray(response, "<f4").tobytes(), check=True)

    def heard(self, path, own, other=""):
        next(e for e in self.catalog["effects"] if e["id"] == "camilladsp")["config"]["config_yml"] = str(self.yml)
        next(e for e in self.catalog["effects"] if e["id"] == "room_fir")["config"]["wav"] = other
        self.profiles["presets"]["p"].update(effects={"camilladsp": {"enabled": own is not None}, "room_fir": {"enabled": bool(other)}}, headroom_db=-4.5, headroom_auto=True)
        self.yml.write_text(own or "")
        for name, data in (("profiles.json", self.profiles), ("effects.json", self.catalog)):
            (self.box / name).write_text(json.dumps(data))
        return self.convert(path)

    def test_a_track_as_a_whole(self):
        self.room([0.25, *[0] * 8])
        song = self.recording(1.0, 96000)
        song[24000:84000] = 0
        path = self.track(song, 96000)
        plain = self.heard(path, None)
        self.assertEqual(len(plain), 96000)
        dull = 10 ** (-6 / 20)
        for case, own, gain in (("gain", self.OWN % -6 + self.both("half", "noise"), dull), ("a number that YAML 1.1 takes for text", self.OWN % "-6e0" + self.both("half"), dull),
                                ("four outputs", self.OWN % 0 + "- {type: Mixer, name: four}\n", None), ("no such filter", self.OWN % 0 + self.both("x"), None),
                                ("a filter of nothing", self.OWN % 0 + self.both("nothing"), None)):
            with self.subTest(case):
                got = self.heard(path, own)
                if gain is None:
                    self.assertTrue(np.array_equal(got, plain))
                else:
                    self.assertLess(np.abs(got[:len(plain)] - plain * gain * 10 ** (-4.5 / 20)).max(), 2**-21)
                    self.assertLess(np.abs(got[len(plain):]).max(initial=0), 2**-21)

    def test_a_long_correction_keeps_the_end_of_the_track(self):
        """And sounds as the same file does as room correction, at whatever rate."""
        taps = np.sinc(0.5 * (np.arange(32769) - 16384)) * np.blackman(32769)
        self.room(taps / taps.sum(), 48000)
        song = self.recording(1.0, 44100)
        path = self.track(song, 44100)
        ours, theirs = self.heard(path, self.OWN % 0 + self.both("own")), self.heard(path, None, str(self.box / "room.wav"))
        self.assertGreater(len(ours), 44100 + 15000)
        size = min(len(ours), len(theirs))
        self.assertLess(np.abs(ours[:size] - theirs[:size]).max(), 2**-21)
        self.assertGreater(np.abs(ours[44100:44100 + 14000]).max(), 0.01)

    def test_coefficients_and_samples_belong_to_the_rate_of_the_configuration(self):
        """Whatever plays, they do what the same filter does that is given in hertz and milliseconds."""
        gain, w = 10 ** (9 / 40), 2 * np.pi * 63 / 44100
        alpha = np.sin(w) / 7
        b, a = np.array([1 + alpha * gain, -2 * np.cos(w), 1 - alpha * gain]), np.array([1 + alpha / gain, -2 * np.cos(w), 1 - alpha / gain])
        b, a = b / a[0], a / a[0]
        unit = "delay_unit" if subprocess.run([constants.CAMILLADSP, "--version"], capture_output=True, text=True).stdout.split()[1] >= "5" else "unit"
        own = (self.OWN % 0).replace("mixers:", f"""  free: {{type: Biquad, parameters: {{type: Free, b0: {b[0]}, b1: {b[1]}, b2: {b[2]}, a1: {a[1]}, a2: {a[2]}}}}}
  diff: {{type: DiffEq, parameters: {{b: [{b[0]}, {b[1]}, {b[2]}], a: [1.0, {a[1]}, {a[2]}]}}}}
  late: {{type: Delay, parameters: {{delay: 441, {unit}: samples}}}}
  ten: {{type: Delay, parameters: {{delay: 10, {unit}: ms}}}}
mixers:""")
        for rate in (44100, 96000):
            path = self.track(self.recording(1.0, rate), rate)
            spectra = {names: np.fft.rfft(self.heard(path, own + self.both(*names.split())), 4 * rate, 0)[40:4000] for names in ("low", "free", "diff", "ten", "late")}
            for one, other in (("free", "low"), ("diff", "low"), ("late", "ten")):
                with self.subTest(one, rate=rate):
                    self.assertLess(np.abs(spectra[one] - spectra[other]).max() / np.abs(spectra[other]).max(), 1e-3)

    def test_a_boost_does_not_clip_ahead_of_the_headroom(self):
        t = np.arange(44100) / 44100
        song = np.repeat(np.round(0.9 * 32767 * np.sin(2 * np.pi * 63 * t))[:, None], 2, 1)
        got = self.heard(self.track(song, 44100), self.OWN % 0 + self.both("low"))[30000:44100, 0]
        basis = np.exp(-2j * np.pi * 63 * np.arange(len(got))[:, None] / 44100 * np.arange(1, 6))
        window = np.blackman(len(got))[:, None]
        levels = 20 * np.log10(np.abs((got[:, None] * window * basis).sum(0)) * 2 / window.sum())
        self.assertLess(levels[1:].max() - levels[0], -100)


if __name__ == "__main__":
    unittest.main()
