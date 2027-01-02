"""A random life of a music library: files come, go and change places, shares are away, scans fail, are stopped or are cut off at any point.

After every step a lookup may only give a track the loudness of an album that was computed with this very file, nothing that was
measured may be lost, and a scan without trouble has to put everything right.

    python3 -m unittest tests.test_lufs_walk
"""

import contextlib
import errno
import io
import json
import os
from pathlib import Path
import random
import shutil
import signal
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from hifi_lufs import measure as measure_mod, measuring, missing, scanner, scanner_fs, schema, stopping, store  # noqa: E402

# How a track is measured by every scan, and how when a player with a limit asks for it: PCM, and DSD of either clock. At 44.1 kHz both
# clocks are played alike.
OWN, LIMITED = "pcm_v2_native", "pcm_v2_ar48000"
LOW = "dsd_sox_v2_44100"
DSD = (("dsd_plus_v2_dsd-30k_176400", "dsd_sox_v2_88200", LOW), ("dsd_plus_v2_dsd-30k_192000", "dsd_sox_v2_96000", LOW))
WAYS = (OWN, LIMITED, *DSD[0], *DSD[1][:2])
CHANGES = ("add", "add", "delete", "rename", "move album", "away", "away", "back", "back", "swap", "wipe")
real_open, real_scandir, real_listdir = scanner_fs._open_safe_regular_under_root_ex, os.scandir, os.listdir


class Killed(BaseException):
    pass


def energies(ident, method):
    r = random.Random(repr((ident, method)))
    return [r.uniform(0.001, 0.4) for _ in range(3)]


def rate(ident):
    """Of most files a multiple of 48 kHz, so that some albums have both kinds, which no player with a limit can play alike."""
    return random.Random(repr(ident)).choice([48000, 96000, 192000, 96000, 48000, 192000, 44100])


def ways(path, who):
    """Most DSD is of the clock of the CD."""
    return DSD[random.Random(repr(who)).random() < 0.15] if str(path).endswith(".dsf") else (OWN, LIMITED)


def album_value(tracks, method):
    return schema.bs1770_gated_lufs([e for _, ident in sorted(tracks) for e in energies(ident, method)])


def ident(path):
    st = path.stat()
    return st.st_size, st.st_mtime_ns, st.st_ino


