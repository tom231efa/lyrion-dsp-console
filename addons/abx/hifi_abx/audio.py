"""Clip measurement and encoding: loudness, gain, fades and FLAC output."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import wave

import numpy as np

FULL_SCALE_24 = 2.0**23
CHUNK_FRAMES = 1 << 19
AUDIBLE_HZ = 20000.0
MATCH_TOLERANCE_DB = 0.02
CALIBRATION_DB = -0.648  # full-scale 997 Hz in one channel reads -3.01, as BS.1770 asks


class ClipError(Exception):
    """The rendered audio cannot be used for a test."""


def _biquad_power(freqs: np.ndarray, rate: int, b: tuple, a: tuple) -> np.ndarray:
    z = np.exp(-2j * np.pi * freqs / rate)
    return np.abs((b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)) ** 2


def k_weight_power(freqs: np.ndarray, rate: int) -> np.ndarray:
    """Squared magnitude of the BS.1770 K-weighting, the same at every sample rate and limited to the audible band."""
    k = np.tan(np.pi * 1681.974450955533 / rate)
    q = 0.7071752369554196
    vh = 10 ** (3.999843853973347 / 20)
    vb = vh**0.4996667741545416
    shelf = _biquad_power(
        freqs, rate,
        (vh + vb * k / q + k * k, 2 * (k * k - vh), vh - vb * k / q + k * k),
        (1 + k / q + k * k, 2 * (k * k - 1), 1 - k / q + k * k),
    )
    k = np.tan(np.pi * 38.13547087602444 / rate)
    q = 0.5003270373238773
    norm = 1 + k / q + k * k
    highpass = _biquad_power(freqs, rate, (1, -2, 1), (norm, 2 * (k * k - 1), 1 - k / q + k * k))
    return np.where(freqs <= AUDIBLE_HZ, shelf * highpass, 0.0)


class Clip:
    """A span of a 24-bit stereo WAV file."""

    def __init__(self, path: Path, start_sec: float, seconds: float) -> None:
        self.path = path
        with wave.open(str(path), "rb") as w:
            if w.getnchannels() != 2 or w.getsampwidth() != 3:
                raise ClipError("expected 24-bit stereo")
            self.rate = w.getframerate()
            available = w.getnframes()
        self.used_bits = 0
        self.first = round(start_sec * self.rate)
        self.frames = round(seconds * self.rate)
        if self.first + self.frames > available:
            raise ClipError("rendered audio is shorter than the clip")

    def blocks(self, size: int):
        """Yield int32 arrays of shape (frames, 2)."""
        with wave.open(str(self.path), "rb") as w:
            w.setpos(self.first)
            left = self.frames
            while left > 0:
                raw = np.frombuffer(w.readframes(min(size, left)), np.uint8).reshape(-1, 2, 3)
                if not len(raw):
                    raise ClipError("rendered audio ended early")
                wide = np.zeros((len(raw), 2, 4), np.uint8)
                wide[:, :, 1:] = raw
                yield wide.view("<i4").reshape(-1, 2) >> 8
                left -= len(raw)

    def loudness_db(self) -> float:
        """K-weighted level of the clip in dB, averaged over 100 ms blocks."""
        size = self.rate // 10
        window = np.hanning(size)[:, None]
        weight = k_weight_power(np.fft.rfftfreq(size, 1 / self.rate), self.rate)[:, None]
        power, count = 0.0, 0
        for block in self.blocks(size):
            if len(block) < size:
                break
            self.used_bits |= int(np.bitwise_or.reduce(block, axis=None))
            spectrum = np.fft.rfft(block / FULL_SCALE_24 * window, axis=0)
            power += float(np.sum(np.abs(spectrum) ** 2 * weight))
            count += 1
        if not count or power <= 0:
            raise ClipError("silent")
        level = CALIBRATION_DB + 10 * np.log10(power * 2 / (count * size * float(np.sum(window**2))))
        if level < -70:
            raise ClipError("silent")
        return float(level)


def matching_gains(level_a: float, level_b: float) -> tuple[float, float]:
    """Attenuation in dB that brings the louder clip down to the quieter one."""
    diff = level_a - level_b
    if abs(diff) <= MATCH_TOLERANCE_DB:
        return 0.0, 0.0
    return (-diff, 0.0) if diff > 0 else (0.0, diff)


@contextmanager
def _flac(out: Path, rate: int):
    """An encoder that takes 24-bit frames. Frames stay uncompressed, so equally long clips have equally large files."""
    cmd = [
        "flac", "--totally-silent", "--force", "--ogg", "--lax", "--no-padding", "--serial-number=1",
        "--blocksize=4608", "--no-mid-side", "--max-lpc-order=0",
        "--disable-constant-subframes", "--disable-fixed-subframes",
        "--force-raw-format", "--endian=little", "--sign=signed", "--channels=2", "--bps=24",
        f"--sample-rate={rate}", "--tag=TITLE=ABX", "--tag=ARTIST=ABX", "--tag=ALBUM=ABX",
        f"--output-name={out}", "-",
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"}) as proc:
        def write(frames: np.ndarray) -> None:
            proc.stdin.write(frames.astype("<i4").view(np.uint8).reshape(-1, 2, 4)[:, :, :3].tobytes())
        try:
            yield write
            proc.stdin.close()
        except BrokenPipeError:
            pass
    if proc.returncode != 0:
        raise ClipError(f"flac exited with {proc.returncode}")


def encode_silence(out: Path, rate: int, seconds: float) -> None:
    with _flac(out, rate) as write:
        write(np.zeros((round(seconds * rate), 2), np.int32))


def encode(clip: Clip, out: Path, gain_db: float, fade_sec: float, lead_sec: float = 0.0) -> None:
    """Write the clip as Ogg FLAC, optionally after some silence. Call loudness_db() first: it also finds the bit depth."""
    gain = 10 ** (gain_db / 20)
    # 16-bit audio in a 24-bit file would come out smaller and give itself away, so it gets the 24-bit dither too.
    dither = gain_db != 0 or not clip.used_bits & 1
    fade = max(1, round(fade_sec * clip.rate))
    rng = np.random.default_rng()
    pos = 0
    with _flac(out, clip.rate) as write:
        if lead_sec:
            write(np.zeros((round(lead_sec * clip.rate), 2), np.int32))
        for block in clip.blocks(CHUNK_FRAMES):
            idx = np.arange(pos, pos + len(block))
            edge = np.minimum(idx, clip.frames - 1 - idx)
            x = block.astype(np.float64) * gain
            near = edge < fade
            if near.any():
                x[near] *= 0.5 - 0.5 * np.cos(np.pi * edge[near, None] / fade)
            if dither:
                x += rng.random(x.shape) - rng.random(x.shape)
            write(np.clip(np.rint(x), -FULL_SCALE_24, FULL_SCALE_24 - 1))
            pos += len(block)
