"""One blind test at a time: preparing the clips, playing them on request, keeping score."""

from dataclasses import dataclass, field
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import catalog, config, stats
from .catalog import NotReady
from .i18n import Text
from .lms import Lms, LmsError
from .transport import Transport, pending, recover

TAKEN = Text("The test was ended because the player changed tracks or joined a sync group.")
INVALID = Text("The request is not valid.")
WATCH_SEC = 2.0
RECOVER_SEC = 15.0


@dataclass
class Test:
    player: str
    player_name: str
    track: str
    names: dict
    seconds: int
    trials: int
    start: float
    phase: str = "preparing"
    step: str = "a"
    rates: dict = field(default_factory=dict)
    gains: dict = field(default_factory=dict)
    answers: list = field(default_factory=list)
    truth: str = ""
    heard_x: bool = False
    heard_at: float = 0.0
    now: str = ""
    result: dict = field(default_factory=dict)


class Manager:
    """All public methods are safe to call from any thread. `_op` serialises whatever talks to the player."""

    def __init__(self, lms: Lms) -> None:
        self.lms = lms
        self.transport = Transport(lms)
        self._op = threading.RLock()
        self._lock = threading.RLock()
        self._test: Test | None = None
        self._notice: Text | str = ""
        self._render: subprocess.Popen | None = None
        self._acted = self._seen = time.monotonic()
        self._recover_at = 0.0

    # ---- views ----

    def seen(self, acted: bool) -> None:
        """Any request keeps the service up; only pressing something keeps a test going."""
        self._seen = time.monotonic()
        if acted:
            self._acted = self._seen

    def idle_for(self) -> float:
        """Seconds without any use. A test in progress or a player still to be handed back counts as use."""
        with self._lock:
            active = self._test is not None and self._test.phase != "done"
        return 0.0 if active or pending() else time.monotonic() - self._seen

    def view(self) -> dict:
        """What the page may know. Which clip X is stays out of it, and so does the score until the end."""
        with self._lock:
            t = self._test
            if t is None:
                return {"phase": "idle", "notice": self._notice}
            out = {
                "phase": t.phase, "notice": self._notice, "player": t.player_name, "track": t.track,
                "names": t.names, "seconds": t.seconds, "start": t.start, "trials": t.trials,
            }
            if t.phase == "preparing":
                out["step"] = t.step
            elif t.phase == "testing":
                out.update(trial=len(t.answers) + 1, heard_x=t.heard_x, now=t.now, rates=t.rates)
            else:
                out["result"] = t.result
            return out

    def options(self) -> dict:
        players = catalog.list_players(self.lms)
        for row in players:
            row.pop("job", None)
        return {
            "players": players,
            "presets": catalog.list_presets(catalog.read_json(config.PROFILES_FILE)),
            "seconds": list(config.CLIP_SECONDS),
            "trials": [{"count": n, "needed": stats.needed(n)} for n in config.TRIAL_COUNTS],
        }

    # ---- starting ----

    def start(self, player: str, a: str, b: str, seconds: int, trials: int, start: float | None) -> None:
        if seconds not in config.CLIP_SECONDS or trials not in config.TRIAL_COUNTS:
            raise NotReady(INVALID)
        if a == b:
            raise NotReady("Please choose two different presets.")
        profiles = catalog.read_json(config.PROFILES_FILE)
        known = {p["id"]: p for p in catalog.list_presets(profiles)}
        if a not in known or b not in known:
            raise NotReady("The selected preset no longer exists. Please choose again.")
        if known[a]["why"] or known[b]["why"]:
            raise NotReady("Presets with DSD output cannot be tested.")
        with self._op:
            with self._lock:
                if self._test and self._test.phase != "done":
                    raise NotReady("A test is already in progress.")
            if any(o.player == player for o in pending()):
                recover(self.lms)
            if any(o.player == player for o in pending()):
                raise NotReady("The previous test is still being cleaned up. Please try again shortly.")
            row = next((p for p in catalog.list_players(self.lms) if p["id"] == player), None)
            if row is None or row["why"]:
                raise NotReady(row["why"] if row else catalog.NOT_CONNECTED)
            if row["track"]["duration"] < seconds:
                raise NotReady(catalog.TOO_SHORT)
            latest = max(0.0, row["track"]["duration"] - seconds - 0.6)
            begin = min(latest, max(0.0, row["track"]["position"] if start is None else start))
            if any(catalog.plays_native_dsd(profiles["presets"][pid], row["job"]) for pid in (a, b)):
                raise NotReady("This track requires upsampling in both presets. Please choose another track or preset.")
            job = dict(row["job"], start=round(begin, 2), seconds=seconds, presets={
                side: {"id": pid, "container": catalog.container_for(profiles["presets"][pid], row["job"]["max_rate"])}
                for side, pid in (("a", a), ("b", b))
            })
            self._prepare_files(job, profiles)
            test = Test(
                player=player, player_name=row["name"], track=row["track"]["title"],
                names={"a": known[a]["name"], "b": known[b]["name"]},
                seconds=seconds, trials=trials, start=job["start"],
            )
            with self._lock:
                self._test, self._notice = test, ""
        threading.Thread(target=self._run_render, args=(test,), daemon=True).start()

    def _prepare_files(self, job: dict, profiles: dict) -> None:
        clear_cache()
        if shutil.disk_usage(config.CACHE_ROOT).free < config.MIN_FREE_BYTES:
            raise NotReady("Not enough free disk space. At least {size} GiB is required.", size=config.MIN_FREE_BYTES // 1024**3)
        config.WORK_DIR.mkdir(parents=True, exist_ok=True)
        config.PLAY_DIR.mkdir(parents=True, exist_ok=True)
        # A frozen copy without device bindings: edits made during the test change nothing, and --preset decides.
        frozen = dict(profiles, device_bindings={})
        (config.WORK_DIR / "profiles.json").write_text(json.dumps(frozen, ensure_ascii=False), encoding="utf-8")
        shutil.copyfile(config.EFFECTS_FILE, config.WORK_DIR / "effects.json")
        # A copy of the loudness library, so presets that follow it behave as usual without touching the original.
        for suffix in ("", "-wal"):
            try:
                shutil.copyfile(f"{config.LUFS_DB_FILE}{suffix}", config.WORK_DIR / f"lufs.sqlite{suffix}")
            except OSError:
                break
        (config.WORK_DIR / "job.json").write_text(json.dumps(job), encoding="utf-8")

    def _run_render(self, test: Test) -> None:
        try:
            self._render_clips(test)
        except (OSError, ValueError, KeyError) as exc:
            print(f"hifi-abx: render failed: {exc}", file=sys.stderr)
            with self._op:
                with self._lock:
                    if self._test is not test:
                        return
                    self._render = self._test = None
                    self._notice = Text("The clips could not be prepared. Please try again later.")
                clear_cache()

    def _render_clips(self, test: Test) -> None:
        cmd = [sys.executable, "-B", "-m", "hifi_abx.render_job", str(config.WORK_DIR / "job.json")]
        with self._lock:
            if self._test is not test:
                return
            proc = self._render = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, start_new_session=True
            )
        killer = threading.Timer(config.RENDER_TIMEOUT_SEC, _kill_group, args=(proc,))
        killer.daemon = True
        killer.start()
        try:
            with proc.stdout:
                for line in proc.stdout:
                    with self._lock:
                        test.step = line.strip() or test.step
            proc.wait()
        finally:
            killer.cancel()
            _kill_group(proc)
            proc.wait()
        result = catalog.read_json(config.WORK_DIR / "result.json") if proc.returncode in (0, 1) else {}
        with self._op:
            with self._lock:
                if self._render is proc:
                    self._render = None
                if self._test is not test:
                    return
                if proc.returncode == 0 and "rate" in result:
                    test.rates, test.gains = result["rate"], result["gain_db"]
                    test.phase = "testing"
                    self._next_trial(test)
                    self.seen(acted=True)
                    return
                self._test = None
                if result.get("error") == "silent":
                    self._notice = Text("The selected clip is silent or too quiet. Please choose another start position.")
                else:
                    self._notice = Text("The clips could not be prepared. Please choose another track or preset.")
            clear_cache()

    @staticmethod
    def _next_trial(test: Test) -> None:
        test.truth, test.heard_x, test.now = secrets.choice("ab"), False, ""

    # ---- running ----

    def _active(self) -> Test:
        with self._lock:
            if self._test is None or self._test.phase != "testing":
                raise NotReady("The test has ended.")
            return self._test

    def play(self, which: str) -> None:
        if which not in ("a", "b", "x"):
            raise NotReady(INVALID)
        with self._op:
            test = self._active()
            try:
                if not self.transport.playing:
                    self.transport.begin(test.player)
                elif not self.transport.on_clip():
                    self._end(TAKEN)
                    raise NotReady(TAKEN)
                # Every press gets a new file name, so neither the queue nor the player shows a repeat.
                name = _publish(test.truth if which == "x" else which)
                spacer = _publish("spacer") if test.rates["a"] != test.rates["b"] else ""
                self.transport.play(name, spacer)
            except (LmsError, OSError) as exc:
                print(f"hifi-abx: play failed: {exc}", file=sys.stderr)
                with self._lock:
                    test.now = ""
                raise NotReady("The clip could not be played. Please try again.") from exc
            for old in config.PLAY_DIR.iterdir():
                if old.name != name:
                    old.unlink(missing_ok=True)
            with self._lock:
                test.now = which
                if which == "x" and not test.heard_x:
                    test.heard_x, test.heard_at = True, time.monotonic()

    def answer(self, choice: str, trial: int) -> None:
        if choice not in ("a", "b"):
            raise NotReady(INVALID)
        with self._op:
            test = self._active()
            with self._lock:
                if trial != len(test.answers) + 1:
                    raise NotReady("This question has already been answered.")
                if not test.heard_x or time.monotonic() - test.heard_at < config.MIN_LISTEN_SEC:
                    raise NotReady("Please listen to X before answering.")
                test.answers.append(choice == test.truth)
                last = len(test.answers) >= test.trials
                if not last:
                    self._next_trial(test)
            if last:
                self._finish(test)
            else:
                self.play("x")

    def finish(self) -> None:
        """The user ends the test: before the last answer that means no score."""
        with self._op:
            with self._lock:
                test, render = self._test, self._render
                if test is None:
                    return
                if test.phase != "testing":
                    self._test, self._notice = None, ""
            if test.phase == "testing":
                self._finish(test)
            elif test.phase == "preparing":
                if render:
                    _kill_group(render)
                    render.wait()
                clear_cache()

    def _finish(self, test: Test) -> None:
        done = len(test.answers) >= test.trials
        result = {"complete": done, "answered": len(test.answers), "rates": test.rates, "gains": test.gains}
        if done:
            correct = sum(test.answers)
            result.update(
                correct=correct,
                needed=stats.needed(test.trials),
                guess=stats.guess_probability(correct, test.trials),
            )
        with self._lock:
            test.result, test.phase, test.now = result, "done", ""
            self.seen(acted=True)
        self._give_back(resume=True)

    def _end(self, notice: Text) -> None:
        """Close the test without a score because something else happened on the player."""
        with self._lock:
            self._test, self._notice = None, notice
            self.seen(acted=True)
        self._give_back(resume=False)

    def _give_back(self, resume: bool) -> None:
        try:
            self.transport.restore(resume)
        except LmsError as exc:
            print(f"hifi-abx: player not restored yet: {exc}", file=sys.stderr)
            self.transport = Transport(self.lms)  # the restore file is still there and tick() keeps trying
        clear_cache()

    # ---- background ----

    def tick(self) -> None:
        """Called every couple of seconds: notices when the player is used for something else, or nobody is there."""
        with self._lock:
            test = self._test
            phase = test.phase if test else ""
        if phase == "testing":
            with self._op:
                if self._test is not test or test.phase != "testing":
                    return
                if time.monotonic() - self._acted > config.SESSION_IDLE_SEC:
                    self._end(Text("The test was ended after a long period of inactivity."))
                    return
                if not self.transport.playing:
                    return
                try:
                    taken = not self.transport.on_clip()
                except LmsError:
                    return
                if taken:
                    self._end(TAKEN)
        elif phase != "preparing" and time.monotonic() >= self._recover_at:
            self._recover_at = time.monotonic() + RECOVER_SEC
            with self._op:
                if self.transport.origin is None and pending():
                    recover(self.lms)

    def shutdown(self) -> None:
        """Stop rendering; the service's stop step puts the player back."""
        with self._lock:
            render = self._render
        if render:
            _kill_group(render)


def _publish(clip: str) -> str:
    """Give a prepared file a fresh random name in the directory the player reads from."""
    name = f"{secrets.token_hex(12)}.ogf"
    os.link(config.WORK_DIR / f"{clip}.ogf", config.PLAY_DIR / name)
    return name


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def clear_cache() -> None:
    for path in (config.WORK_DIR, config.PLAY_DIR):
        shutil.rmtree(path, ignore_errors=True)
