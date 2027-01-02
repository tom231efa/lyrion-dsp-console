#pragma once

#include "common.hpp"

// ============================================================
// Chord Electronics: measured responses of DAVE, Hugo 2 and Mojo, and the tone controls of Mojo 2
// ============================================================
namespace voice {

using R = long double;
static constexpr R pi = std::numbers::pi_v<R>;

inline R sq(R x) noexcept { return x * x; }
inline R pow10(R x) noexcept { return std::pow(10.0L, x); }

struct Poly {
    R a, b, c = 0;
};

struct SOS {
    R b0 = 1, b1 = 0, b2 = 0;
    R a1 = 0, a2 = 0;
    R s1 = 0, s2 = 0;
    bool on = false;

    inline R tick(R x) noexcept {
        if (!on) return x;
        R y = b0 * x + s1;
        s1 = (b1 * x - a1 * y) + s2;
        s2 = b2 * x - a2 * y;
        return y;
    }
};

// Stable minimum-phase spectral factorization from squared magnitude in tan^2(w/2)
inline SOS make(Poly n, Poly d) noexcept {
    const bool one = (n.c == 0 && d.c == 0);
    auto factor = [one](Poly z) noexcept -> Poly {
        R a = std::sqrt(std::max<R>(0, z.a));
        R c = std::sqrt(std::max<R>(0, z.c));
        R b = std::sqrt(std::max<R>(0, z.b + 2 * a * c));
        if (one) return {a + b, a - b, 0};
        return {a + b + c, 2 * (a - c), a - b + c};
    };
    auto u = factor(n);
    auto v = factor(d);
    return {u.a / v.a, u.b / v.a, u.c / v.a, v.b / v.a, v.c / v.a, 0, 0, true};
}

template<std::size_t N>
struct Bank {
    std::array<SOS, N> s{};
    bool active = false;

