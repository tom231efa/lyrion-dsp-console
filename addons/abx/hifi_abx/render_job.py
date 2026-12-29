"""Renders both sides of a test in a process of its own.

usage: python3 -m hifi_abx.render_job JOB.json
Prints one progress word per line; the outcome goes to result.json beside the job file.
"""

import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import threading

from . import config
from .audio import Clip, ClipError, encode, encode_silence, matching_gains

MAX_FILE_BYTES = 1024**3


def _step_aside() -> None:
    """Use only what nobody else wants: real playback on this machine always goes first."""
    os.nice(19)
    try:
        os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
    except OSError:
        pass
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ["OMP_NUM_THREADS"] = str(max(1, min(4, (os.cpu_count() or 2) // 2)))


def _render(job: dict, side: str, private: Path) -> Path:
    """Run the pipeline the way playback after a seek does, and keep only as much of its output as the clip needs."""
    preset = job["presets"][side]
    out = private / f"{side}.wav"
    start = max(0.0, job["start"] - config.PREROLL_SEC)
    pipeline = [
        sys.executable, "-B", "-m", "hifi_abx.pipeline_shim", str(private),
        "--client", job["player"], "--player", job["model"], "--preset", preset["id"],
        "--in-fmt", job["in_fmt"], "--out-fmt", preset["container"], "--in-bits", str(job["bits"]),
        "--file", job["file"], "--start", f"{job['offset'] + start:.3f}",
    ]
    if job["cue_end"]:
        pipeline += ["--end", f"{job['cue_end']:.3f}"]
    needed = job["start"] - start + job["seconds"] + 0.1
    to_wav = [
        "ffmpeg", "-v", "error", "-nostdin", "-y", "-i", "pipe:0", "-map", "0:a:0",
        "-t", f"{needed:.3f}", "-ac", "2", "-c:a", "pcm_s24le", str(out),
    ]
    with subprocess.Popen(pipeline, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as src:
        notes = []
        reader = threading.Thread(target=lambda: notes.append(src.stderr.read()[-2000:]), daemon=True)
        reader.start()
        done = subprocess.run(to_wav, stdin=src.stdout, check=False)
        src.stdout.close()
        src.terminate()
        try:
            src.wait(10)
        except subprocess.TimeoutExpired:
            src.kill()
        reader.join(5)
    if done.returncode:
        raise ClipError(f"no audio from the pipeline: {b''.join(notes).decode(errors='replace').strip()}")
    return out


def _spacer_rate(rates: set[int], limit: int) -> int:
    """A rate from the other clock family, so reaching either clip from it is the same kind of change."""
    family = (96000, 48000) if all(r % 44100 == 0 for r in rates) else (88200, 44100)
    return next((r for r in family if r <= limit), family[-1])


def run(job: dict, private: Path) -> dict:
    preroll = min(job["start"], config.PREROLL_SEC)
    clips = {}
    for side in ("a", "b"):
        print(side, flush=True)
        clips[side] = Clip(_render(job, side, private), preroll, job["seconds"])
    print("match", flush=True)
    levels = {side: clip.loudness_db() for side, clip in clips.items()}
    gains = dict(zip(("a", "b"), matching_gains(levels["a"], levels["b"])))
    rates = {side: clip.rate for side, clip in clips.items()}
    # A converter pauses or clicks when the rate changes. If the rates differ, that alone would tell whether X is what
    # played before, so every jump goes through silence at a third rate and each clip starts after a short pause.
    uneven = rates["a"] != rates["b"]
    if uneven:
        encode_silence(private / "spacer.ogf", _spacer_rate(set(rates.values()), job["max_rate"]), config.SPACER_SEC)
    for side, clip in clips.items():
        encode(clip, private / f"{side}.ogf", gains[side], config.FADE_SEC, config.LEAD_SEC if uneven else 0.0)
        clip.path.unlink()
    return {"rate": rates, "gain_db": {side: round(gain, 2) for side, gain in gains.items()}}


def main() -> int:
    job_file = Path(sys.argv[1])
    private = job_file.parent
    _step_aside()
    job = json.loads(job_file.read_text(encoding="utf-8"))
    try:
        result = run(job, private)
    except ClipError as exc:
        print(f"hifi-abx: {exc}", file=sys.stderr)
        result = {"error": "silent" if str(exc) == "silent" else "render"}
    finally:
        shutil.rmtree(private / "kernels", ignore_errors=True)
    (private / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