class Library:
    def __init__(self, seed, box):
        self.r, self.box, self.log = random.Random(seed), box, []
        self.roots = [box / "m1", box / "m2"]
        self.albums = [box / root / album for root in ("m1", "m2") for album in ("one/a", "one/b", "nas/c", "nas/d")]
        for root in self.roots:
            root.mkdir()
        self.away, self.held, self.ever, self.written, self.n, self.measured, self.wrong = {}, {}, {}, {}, 0, [], []
        for album in self.albums[:5]:
            for _ in range(self.r.randint(1, 3)):
                self.add(album)
        self.remember()
        self.decoder = str(box / "decoder")
        Path(self.decoder).touch()

    def files(self):
        return sorted(p for root in self.roots if root.is_dir() for p in root.rglob("*.*") if p.suffix in (".flac", ".dsf"))

    def remember(self):
        """What each folder holds now, as any of it may be what an album was computed from."""
        now = {}
        for p in self.files():
            now.setdefault(p.parent, set()).add((str(p), ident(p)))
        for folder, tracks in now.items():
            self.held.setdefault(folder, set()).add(frozenset(tracks))

    def add(self, album):
        file = album / f"{self.r.randint(0, 5)}{'.dsf' if self.r.random() < (0.9 if album.name in 'bd' else 0.04) else '.flac'}"
        if not album.parent.exists() and any(str(file).startswith(str(k)) for k in self.away):
            return
        album.mkdir(parents=True, exist_ok=True)
        self.n += 1
        if file.exists() and self.r.random() < 0.5:
            file.unlink()
        file.write_bytes(b"x" * self.r.randint(50, 5000))
        os.utime(file, ns=(self.n * 10**9,) * 2)

    def change(self):
        r, files, what = self.r, self.files(), self.r.choice(CHANGES)
        self.log.append(what)
        try:
            if what == "add":
                self.add(r.choice(self.albums))
            elif what == "back" and self.away:
                folder = r.choice(sorted(self.away))
                if folder.exists():
                    shutil.rmtree(folder)
                folder.parent.mkdir(parents=True, exist_ok=True)
                self.away.pop(folder).rename(folder)
            elif what == "away" and len(self.away) < 2:
                folder = r.choice([*self.roots, *(root / part for root in self.roots for part in ("nas", "one", "nas/c"))])
                if folder.is_dir() and not any(str(folder).startswith(str(k)) or str(k).startswith(str(folder)) for k in self.away):
                    self.n += 1
                    self.away[folder] = folder.rename(self.box / f"away{self.n}")
                    if r.random() < 0.6:
                        folder.mkdir()
            elif not files:
                pass
            elif what == "delete":
                r.choice(files).unlink()
            elif what == "wipe":
                shutil.rmtree(r.choice(files).parent)
            elif what == "rename":
                file = r.choice(files)
                file.rename(file.with_name(f"{r.randint(0, 9)}{file.suffix}"))
            elif what == "move album":
                source, target = r.choice(files).parent, r.choice(self.albums)
                if not target.exists() and target.parent.exists():
                    source.rename(target)
            elif what == "swap" and len(files) > 1:
                one, two = r.sample(files, 2)
                aside = one.rename(self.box / "aside")
                two.rename(one)
                aside.rename(two)
        except FileNotFoundError:
            pass
        self.remember()

    def scan(self, healthy=False, asked=None):
        r, self.measured, self.wrong, self.vain = self.r, [], [], []
        scope, force, trouble = "missing", False, None
        if not healthy:
            scope, force = r.choice(["missing", "missing", "misses", "misses", "library"]), r.random() < 0.2
            trouble = r.choice([None, None, "open", "list", "kill upsert", "kill album", "busy album", "change", "decoder",
                                "stop measure", "stop open", "stop list", "stop upsert", "stop album"])
        code, left = r.choice([errno.EIO, errno.ESTALE, errno.EACCES, errno.ENOENT]), r.randint(0, 6)
        self.log.append((scope, force, trouble, errno.errorcode[code], left))
        if asked or asked is None and (scope == "misses" or r.random() < 0.3):
            with open(self.box / "queue", "a") as queue:
                for p in r.sample(self.files(), min(2, len(self.files()))):
                    queue.write(json.dumps({"path": str(p), "method": r.choice([ways(p, ident(p))[k] for k in (0, 0, 1, -1)])}) + "\n")

        def now(*troubles):
            nonlocal left
            if trouble not in troubles:
                return False
            left -= 1
            return left < 0

        def stop_now(where):
            if now(f"stop {where}"):
                os.kill(os.getpid(), signal.SIGINT)

        def measure(path, method, **_):
            who = ident(Path(path))
            e = energies(who, method)
            self.measured.append((path, method))
            stop_now("measure")
            if r.random() < 0.2:
                self.wrong += self.wrong_values()
            if now("change") and left > -3:
                self.change()
            if now("decoder"):
                return measure_mod.MeasureResult(ok=False, error=r.choice(["timeout", "worker_io_error", "pcm_rc_1_0"]))
            if method.startswith("pcm_") == path.endswith(".dsf") or method.startswith("dsd_plus") and method not in ways(path, who):
                self.vain.append((path, method))
                return measure_mod.MeasureResult(ok=False, error="dsd_plus_rc_1_0")  # another format, or DSD+ for the other clock
            return measure_mod.MeasureResult(ok=True, track_lufs=schema.bs1770_gated_lufs(e), track_tp_dbtp=-1.0,
                                             block_energies=e, duration_frames=3, raw_rate=rate(who))

        def open_file(path, root):
            stop_now("open")
            return (None, code) if now("open") and r.random() < 0.5 else real_open(path, root)

        def listing(real):
            def call(path=".", *rest):
                if str(path).startswith(str(self.box / "m")):
                    stop_now("list")
                if str(path).startswith(str(self.box / "m")) and now("list") and r.random() < 0.4:
                    raise OSError(code, os.strerror(code), str(path))
                return real(path, *rest)
            return call

        def cut_off(real, name):
            def call(*args, **options):
                stop_now(name)
                if now(f"kill {name}", f"busy {name}"):
                    raise Killed if trouble.startswith("kill") else sqlite3.OperationalError("database is locked")
                got = real(*args, **options)
                if name == "upsert":
                    _, path, size, mtime, method, *_ = args
                    who = size, mtime, options["ino"]
                    for key in ((path, way) for way in WAYS):  # another file there replaces what was measured in either way
                        if key[1] == method or self.written.get(key, self.ever.get(key)) != who:
                            self.written[key] = who if key[1] == method and "block_energies" in options else None
                return got
            return call

        with (contextlib.redirect_stderr(io.StringIO()), mock.patch.object(measuring, "measure_file_lufs", measure),
              mock.patch.object(scanner, "_methods_for_file", lambda path, *_, **__: [ways(path, ident(Path(path)))[0]]),
              mock.patch.object(scanner_fs, "_open_safe_regular_under_root_ex", open_file),
              mock.patch.object(scanner, "_open_safe_regular_under_root_ex", open_file),
              mock.patch.object(measuring, "_open_safe_regular_under_root_ex", open_file),
              mock.patch.object(os, "scandir", listing(real_scandir)), mock.patch.object(os, "listdir", listing(real_listdir)),
              mock.patch.object(measuring, "upsert_track_lufs", cut_off(measuring.upsert_track_lufs, "upsert")),
              mock.patch.object(measuring, "recompute_album_lufs", cut_off(measuring.recompute_album_lufs, "album"))):
            pending, asked, stop = self.sql("SELECT album_key, method FROM lufs_pending_albums"), self.queued(), stopping.Stop()
            old = signal.signal(signal.SIGINT, stop)
            try:
                done = scanner.scan_folders([str(root) for root in self.roots], workers=1, scope=scope, force=force, db_path=str(self.box / "db"),
                                     status_path=str(self.box / "status"), miss_queue_path=str(self.box / "queue"),
                                     dsd_plus_bin=self.decoder, sox_dsd_bin=self.decoder, stop=stop)
                if done["state"] == "stopped":
                    self.check_stop(pending, asked)
            except (Killed, sqlite3.OperationalError):
                if healthy or not trouble.startswith(("kill", "busy")):
                    raise
            finally:
                signal.signal(signal.SIGINT, old)
        self.remember()

    def sql(self, command):
        if not (self.box / "db").exists():
            return set()
        conn = sqlite3.connect(self.box / "db")
        rows = set(conn.execute(command))
        conn.close()
        return rows

    def queued(self):
        """The tracks that were played and had no loudness."""
        lines = [line for file in self.box.glob("queue*") for line in file.read_text().splitlines()]
        return {(asked["path"], asked["method"]) for asked in map(json.loads, lines)}

    def check_stop(self, pending, asked):
        """A track that was not measured yet is no failure, and is still asked for."""
        if not self.sql("SELECT album_key, method FROM lufs_pending_albums") <= pending:
            self.wrong.append("noted as a failure")
        have = self.sql("SELECT path, method FROM lufs_variants")
        self.wrong += [("no longer asked for", *who) for who in asked - self.queued() - have - set(self.vain) if Path(who[0]).exists()]

    def forget(self):
        """The user knows that what is not there now does not come back."""
        gone = {path for (path,) in self.sql("SELECT path FROM lufs_missing")}
        conn = store.open_rw(str(self.box / "db"))
        before, removed = store.count_cached_stats(str(self.box / "db")), missing.forget_missing(conn)
        conn.close()
        after = store.count_cached_stats(str(self.box / "db"))
        if removed != before["missing"] or after != {**before, "missing": 0}:
            self.wrong.append(("forgotten", removed, before, after))
        self.ever, self.written = ({key: who for key, who in known.items() if key[0] not in gone} for known in (self.ever, self.written))

    def lookup(self, path, method, limit=0):
        size, mtime, ino = ident(path)
        return store.lookup_fast(str(path), size, mtime, method, "album", db_path=str(self.box / "db"), timeout_sec=5,
                                 pcm_rate_cap=limit, player_max_rate=limit, dev=path.stat().st_dev, ino=ino)

    def wrong_values(self):
        for p in self.files() if (self.box / "db").exists() else ():
            for method in ways(p, ident(p)):
                got, me = self.lookup(p, method), (str(p), ident(p))
                if got.track_lufs is not None and abs(got.track_lufs - album_value({me}, method)) > 1e-9:
                    yield "value of another track", p, method
                if got.hit and not any(abs(album_value(tracks, method) - got.album_lufs) < 1e-9 for tracks in self.held[p.parent] if me in tracks):
                    yield "value of an album without this track", p, method

    def faults(self, settled):
        yield from self.wrong
        yield from self.wrong_values()
        db, files = str(self.box / "db"), self.files()
        if not os.path.exists(db):
            if settled and files:
                yield "nothing measured"
            return
        conn = sqlite3.connect(db)
        have = {(path, method): tuple(who) for path, method, *who in conn.execute("SELECT path, method, size, mtime_ns, ino FROM lufs_blocks")}
        used = {(Path(album), method) for album, method in conn.execute("SELECT album_key, method FROM albums_lufs")}
        conn.close()
        for key, who in self.ever.items():
            if have.get(key) != self.written.get(key, who):
                yield "lost", key
        self.ever = have
        if not settled:
            return
        albums = 0
        for folder in {p.parent for p in files}:
            now = {(str(p), ident(p)) for p in files if p.parent == folder}
            kinds, rates, has_value = {ways(*track) for track in now}, {rate(who) for _, who in now}, False
            mixed = (OWN, LIMITED) in kinds and len(kinds) > 1
            for path, who in now:
                usual, *others = ways(path, who)
                # DSD+ cannot make the same rate of both clocks. The other decoder can.
                asked = [(self.lookup(Path(path), usual), usual if len(kinds) == 1 else None)]
                if path.endswith(".dsf"):
                    asked += [(self.lookup(Path(path), way), way if (folder, way) in used else None) for way in others]
                else:  # one way for all tracks: as they are, or all at the same rate if both clocks are not mixed
                    way = OWN if max(rates) <= 48000 else LIMITED if (folder, LIMITED) in used and 44100 not in rates else None
                    asked.append((self.lookup(Path(path), OWN if rate(who) <= 48000 else LIMITED, 48000), way))
                for got, way in asked:
                    way = None if mixed else way  # what cannot be measured alike has no value for any
                    has_value |= way is not None
                    if got.hit != (way is not None) or way and abs(got.album_lufs - album_value(now, way)) > 1e-9:
                        yield "not settled", path, way, got.method, got.reason, got.album_lufs
            albums += has_value
        counts = store.count_cached_stats(db)
        if (counts["tracks"], counts["albums"]) != (len(files), albums):
            yield "counts", counts, len(files), albums