    inline R tick(R x) noexcept {
        if (!active) return x;
        for (auto& z : s) x = z.tick(x);
        return x;
    }
};

inline SOS low_shelf(R F, R fc, R db, bool first = false) noexcept {
    if (db == 0) return {};
    R k = sq(std::tan(pi * fc / F));
    R g = pow10(db / 20.0L);
    if (first) return make({g * k, 1}, {k / g, 1});
    return make({g * k * k, 0, 1}, {k * k / g, 0, 1});
}

inline Poly hf_correction(R F) noexcept {
    auto u = [=](R f) noexcept { return sq(std::sin(pi * f / F)); };
    auto h = [=](R f) noexcept { return sq(u(f) / sq(pi * f / F)); };
    // Keep all three interpolation points below Nyquist, where sin² is one-to-one.
    const R scale = std::min(1.0L, F / 44100.0L);
    const R lo = 6000 * scale, mid = 12000 * scale, hi = 19000 * scale;
    R x = u(lo), y = u(mid), z = u(hi);
    R m = (h(mid) - h(lo)) / (y - x);
    R l = (h(hi) - h(mid)) / (z - y);
    R c = (l - m) / (z - x);
    R b = m - c * (x + y);
    R a = h(lo) - x * (b + c * x);
    return {a, 2 * a + b, a + b + c};
}

inline SOS high_shelf(R F, Poly p, R fc, R db) noexcept {
    if (db == 0) return {};
    R h = sq(sq(F / (pi * fc)));
    R g = pow10(db / 20.0L);
    return make({p.a, p.b, p.c + g * h}, {p.a, p.b, p.c + h / g});
}

// Biquad with no gain at DC whose |H|^2 equals mag2(f) at a tenth, a fifth, half and all of `top`, whatever the rate. At 34
// to 38 kHz none that is stable and smooth does for a bell at 21 kHz; there a first-order section meets half and all of it.
template<class Mag2>
inline SOS matched(R F, R top, Mag2 mag2) noexcept {
    top = std::min(top, 0.4535L * F);
    const auto u = [F](R f) noexcept { return sq(std::sin(pi * f / F)); };
    const R s = u(top);
    std::array<std::array<R, 5>, 4> m{};  // numerator - mag2 * denominator = 0, both 1 + b x + c x^2
    constexpr std::array<R, 4> at = {0.1L, 0.2L, 0.5L, 1.0L};
    for (std::size_t i = 0; i < 4; ++i) {
        const R x = u(top * at[i]) / s, t = mag2(top * at[i]);
        m[i] = {1, x, -t, -t * x, (t - 1) / x};
    }
    for (std::size_t i = 0; i < 4; ++i) {
        std::size_t best = i;
        for (std::size_t r = i + 1; r < 4; ++r) if (std::abs(m[r][i]) > std::abs(m[best][i])) best = r;
        std::swap(m[i], m[best]);
        for (std::size_t r = 0; r < 4; ++r) {
            if (r == i) continue;
            const R k = m[r][i] / m[i][i];
            for (std::size_t c = i; c < 5; ++c) m[r][c] -= k * m[i][c];
        }
    }
    const auto poly = [&](std::size_t i) noexcept -> Poly {
        const R b = m[i][4] / m[i][i] / s, c = m[i + 1][4] / m[i + 1][i + 1] / (s * s);
        return {1, 2 + b, 1 + b + c};
    };
    const Poly n = poly(0), d = poly(2);
    const auto sound = [](const Poly& p) noexcept { return p.c > 0.01L && p.b + 2 * std::sqrt(p.c) > 0.01L; };
    if (sound(n) && sound(d)) return make(n, d);
    const R x = u(top / 2), t = mag2(top / 2), t1 = mag2(top);
    const R below = ((t1 - 1) / s - (t - 1) / x) / (t - t1), above = (t - 1) / x + t * below;
    return make({1, 1 + above, 0}, {1, 1 + below, 0});
}

// Mojo 2 tone controls as measured at +-9 and +-4 dB (Hi-Fi News 2022, Lab Report graph 2, read to 0.1 dB):
// bells at 20 Hz and 20 kHz, Butterworth shelves at 125 Hz and 3 kHz, cuts mirroring boosts. Rob Watts describes the
// same four shapes. The corners are where the graph shows them, about 4 % above their names.
inline Bank<4> mojo2_measured(R F, R g20, R g125, R g3k, R g20k) noexcept {
    F = std::max(F, 8000.0L);
    const auto sided = [](R g, R boost) noexcept { return g < 0 ? 1 / boost : boost; };
    const auto bell = [&](R f0, R Q, R top, R g) noexcept -> SOS {
        if (g == 0) return {};
        const R A = pow10(std::abs(g) / 40.0L);
        return matched(F, top, [&](R f) noexcept {
            const R x = sq(f / f0), y = sq(1 - x);
            return sided(g, (y + x * sq(A / Q)) / (y + x / sq(A * Q)));
        });
    };
    // A shelf whose corner stays put is half way up at corner * 10^(|dB| / 80).
    const auto half = [](R g) noexcept { return pow10(std::abs(g) / 80.0L); };
    const R treble = 3139.0L * (1 + 0.0048L * std::max<R>(g3k, 0));
    return {{{
        bell(20.72L, 0.62L, 100.0L, g20),
        low_shelf(F, 130.5L * half(g125), g125),
        g3k == 0 ? SOS{} : matched(F, 20000.0L, [&](R f) noexcept {
            const R G = pow10(std::abs(g3k) / 10.0L), x = sq(sq(f / treble));
            return sided(g3k, (1 + G * x) / (1 + x));
        }),
        bell(21042.0L, 0.6225L, 20000.0L, g20k)
    }}, true};
}

// Mojo 2 tone controls (20 Hz, 125 Hz, 3 kHz, 20 kHz; -9..+9 dB). Fit 2 is the measured unit, 0 and 1 are plain shelves.
inline Bank<4> mojo2_tone(R F, int g20, int g125, int g3k, int g20k, int fit) noexcept {
    g20  = std::clamp(g20,  -9, 9);
    g125 = std::clamp(g125, -9, 9);
    g3k  = std::clamp(g3k,  -9, 9);
    g20k = std::clamp(g20k, -9, 9);
    if (!(g20 || g125 || g3k || g20k)) return {};
    if (fit == 2) return mojo2_measured(F, g20, g125, g3k, g20k);

    const bool first125 = (fit == 1);
    const auto p = hf_correction(F);
    return {{{
        low_shelf(F, first125 ? 55.0L : 46.0L, static_cast<R>(g20)),
        low_shelf(F, first125 ? 125.0L : 82.0L, static_cast<R>(g125), first125),
        high_shelf(F, p, 3000.0L, static_cast<R>(g3k)),
        high_shelf(F, p, 8700.0L, static_cast<R>(g20k))
    }}, true};
}

// Responses of whole units, analogue output included, as |1/H|^2 = 1 + a x + b x^2 + c x^3 with x = (f / 20 kHz)^2.
// Each is within 0.1 dB of the figures named here up to 50 kHz.
struct Rolloff {
    double a = 0, b = 0, c = 0;
    constexpr double operator()(double x) const noexcept { return 1.0 + x * (a + x * (b + x * c)); }
};
// DAVE, HF filter on: GoldenSound, March 2022 (-0.19 dB at 10 kHz, -0.77 at 20 kHz) and Stereophile, June 2017
// (-3 at 40 kHz, -8 at 60).
inline constexpr Rolloff dave_hf{0.188626, 0.002472, 0.004227};
// Hugo 2: Hi-Fi News, August 2018, at 20 / 45 kHz. White 0 / -1.25, orange 0 / -1.35, green -0.85 / -4.7, red -0.85 / -4.8.
// Between those points the shape is that of Qutest, which has the same filters (Stereophile, January 2019, figs 5 and 6).
inline constexpr Rolloff hugo2_white{0.0, 0.013013}, hugo2_orange{0.006136, 0.013013}, hugo2_hf{0.210376, 0.005856};

enum class IIRMode { None, Orange, Red, Mojo };

inline Bank<4> iir_profile(R F, IIRMode mode) noexcept {
    Bank<4> chain{};
    if (mode == IIRMode::None) return chain;
    F = std::max(F, 8000.0L);
    // x = q u / (1 + r u) with u = sin^2(pi f / F), exact at 20 and 45 kHz where the rate allows.
    const auto u = [F](R f) noexcept { return sq(std::sin(pi * f / F)); };
    const R lo = std::min(20000.0L, 0.3L * F), hi = std::min(45000.0L, 0.4535L * F);
    const R x_lo = sq(lo / 20000.0L), x_hi = sq(hi / 20000.0L);
    const R q = (1 / u(lo) - 1 / u(hi)) / (1 / x_lo - 1 / x_hi), r = q / x_lo - 1 / u(lo);
    const auto poly = [q, r](R a, R b) noexcept -> Poly {
        const R B = 2 * r + a * q, C = r * r + a * q * r + b * q * q;
        return {1, 2 + B, 1 + B + C};
    };
    const auto lowpass = [&](const Rolloff& k) noexcept { return make(poly(0, 0), poly(k.a, k.b)); };
    if (mode == IIRMode::Mojo) {
        // Mojo of 2015 into 100 kohm (Stereophile, January 2016, fig. 3): flat to 15 kHz, -0.1 dB at 20 kHz, -3.2 at 45.
        chain.s[0] = make(poly(0.0605L, 0), poly(0.022L, 0.0646L));
    } else {
        chain.s[0] = lowpass(hugo2_orange);
        if (mode == IIRMode::Red) chain.s[1] = lowpass(hugo2_hf);
    }
    chain.active = true;
    return chain;
}

} // namespace voice

