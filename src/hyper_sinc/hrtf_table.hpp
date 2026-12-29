#pragma once

// Measured dummy-head HRTFs, diffuse-field normalised: log-magnitude plus the interaural delay that minimum phase does
// not explain. The directions of the loudspeakers are tabulated as measured, all others as real spherical harmonics.

#include "hrtf_fabian.hpp"
#include "hrtf_ku100.hpp"
#include "hrtf_phase.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <numbers>
#include <string_view>

namespace brir::hrtf {

constexpr int kOrder = 12;
constexpr int kDelayOrder = 8;
constexpr int kNodes = 64;
constexpr int kTerms = (kOrder + 1) * (kOrder + 1);
constexpr int kDelayTerms = (kDelayOrder + 1) * (kDelayOrder + 1);
constexpr double kNodeMaxHz = 20000.0;
constexpr int kFrontNodes = 96;
constexpr double kFrontKneeHz = 2000.0; // the finer grid of the loudspeaker directions: even below, logarithmic above
constexpr double kDbStep = 0.02;
constexpr double kDelayStepSec = 1e-7;

using Nodes = std::array<double, kNodes>; // one value (dB) per ERB node
using FrontNodes = std::array<double, kFrontNodes>;
using Basis = std::array<double, kTerms>;

constexpr std::array<const char*, 2> kHeadIds = {"ku100", "fabian"};

inline int parse_head_id(std::string_view s) noexcept {
    for (size_t i = 0; i < kHeadIds.size(); ++i) {
        if (s == kHeadIds[i]) return static_cast<int>(i);
    }
    return -1;
}

inline double erb_rate(double f) noexcept { return 21.4 * std::log10(1.0 + 0.00437 * f); }

inline double node_position(double f) noexcept {
    return erb_rate(std::clamp(f, 0.0, kNodeMaxHz)) / erb_rate(kNodeMaxHz) * static_cast<double>(kNodes - 1);
}

inline double node_hz(int k) noexcept {
    const double e = erb_rate(kNodeMaxHz) * static_cast<double>(k) / static_cast<double>(kNodes - 1);
    return (std::pow(10.0, e / 21.4) - 1.0) / 0.00437;
}

inline double front_position(double f) noexcept {
    return std::log1p(std::clamp(f, 0.0, kNodeMaxHz) / kFrontKneeHz) / std::log1p(kNodeMaxHz / kFrontKneeHz) * (kFrontNodes - 1);
}

template <size_t N>
inline double node_interp(const std::array<double, N>& v, double pos) noexcept {
    const size_t k = std::min(static_cast<size_t>(pos), N - 2);
    const double t = pos - static_cast<double>(k);
    return (1.0 - t) * v[k] + t * v[k + 1];
}

// Orthonormal real spherical harmonics without Condon-Shortley phase, ACN order.
// Azimuth: 0 = front, +pi/2 = left. Elevation: +pi/2 = up.
inline Basis sh_basis(double az, double el) noexcept {
    const double x = std::sin(el), s = std::cos(el);
    double p[kOrder + 1][kOrder + 1] = {};
    p[0][0] = std::sqrt(1.0 / (4.0 * std::numbers::pi));
    for (int m = 1; m <= kOrder; ++m) p[m][m] = std::sqrt((2.0 * m + 1.0) / (2.0 * m)) * s * p[m - 1][m - 1];
    for (int m = 0; m < kOrder; ++m) p[m + 1][m] = std::sqrt(2.0 * m + 3.0) * x * p[m][m];
    for (int m = 0; m <= kOrder; ++m) {
        for (int n = m + 2; n <= kOrder; ++n) {
            const double nn = static_cast<double>(n), mm = static_cast<double>(m);
            const double a = std::sqrt((4.0 * nn * nn - 1.0) / (nn * nn - mm * mm));
            const double b = std::sqrt(((nn - 1.0) * (nn - 1.0) - mm * mm) / (4.0 * (nn - 1.0) * (nn - 1.0) - 1.0));
            p[n][m] = a * (x * p[n - 1][m] - b * p[n - 2][m]);
        }
    }
    Basis y{};
    for (int n = 0; n <= kOrder; ++n) {
        for (int m = -n; m <= n; ++m) {
            const double angular = m == 0 ? 1.0
                : std::numbers::sqrt2 * (m > 0 ? std::cos(m * az) : std::sin(-m * az));
            y[static_cast<size_t>(n * n + n + m)] = p[n][std::abs(m)] * angular;
        }
    }
    return y;
}

struct Head {
    static constexpr double kFrontStep = 2.0; // degrees
    const int16_t* d;
    const int16_t* front;
    const int16_t* front_delay;
    const hrtf_data::PhaseRow* phase;
    double front_min;
    int front_count;

