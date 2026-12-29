#pragma once

#include "analog_math.hpp"
#include <string_view>

namespace brand_dsp {

// R in series with a lossy voice coil (L || Rloss) and up to three parallel RLC resonators.
// inferred: a custom load has no coil data. Q = 0.6 is typical of the single-peak fits.
struct OtlLoad {
    struct Resonance { LD r = 0, fc = 0, q = 0; };
    std::string_view name;
    LD ohms, henry, loss;
    Resonance bass, mid{}, high{};

    static OtlLoad custom(double ohms, double peak, double hz) {
        return {"custom", ohms, 0, 0, {std::max(0.0, peak - ohms), hz, 0.6L}};
    }

    // Numerator and denominator of Z in s / (2 pi 1 kHz), ascending.
    using Poly = std::vector<LD>;
    std::array<Poly, 2> impedance() const {
        Poly num{ohms}, den{1.0L};
        if (henry) {
            const LD x = 2000.0L * PI_LD * henry;
            num.push_back(x * (1.0L + ohms / loss));
            den.push_back(x / loss);
        }
        for (const auto& r : {bass, mid, high}) {
            if (!r.r) continue;
            const LD f = r.fc / 1000.0L;
            const Poly own{f, 1.0L / r.q, 1.0L / f};
            num = poly_add_ld(poly_mul_ld(num, own), poly_mul_ld(den, {0.0L, r.r / r.q}));
            den = poly_mul_ld(den, own);
        }
        return {num, den};
    }

    // Factor from the treble down, dividing in ascending order so the low-frequency terms keep their precision.
    // The coil is an isolated real root. Bairstow's method takes the others two at a time, so a double root
    // or a change from a conjugate pair to two real roots never calls for a decision about a tiny imaginary part.
    static Poly divide(Poly p, LD b, LD c) {
        for (size_t i = 1; i < p.size(); ++i) p[i] -= b * p[i - 1] + (i > 1 ? c * p[i - 2] : 0.0L);
        return p;
    }
    // A factor 1 + b*s + c*s^2, with c = 0 for a single real root.
    using Factor = std::array<LD, 2>;
    std::vector<Factor> factor(Poly p, LD extra) const {
        std::vector<Factor> out;
        if (henry) {
            LD b = 2000.0L * PI_LD * henry * (1.0L / (ohms + extra) + 1.0L / loss);
            for (int step = 0; step < 10; ++step) {
                const auto t = divide(p, b, 0);
                b += t.back() / divide(t, b, 0)[p.size() - 2];
            }
            out.push_back({b, 0});
            p = divide(p, b, 0);
            p.pop_back();
        }
        // Start with the small high-frequency peak. For the HD 660S the two roots near 150 Hz
        // move together and then off the real axis. Take that pair together, starting at the bass peak.
        for (const auto& r : {high, bass}) {
            if (p.size() <= 3) break;
            const size_t n = p.size() - 1;
            const LD w = 1000.0L / r.fc;
            LD b = w / r.q, c = w * w;
            for (int step = 0; step < 16; ++step) {
                const auto t = divide(p, b, c), u = divide(t, b, c);
                const LD x = u[n - 1], y = u[n - 2], z = u[n - 3], det = y * y - x * z;
                b += (t[n - 1] * y - t[n] * z) / det;
                c += (t[n] * y - t[n - 1] * x) / det;
            }
            out.push_back({b, c});
            p = divide(p, b, c);
            p.resize(n - 1);
        }
        if (p.size() == 3) out.push_back({p[1] / p[0], p[2] / p[0]});
        return out;
    }

    // With u = tan(pi f/F), approximate atan(u)^2 by u^2 (1 + A u^2)/(1 + B u^2 + C u^4).
    // Least 16th-power fit in dB to 0.46 F, within 0.023 dB. A wide custom peak can still be
    // falling steeply at 20 kHz. A bilinear transform matched only at the peak misses that slope.
    // For 1 + t*s, the squared magnitude then has numerator 1 + (B + k) u^2 + (C + A k) u^4.
    // Take its minimum-phase spectral factor. The common denominator cancels in the divider.
    static std::vector<Poly> digital(const std::vector<Factor>& factors, LD fs) {
        using C = std::complex<LD>;
        const auto section = [fs](C t) {
            const C a = t * (fs / (1000.0L * PI_LD)), k = a * a;
            const C d = std::sqrt(0.0668578L + 0.149737L * k);
            return std::array<C, 2>{std::sqrt(0.792513L + k + 2.0L * d), d};
        };
        std::vector<Poly> out;
        for (const auto& [b, c] : factors) {
            const LD half = b / 2.0L, disc = half * half - c;
            if (disc >= 0) {
                const LD t = half + std::sqrt(disc);
                for (LD v : {t, c / t}) {
                    if (!v) continue;
                    const auto [a, d] = section(v);
                    out.push_back({1.0L, a.real(), d.real()});
                }
            } else {
                // Recombine conjugate roots into real sections, one for each frequency range.
                const auto [a, d] = section({half, std::sqrt(-disc)});
                const C t = (a + std::sqrt(a * a - 4.0L * d)) / 2.0L;
                for (C v : {t, d / t}) out.push_back({1.0L, 2.0L * v.real(), std::norm(v)});
            }
        }
        return out;
    }
};

// Fits to the normalised divider at 120 ohms, 20 Hz to 20 kHz. Keep in sync with dsp_preview_math.js.
// K. Howard, headphonetestlab.co.uk, left capsule. Phase inferred from the passive network.
// HD 820 no. 05491 (January 2021), HD 800 S, HD 650, T1 second generation and ATH-ADX5000.
inline constexpr OtlLoad OTL_LOADS[] = {
    {"hd820", 327.1L, 1.735e-3L, 420.1L, {36.2L, 67.77L, 2.707L}, {149.8L, 85.73L, 0.2483L}, {46.89L, 688.4L, 0.8377L}},
    {"hd800s", 315.28L, 1.6851e-3L, 230.96L, {289.87L, 109.13L, 0.37181L}},
    {"hd650", 307.72L, 0.62048e-3L, 106.39L, {129.16L, 94.509L, 0.53956L}},
    {"t1", 561.61L, 0.26557e-3L, 328.34L, {353.99L, 92.535L, 0.45412L}, {}, {47.161L, 5891.6L, 1.3649L}},
    {"adx5000", 393.6L, 0.64744e-3L, 36.377L, {431.65L, 97.911L, 0.88925L}, {}, {39.323L, 3466.5L, 4.9009L}},
    // Reference Audio Analyzer, mean magnitude and mean of the two phase traces. DT 880 and DT 990 250 are Pro.
    {"hd600", 300.13L, 0.99835e-3L, 82.738L, {182.17L, 113.05L, 0.73007L}},
    {"hd660s", 151.36L, 0.82411e-3L, 173.03L, {224.49L, 108.73L, 0.91598L}, {16.089L, 321.12L, 0.32173L}, {10.827L, 4661.3L, 0.91082L}},
    {"dt880_250", 230.78L, 0.67263e-3L, 130.75L, {55.509L, 65.299L, 0.2593L}, {}, {6.7878L, 5143.9L, 1.9076L}},
    {"dt990_250", 233.35L, 0.65128e-3L, 79.758L, {133.81L, 67.724L, 0.66047L}},
    {"dt990_600", 598.03L, 1.0177e-3L, 87.823L, {231.63L, 77.289L, 0.68667L}},
};

} // namespace brand_dsp