// The numbers name cached kernels: a FIR voicing whose curve changes needs a new one.
enum class VoicingMode : uint32_t {
    WTA_REF = 0,         // flat, samples pass unchanged
    WTA_HF = 11,         // DAVE with its HF filter on
    WTA_WARM = 2,        // own colouring, -0.6 dB at 20 kHz
    WTA_WARM_HF = 13,    // both
    HUGO2_HF = 14,       // Hugo 2 / TT 2 / Qutest green
    HUGO2_WARM_HF = 15,  // red with linear phase
    WTA_WARM_IIR = 6,    // Hugo 2 orange
    HUGO2_WARM_IIR = 7,  // Hugo 2 red
    MOJO1_CLASSIC = 8,   // Mojo of 2015
    LAB_ORANGE = 9,      // same as WTA_WARM_IIR
    LAB_RED = 10         // same as HUGO2_WARM_IIR
};

inline VoicingMode parse_voicing(const std::string& s) {
    if (s == "wta-hf" || s == "filter2") return VoicingMode::WTA_HF;
    if (s == "wta-warm" || s == "filter3") return VoicingMode::WTA_WARM;
    if (s == "wta-warm-hf" || s == "filter4") return VoicingMode::WTA_WARM_HF;
    if (s == "hugo2-hf") return VoicingMode::HUGO2_HF;
    if (s == "hugo2-warm-hf") return VoicingMode::HUGO2_WARM_HF;
    if (s == "wta-warm-iir") return VoicingMode::WTA_WARM_IIR;
    if (s == "hugo2-warm-iir") return VoicingMode::HUGO2_WARM_IIR;
    if (s == "mojo1-classic") return VoicingMode::MOJO1_CLASSIC;
    if (s == "lab-orange") return VoicingMode::LAB_ORANGE;
    if (s == "lab-red") return VoicingMode::LAB_RED;
    if (s == "wta-ref") return VoicingMode::WTA_REF;
    throw std::invalid_argument("Unknown --voicing: " + s);
}

