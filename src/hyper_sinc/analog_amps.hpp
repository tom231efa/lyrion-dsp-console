#pragma once

#include "tube_300b.hpp"

namespace brand_dsp {

// ============================================================
// Model 2: Nelson Pass H2 Harmonic Generator, DIY V1 (2019)
// One J112 JFET, common source, 332 ohm drain resistor. A lower supply gives more second harmonic; full scale is the 1 V
// Pass calibrates at. The constants are fitted to his gain, distortion against level, spectrum, scope and bias figures.
// ============================================================
struct H2Generator {
    static constexpr LD R_DRAIN = 332.0L, VP = 2.7L, IDSS = 0.03265L;
    static constexpr LD LAMBDA = 0.0137L, LAW = 1.687L, KNEE = 6.71L;
    static constexpr LD PEAK = std::numbers::sqrt2_v<LD>; // volts at full scale

    LD supply = 0.0L, gain = 1.0L, rest = 0.0L;

    // Drain voltage for a gate voltage and, on request, the gain there. The current rises softly up to pinch-off.
    LD drain(LD gate, LD* slope = nullptr) const noexcept {
        const LD open = gate + VP, h = open / KNEE;
        const LD full = R_DRAIN * IDSS * std::pow(open / VP, LAW);
        LD v = 0.0L, rise = 1.0L, share = 0.0L;
        for (int i = 0; i < 40; ++i) { // from below, the curve is concave
            const LD q = h / (v + h);
            share = 1.0L - q * q;
            rise = 1.0L + full * (share * LAMBDA + (1.0L + LAMBDA * v) * 2.0L * q * q / (v + h));
            const LD step = (supply - v - full * share * (1.0L + LAMBDA * v)) / rise;
            v += step;
            if (std::abs(step) < 1e-16L) break;
        }
        if (slope) {
            const LD q = h / (v + h);
            *slope = full * (1.0L + LAMBDA * v) * (LAW * share / open - 2.0L * q * v / ((v + h) * (v + h) * KNEE)) / rise;
        }
        return v;
    }

    void set_supply(LD volts) noexcept {
        supply = volts;
        rest = drain(0.0L, &gain);
    }

    // Output for an input of unity gain, wired for the right polarity: the peaks above zero are the compressed ones.
    LD transfer(LD x) const noexcept { return (rest - drain(x * PEAK / gain)) / PEAK; }

    // Second harmonic of a full scale sine over its fundamental; negative while it dips at both peaks.
    LD second_harmonic() const noexcept {
        LD h1 = 0.0L, h2 = 0.0L;
        for (int k = 0; k <= 8; ++k) {
            const LD c = std::cos(PI_LD * static_cast<LD>(k) / 8.0L);
            const LD y = transfer(c) * ((k == 0 || k == 8) ? 0.5L : 1.0L);
            h1 += y * c;
            h2 += y * (2.0L * c * c - 1.0L);
        }
        return h2 / h1;
    }

    // Finds the supply voltage for an amount of second harmonic. It vanishes near 17.2 V and reaches 5 % at 13.7 V.
    void calibrate(LD ratio) noexcept {
        LD lo = 13.0L, hi = 18.0L;
        const auto miss = [&](LD volts) { set_supply(volts); return -second_harmonic() - ratio; };
        LD f_lo = miss(lo), f_hi = miss(hi);
        for (int i = 0, side = 0; i < 60; ++i) {
            const LD mid = (lo * f_hi - hi * f_lo) / (f_hi - f_lo), f = miss(mid);
            if (std::abs(f) < 1e-12L) break;
            if (f > 0.0L) {
                lo = mid; f_lo = f;
                if (side == 1) f_hi *= 0.5L;
                side = 1;
            } else {
                hi = mid; f_hi = f;
                if (side == -1) f_lo *= 0.5L;
                side = -1;
            }
        }
    }
};

struct PassH2 {
    bool enabled = false;
    int os_factor = 1;
    int dry_delay = 0;

    // What the circuit adds is x^2 * curve(x), within 1e-6 of it up to RANGE.
    static constexpr size_t TERMS = 12;
    static constexpr double CLEAN = 1.25, RANGE = 1.5;
    static constexpr LD ODD = 0.86L; // puts the third harmonic between his spectrum and his scope picture, 5 dB apart
    std::array<double, TERMS> curve{};
    double norm_g = 1.0;

    struct Fourfold {
        SymmetricHalfBand outer, inner;
        double last = 0.0;
    };
    PerChannel<Fourfold> hb4;
    PerChannel<HalfBand2x<24>> hb24;
    struct Blocker { double x = 0.0, y = 0.0; }; // keeps the shifted working point out, like the output capacitor
    PerChannel<Blocker> dc;
    double dc_gain = 1.0, dc_pole = 0.0;

    size_t dry_mask = 0;
    PerChannel<std::vector<double>> dry_ring;
    PerChannel<size_t> dry_pos;
    PerChannel<uint64_t> recoveries;

