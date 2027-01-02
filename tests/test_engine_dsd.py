#!/usr/bin/env python3
"""DSD made by the compiled engine: every bit, the files around them, and modulators that are text files. Needs numpy and the
binary (HYPER_SINC, else the installed one). What the bits have to be is worked out by modulator_reference.py.

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_dsd
"""

import importlib.util
import io
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "scripts")]

from hifi_pipeline import dsd_splice, dsd_stream  # noqa: E402
from hifi_pipeline.constants import SignalController  # noqa: E402
from tests import modulator_reference, test_engine  # noqa: E402
from tests.test_engine import ENGINE, np  # noqa: E402

SHIPPED = REPO / "dsd-modulators/low-noise.txt"
CEILING = 1 - 4 / 2**31  # of the engine in 32 bits; it never goes up to full scale


def head(rate, bits):
    """What stands in front of a DSF file; without a length as sox-dsd writes it into a pipe."""
    data = 0 if bits is None else -(-bits // 32768) * 8192
    return struct.pack("<4sQQQ4sQIIIIIIQII4sQ", b"DSD ", 28, 0 if bits is None else 92 + data, 0, b"fmt ", 52, 1, 0, 2, 2, rate, 1,
                       2**64 - 1 if bits is None else bits, 4096, 0, b"data", 12 + data)


def blocks(pairs):
    """The bytes of the reference, left and right in turn, as the blocks of a DSF file."""
    turned = np.packbits(np.unpackbits(np.frombuffer(pairs, np.uint8)), bitorder="little").tobytes()
    return b"".join(turned[ch::2][at:at + 4096].ljust(4096, b"\0") for at in range(0, len(turned) // 2, 4096) for ch in (0, 1))


def bits_of(data, count):
    """Of a DSF file, as [bit, channel]."""
    body = np.frombuffer(data, np.uint8, offset=92).reshape(-1, 2, 4096).transpose(1, 0, 2).reshape(2, -1)
    return np.unpackbits(body, axis=1, bitorder="little", count=count).T


class DsdTest(test_engine.EngineTest):
    def setUp(self):
        self.rng = np.random.default_rng(5)

    def play(self, multiple, x, *args, ratio=1, rate=None, seed=1, base=44100, **kw):
        """The DSF file of some frames. At a ratio of 1, `rate` is that of the modulator's input: 32 bits for each frame."""
        self.told = {}
        done = self.engine("--in-f32", "--headroom", 0, "--ratio", ratio, "--dsd", base * multiple, *(() if seed is None else ("--turntable-seed", seed)),
                           *args, data=np.asarray(x, "<f4").tobytes(), rate=rate or base * multiple // 32, **kw)
        if done.returncode == 0:
            self.told = json.loads((self.tmp / "telemetry.json").read_text())
        self.said = done.stderr.decode()
        return done.stdout

    def music(self, frames):
        n = np.arange(frames)[:, None]
        return (0.9 * np.sin(n * [0.03, 0.011]) + self.rng.uniform(-0.05, 0.05, (frames, 2))).astype("<f4")

    def reference(self, multiple, x, file=SHIPPED, ratio=32, seed=1):
        return modulator_reference.render(file, multiple, ratio, (np.asarray(x, "<f4").astype(float) * CEILING).tolist(), seed)

    def variant(self, name, change, only=None):
        """The file that comes along with other numbers: change(key, values) gives those of a line."""
        out, here = [], True
        for line in SHIPPED.read_text(encoding="utf-8").splitlines():
            key, *values = line.split()
            if key == "rate":
                here = only in (None, int(values[0]))
            if here:
                out.append(" ".join([key, *map(str, change(key, values))]))
        path = self.tmp / f"{name}.txt"
        path.write_text("\n".join(out) + "\n", encoding="utf-8")
        return path


class BitsTest(DsdTest):
    def test_every_bit_is_that_of_the_reference(self):
        for base, multiple, frames in ((44100, 64, 1500), (48000, 128, 1200), (44100, 256, 1000), (48000, 512, 900)):
            with self.subTest(multiple=multiple, base=base):
                x = self.music(frames)
                want = head(base * multiple, None) + blocks(self.reference(multiple, x))
                for more in (("--block", 64, "--threads", 1), ("--block", 16384, "--threads", 4), ("--modulator-file", SHIPPED)):
                    self.assertEqual(self.play(multiple, x, *more, base=base), want)
                self.assertEqual([self.told[k] for k in ("dsd_rate", "modulator", "dsd_damped", "shaper_overloads", "emitted_output_frames", "shaper")],
                                 [base * multiple, "low-noise", 0, 0, frames, "none"])
                self.assertEqual((self.said, self.told.get("modulator_error")), ("", None))

    def test_upsampled_music_does_not_depend_on_threads(self):
        x = self.music(20000)
        for multiple, ratio in ((256, 8), (512, 16)):
            a, b = (self.play(multiple, x, "--taps", 262144, "--threads", threads, ratio=ratio, rate=44100) for threads in (1, 4))
            self.assertTrue(a == b)
            self.assertEqual(len(a), 92 + -(-20000 * multiple // 32768) * 8192)

    def guarded(self, multiple, step, hz, seconds):
        """The file that comes along never needs the guard. Here it is made wilder, and a full square wave does the rest."""
        louder = self.variant(f"wild-{multiple}", lambda key, v: [float(w) * step**i for i, w in enumerate(v)] if key == "sum" else v, multiple)
        rate = 44100 * multiple // 32
        t = np.arange(int(rate * seconds))
        x = np.repeat(np.where(2 * (t * hz % rate) < rate, 1, -1)[:, None], 2, 1)
        got = self.play(multiple, x, "--modulator-file", louder)
        self.assertGreater(self.told["dsd_damped"], 0)
        self.assertEqual((self.told["shaper_overloads"], self.told["modulator"]), (0, louder.stem))
        self.assertTrue(got[92:] == blocks(self.reference(multiple, x, louder)))

    def test_the_guard_works_as_in_the_reference(self):
        self.guarded(64, 1.10, 441, 0.5)

    def test_the_guard_works_as_in_the_reference_at_the_highest_rate(self):
        self.guarded(512, 1.11, 3000, 0.17)

    def test_neighbours_are_heard_but_only_the_next_one_comes_out(self):
        rate, last = 88200, 88200 // 50  # the last 20 ms of a track are left to the next one
        before, own, after = (self.music(n) for n in (4000, 3000, 4000))
        files = [self.tmp / name for name in ("before", "after")]
        for path, x in zip(files, (before, after)):
            path.write_bytes(x.tobytes())
        for first, then, edge in ((True, False, 1000), (False, True, 1001), (True, True, 8)):
            with self.subTest(first=first, then=then):
                heard = np.vstack([before[-last - edge:] if first else own[:0], own[:-last] if then else own, after[:0]])
                if then:
                    heard = np.vstack([heard, own[-last:], after])[:len(heard) + edge]
                got = self.play(64, own, *(("--lead-in", files[0]) if first else ()), *(("--lead-out", files[1]) if then else ()), "--edge-frames", edge, rate=rate)
                want = self.reference(64, heard)[edge * 8 if first else 0:]
                self.assertEqual(self.told["emitted_output_frames"], len(heard))
                self.assertTrue(got == head(2822400, None) + blocks(want))

    def test_clipping_is_counted_as_in_pcm(self):
        x = self.music(2000) * np.float32(1.5)
        x[100] = np.nan
        self.engine("--in-f32", "--ratio", 1, "--headroom", 0, data=x.tobytes(), rate=88200)
        pcm = json.loads((self.tmp / "telemetry.json").read_text())
        got = self.play(64, x, rate=88200)
        self.assertGreater(pcm["clipped_samples"], 100)
        self.assertEqual([self.told[k] for k in ("clipped_samples", "peak_dbfs")], [pcm[k] for k in ("clipped_samples", "peak_dbfs")])
        kept = np.clip(np.nan_to_num(x.astype(float), nan=0.0) * CEILING, -1, 1)
        self.assertTrue(got[92:] == blocks(modulator_reference.render(SHIPPED, 64, 32, kept.tolist(), 1)))

    def test_every_track_gets_a_random_number_of_its_own(self):
        x = self.music(3000)
        self.assertNotEqual(*(self.play(64, x, rate=88200, seed=None) for _ in range(2)))
        self.assertNotEqual(*(self.play(64, x, rate=88200, seed=seed) for seed in (1, 2)))


class FileTest(DsdTest):
    def test_lengths_and_heads(self):
        """The ratio need not be even. Into a pipe the head has no length, and the pipeline puts it right."""
        for frames, multiple, ratio in ((0, 64, 4), (1, 64, 4), (1, 256, 32), (10, 512, 32), (11, 64, 9), (17, 64, 5), (17, 256, 147), (1024, 256, 32), (1025, 256, 32), (171, 512, 192), (8193, 64, 4)):
            with self.subTest(frames=frames, multiple=multiple, ratio=ratio):
                x, rate, bits = self.music(frames), 44100 * multiple, frames * ratio
                body = blocks(self.reference(multiple, x, ratio=ratio))
                self.assertEqual(len(body), -(-bits // 32768) * 8192)
                piped = self.play(multiple, x, rate=rate // ratio)
                self.assertTrue(piped == head(rate, None) + body)
                path = self.tmp / "x.dsf"
                with open(path, "wb") as out:
                    done = subprocess.run([ENGINE, "--in-rate", str(rate // ratio), "--in-f32", "--ratio", "1", "--headroom", "0", "--out-bits", "32", "--dsd", str(rate),
                                           "--turntable-seed", "1", "--telemetry", ""], input=x.tobytes(), stdout=out, stderr=subprocess.PIPE)
                self.assertEqual((done.returncode, done.stderr), (0, b""))
                self.assertTrue(path.read_bytes() == head(rate, bits) + body)
                if frames:
                    self.assertTrue(dsd_stream._validate_generated_dsf(str(path), expected_dsd_rate=rate))
                    self.assertEqual(self.patched(piped, bits), path.read_bytes())

    def patched(self, piped, bits):
        written = io.BytesIO()
        with mock.patch.object(dsd_stream, "_write_stdout_interruptible", lambda b, _s: written.write(b)), \
                mock.patch.object(dsd_stream, "_flush_stdout_interruptible", lambda _s: None):
            self.assertTrue(dsd_stream._stream_patched_dsf(io.BytesIO(piped), bits, SignalController()))
        return written.getvalue()

    def test_the_length_of_a_joined_file_is_without_the_track_before(self):
        before = self.tmp / "before"
        before.write_bytes(self.music(4000).tobytes())
        x, path = self.music(5000), self.tmp / "joined.dsf"
        args = ["--in-rate", "88200", "--in-f32", "--ratio", "1", "--dsd", "2822400", "--lead-in", str(before), "--lead-out", os.devnull, "--edge-frames", "1024"]
        with open(path, "wb") as out:
            subprocess.run([ENGINE, *args, "--telemetry", str(self.tmp / "telemetry.json")], input=x.tobytes(), stdout=out, check=True)
        emitted = json.loads((self.tmp / "telemetry.json").read_text())["emitted_output_frames"]
        self.assertEqual(path.read_bytes()[:92], head(2822400, (emitted - 1024) * 32))
        self.assertTrue(dsd_stream.crop_dsf_end(str(path), 1024 * 32))
        self.assertTrue(dsd_stream._validate_generated_dsf(str(path), expected_dsd_rate=2822400))

    def test_the_head_does_not_wait_for_the_first_bits(self):
        with subprocess.Popen([ENGINE, "--in-rate", "352800", "--ratio", "1", "--dsd", "11289600", "--telemetry", ""], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as run:
            self.assertTrue(select.select([run.stdout], [], [], 10)[0])  # it has got no music yet
            self.assertEqual(os.read(run.stdout.fileno(), 200), head(11289600, None))
            self.assertEqual(run.communicate(bytes(8 * 1024))[0], blocks(self.reference(256, np.zeros((1024, 2)))))

    def test_a_full_disk_is_an_error(self):
        with open("/dev/full", "wb") as full:
            done = subprocess.run([ENGINE, "--in-rate", "88200", "--in-f32", "--ratio", "1", "--dsd", "2822400", "--telemetry", ""], input=self.music(9000).tobytes(), stdout=full, stderr=subprocess.PIPE)
        self.assertEqual((done.returncode, done.stderr), (1, b"hyper-sinc: write error on stdout\n"))

    def test_options_that_make_no_dsd_are_refused(self):
        for rate, more in ((44100, ("--dsd", 0)), (44100, ("--dsd", 2822401)), (44100, ("--dsd", 1411200)), (44100, ("--dsd", 3072000)), (705600, ("--dsd", 2822400, "--ratio", 2)),
                           (11025, ("--dsd", 22579200)), (44100, ("--dsd", 2822400, "--wav-header")), (705600, ("--dsd", 2822400, "--edge-frames", 1))):
            with self.subTest(rate=rate, more=more):
                done = self.engine("--ratio", 1, *more, rate=rate, ok=False)
                self.assertEqual((done.returncode, done.stdout), (2, b""))
                self.assertIn(b"Invalid", done.stderr)


class ModulatorFileTest(DsdTest):
    def check(self, text):
        path = self.tmp / "m.txt"
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        done = subprocess.run([ENGINE, "--check-modulator", str(path)], capture_output=True, text=True, timeout=20)
        self.assertEqual((done.stdout, done.returncode), ("", 1 if done.stderr else 0))
        return done.stderr.strip()

    def test_the_default_is_the_file_that_comes_along(self):
        spec = importlib.util.spec_from_file_location("modulator_default", REPO / "src/hyper_sinc/modulator_default.py")
        make = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make)
        self.assertEqual(make.DEFAULT, SHIPPED)
        self.assertIn(f"[id, '{SHIPPED.stem}']", (REPO / "web/dsp_app/static/filter_styles.js").read_text("utf-8"))  # what the page shows without a file
        self.assertEqual(make.written(), (REPO / "src/hyper_sinc/modulator_default.hpp").read_text(encoding="utf-8"), "write it again with src/hyper_sinc/modulator_default.py")

    def test_every_file_that_comes_along_can_be_used_at_every_rate(self):
        for path in sorted((REPO / "dsd-modulators").iterdir()):
            with self.subTest(path.name):
                text = path.read_text(encoding="utf-8")
                self.assertEqual([line for line in text.splitlines() if line.startswith("rate")], ["rate 64", "rate 128", "rate 256", "rate 512"])
                self.assertEqual(self.check(text), "")

    def test_what_makes_no_difference(self):
        good = SHIPPED.read_text(encoding="utf-8")
        one = good[:good.index("rate 128")]
        for text in (one, good.replace("\n", "\r\n"), "\ufeff" + good, "\n# x\n\n" + good.replace("\nsum", "\n\t# y\n  sum"), good.rstrip("\n"),
                     one + "short x y\nshort.zh z\ngroup.zh_CN w\nname.pt-BR v\n"):
            self.assertEqual(self.check(text), "")

    def test_a_broken_file_is_refused_with_the_line_and_the_reason(self):
        good = SHIPPED.read_text(encoding="utf-8")
        one = good[:good.index("rate 128")].splitlines()
        at = {line.split()[0]: i for i, line in enumerate(one)}
        weights, last = one[at["sum"]].split(), len(one) + 1

        def instead(key, *new):
            return "\n".join([*one[:at[key]], *new, *one[at[key] + 1:]]) + "\n"

        def added(line):
            return "\n".join([*one, line]) + "\n"

        def other(multiple, key, new):
            rows = good[good.index(f"rate {multiple}\n"):].split("\nrate ")[0].splitlines()
            return "\n".join(["dsd 1", *(new if row.startswith(key + " ") else row for row in rows)]) + "\n"

        line = {key: i + 1 for key, i in at.items()}
        cases = [
            ("", 1, 'the first line must be "dsd 1"'), ("fir 1\n" + good, 1, 'the first line must be "dsd 1"'), (instead("dsd", "dsd 2"), 1, 'the first line must be "dsd 1"'),
            ("dsd 1\nname x\n", 2, 'there is no "rate"'),
            (instead("rate", "rate 96"), line["rate"], "the rate must be 64, 128, 256 or 512"), (instead("rate", "rate 64 128"), line["rate"], '"rate" takes one number'),
            (instead("rate", "rate x"), line["rate"], '"x" is not a whole number'), (instead("rate"), line["rate"], '"sum" must come after a "rate"'),
            (added("rate 64"), last, "the rate 64 is there twice"), (added("dither 0.01"), last, '"dither" is there twice'), (added("name y"), last, '"name" is there twice'),
            (added("order 1 2"), last, '"order" takes one number'), (added("short"), last, '"short" takes a text'), (added("gain 1"), last, 'unknown word "gain"'),
            (added("name.zh.cn x"), last, 'unknown word "name.zh.cn"'), (added("name. x"), last, 'unknown word "name."'),
            (instead("sum", " ".join(weights[:-1])), line["sum"], '"sum" takes 7 numbers'), (instead("sum", " ".join(weights) + " # x"), line["sum"], '"sum" takes 7 numbers'),
            (instead("sum", "sum 0.9 " + " ".join(weights[2:])), line["sum"], 'the first number of "sum" must be 1'),
            (instead("sum", " ".join(weights[:-1]) + " 2.1"), line["sum"], "2.1 is not between -2 and 2"), (instead("sum", " ".join(weights[:-1]) + " nan"), line["sum"], '"nan" is not a number'),
            (instead("zeros", "zeros 1 2 -3"), line["zeros"], "-3 is not between 0 and 1000000"), (instead("adapt", "adapt 0 1.01"), line["adapt"], "1.01 is not between -1 and 1"),
            (instead("drive", "drive 4.5"), line["drive"], "4.5 is not between -4 and 4"), (instead("dither", "dither 0.2"), line["dither"], "0.2 is not between 0 and 0.1"),
            (instead("dither", "dither 0,01"), line["dither"], '"0,01" is not a number'), ("\n".join(one).encode() + b"\nname.zh \xff\n", last, "this is not UTF-8"),
            *((instead(key), line["rate"], f'the rate 64 has no "{key}"') for key in ("sum", "zeros", "adapt", "drive", "dither")),
            # They keep every rule, but not their calm: too loud, wrong only in between, and one in which an error grows for seconds.
            (instead("sum", "sum 1 0 0 0 0 0 0"), line["rate"], "the modulator for DSD64 is not stable"), (instead("sum", " ".join(weights[:2] + ["1.5"] + weights[3:])), line["rate"], "the modulator for DSD64 is not stable"),
            (other(64, "adapt", "adapt 0.7 -0.1"), 2, "the modulator for DSD64 is not stable"), (other(128, "adapt", "adapt 1 0.2"), 2, "the modulator for DSD128 is not stable"),
            (instead("zeros", "zeros 8975 16358 15350"), line["rate"], "the modulator for DSD64 is not stable"),
            ("dsd 1\nrate 64\nsum 1 0 0 0 0 0 0\nzeros 10000 15000 19000\nadapt 0 0\ndrive 1\ndither 0\n", 2, "the modulator for DSD64 makes too much noise"),
        ]
        for text, where, why in cases:
            with self.subTest(why):
                self.assertEqual(self.check(text), f"m.txt line {where}: {why}")

    def test_the_trial_finds_what_a_short_run_does_not_show(self):
        """A resonance that grows for seconds, trouble at one level only, and too much noise. Good coefficients of the fifth order pass."""
        ours = {64: ("1 0.368905 0.0857291 0.00909436 0.000476071 2.48553e-06 -6.8927e-07", "8975 16358 20748", "-0.0859159 -0.00205191", "0.616067", "0.00655857"),
                256: ("1 0.327739 0.0623251 0.00639903 0.000268499 4.09564e-06 4.03511e-09", "9607 19768 36284", "-0.181826 0.0323156", "1.13874", "0.00442242"),
                512: ("1 0.38893 0.0740259 0.00718691 0.000307694 7.64067e-06 2.97102e-10", "10537 21980 49367", "-0.152655 -0.0285124", "0.607491", "0.0102961")}
        keys = ("sum", "zeros", "adapt", "drive", "dither")
        for name, multiple, other, why in (
                ("slow-resonance", 512, {"sum": "1 0.38893 0.0740259 0.00718691 0.000307694 0 2.97102e-10"}, "is not stable"),
                ("slower-still", 512, {"sum": "1 0.38893 0.0740259 0.00718691 0.000307694 -1e-13 0", "zeros": "10537 21980 0"}, "is not stable"),
                ("as-slow-but-calm", 512, {"sum": "1 0.38893 0.0740259 0.00718691 0.000307694 1e-13 0", "zeros": "10537 21980 0"}, ""),
                # Here only more digits than those of `double` tell which is which.
                ("slowest", 512, {"sum": "1 0.38893 0.0740259 0.00718691 0.000307694 -2.2255162983165283e-05 -9.5281712006257314e-07", "zeros": "0 0 200000"}, "is not stable"),
                ("slowest-but-calm", 512, {"sum": "1 0.38893 0.0740259 0.00718691 0.000307694 -1.2521798943033608e-07 -5.3609721490136899e-09", "zeros": "0 0 15000"}, ""),
                ("only-in-silence", 512, {"sum": "1 0 0 0 0 0 0", "zeros": "0 0 0", "adapt": "0 -1e-6", "drive": "1", "dither": "0"}, "is not stable"),
                ("only-loud", 64, {"sum": "1 0.368905 0.0857291 0.01818872 0.000476071 2.48553e-06 -6.8927e-07"}, "is not stable"),
                ("only-quiet", 256, {"adapt": "-0.41 -0.2"}, "is not stable"),
                ("noise-77", 64, {"zeros": "36000 40000 20748"}, "makes too much noise"),
                ("fifth-order", 512, {"sum": "1 0.38893 0.0740259 0.00718691 0.000307694 0 0", "zeros": "10537 21980 0"}, "")):
            with self.subTest(name):
                rows = [f"{key} {other.get(key, value)}" for key, value in zip(keys, ours[multiple], strict=True)]
                self.assertEqual(self.check("\n".join(["dsd 1", f"rate {multiple}", *rows]) + "\n"), why and f"m.txt line 2: the modulator for DSD{multiple} {why}")

    def test_only_a_small_regular_file_is_read(self):
        pipe, big = self.tmp / "pipe.txt", self.tmp / "big.txt"
        os.mkfifo(pipe)
        big.write_text(SHIPPED.read_text(encoding="utf-8") + "#" * 262144, encoding="utf-8")
        for path, why in ((pipe, "the file cannot be read"), (self.tmp, "the file cannot be read"), (self.tmp / "none.txt", "the file cannot be read"), (big, "the file is larger than 262144 bytes")):
            done = subprocess.run([ENGINE, "--check-modulator", str(path)], capture_output=True, text=True, timeout=20)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (1, "", f"{path.name}: {why}\n"))

    def test_music_never_stops_for_a_modulator(self):
        x = self.music(3000)
        plain = self.play(64, x, rate=88200)
        broken = self.tmp / "broken.txt"
        broken.write_text('dsd 1\nrate 64\nsum "1"\n')
        noisy = self.tmp / "noisy.txt"
        noisy.write_text("dsd 1\nrate 64\nsum 1 0 0 0 0 0 0\nzeros 10000 15000 19000\nadapt 0 0\ndrive 1\ndither 0\n")
        wild = self.variant("wild", lambda key, v: ["0.7", "-0.1"] if key == "adapt" else v, 64)
        for path, why in ((self.tmp / "gone.txt", "gone.txt: the file cannot be read"), (broken, 'broken.txt line 3: "sum" takes 7 numbers'),
                          (self.variant("half", lambda _, v: v, 128), "half.txt line 10: there is nothing for DSD64"),
                          (noisy, "noisy.txt line 2: the modulator for DSD64 makes too much noise"), (wild, "wild.txt line 5: the modulator for DSD64 is not stable")):
            with self.subTest(path.name):
                self.assertEqual(self.play(64, x, "--modulator-file", path, rate=88200), plain)
                self.assertEqual((self.said, self.told["modulator"], self.told["modulator_error"]), (why + "\n", "low-noise", why))

    def test_a_file_of_ones_own_plays_and_is_named(self):
        x = self.music(1500)
        mine = self.variant("My own (2)", lambda key, v: [0.005] if key == "dither" else v)
        got = self.play(64, x, "--modulator-file", mine, rate=88200)
        self.assertEqual((self.said, self.told["modulator"]), ("", "My_own__2_"))  # the console takes no other letters
        self.assertTrue(got[92:] == blocks(self.reference(64, x, mine)))


class SoundTest(DsdTest):
    def test_silence_is_what_a_player_sends_in_a_pause(self):
        for multiple, ratio in ((64, 2), (128, 4), (256, 8), (512, 16)):
            got = self.play(multiple, np.zeros((44100, 2)), "--taps", 262144, ratio=ratio, rate=44100)
            self.assertEqual(set(got[92:-8192]), {0x96})  # 0x69 with the first bit at the bottom
            self.assertEqual((self.told["dsd_damped"], self.told["shaper_overloads"]), (0, 0))

    def calm(self, multiple, ratio):
        t = np.arange(441000) / 44100
        for x in (np.ones(len(t)), np.sin(2 * np.pi * 997 * t), 10 ** (-3 * (1 + t / 10)) * (2 * np.abs(2 * (3 * t % 1) - 1) - 1)):
            self.play(multiple, np.stack([x, -x], 1), "--taps", 65536, ratio=ratio, rate=44100)
            self.assertEqual([self.told[k] for k in ("dsd_damped", "shaper_overloads")], [0, 0])

    def test_loud_and_faint_sounds_do_not_need_the_guard(self):
        self.calm(256, 8)

    def test_loud_and_faint_sounds_do_not_need_the_guard_at_the_highest_rate(self):
        self.calm(512, 16)

    def test_level_and_noise(self):
        """0 dBFS is half of what DSD could do. Float samples would bring noise of their own, so these are whole numbers."""
        size = 1 << 22
        for multiple, most in ((256, -165), (512, -185)):
            rate, hz = 44100 * multiple, 2822400 * multiple / size  # so that it repeats
            t = np.arange((size + 4 * 32768) // 32) * 32 / rate
            x = np.sin(2 * np.pi * hz * t)
            done = self.engine("--ratio", 1, "--headroom", 0, "--dsd", rate, "--turntable-seed", 1, data=self.pcm(np.stack([x, x], 1)), rate=rate // 32)
            bits = 2.0 * bits_of(done.stdout, size + 65536)[65536:, 0] - 1
            spectrum = np.abs(np.fft.rfft(bits * (1 - np.cos(2 * np.pi * np.arange(size) / size)))) / size
            tone = round(hz * size / rate)
            self.assertAlmostEqual(20 * np.log10(2 * spectrum[tone] / 0.5), 0, delta=0.001)
            power = spectrum[1:int(20000 * size / rate)] ** 2
            power[tone - 9:tone + 8] = 0
            self.assertLess(10 * np.log10(power.sum() * 2 / 1.5 * 2 / 0.25), most)

    def test_a_track_goes_on_where_the_one_before_it_ends(self):
        """Made by two processes, and joined by the pipeline as it joins those of sox-dsd."""
        edge, place = 8192, 30000
        t = np.arange(60000)[:, None] / 44100
        whole = (0.4 * np.sin(2 * np.pi * t * [997, 440]) + 0.2 * np.sin(2 * np.pi * t * [61, 3000])).astype("<f4")
        parts = [self.tmp / "first", self.tmp / "second"]
        for path, x in zip(parts, (whole[:place], whole[place:])):
            path.write_bytes(x.tobytes())
        for multiple, ratio in ((256, 8), (512, 16)):
            first = self.play(multiple, whole[:place], "--taps", 262144, "--lead-out", parts[1], "--edge-frames", edge, ratio=ratio, rate=44100, seed=1)
            ends = (self.told["emitted_output_frames"] - edge) * 32
            second = self.play(multiple, whole[place:], "--taps", 262144, "--lead-in", parts[0], "--edge-frames", edge, ratio=ratio, rate=44100, seed=2)
            kept = np.packbits(bits_of(first, ends + 65536)[ends:], axis=0, bitorder="little").T.tobytes()
            own = second[92:92 + 2 * dsd_splice.SPLICE_BYTES]
            joined = dsd_splice.splice_start(kept, own)
            self.assertNotEqual(joined[:4096], own[:4096])
            self.assertNotEqual(joined[4096:8192], own[4096:8192])


if __name__ == "__main__":
    unittest.main()
