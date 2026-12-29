#pragma once

#include "r2r_models.hpp"

namespace r2r {

// Hi-Fi News CD960 and Premier, fig. 1. Glitch first moments (LSB at the reference
// clock), inferred from the 20 kHz curves with 1 kHz and intermodulation constraints.
// Prefix sums count every crossed segment, even when a single step skips several.
inline constexpr auto cd_charge = [] {
    struct Segment { int code; double signed_part, common; };
    // The SAA7220 idles at 1638, between two conspicuous carry boundaries.
    constexpr Segment segments[] = {
        {0, 0, -0.090}, {1536, 1.232, 0.548}, {1600, -0.867, -1.145},
        {1664, -0.218, -0.145}, {3072, 0, 0.704}, {4096, 0, -0.439}, {16384, 0, 0.632},
    };
    std::array<std::array<double, 1024>, 2> table{};
    for (size_t down = 0; down < 2; ++down) {
        for (auto [code, odd, even] : segments) {
            for (size_t i = (32768 + code) / 64; i < 1024; ++i) table[down][i] += odd + (down ? -even : even);
        }
    }
    return table;
}();

// Premier: binary switching inferred from the 6 dB spacing. Each half has a common
// contribution per unit of current and a differential one, in parts per thousand.
inline constexpr auto premier_charge = [] {
    constexpr double differential[] = {1.511, 0.284, -0.465, -1.031, 0.629};
    std::array<std::array<std::array<double, 256>, 2>, 2> table{};
    for (size_t half = 0; half < 2; ++half) {
        for (int bit = 8; bit < 23; ++bit) {
            const int group = std::max(0, bit - 15);
            const double common = bit >= 20 ? 0.208 : 0.708 - 0.044 * group;
            const double diff = bit >= 20 ? 0 : differential[group];
            for (int j = 0; j < 256; ++j) {
                if (j & (1 << (bit & 7))) table[half][(bit >> 3) - 1][j] += (1 << bit) * 0.001 * (common + (half ? -diff : diff));
            }
        }
    }
    return table;
}();

struct Transition {
    double bipolar = 0.0, even = 0.0, odd = 0.0;
    double previous = 0.0, mismatch = 0.0, change = 0.0, strength = 0.0;
    int last = 0;

    static constexpr double cd_residual = 0.723; // charge proportional to individual bit-weight errors

    static double fine(int code) noexcept {
        // Residual timing of bits 4 and 5 below the 64-code segments.
        constexpr double low[] = {0, 0.054, 0.230, 0.284};
        return low[(code >> 4) & 3];
    }

    void init(int id, int fd, double out, double tol, double unit, int idle, double error) noexcept {
        // Opposite lobes one tick apart: scale by rate squared to preserve the first
        // moment. NOS is inferred to retain the switches at the lower clock rate.
        if (id == 0 || id == 3) bipolar = unit * std::pow(fd / (id == 0 ? 176400.0 : 384000.0), 2);
        strength = 2 * tol;
        last = idle;
        if (id == 0) mismatch = cd_residual * error + strength * fine(idle);
        // Output-stage curvature in slew rate (step * fd). Unequal rising/falling
        // responses give an even term (Stereophile, Generation III fig. 9).
        const double slope = 2 * out * fd * fd;
        even = id == 1 ? 1.35e-14 * slope : 0.0;
        odd = (id == 1 ? 4.11e-14 : id == 3 ? 4.70e-14 : 0.0) * slope;
    }