class RandomLifeTest(unittest.TestCase):
    def test_no_track_gets_a_wrong_value_and_nothing_is_lost(self):
        first, lives = int(os.environ.get("WALK_SEED", 1)), int(os.environ.get("WALK_LIVES", 12))
        self.addCleanup(store.close_cached_ro_conns)
        for seed in range(first, first + lives):
            with self.subTest(seed=seed), tempfile.TemporaryDirectory(prefix="walk-") as box:
                life = Library(seed, Path(box))
                for _ in range(25):
                    for _ in range(life.r.randint(0, 3)):
                        life.change()
                    known, healthy = {(*key, *who) for key, who in life.ever.items()}, life.r.random() < 0.35
                    life.scan(healthy)
                    self.assertEqual(list(life.faults(healthy)), [], life.log[-12:])
                    if healthy:
                        self.assertEqual([key for key in life.measured if (*key, *ident(Path(key[0]))) in known], [], "measured again")
                        life.scan(healthy=True, asked=False)
                        self.assertEqual(life.measured, [], "tried again without need")
                        life.scan(healthy=True, asked=True)
                        self.assertEqual([life.vain, list(life.faults(True))], [[], []], "after two tracks were played")
                        if life.r.random() < 0.3:
                            life.forget()
                            self.assertEqual(list(life.faults(True)), [], "after the rest was forgotten")
                store.close_cached_ro_conns()


if __name__ == "__main__":
    unittest.main()