    explicit Head(int id) noexcept
        : d(id == 1 ? hrtf_data::kFabian.data() : hrtf_data::kKu100.data()),
          front(id == 1 ? hrtf_data::kFabianFront.data() : hrtf_data::kKu100Front.data()),
          front_delay(id == 1 ? hrtf_data::kFabianFrontDelay.data() : hrtf_data::kKu100FrontDelay.data()),
          phase(id == 1 ? hrtf_data::kFabianPhase.data() : hrtf_data::kKu100Phase.data()),
          front_min(id == 1 ? 14.0 : 15.0),
          front_count(static_cast<int>(id == 1 ? hrtf_data::kFabianFrontDelay.size() : hrtf_data::kKu100FrontDelay.size()) / 2) {
        static_assert(hrtf_data::kKu100Phase.size() == hrtf_data::kKu100FrontDelay.size());
        static_assert(hrtf_data::kFabianPhase.size() == hrtf_data::kFabianFrontDelay.size());
        static_assert(hrtf_data::kKu100.size() == size_t{2} * kTerms * kNodes + kDelayTerms);
        static_assert(hrtf_data::kFabian.size() == hrtf_data::kKu100.size());
        static_assert(hrtf_data::kKu100Front.size() == size_t{2} * kFrontNodes * hrtf_data::kKu100FrontDelay.size());
        static_assert(hrtf_data::kFabianFront.size() == size_t{2} * kFrontNodes * hrtf_data::kFabianFrontDelay.size());
    }

    // Loudspeaker at ear height, `angle_deg` off centre.
    struct Between { int i; double t; };
    Between front_index(double angle_deg) const noexcept {
        const double p = std::clamp((angle_deg - front_min) / kFrontStep, 0.0, front_count - 1.0);
        const int i = std::min(static_cast<int>(p), front_count - 2);
        return {i, p - i};
    }
    FrontNodes front_db(int side, int ear, double angle_deg) const noexcept {
        const auto [i, t] = front_index(angle_deg);
        const int16_t* a = front + ((side * front_count + i) * 2 + ear) * kFrontNodes;
        const int16_t* b = a + 2 * kFrontNodes;
        FrontNodes out;
        for (int k = 0; k < kFrontNodes; ++k) out[static_cast<size_t>(k)] = kDbStep * ((1.0 - t) * a[k] + t * b[k]);
        return out;
    }
    double front_itd_sec(int side, double angle_deg) const noexcept {
        const auto [i, t] = front_index(angle_deg);
        const int16_t* a = front_delay + side * front_count + i;
        return kDelayStepSec * ((1.0 - t) * a[0] + t * a[1]);
    }

    // Residual phase only. Use absolute Hz at every rendering rate. The low end is flat
    // to preserve the fitted ITD and the high end fades to zero before the 44.1 kHz Nyquist limit.
    struct FarPhase {
        std::array<double, hrtf_data::PhaseRow{}.size()> coeff;

        double radians(double f) const noexcept {
            if (f >= 20500.0) return 0.0;
            const double a = std::numbers::pi * f / 24000.0;
            const double c = std::cos(a);
            double sum = 0.0, prev = 0.0, term = std::sin(a);
            for (double v : coeff) {
                sum += v * term;
                const double next = 2.0 * c * term - prev;
                prev = term;
                term = next;
            }
            const double low = f / 2250.0;
            const double high = std::cos(std::numbers::pi * std::max(f - 14000.0, 0.0) / 13000.0);
            return sum * (1.0 - c) * (1.0 - std::exp(-low * low * low * low)) * high * high * high * high;
        }
    };
    FarPhase far_phase(int side, double angle_deg) const noexcept {
        const auto [i, t] = front_index(angle_deg);
        const auto* row = phase + side * front_count + i;
        FarPhase out;
        for (size_t k = 0; k < out.coeff.size(); ++k) out.coeff[k] = 0.001 * ((1.0 - t) * row[0][k] + t * row[1][k]);
        return out;
    }

    // ear: 0 = left, 1 = right
    Nodes level_db(int ear, const Basis& y) const noexcept {
        Nodes out{};
        const int16_t* c = d + static_cast<std::ptrdiff_t>(ear) * kTerms * kNodes;
        for (int i = 0; i < kTerms; ++i, c += kNodes) {
            for (int k = 0; k < kNodes; ++k) out[static_cast<size_t>(k)] += y[static_cast<size_t>(i)] * c[k];
        }
        for (double& v : out) v *= kDbStep;
        return out;
    }

    // Right-ear arrival minus left-ear arrival beyond the minimum-phase part.
    double excess_itd_sec(const Basis& y) const noexcept {
        const int16_t* c = d + std::ptrdiff_t{2} * kTerms * kNodes;
        double v = 0.0;
        for (int i = 0; i < kDelayTerms; ++i) v += y[static_cast<size_t>(i)] * c[i];
        return v * kDelayStepSec;
    }
};

} // namespace brir::hrtf
