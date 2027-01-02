"""coefficients.py <file.rs>   works out the coefficients of dsd-plus; tests/test_dsd_coefficients.py checks the file in Git

Their last bits decide the last bits of the output. The arithmetic is that of the `long double` of x86 (mantissas of 64 bits), which
Rust does not have; here it is done in whole numbers, every step rounded half to even. So no mathematics library takes part in it,
and every system gives the same coefficients. At the start of the program this would take too long.
"""
import math
import sys
import textwrap

CLOCKS = (352800, 384000)
RATIOS = (8, 16, 32, 64, 128, 256)
POINT = 300  # bits after the point in sine()


def rounded(m, e, bits=64, more=False):
    """m * 2^e with so many bits. `more` says that something smaller than m was lost before."""
    if more:
        m, e = 4 * m + (1 if m > 0 else -1), e - 2
    excess = abs(m).bit_length() - bits
    if excess <= 0:
        return m, e
    size, rest = divmod(abs(m), 1 << excess)
    size += (2 * rest, size & 1) > (1 << excess, 0)
    return (size if m > 0 else -size), e + excess


def add(a, b):
    e = min(a[1], b[1])
    return rounded((a[0] << a[1] - e) + (b[0] << b[1] - e), e)


def mul(a, b):
    return rounded(a[0] * b[0], a[1] + b[1])


def div(a, b, bits=64):
    up = 2 * bits + b[0].bit_length()
    size, rest = divmod(abs(a[0]) << up, abs(b[0]))
    return rounded(size if (a[0] < 0) == (b[0] < 0) else -size, a[1] - b[1] - up, bits, rest > 0)


def sqrt(a):
    up = 200 + (a[1] & 1)
    root = math.isqrt(a[0] << up)
    return rounded(root, (a[1] - up) // 2, more=root * root != a[0] << up)


def less(a, b):
    e = min(a[1], b[1])
    return a[0] << a[1] - e < b[0] << b[1] - e


def whole(n):
    return n, 0


def arctangent(n):
    """of 1 / n, with 20 bits more than POINT"""
    term = total = (1 << POINT + 20) // n
    k = 1
    while term:
        term //= -n * n
        k += 2
        total += term // k
    return total


PI = 4 * (4 * arctangent(5) - arctangent(239)) >> 20


def sine(x, bits=64):
    turns, x = divmod(x[0] << POINT + x[1], PI)
    term = total = x
    k = 1
    while abs(term) > 1:
        term = -(term * x >> POINT) * x // ((k + 1) * (k + 2)) >> POINT
        k += 2
        total += term
    return rounded(-total if turns % 2 else total, -POINT, bits, True)


def bessel(x):
    """The modified Bessel function of order zero."""
    total = term = whole(1)
    for k in range(1, 129):
        term = mul(term, div(mul(x, x), whole(4 * k * k)))
        total = add(total, term)
        if less(term, mul(total, div(whole(1), whole(10**22)))):
            break
    return total


def double(x):
    return math.ldexp(*rounded(*x, 53))


def low_pass(side, cut, rate, beta=38):
    """The middle and one side of a low pass with its edge at `cut` Hz, under a Kaiser window. 0 Hz passes as it is."""
    pi, beta = rounded(PI, -POINT), whole(beta)
    full = bessel(beta)
    exact = [div(whole(2 * cut), whole(rate))]
    total = exact[0]
    for j in range(1, side + 1):
        out = div(whole(j), whole(side))
        value = whole(0)
        if 2 * cut * j % rate:
            wave = sine(div(mul(pi, whole(2 * cut * j)), whole(rate)))
            size, e = mul(out, out)
            window = bessel(mul(beta, sqrt(add(whole(1), (-size, e)))))
            value = div(mul(div(wave, mul(pi, whole(j))), window), full)
        exact.append(value)
        total = add(total, mul(whole(2), value))
    return [double(div(value, total)) for value in exact]


def bell(half):
    """sin(pi (k + 1/2) / (2 half))^4, every step in the 53 bits of a double."""
    out = []
    for k in range(2 * half):
        x = div(rounded(rounded(PI, -POINT, 53)[0] * (2 * k + 1), rounded(PI, -POINT, 53)[1] - 1, 53), whole(2 * half), 53)
        size, e = sine(x, 53)
        if (half, k) in ((28, 49), (122, 15)):
            size -= 1  # The C library rounds these two the other way, and the first version of the program had them from there.
        out.append(double(rounded(size**4, 4 * e, 53)))
    return out


def first(clock, ratio):
    """Above DSD512 down to the rate of DSD64, whose filter follows. Nothing that it leaves comes down to less than 180 kHz."""
    return low_pass(28 * ratio, clock // 2, clock * ratio) if ratio <= 64 else low_pass(12 * ratio // 8, 4 * clock, clock * ratio, 33)


def written():
    def table(name, about, keys, rows):
        text = f"/// {about}\npub static {name}: [({', '.join(keys)}, &[f64]); {len(rows)}] = [\n"
        for *key, values in rows:
            numbers = textwrap.fill(", ".join(map(repr, values)) + ",", 136, initial_indent=" " * 8, subsequent_indent=" " * 8, break_on_hyphens=False)
            text += f"    ({', '.join(map(str, key))}, &[\n{numbers}\n    ]),\n"
        return text + "];\n"

    return "\n".join((
        "//! Written by coefficients.py, which also tells how.\n",
        table("FIRST", "The first filter by the rate that it leads to and how many times the rate of DSD is higher: the middle and one side.\n/// From 128 times on only its first step, which leads to eight times the rate.", ("u32", "u32"),
              [(clock, ratio, first(clock, ratio)) for clock in CLOCKS for ratio in RATIOS]),
        table("SECOND", "The second filter by the rate that it works at and whether it goes up to 50 kHz: the middle and one side.", ("u32", "bool"),
              [(clock, *shape) for clock in CLOCKS for shape in (("false", low_pass(256, 40000, clock)), ("true", low_pass(144, 67500, clock)))]),
        table("BELL", "The weights of a short average by half their number.", ("usize",),
              [(half, bell(half)) for half in sorted(clock * ratio // 200000 for clock in CLOCKS for ratio in RATIOS)]),
    ))


if __name__ == "__main__":
    with open(sys.argv[1], "w", encoding="ascii") as f:
        f.write(written())
