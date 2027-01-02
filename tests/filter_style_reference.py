"""Independent float64 reference for the 'fir 1' filter description. Requires only NumPy."""
from math import ceil, erfc, fsum, isfinite
from numbers import Integral
import re

import numpy as np


def _check(ok, what):
    if not ok:
        raise ValueError("Invalid filter style: " + what)


def _integer(s):
    _check(re.fullmatch(r"[0-9]+", s), "expected an unsigned integer")
    return int(s)


def _number(s):
    _check(re.fullmatch(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", s), "bad number")
    v = float(s)
    _check(isfinite(v), "nonfinite number")
    return v


def _section(rows):
    """Validate the whole section, even if this track will use a different one."""
    s = {"tone": [], "stages": []}
    factor, size = 1, 1
    for key, args, data in rows:
        _check(key not in s or key == "tone", "repeated " + key)
        if key == "phase":
            p = _number(args[0])
            _check(0 <= p <= 100, "phase")
            s[key] = p
        elif key == "reach":
            r = _integer(args[0])
            _check(16 <= r <= 2048, "reach")
            s[key] = r
        elif key == "tone":
            x, y = map(_number, args)
            prev = s[key][-1][0] if s[key] else 0
            _check(x > prev and -24 <= y <= 6, "tone")
            s[key].append((x, y))
        elif key == "edge":
            a, b = map(_number, args)
            _check(a >= 0 and b - a >= 2000, "edge")
            s[key] = a, b
        elif key == "sinc":
            c, r = map(_number, args[:2])
            _check(.05 <= c <= .5 and 16 <= r <= 262144 and args[2] in ("gauss", "flat"), "sinc")
            s[key] = c, r, args[2]
        elif key == "points":
            _check(args[0] in ("hz", "rate") and len(data) >= 4 and len(data) % 2 == 0, "points")
            x, y = np.asarray(data).reshape(-1, 2).T
            _check(x[0] >= 0 and np.all(np.diff(x) > 0) and np.all((-320 <= y) & (y <= 48)), "points")
            s[key] = args[0], x, y
        else:
            k, n = map(_integer, args[:2])
            div = _number(args[2])
            _check(k in (2, 4, 8, 16) and factor * k <= 16 and n > 0 and div > 0, key)
            size = (size - 1) * k + n
            factor *= k
            _check(size - 1 <= 4096 * factor, "cascade length")
            if key == "taps":
                _check(len(data) == n and not s["stages"], "taps")
                s[key] = _integer(args[3])
                _check(s[key] * k < n, "delay")
            else:
                _check(len(data) == (n + 1) // 2 and "taps" not in s, "stage")
                data = data[n % 2:][::-1] + data
            s["stages"].append((k, np.array(data) / div))
    forms = ("edge" in s, "points" in s, bool(s["stages"]), "sinc" in s)
    _check(sum(forms) == 1 and (not s["tone"] or forms[0]), "missing or mixed forms")
    _check(not (forms[2] or forms[3]) or not ({"phase", "reach"} & s.keys()), "phase or reach with coefficients or a sinc")
    return s


def _parse(text):
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    _check(len(text.encode("utf-8")) <= 262144, "file size")
    lines = [line.split() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    _check(lines and lines[0] == ["fir", "1"], "version")
    arity = {"edge": 2, "tone": 2, "points": 1, "phase": 1, "reach": 1, "sinc": 3, "stage": 3, "taps": 4}
    header, blocks, rows = {}, {}, []
    floor = 0
    for key, *args in lines[1:]:
        if key in ("order", "at-1x") or re.fullmatch(r"(name|short|group)(\.[a-zA-Z0-9_-]+)?", key):
            _check(key not in header and args, key)
            header[key] = " ".join(args)
            if key in ("order", "at-1x"):
                header[key] = _integer(header[key])
        elif key == "rate":
            _check(len(args) == 1, "rate")
            f = _integer(args[0])
            _check(f > floor and 0 not in blocks, "rate order")
            floor = f
            rows = blocks[f] = []
        elif key in arity:
            _check(len(args) == arity[key], key)
            if not blocks:
                blocks[0] = rows
            rows.append((key, args, []))
        else:
            _check(blocks and rows and rows[-1][0] in ("stage", "taps", "points"), key)
            rows[-1][2].extend(map(_number, (key, *args)))
    _check(blocks, "no filter")
    sections = {f: _section(v) for f, v in blocks.items()}
    if "at-1x" in header:
        _check(not any(s["stages"] for s in sections.values()), "at-1x with coefficients")
    return header.get("at-1x"), sections


def _tone(points, f):
    """Cubic Hermite interpolation in dB, horizontal at each end."""
    if not points:
        return 0.
    x, y = np.array([(0., 0.), *points]).T
    h = np.diff(x)
    d = np.diff(y) / h
    m = np.zeros_like(x)
    for i in range(1, len(d)):
        if d[i - 1] * d[i] > 0:
            a, b = 2*h[i] + h[i - 1], h[i] + 2*h[i - 1]
            m[i] = (a + b) / (a/d[i - 1] + b/d[i])
    j = np.clip(np.searchsorted(x, f, side="right") - 1, 0, len(d) - 1)
    u = (np.minimum(f, x[-1]) - x[j]) / h[j]
    v = 1 - u
    return (y[j]*(1 + 2*u)*v*v + y[j + 1]*(1 + 2*v)*u*u
            + h[j]*u*v*(m[j]*v - m[j + 1]*u))


def _level(s, rate, f):
    if "points" in s:
        unit, x, y = s["points"]
        level = np.interp(f if unit == "hz" else f/rate, x, y)
        return 10.**(level/20)
    a, b = s["edge"]
    b = min(b, rate/2)
    a = min(a, b - 2000)
    p, q = 2.2752020712245065, 4.264890793922845
    width = (b - a) / (p + q)
    z = (f - a - p*width) / (np.sqrt(2.)*width)
    edge = np.fromiter(map(erfc, z), float, len(z)) * .5
    return edge * 10.**(_tone(s["tone"], f)/20)


def _curve(s, rate, L):
    n = 8192*L
    r = s.get("reach", min(1024, ceil(rate/250)))
    f = np.arange(n//2 + 1) * (rate/8192)
    a = _level(s, rate, f)
    if s.get("phase", 0):
        # The floor protects only the logarithm. Keep the original magnitude.
        c = np.fft.irfft(np.log(np.maximum(a, 1e-7)))
        c[1:n//2] *= 2
        c[n//2 + 1:] = 0
        a = a * np.exp(1j * (s["phase"]/100) * np.fft.rfft(c).imag)
    j = np.arange(-r*L, r*L + 1)
    w = np.cos(np.pi/2 * np.clip(4*np.abs(j)/(r*L) - 3, 0, 1))**2
    # irfft includes 1/n. Zero stuffing needs an additional gain of L.
    return L * np.fft.irfft(a)[j] * w, r, r


# The flat-top window HFT248D of Heinzel, Ruediger and Schilling (2002), equation 194, with its time zero in the middle.
FLAT = (1, 1.985844164102, 1.791176438506, 1.282075284005, .667777530266, .240160796576, .056656381764, .008134974479, .000624544650,
        .000019808998, .000000132974)


def _sinc(s, L):
    """The sinc of an ideal low-pass under a window that ends `reach` input samples from its middle."""
    cutoff, reach, window = s["sinc"]
    _check(2*reach*L <= 2**20, "length")
    d = ceil(reach)
    j = np.arange(-d*L, int(reach*L) + 1)
    x = j/(reach*L)
    w = np.exp(-32*x*x) if window == "gauss" else sum(a*np.cos(np.pi*k*x) for k, a in enumerate(FLAT))/sum(FLAT)
    return 2*cutoff*np.sinc(2*cutoff*j/L) * np.where(np.abs(x) <= 1, w, 0), d, d


def _coefficients(s, L):
    h, K = np.ones(1), 1
    for step, taps in s["stages"]:
        x = np.zeros((len(h) - 1)*step + 1)
        x[::step] = h
        h = np.convolve(x, taps)
        K *= step
    m = s["taps"]*K if "taps" in s else (len(h) - 1)/2
    c = min(K, L)
    pad = 0 if K == L else 16/c
    d = ceil(m/K + pad)
    t = ceil((len(h) - 1 - m)/K + pad)
    _check(d + t <= 4096, "length")
    if L == K:
        # A half-sample centre is between output indices d*K-1 and d*K.
        left = d*K - ceil(m)
        length = (d + t)*K + 1 - int(m % 1 != 0)
        return np.pad(h, (left, length - len(h) - left)), d, t

    # A common grid represents even the half-sample centres exactly.
    grid = max(2*K, L)
    x = np.zeros((len(h) - 1)*(grid//K) + 1)
    x[::grid//K] = h
    r = 16*grid//c
    u = np.arange(-r, r + 1) * (c/grid)
    sinc = np.where(u == np.rint(u), (u == 0).astype(float), np.sinc(u))
    y = np.convolve(x, (c/K)*sinc*np.kaiser(len(u), 15.))
    i = np.arange(-d*L, t*L + 1)*(grid//L) + int(m*grid/K) + r
    valid = (i >= 0) & (i < len(y))
    out = np.zeros(len(i))
    out[valid] = y[i[valid]]
    return out, d, t


def _raw(s, rate, L):
    return _coefficients(s, L) if s["stages"] else _sinc(s, L) if "sinc" in s else _curve(s, rate, L)


def design(text, input_rate, ratio):
    """Return (float64 taps, delay, tail) in output, input and input samples."""
    _check(isinstance(input_rate, Integral) and 8000 <= input_rate <= 768000, "input rate")
    _check(isinstance(ratio, Integral) and ratio in (1, 2, 4, 8, 16), "ratio")
    rate, L = int(input_rate), int(ratio)
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise", under="ignore"):
            at_1x, sections = _parse(text)
            s = sections[max((f for f in sections if f <= rate), default=min(sections))]
            if L == 1 and (at_1x is None or rate < at_1x):
                return np.ones(1), 0, 0
            h, d, t = _raw(s, rate, L)
            for p in range(L):
                branch = h[p::L]
                total = fsum(branch)
                _check(.5 - 1e-9 <= total <= 2. + 1e-9, "branch sum")  # coefficients such as 0.05 add up to just the limit
                branch /= total
                _check(np.abs(branch).sum() <= 10.**1.5, "branch gain")
            return h, d, t
    except (FloatingPointError, OverflowError) as exc:
        raise ValueError("Invalid filter arithmetic") from exc
