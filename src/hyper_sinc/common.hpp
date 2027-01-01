#pragma once

// hyper-sinc: long-tap upsampling, filters and models of analogue equipment, in 64 bits (80 where it matters).
// SPDX-License-Identifier: AGPL-3.0-only

#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <cctype>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <cmath>
#include <complex>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <mutex>
#include <numbers>
#include <numeric>
#include <optional>
#include <random>
#include <regex>
#include <span>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <thread>
#include <utility>
#include <variant>
#include <vector>

#include <fftw3.h>
#include <fcntl.h>
#include <omp.h>
#include <sndfile.h>
#include <sys/mman.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <cpuid.h>
#include <immintrin.h>
#endif

namespace fs = std::filesystem;

static constexpr double PI = 3.141592653589793238462643383279502884;
static constexpr uint32_t CACHE_MAGIC = 0x48534E43; // "HSNC"
static constexpr uint32_t CACHE_VERSION = 6;
static constexpr uint32_t CACHE_DESIGN_REV = 4;

inline double bessel_i0(double x) {
    double sum = 1.0;
    double term = 1.0;
    double half_x = 0.5 * x;
    double half_x2 = half_x * half_x;
    for (int k = 1; k < 200; ++k) {
        term *= half_x2 / (static_cast<double>(k) * static_cast<double>(k));
        sum += term;
        if (term <= sum * 1e-17) break;
    }
    return sum;
}

// bessel_i0() of each, to the last bit, for less time: the terms behind its last one are too small to change a sum.
inline void bessel_i0_of(const double* x, double* sum, size_t n) {
    constexpr size_t kLanes = 8;
    for (size_t at = 0; at < n; at += kLanes) {
        double half_x2[kLanes]{}, term[kLanes], total[kLanes];
        for (size_t j = 0; j < std::min(kLanes, n - at); ++j) { const double half_x = 0.5 * x[at + j]; half_x2[j] = half_x * half_x; }
        std::fill_n(term, kLanes, 1.0);
        std::fill_n(total, kLanes, 1.0);
        bool more = true;
        for (int k = 1; k < 200 && more; ++k) {
            const double kk = static_cast<double>(k) * static_cast<double>(k);
            int left = 0;
            #pragma omp simd reduction(+:left)
            for (size_t j = 0; j < kLanes; ++j) {
                term[j] *= half_x2[j] / kk;
                total[j] += term[j];
                left += term[j] > total[j] * 1e-17;
            }
            more = left > 0;
        }
        std::copy_n(total, std::min(kLanes, n - at), sum + at);
    }
}

static inline double sinc_norm(double x) {
    if (std::abs(x) < 1e-14) return 1.0;
    double px = PI * x;
    return std::sin(px) / px;
}

// ============================================================
// P20 / Q20: windows that compensate the transient error of a truncated sinc
//   W(u) = (1 - u^2)^(21) * [1 + 21*alpha*u^2]
//   w(u) = W(u) - u*W'(u)
//   => int_{-inf}^{inf} (w(u) - 1) / u^2 du = 0 (eliminates O(1/R) transient error!)
// ============================================================
static inline double wta_transient_window(double u, bool use_p20) noexcept {
    const double z = u * u;
    if (z >= 1.0) return 0.0;
    const double t = 1.0 - z;
    const double t2 = t * t;
    const double t4 = t2 * t2;
    const double t8 = t4 * t4;
    const double t16 = t8 * t8;
    const double t20 = t16 * t4;
    const double poly = use_p20
        ? std::fma(z, std::fma(903.0, z, 20.0), 1.0)
        : std::fma(41.0, z, 1.0);
    return t20 * poly;
}

// ============================================================
// Provably Stable KKT-Optimal Zero-NFM FIR Noise Shapers
// Topology:
//   u[n] = x[n] * 2^23 + sum_{i=0}^{K-1} c[i] * e[n-1-i]
//   q[n] = round(u[n] + d_tpdf[n])
//   e[n] = q[n] - u[n]
// Peak |NTF| <= 1.99999999 (+6.02 dB), Zero-NFM (2nd-order), 0 overload >= 7 LSB headroom.
// ============================================================
static constexpr std::array<double, 11> WTA_NS_192 = {
    -1.1998698093859708,
    -0.024782379060686695,
     0.35996725347113523,
     0.22450038430077415,
    -0.031842266789170000,
    -0.15017804263797782,
    -0.099826578496632570,
     0.006841829449633397,
     0.060820205131907036,
     0.044602208850040743,
     0.011735206970514679
};

static constexpr std::array<double, 15> WTA_NS_768 = {
    -1.3320223165969525,
    -0.32483125022890885,
     0.17316766163390832,
     0.32515966847347844,
     0.27851902098678183,
     0.14904932737629017,
     0.015537860278602546,
    -0.078228852922609130,
    -0.11711566265273946,
    -0.10653024691074590,
    -0.064217284375621350,
    -0.012746815784458486,
     0.027066560628944100,
     0.041697409544599410,
     0.029003929642780120
};
