"""Bit reference for short stereo fixtures. Python 3.13+, standard library only.

render(profile, multiple, ratio, frames, seed) accepts (L,R) pairs at PCM
full scale ±1. It returns two bytes per 8 DSD samples, L before R, MSB first:
exactly len(frames)*ratio bits per channel. Zeros fill up the last byte.
"""
from math import copysign, fma, isfinite, pi, sin, sqrt
from pathlib import Path

MASK = (1 << 64) - 1


def read_rate(path, multiple):
    """Read a valid preset. File validation belongs to the C++ reader."""
    active = False
    values = {}
    for line in Path(path).read_text(encoding="utf-8-sig").split("\n"):
        tokens = line.split("#", 1)[0].split()
        if not tokens:
            continue
        key, *args = tokens
        if key == "rate":
            active = int(args[0]) == multiple
        elif active and key in ("sum", "zeros", "adapt", "drive", "dither"):
            values[key] = list(map(float, args))
    if not values:
        raise ValueError("unsupported DSD rate")
    return values


def i0(t):
    value = term = 1.0
    for k in range(1, 65):
        term *= (t * t) / (4.0 * k * k)
        value += term
        if term < value * 1e-20:
            break
    return value


def kernel(ratio):
    if not 4 <= ratio <= 192:
        raise ValueError("invalid interpolation ratio")
    table = []
    for i in range(ratio):
        total = 0.0
        taps = []
        for j in range(20):
            x = (j - 10) + i / ratio
            a = pi * x
            sinc = sin(a) / a if i else float(j == 10)
            t = sinc * i0(16.0 * sqrt(max(0.0, 1.0 - x * x / 100.0)))
            total += t  # sequential, deliberately not Python's compensated sum()
            taps.append(t)
        table.append([(t / total) * (1.0 - 2.0**-17) for t in taps])
    return table


def interpolate(memory, taps, limit):
    a = b = 0.0
    for i in range(0, 20, 2):
        a = fma(taps[i], memory[i], a)
        b = fma(taps[i + 1], memory[i + 1], b)
    return max(-limit, min(limit, a + b))


def initial(seed, channel):
    z = (seed + (channel + 1) * 0x9E3779B97F4A7C15) & MASK
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK
    return (z ^ (z >> 31)) or (channel + 1)


class Loop:
    def __init__(self, cfg, multiple, seed, channel):
        self.a = cfg["sum"]
        self.bx, self.bp = cfg["adapt"]
        self.drive, = cfg["drive"]
        self.dither, = cfg["dither"]
        self.g = []
        for hz in cfg["zeros"]:
            t = sin(pi * hz / (44100.0 * multiple))
            self.g.append(4.0 * (t * t))
        # what an endless 0x69, with which the player fills every pause, leaves between two of its bytes
        self.x = 0.0
        self.p, self.q = [0.0, 0.5, -1.0], [-1.0, 2.0, -3.5]
        self.rng = initial(seed, channel)
        self.guards = 0

    def group(self, inputs):
        a, p, q = self.a, self.p, self.q
        self.rng ^= (self.rng << 13) & MASK
        self.rng ^= self.rng >> 7
        self.rng ^= (self.rng << 17) & MASK
        maximum = 0.0
        nibble = 0
        for j, u in enumerate(inputs):
            f = fma(-4.0 * u, u, 1.0)
            ax = fma(self.bx, f, 1.0)
            ap = fma(self.bp, f, a[1])
            mid = fma(a[3], p[1], a[4] * q[1])
            tail = fma(a[5], p[2], a[6] * q[2])
            noise = ((self.rng >> (16 * j)) & 65535) / 65536.0 - 0.5
            other = fma(self.drive, u, noise * (2.0 * self.dither))
            s = fma(a[2], q[0], (mid + tail) + other)
            s = fma(ax, self.x, fma(ap, p[0], s))
            maximum = max(maximum, abs(s))
            bit = copysign(1.0, s)
            nibble = (nibble << 1) | int(bit > 0)
            for k in (2, 1, 0):
                source = q[k - 1] if k else self.x
                p[k] = fma(-self.g[k], q[k], p[k]) + source
                q[k] += p[k]
            self.x = (self.x + u) - bit
        if maximum >= 2.75:
            self.guards += 1
            if not isfinite(self.x) or abs(self.x) > 32:
                self.x = 0.0
            d = max(0.0, maximum - 3.2)
            scale = 0.62 / (1.0 + 18.0 * d * d)
            for k in range(3):
                p[k] = p[k] * scale if scale else 0.0
                q[k] = q[k] * scale if scale else 0.0
                scale *= 0.67
        return nibble


def render(profile, multiple, ratio, frames, seed=1, limit=0.5):
    cfg = read_rate(profile, multiple)
    taps = kernel(ratio)
    loops = [Loop(cfg, multiple, seed, ch) for ch in (0, 1)]
    memory = [[0.0] * 20 for _ in loops]
    pending = [[], []]
    data = bytearray()

    def flush_group():
        data.extend(loop.group(p[:4]) << 4 | loop.group(p[4:]) for loop, p in zip(loops, pending))
        for p in pending:
            p.clear()

    samples = -(10 * ratio + 1)  # the delay of the interpolator, and the one bit that sox-dsd is early: dropped in front of the loop
    valid = len(frames) * ratio
    for frame in [*frames, *[(0.0, 0.0)] * 11]:  # silence brings out what the interpolator still holds
        for ch in (0, 1):
            x = float(frame[ch])
            memory[ch].insert(0, 0.5 * x if 1e-30 <= abs(x) <= 8 else 0.0)
            memory[ch].pop()
        for phase in taps:
            samples += 1
            if not 0 < samples <= valid:
                continue
            for ch in (0, 1):
                pending[ch].append(interpolate(memory[ch], phase, limit))
            if len(pending[0]) == 8:
                flush_group()
    if valid % 8:
        for p in pending:
            p.extend([0.0] * (8 - len(p)))
        flush_group()
        keep = 0xFF00 >> valid % 8 & 255
        data[-2] &= keep
        data[-1] &= keep
    return bytes(data)