    template<int Id>
    double apply(double level, int code, double error, double clock) noexcept {
        if constexpr (Id == 2) return level;
        const double step = level - previous;
        previous = level;
        // A late edge shortens this hold by dt, losing step * dt of area.
        double y = level - step * (clock + odd * std::abs(step) - even * step);
        if constexpr (Id == 0 || Id == 3) {
            double weight, switched;
            if constexpr (Id == 0) {
                const auto& bank = cd_charge[code < last];
                switched = bank[(code + 32768) >> 6] - bank[(last + 32768) >> 6];
                weight = cd_residual * error + strength * fine(code);
                last = code;
            } else {
                const int u = std::abs(code);
                const auto& bank = premier_charge[code < 0];
                weight = 1.85 * error + strength * (bank[0][(u >> 8) & 255] + bank[1][u >> 16]);
                // Pack the two halves separately. XOR counts all toggles, including
                // simultaneous on/off at a carry or when the other half takes over.
                const int bits = ((u >> 8) & 511) << (code < 0 ? 9 : 0);
                const int flips = bits ^ last;
                switched = -0.000451 * 256 * ((flips & 511) - (flips >> 9));
                last = bits;
            }
            const double delta = (weight - mismatch) + strength * switched;
            mismatch = weight;
            y += bipolar * (delta - change);
            change = delta;
        }
        return y;
    }
};

// Robert Harley, "The Jitter Game", table 1 and fig. 13. The Gen.III word clock has
// a broad 3–6 kHz maximum and small lines at the input frequency and twice that frequency.
// Only the RMS range and the relative spectrum are known. Use the same random clock on L/R.
struct ThetaClock {
    double fast = 0.0, slow = 0.0, norm = 0.0, release = 0.0;
    double low = 0.0, high = 0.0, peak = 0.0, last = 0.0;

    void init(int fi, int ticks) noexcept {
        fast = std::exp(-2 * pi * 7500 / fi);
        slow = std::exp(-2 * pi * 3000 / fi);
        release = std::exp(-1.0 / (0.020 * fi));
        // Variance of the two parallel one-poles for unit white noise, including the
        // linear interpolation between file samples. The latter needs lag-one covariance.
        const auto variance = [&](double a, double b) {
            return (1 - a) * (1 - b) / (1 - a * b) *
                   (1 - (1 - 0.5 * (a + b)) * (1 - 1.0 / (ticks * ticks)) / 3);
        };
        norm = std::sqrt(12 / (variance(fast, fast) - 1.7 * variance(fast, slow) + 0.85 * 0.85 * variance(slow, slow)));
    }

    double offset(double sample, double random) noexcept {
        high = fast * high + (1 - fast) * random;
        low = slow * low + (1 - slow) * random;
        const double broad = norm * (high - 0.85 * low);
        peak = std::max({std::abs(sample), peak * release, 1.0 / 32768});
        // Interpolate in level. The text and caption disagree on -90 vs -70 dBFS for fig. 13.
        const double quiet = std::clamp(-std::log2(peak) * (20 * std::numbers::log10e * std::numbers::ln2 / 80), 0.0, 1.0);
        const double x = sample / peak;
        // Relative peak heights after normalising the digitised trace to the table's RMS.
        const double lines = quiet * (0.50 * x + 0.70 * (2 * x * x - 1));
        return (172 + 206 * quiet) * 1e-12 * ((1 - 0.206 * quiet * quiet) * broad + lines);
    }
};

// Stereophile, Generation III figs. 3–4. Use the author's 60/180 Hz, not the centres of
// the one-third-octave bands. The frame counter also locks the phase through a track join.
struct ThetaHum {
    std::vector<double> cycle;
    uint64_t increment = 0, fade = 0;
    int hold = 0;
    void init(int fi, int delay) {
        increment = static_cast<uint64_t>(0x1p64 * 60 / fi);
        fade = fi / 160; // inferred: ease across 6.25 ms outside the common interval
        hold = std::max(1, std::min(delay, fi / 500));
        cycle.resize(1024);
        for (size_t k = 0; k < cycle.size(); ++k) {
            const double a = 2 * pi * k / cycle.size();
            cycle[k] = 1.85e-6 * std::sin(a) + 1.35e-6 * std::sin(3 * a);
        }
    }
    double at(uint64_t count) const noexcept { return cycle[(count * increment) >> 54]; }

    double value(double line, double sample, int& active) const noexcept {
        // Let zero crossings through, but leave no tones in digital silence or past the FIR tail.
        active = sample != 0 ? hold : std::max(0, active - 1);
        return 2 * active >= hold ? line : line * (2.0 * active / hold);
    }
};

} // namespace r2r
