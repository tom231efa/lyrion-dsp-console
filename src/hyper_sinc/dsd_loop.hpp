#pragma once

#include "common.hpp"

// One modulator at one DSD rate, as its file gives it. What the numbers do is explained below.
struct DsdCoefficients {
    int rate = 64; // that is DSD64
    std::array<double, 7> sum{};
    std::array<double, 3> zeros{}; // Hz at a multiple of 44.1 kHz. At one of 48 kHz they move up in proportion
    std::array<double, 2> adapt{};
    double drive = 0.0, dither = 0.0;
};

// ============================================================
// Delta-sigma modulator of the seventh order: music that is already at the rate of the bits, +-0.5 at most, becomes bits
//
//   x  += u - bit                 what the bits still owe the music u. A bit is +1 or -1
//   p0 += x  - g0 q0,  q0 += p0   Three resonators add it up again and again, most of all near their own frequencies, the
//   p1 += q0 - g1 q1,  q1 += p1   `zeros`. The longer an error lasts, the more it weighs, until the next bits make up for it.
//   p2 += q1 - g2 q2,  q2 += p2   So little noise is left in the range of hearing. It goes to where nothing can be heard.
//
//   s = drive u + (sum0 + adapt0 f) x + (sum1 + adapt1 f) p0 + sum2 q0 + sum3 p1 + sum4 q1 + sum5 p2 + sum6 q2 + dither
//   f = 1 - 4 u^2, which is 1 in silence and 0 at full level
//
// The next bit is the sign of s. All of this is taken from the step before, but q from the new p. The dither is a random number
// between plus and minus what the file says. What is fused and the order of the additions are part of the result: a last digit
// that differs makes another stream of bits after a while, as good as this one but not the one the tests know.
// ============================================================
class DsdLoop {
    using V = __m128d;                                   // left and right
    typedef uint64_t I __attribute__((vector_size(16))); // the same as whole numbers. A cast from one to the other keeps the bits

    static constexpr double kLoud = 2.75; // with a larger |s| the resonators may be about to run away

    V sum[7], g[3], adapt[2], drive, dither, limit;
    V x, p[3], q[3];
    I random;

    static V all(double v) noexcept { return _mm_set1_pd(v); }
    static V abs(V v) noexcept { return _mm_andnot_pd(all(-0.0), v); }
    static V fma(V a, V b, V c) noexcept { return _mm_fmadd_pd(a, b, c); }

    // One bit for each channel. Returns s. `dice` is a random number from 0 to 65535.
    [[gnu::always_inline]] V step(V u, I dice) noexcept {
        const V one = all(1.0), f = fma(-4.0 * u, u, one);
        const V noise = (V)((I)one | dice << 36) - 1.5; // the number becomes the first digits of a fraction, 1 to 2
        const V rest = fma(sum[3], p[1], sum[4] * q[1]) + fma(sum[5], p[2], sum[6] * q[2]);
        const V resonators = fma(fma(adapt[1], f, sum[1]), p[0], fma(sum[2], q[0], rest + fma(drive, u, noise * dither)));
        const V s = fma(fma(adapt[0], f, sum[0]), x, resonators);
        for (size_t i = 3; i-- > 0;) {
            p[i] = _mm_fnmadd_pd(g[i], q[i], p[i]) + (i > 0 ? q[i - 1] : x);
            q[i] += p[i];
        }
        x = x + u - _mm_or_pd(_mm_and_pd(s, all(-0.0)), one); // 1 with the sign of s
        return s;
    }