    void configure(double fs_out, double level_pct, bool positive_polarity, double norm_gain) {
        if (!(std::isfinite(level_pct) && level_pct >= 0.0 && level_pct <= 5.0)) {
            throw std::invalid_argument("Invalid Pass H2 level_pct (must be 0..5%)");
        }
        enabled = false;
        dry_delay = 0;
        os_factor = 1;
        norm_g = std::max(1e-6, norm_gain);

        if (level_pct <= 1e-9) return;

        // At twice the CD rate a fourth harmonic of 20 kHz would return at 8.2 kHz.
        constexpr int outer = 38, inner = 5;
        if (fs_out < 64000.0) {
            os_factor = 4;
            dry_delay = 2 * outer - 1 + inner;
        } else if (fs_out < 352800.0) {
            os_factor = 2;
            dry_delay = 24;
        }

        const size_t dry_cap = std::bit_ceil(static_cast<size_t>(dry_delay + 2));
        dry_mask = dry_cap - 1;
        const BQLd blocker = make_dc_blocker_5hz_ld(fs_out);
        dc_gain = static_cast<double>(blocker.b0);
        dc_pole = static_cast<double>(-blocker.a1);
        for (int ch = 0; ch < 2; ++ch) {
            if (os_factor == 4) {
                hb4[ch].outer.init(outer);
                hb4[ch].inner.init(inner);
                hb4[ch].last = 0.0;
            } else if (os_factor == 2) hb24[ch].init();
            dc[ch] = {};
            dry_ring[ch].assign(dry_cap, 0.0);
            dry_pos[ch] = 0;
            recoveries[ch] = 0;
        }

        H2Generator circuit;
        circuit.calibrate(static_cast<LD>(level_pct) / 100.0L);
        // Positive phase is the same circuit with the signal turned over in front of it instead of behind it.
        const LD turn = positive_polarity ? -1.0L : 1.0L;
        std::array<LD, TERMS> at{}, c{};
        for (size_t i = 0; i < TERMS; ++i) {
            at[i] = static_cast<LD>(RANGE) * std::cos(PI_LD * (static_cast<LD>(i) + 0.5L) / static_cast<LD>(TERMS));
            c[i] = (turn * circuit.transfer(turn * at[i]) - at[i]) / (at[i] * at[i]);
        }
        for (size_t j = 1; j < TERMS; ++j) { // divided differences, then Newton's form expanded into powers
            for (size_t i = TERMS - 1; i >= j; --i) c[i] = (c[i] - c[i - 1]) / (at[i] - at[i - j]);
        }
        for (size_t k = TERMS - 1; k-- > 0;) {
            for (size_t j = k; j + 1 < TERMS; ++j) c[j] -= at[k] * c[j + 1];
        }
        for (size_t i = 0; i < TERMS; ++i) curve[i] = static_cast<double>(i % 2 ? ODD * c[i] : c[i]);
        enabled = true;
    }

    // In place. Peaks beyond CLEAN are held inside the range of the polynomial.
    void add_harmonics(double* v, size_t n) const noexcept {
        double top = 0.0;
        #pragma omp simd reduction(max:top)
        for (size_t i = 0; i < n; ++i) top = std::max(top, std::abs(v[i]));
        if (top > CLEAN) {
            for (size_t i = 0; i < n; ++i) {
                const double a = std::abs(v[i]) - CLEAN;
                if (a > 0.0) v[i] = std::copysign(CLEAN + (RANGE - CLEAN) * std::tanh(a / (RANGE - CLEAN)), v[i]);
            }
        }
        const std::array<double, TERMS> c = curve;
        #pragma omp simd
        for (size_t i = 0; i < n; ++i) {
            const double x = v[i];
            double y = c[TERMS - 1];
            for (size_t k = TERMS - 1; k-- > 0;) y = std::fma(y, x, c[k]);
            v[i] = y * (x * x);
        }
    }

    void process_channel(double* x, size_t count, int ch) noexcept {
        constexpr size_t tile = HalfBand2x<24>::tile;
        for (size_t off = 0; off < count; off += tile) {
            const size_t n = std::min(tile, count - off);
            double y[tile];
            for (size_t i = 0; i < n; ++i) {
                double& v = x[off + i];
                if (!std::isfinite(v)) { ++recoveries[ch]; v = 0.0; }
                y[i] = v / norm_g;
            }
            const auto nonlinear = [&](double* even, double* odd) {
                add_harmonics(even, n);
                add_harmonics(odd, n);
            };
            if (os_factor == 1) add_harmonics(y, n);
            else if (os_factor == 2) hb24[ch].round_trip(y, n, nonlinear);
            else {
                Fourfold& stage = hb4[ch];
                double mid[2 * tile + 1], high[4 * tile];
                stage.outer.up(y, mid, n);
                stage.inner.up(mid, high, 2 * n);
                add_harmonics(high, 4 * n);
                // One more sample at 2x completes the odd delay of the inner pair.
                mid[0] = stage.last;
                stage.inner.down(high, mid + 1, 2 * n);
                stage.last = mid[2 * n];
                stage.outer.down(mid, y, n);
            }
            mix(x + off, y, n, ch);
        }
    }

    void mix(double* x, const double* added, size_t n, int ch) noexcept {
        Blocker b = dc[ch];
        double* const dry = dry_ring[ch].data();
        size_t at = dry_pos[ch];
        for (size_t i = 0; i < n; ++i) {
            b.y = std::fma(dc_pole, b.y, dc_gain * (added[i] - b.x));
            b.x = added[i];
            dry[at] = x[i];
            x[i] = dry[(at - static_cast<size_t>(dry_delay)) & dry_mask] + b.y * norm_g;
            at = (at + 1) & dry_mask;
        }
        if (std::abs(b.y) < 1e-30) b.y = 0.0; // a long silence must not end in denormal numbers
        dc[ch] = b;
        dry_pos[ch] = at;
    }

    inline uint64_t total_recoveries() const noexcept { return recoveries[0] + recoveries[1]; }
};

} // namespace brand_dsp