inline std::string voicing_name(VoicingMode m) {
    switch (m) {
        case VoicingMode::WTA_HF: return "wta-hf";
        case VoicingMode::WTA_WARM: return "wta-warm";
        case VoicingMode::WTA_WARM_HF: return "wta-warm-hf";
        case VoicingMode::HUGO2_HF: return "hugo2-hf";
        case VoicingMode::HUGO2_WARM_HF: return "hugo2-warm-hf";
        case VoicingMode::WTA_WARM_IIR: return "wta-warm-iir";
        case VoicingMode::HUGO2_WARM_IIR: return "hugo2-warm-iir";
        case VoicingMode::MOJO1_CLASSIC: return "mojo1-classic";
        case VoicingMode::LAB_ORANGE: return "lab-orange";
        case VoicingMode::LAB_RED: return "lab-red";
        default: return "wta-ref";
    }
}

static inline voice::IIRMode to_iir_mode(VoicingMode m) noexcept {
    switch (m) {
        case VoicingMode::WTA_WARM_IIR:
        case VoicingMode::LAB_ORANGE: return voice::IIRMode::Orange;
        case VoicingMode::HUGO2_WARM_IIR:
        case VoicingMode::LAB_RED: return voice::IIRMode::Red;
        case VoicingMode::MOJO1_CLASSIC: return voice::IIRMode::Mojo;
        default: return voice::IIRMode::None;
    }
}

static inline bool is_iir_voicing(VoicingMode m) noexcept {
    return to_iir_mode(m) != voice::IIRMode::None;
}

static inline bool has_fir_voicing(VoicingMode m) noexcept {
    return (m != VoicingMode::WTA_REF) && !is_iir_voicing(m);
}

static inline double chord_voicing_mag(double f, VoicingMode mode) noexcept {
    const double r = std::abs(f) / 20000.0, x = r * r;
    const double warm = std::pow(10.0, -0.05 * (0.6 * r * r));
    switch (mode) {
        case VoicingMode::WTA_HF: return 1.0 / std::sqrt(voice::dave_hf(x));
        case VoicingMode::WTA_WARM: return warm;
        case VoicingMode::WTA_WARM_HF: return warm / std::sqrt(voice::dave_hf(x));
        case VoicingMode::HUGO2_HF: return 1.0 / std::sqrt(voice::hugo2_white(x) * voice::hugo2_hf(x));
        case VoicingMode::HUGO2_WARM_HF: return 1.0 / std::sqrt(voice::hugo2_orange(x) * voice::hugo2_hf(x));
        default: return 1.0;
    }
}