    // Damps the resonators before they run away, the more the larger |s| was. x stays, since what it owes is music. Each channel
    // is on its own: one that was not loud is multiplied by 1.
    [[gnu::always_inline]] void damp(V peak) noexcept {
        const V loud = _mm_cmpge_pd(peak, all(kLoud)), lost = _mm_and_pd(loud, _mm_cmpnle_pd(abs(x), all(32.0)));
        const V excess = _mm_max_pd(peak - 3.2, all(0.0));
        const V more = 18.0 * excess * excess; // in one line with the next the compiler would fuse it with the sum
        const V less = _mm_blendv_pd(all(1.0), all(0.67), loud);
        V keep = _mm_blendv_pd(all(1.0), 0.62 / (1.0 + more), loud);
        for (size_t i = 0; i < 3; ++i, keep *= less) {
            p[i] *= keep;
            q[i] *= keep;
        }
        x = _mm_andnot_pd(lost, x);
        ++damped;
        overloads += _mm_movemask_pd(lost) != 0;
    }

    [[gnu::always_inline]] void modulate(const double* left, const double* right, size_t samples, uint8_t* bytes) noexcept {
        unsigned l = 0, r = 0;
        for (size_t i = 0; i < samples; i += 4) {
            random ^= random << 13; // xorshift64: one turn for four random numbers
            random ^= random >> 7;
            random ^= random << 17;
            V peak = all(0.0);
            for (size_t k = 0; k < 4; ++k) {
                const V u = _mm_min_pd(_mm_max_pd(V{left[i + k], right[i + k]}, -limit), limit);
                const V s = step(u, random >> (16 * k) & 65535);
                const int minus = _mm_movemask_pd(s);
                l = 2 * l + !(minus & 1);
                r = 2 * r + !(minus & 2);
                peak = _mm_max_pd(peak, abs(s));
            }
            if (_mm_movemask_pd(_mm_cmpge_pd(peak, all(kLoud)))) damp(peak);
            if (i % 8 == 0) continue; // half a byte
            *bytes++ = static_cast<uint8_t>(l);
            *bytes++ = static_cast<uint8_t>(r);
        }
    }

public:
    uint64_t damped = 0;    // how often that was needed
    uint64_t overloads = 0; // how often x had to be emptied as well: the last resort, which no file of ours has ever needed

    // The seed is another one for every track. `most` is for tests: the loop is only known to hold up to 0.5.
    DsdLoop(const DsdCoefficients& c, uint64_t seed, double most = 0.5) noexcept
        : adapt{all(c.adapt[0]), all(c.adapt[1])}, drive(all(c.drive)), dither(all(2.0 * c.dither)), limit(all(most)) {
        for (size_t i = 0; i < 7; ++i) sum[i] = all(c.sum[i]);
        // The player fills every pause with the byte 0x69. The loop begins as if it had made that for ever, or the first bit would
        // tick. As long as there is no music it goes on with it, without any noise.
        x = all(0.0);
        for (size_t i = 0; i < 3; ++i) {
            const double half = std::sin(PI * c.zeros[i] / (44100.0 * c.rate));
            g[i] = all(4.0 * (half * half));
            p[i] = all(std::array{0.0, 0.5, -1.0}[i]);
            q[i] = all(std::array{-1.0, 2.0, -3.5}[i]);
        }
        for (uint64_t ch = 0; ch < 2; ++ch) { // SplitMix64 makes two unrelated numbers of the seed
            uint64_t v = seed + (ch + 1) * 0x9E3779B97F4A7C15ULL;
            v = (v ^ (v >> 30)) * 0xBF58476D1CE4E5B9ULL;
            v = (v ^ (v >> 27)) * 0x94D049BB133111EBULL;
            v ^= v >> 31;
            random[ch] = v ? v : ch + 1; // a 0 would remain one
        }
    }

    // Eight samples of each channel make one byte, the first bit on top, and the bytes are for the left and the right in turn.
    // `samples` is a multiple of 8.
    void run(const double* left, const double* right, size_t samples, uint8_t* bytes) noexcept {
        DsdLoop copy = *this; // `bytes` may point to this object, for all the compiler knows. Only a copy can stay in registers
        copy.modulate(left, right, samples, bytes);
        *this = copy;
    }
};
