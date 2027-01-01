#pragma once

#include "brand_base.hpp"

namespace brand_dsp {

// Left and right state on separate cache lines: the two channels run on two threads.
template <class T>
struct PerChannel {
    struct alignas(128) Slot { T v{}; };
    std::array<Slot, 2> slot{};
    T& operator[](size_t ch) noexcept { return slot[ch].v; }
    const T& operator[](size_t ch) const noexcept { return slot[ch].v; }
    T& operator[](int ch) noexcept { return slot[static_cast<size_t>(ch)].v; }
    const T& operator[](int ch) const noexcept { return slot[static_cast<size_t>(ch)].v; }
};

// Doubles the rate and halves it again. Only every other tap of such a low-pass is not zero, besides the one in the middle.
struct SymmetricHalfBand {
    static constexpr size_t MAX_K = 48, MAX_IN = 512;
    size_t K = 0;
    std::array<double, MAX_K> h{}; // from the middle outwards; the filter has 4K - 1 taps
    std::array<double, 2 * MAX_K> up_old{}, even_old{};
    std::array<double, MAX_K> odd_old{};

    // 100 dB down where the stopband begins, 3.2 / K of the lower rate above where the passband ends.
    void init(size_t k) {
        *this = {};
        K = k;
        constexpr double beta = 10.06;
        double sum = 0.0;
        for (size_t t = 0; t < K; ++t) {
            const double x = static_cast<double>(2 * t + 1), u = x / static_cast<double>(2 * K);
            h[t] = 0.5 * sinc_norm(0.5 * x) * bessel_i0(beta * std::sqrt(1.0 - u * u));
            sum += 2.0 * h[t];
        }
        for (size_t t = 0; t < K; ++t) h[t] *= 0.5 / sum;
    }
    // Up and down again, in samples of the higher rate.
    size_t round_trip() const noexcept { return 2 * (2 * K - 1); }

    void side_taps(const double* newest, double* out, size_t n) const noexcept {
        std::fill_n(out, n, 0.0);
        for (size_t t = 0; t < K; ++t) {
            const double *a = newest - (K - 1) + t, *b = newest - K - t, c = h[t];
            #pragma omp simd
            for (size_t i = 0; i < n; ++i) out[i] = std::fma(c, a[i] + b[i], out[i]);
        }
    }

    void up(const double* x, double* y, size_t n) noexcept {
        double line[2 * MAX_K + MAX_IN], even[MAX_IN];
        std::copy_n(up_old.data(), 2 * K, line);
        std::copy_n(x, n, line + 2 * K);
        side_taps(line + 2 * K, even, n);
        const double* middle = line + 2 * K - (K - 1);
        for (size_t i = 0; i < n; ++i) {
            y[2 * i] = 2.0 * even[i];
            y[2 * i + 1] = middle[i];
        }
        std::copy_n(line + n, 2 * K, up_old.data());
    }

    void down(const double* x, double* y, size_t n) noexcept {
        double even[2 * MAX_K + MAX_IN], odd[MAX_K + MAX_IN];
        std::copy_n(even_old.data(), 2 * K, even);
        std::copy_n(odd_old.data(), K, odd);
        for (size_t i = 0; i < n; ++i) {
            even[2 * K + i] = x[2 * i];
            odd[K + i] = x[2 * i + 1];
        }
        side_taps(even + 2 * K, y, n);
        for (size_t i = 0; i < n; ++i) y[i] += 0.5 * odd[i];
        std::copy_n(even + n, 2 * K, even_old.data());
        std::copy_n(odd + n, K, odd_old.data());
    }
};

// ============================================================
template<int HALF_TAPS>
struct HalfBand2x {
    static constexpr int HALF = HALF_TAPS;
    static constexpr int TAPS = 2 * HALF_TAPS + 1;
    std::array<double, TAPS> h{};
    std::array<double, HALF> up_history{}, even_history{}, odd_history{};

    void init() noexcept {
        constexpr double beta = 10.0;
        const double inv_i0 = 1.0 / bessel_i0(beta);
        double sum_even = 0.0, sum_odd = 0.0;
        for (int i = 0; i < TAPS; ++i) {
            const int n = i - HALF;
            const double u = static_cast<double>(n) / static_cast<double>(HALF);
            const double w = bessel_i0(beta * std::sqrt(std::max(0.0, 1.0 - u * u))) * inv_i0;
            const double val = 0.5 * sinc_norm(0.5 * static_cast<double>(n)) * w;
            h[static_cast<size_t>(i)] = val;
            if ((i & 1) == 0) sum_even += val;
            else sum_odd += val;
        }
        // Normalize even & odd polyphase branches independently to 0.5 for exact 0 dB DC & zero 2x ripple
        for (int i = 0; i < TAPS; ++i) {
            const double s = ((i & 1) == 0) ? sum_even : sum_odd;
            if (std::abs(s) > 1e-18) h[static_cast<size_t>(i)] *= (0.5 / s);
        }
        reset_state();
    }

    inline void reset_state() noexcept {
        up_history.fill(0.0);
        even_history.fill(0.0);
        odd_history.fill(0.0);
    }

    // Only independent frames share SIMD lanes. Taking four taps (eight coefficients) at a time saves most of the traffic with memory.
    static constexpr size_t tile = 256;
    static_assert(HALF % 4 == 0);
    void up_tile(const double* x, size_t n, double* even, double* odd) noexcept {
        double src[HALF + tile];
        double* in = src + HALF;
        std::copy_n(up_history.data(), HALF, src);
        for (size_t i = 0; i < n; ++i) {
            in[i] = 2.0 * x[i];
            even[i] = odd[i] = 0.0;
        }
        for (int k = 0; k < HALF; k += 4) {
            std::array<double, 8> c;
            std::copy_n(h.begin() + 2 * k, 8, c.begin());
            #pragma omp simd
            for (size_t i = 0; i < n; ++i) {
                double e = even[i], o = odd[i];
                for (int t = 0; t < 4; ++t) {
                    const double v = (in - k - t)[i];
                    e = std::fma(c[2 * t], v, e);
                    o = std::fma(c[2 * t + 1], v, o);
                }
                even[i] = e;
                odd[i] = o;
            }
        }
        for (size_t i = 0; i < n; ++i) even[i] = std::fma(h[2 * HALF], src[i], even[i]);
        std::copy_n(src + n, HALF, up_history.data());
    }
    // `even` and `odd` need room for HALF earlier samples in front.
    void down_tile(double* even, double* odd, size_t n, double* x) noexcept {
        std::copy_n(even_history.data(), HALF, even - HALF);
        std::copy_n(odd_history.data(), HALF, odd - HALF);
        for (size_t i = 0; i < n; ++i) x[i] = 0.0;
        for (int k = 0; k < HALF; k += 4) {
            std::array<double, 8> c;
            std::copy_n(h.begin() + 2 * k, 8, c.begin());
            #pragma omp simd
            for (size_t i = 0; i < n; ++i) {
                double y = x[i];
                for (int t = 0; t < 4; ++t) y = std::fma(c[2 * t + 1], (odd - k - t - 1)[i], std::fma(c[2 * t], (even - k - t)[i], y));
                x[i] = y;
            }
        }
        for (size_t i = 0; i < n; ++i) x[i] = std::fma(h[2 * HALF], (even - HALF)[i], x[i]);
        std::copy_n(even + n - HALF, HALF, even_history.data());
        std::copy_n(odd + n - HALF, HALF, odd_history.data());
    }
    template<class Process>
    void round_trip(double* x, size_t n, Process process) noexcept {
        double even[HALF + tile], odd[HALF + tile];
        up_tile(x, n, even + HALF, odd + HALF);
        process(even + HALF, odd + HALF);
        down_tile(even + HALF, odd + HALF, n, x);
    }
};

// ============================================================
// Models of analogue equipment:
//   1. Western Electric 300B single-ended amplifier (tube_300b.hpp)
//   2. Pass Labs / First Watt Nelson Pass H2 Harmonic Generator (pos/neg polarity)
//   3. Pultec EQP-1A Passive Tube Program Equalizer (factory network fitted to a measured unit)
//   4. Neve 1073 Line Stage (measured response, transformer core hysteresis, BA283 amplifier)
//   5. High-Z OTL Tube Amp Damping + Sennheiser HD 820 Glass-Chamber Correction
// Plus: Exact Bernstein Continuous-Frequency H_inf Peak Estimator
// ============================================================
using LD = long double;
static constexpr LD PI_LD = std::numbers::pi_v<LD>;

inline std::vector<LD> poly_mul_ld(const std::vector<LD>& a, const std::vector<LD>& b) {
    if (a.empty() || b.empty()) return {0.0L};
    std::vector<LD> out(a.size() + b.size() - 1, 0.0L);
    for (size_t i = 0; i < a.size(); ++i) {
        for (size_t j = 0; j < b.size(); ++j) {
            out[i + j] += a[i] * b[j];
        }
    }
    return out;
}

inline std::vector<LD> poly_add_ld(const std::vector<LD>& a, const std::vector<LD>& b) {
    const size_t n = std::max(a.size(), b.size());
    std::vector<LD> out(n, 0.0L);
    for (size_t i = 0; i < a.size(); ++i) out[i] += a[i];
    for (size_t i = 0; i < b.size(); ++i) out[i] += b[i];
    return out;
}

inline std::vector<LD> poly_trim_ld(std::vector<LD> p, LD eps = 1e-18L) {
    while (p.size() > 1 && std::abs(p.back()) <= eps) p.pop_back();
    return p;
}

inline LD poly_eval_ld(const std::vector<LD>& p, LD x) noexcept {
    LD acc = 0.0L;
    for (size_t i = p.size(); i > 0; --i) {
        acc = acc * x + p[i - 1];
    }
    return acc;
}

// |p(ju)|^2, x = u^2. Split into even and odd powers for a real Horner evaluation.
inline double poly_power_u(const std::vector<double>& p, double x) noexcept {
    double part[2]{};
    for (size_t k = p.size(); k-- > 0;) part[k & 1] = p[k] - x * part[k & 1];
    return part[0] * part[0] + x * part[1] * part[1];
}

// u = tan(pi f / F). Keep f fixed through each doubling of F.
inline double rate_u_squared(double u, int ratio) noexcept {
    for (; ratio > 1; ratio /= 2) u /= 1.0 + std::sqrt(1.0 + u * u);
    return u * u;
}

inline LD poly_mag_u_ld(const std::vector<LD>& p, LD w_u) noexcept {
    // Evaluate |p(j * w_u)| for ascending-order polynomial p
    LD re = 0.0L, im = 0.0L;
    LD pw = 1.0L;
    for (size_t k = 0; k < p.size(); ++k) {
        const LD term = p[k] * pw;
        switch (k & 3U) {
            case 0: re += term; break;
            case 1: im += term; break;
            case 2: re -= term; break;
            case 3: im -= term; break;
        }
        pw *= w_u;
    }
    return std::hypot(re, im);
}

inline BQLd make_bq1_from_u(LD n0, LD n1, LD d0, LD d1, LD gain = 1.0L) {
    const LD a0 = d0 + d1;
    if (!std::isfinite(a0) || std::abs(a0) < 1e-30L) {
        throw std::invalid_argument("Degenerate 1st-order bilinear denominator");
    }
    BQLd bq{
        gain * (n0 + n1) / a0,
        gain * (n0 - n1) / a0,
        0.0L,
        (d0 - d1) / a0,
        0.0L,
        0.0L,
        0.0L
    };
    if (!std::isfinite(bq.b0) || !std::isfinite(bq.b1) || !std::isfinite(bq.a1) ||
        biquad_pole_radius_ld(bq) >= 1.0L - 1e-9L) {
        throw std::invalid_argument("Unstable 1st-order bilinear section");
    }
    return bq;
}

inline BQLd make_bq2_from_u(LD n0, LD n1, LD n2, LD d0, LD d1, LD d2, LD gain = 1.0L) {
    const LD a0 = d0 + d1 + d2;
    if (!std::isfinite(a0) || std::abs(a0) < 1e-30L) {
        throw std::invalid_argument("Degenerate 2nd-order bilinear denominator");
    }
    BQLd bq{
        gain * (n0 + n1 + n2) / a0,
        gain * 2.0L * (n0 - n2) / a0,
        gain * (n0 - n1 + n2) / a0,
        2.0L * (d0 - d2) / a0,
        (d0 - d1 + d2) / a0,
        0.0L,
        0.0L
    };
    if (!std::isfinite(bq.b0) || !std::isfinite(bq.b1) || !std::isfinite(bq.b2) ||
        !std::isfinite(bq.a1) || !std::isfinite(bq.a2) ||
        biquad_pole_radius_ld(bq) >= 1.0L - 1e-9L) {
        throw std::invalid_argument("Unstable 2nd-order bilinear section");
    }
    return bq;
}

inline BQLd make_dc_blocker_5hz_ld(double fs) {
    const LD t = std::tan(5.0L * PI_LD / static_cast<LD>(std::max(8000.0, fs)));
    const LD p = (1.0L - t) / (1.0L + t);
    const LD c = 0.5L * (1.0L + p);
    BQLd dc{c, -c, 0.0L, -p, 0.0L, 0.0L, 0.0L};
    if (!std::isfinite(dc.b0) || !std::isfinite(dc.a1) || biquad_pole_radius_ld(dc) >= 1.0L - 1e-9L) {
        throw std::invalid_argument("Unstable 5 Hz DC blocker");
    }
    return dc;
}

inline LD tick_bq_safe_ld(BQLd& bq, LD x, uint64_t& nonfinite_recoveries) noexcept {
    const LD y = bq.tick(x);
    if (!std::isfinite(bq.u) || !std::isfinite(bq.v)) { // whatever is not finite in x or y ends up in v
        bq.reset();
        ++nonfinite_recoveries;
        return 0.0L;
    }
    if (std::abs(bq.u) < 1e-30L) bq.u = 0.0L;
    if (std::abs(bq.v) < 1e-30L) bq.v = 0.0L;
    return y;
}

inline double soft_guard_c2(double v) noexcept {
    if (!std::isfinite(v)) return 0.0;
    const double av = std::abs(v);
    if (av <= 1.01) return v;
    const double mag = 1.01 + 0.24 * std::tanh((av - 1.01) / 0.24);
    return std::copysign(mag, v);
}

// Exact continuous-frequency upper bound on max_{f in [0, F/2]} 20*log10(|gain * N(ju) / D(ju)|)
// via rational Bernstein subdivision on v = x / (1 + x), x = tan^2(pi*f/F) in [0, +inf).
inline double rational_u_peak_db_ld(const std::vector<LD>& N_in, const std::vector<LD>& D_in, LD gain = 1.0L) {
    auto sq_mag_poly = [](const std::vector<LD>& P) {
        std::vector<LD> pe, po;
        for (size_t k = 0; k < P.size(); ++k) {
            const LD sgn = (((k / 2) & 1U) == 0) ? 1.0L : -1.0L;
            if ((k & 1U) == 0) pe.push_back(sgn * P[k]);
            else po.push_back(sgn * P[k]);
        }
        auto a = pe.empty() ? std::vector<LD>{0.0L} : poly_mul_ld(pe, pe);
        if (!po.empty()) {
            auto b = poly_mul_ld(po, po);
            b.insert(b.begin(), 0.0L); // multiply by x
            a = poly_add_ld(a, b);
        }
        return poly_trim_ld(std::move(a), 0.0L);
    };

    auto A = sq_mag_poly(N_in);
    auto B = sq_mag_poly(D_in);
    const size_t n = std::max(A.size(), B.size()) - 1;
    if (n == 0) {
        const LD r = (B[0] > 0.0L) ? (gain * gain * A[0] / B[0]) : 1.0L;
        return static_cast<double>(10.0L * std::log10(std::max<LD>(1.0L, r)));
    }
    A.resize(n + 1, 0.0L);
    B.resize(n + 1, 0.0L);

    // Precompute binomials C(n, k) in long double (n <= 32 => C(n,k) <= 6e8, exact in 64-bit mantissa)
    std::vector<LD> binom(n + 1, 1.0L);
    for (size_t k = 1; k <= n; ++k) {
        binom[k] = binom[k - 1] * static_cast<LD>(n - k + 1) / static_cast<LD>(k);
    }

    std::vector<LD> a0(n + 1), b0(n + 1);
    const LD g2 = gain * gain;
    for (size_t k = 0; k <= n; ++k) {
        a0[k] = (g2 * A[k]) / binom[k];
        b0[k] = B[k] / binom[k];
    }

    auto split_bernstein = [](const std::vector<LD>& c, std::vector<LD>& left, std::vector<LD>& right) {
        const size_t m = c.size();
        left.resize(m);
        right.resize(m);
        std::vector<LD> work = c;
        left[0] = work[0];
        right[m - 1] = work[m - 1];
        for (size_t r = 1; r < m; ++r) {
            for (size_t i = 0; i < m - r; ++i) {
                work[i] = 0.5L * (work[i] + work[i + 1]);
            }
            left[r] = work[0];
            right[m - 1 - r] = work[m - 1 - r];
        }
    };

    struct Box {
        std::vector<LD> a;
        std::vector<LD> b;
        LD ub;
        int depth;
    };

    auto eval_ub = [&](const std::vector<LD>& a, const std::vector<LD>& b) noexcept -> LD {
        LD u = 0.0L;
        for (size_t k = 0; k < a.size(); ++k) {
            if (b[k] <= 0.0L) return std::numeric_limits<LD>::infinity();
            const LD r = a[k] / b[k];
            if (r > u) u = r;
        }
        return u;
    };

    LD best_lb = 1.0L;
    auto update_lb = [&](const std::vector<LD>& a, const std::vector<LD>& b) noexcept {
        if (b.front() > 0.0L) best_lb = std::max(best_lb, a.front() / b.front());
        if (b.back() > 0.0L) best_lb = std::max(best_lb, a.back() / b.back());
    };
    update_lb(a0, b0);

    std::vector<Box> stack;
    stack.reserve(256);
    stack.push_back({std::move(a0), std::move(b0), 0.0L, 0});
    stack.back().ub = eval_ub(stack.back().a, stack.back().b);

    const LD tol_factor = std::pow(10.0L, 1e-6L / 10.0L);
    LD max_rem_ub = best_lb;
    int iters = 0;
    constexpr int MAX_ITERS = 4096;

    while (!stack.empty() && iters < MAX_ITERS) {
        // Pop interval with largest upper bound
        size_t best_i = 0;
        for (size_t i = 1; i < stack.size(); ++i) {
            if (stack[i].ub > stack[best_i].ub) best_i = i;
        }
        Box cur = std::move(stack[best_i]);
        stack[best_i] = std::move(stack.back());
        stack.pop_back();

        if (cur.ub <= best_lb * tol_factor) {
            max_rem_ub = std::max(max_rem_ub, cur.ub);
            continue;
        }
        if (cur.depth >= 52) {
            max_rem_ub = std::max(max_rem_ub, cur.ub);
            continue;
        }

        std::vector<LD> al, ar, bl, br;
        split_bernstein(cur.a, al, ar);
        split_bernstein(cur.b, bl, br);
        update_lb(al, bl);
        update_lb(ar, br);

        const LD ubl = eval_ub(al, bl);
        const LD ubr = eval_ub(ar, br);
        if (ubl > best_lb * tol_factor) stack.push_back({std::move(al), std::move(bl), ubl, cur.depth + 1});
        else max_rem_ub = std::max(max_rem_ub, ubl);
        if (ubr > best_lb * tol_factor) stack.push_back({std::move(ar), std::move(br), ubr, cur.depth + 1});
        else max_rem_ub = std::max(max_rem_ub, ubr);
        ++iters;
    }
    for (const auto& bx : stack) {
        max_rem_ub = std::max(max_rem_ub, bx.ub);
    }
    const LD final_sq = std::max(best_lb, max_rem_ub);
    if (!std::isfinite(final_sq)) {
        throw std::invalid_argument("Rational filter cascade has unbounded peak gain");
    }
    return static_cast<double>(10.0L * std::log10(std::max<LD>(1.0L, final_sq))) + 1e-5;
}

// ============================================================
// Residual-only oversampling and the leaky iron core of the Pultec makeup stage
// ============================================================
struct ResidualOS {
    HalfBand2x<80> big{};
    HalfBand2x<24> hb1{};
    HalfBand2x<24> hb2{};
    int m = 1;
    int d = 0;
    static constexpr size_t tile = HalfBand2x<24>::tile / 2;

    static int factor(double fs) noexcept {
        const auto f = std::llround(fs);
        return (f < 88200) ? 4 : ((f < 352800) ? 2 : 1);
    }

    void configure(double fs) noexcept {
        const int f = static_cast<int>(std::llround(fs));
        m = factor(fs);
        d = (f < 64000) ? 92 : ((f < 88200) ? 36 : ((f < 352800) ? 24 : 0));
        big.init(); hb1.init(); hb2.init();
    }

    void reset_state() noexcept {
        big.reset_state(); hb1.reset_state(); hb2.reset_state();
    }

    template<class Tick>
    void process(double* x, size_t n, Tick tick) noexcept {
        if (m == 1) {
            for (size_t i = 0; i < n; ++i) x[i] = tick(x[i]);
            return;
        }
        const auto pair = [&](double* even, double* odd, size_t len) {
            for (size_t i = 0; i < len; ++i) {
                even[i] = tick(even[i]);
                odd[i] = tick(odd[i]);
            }
        };
        if (m == 2) return hb1.round_trip(x, n, [&](double* a, double* b) { pair(a, b, n); });
        const auto twice = [&](double* even, double* odd) {
            double y[2 * tile];
            for (size_t i = 0; i < n; ++i) { y[2 * i] = even[i]; y[2 * i + 1] = odd[i]; }
            hb2.round_trip(y, 2 * n, [&](double* a, double* b) { pair(a, b, 2 * n); });
            for (size_t i = 0; i < n; ++i) { even[i] = y[2 * i]; odd[i] = y[2 * i + 1]; }
        };
        if (d == 92) big.round_trip(x, n, twice);
        else hb1.round_trip(x, n, twice);
    }
};

// Leaky magnetic flux core with optional quiescent SE DC magnetization bias b0 (zero-offset, unit small-signal slope)
struct IronCore {
    double a = 0.0;
    double k = 0.0;
    double b0 = 0.0;
    double phi0 = 0.0;
    double inv_slope0 = 1.0;
    double b = 0.0;
    double s = 1.0;
    uint64_t rec = 0;

    void configure(double h_rate, double fc_hz, double sat_k, double dc_bias_b0 = 0.0) noexcept {
        a = -std::expm1(-2.0 * PI * fc_hz / std::max(8000.0, h_rate));
        k = sat_k;
        b0 = dc_bias_b0;
        const double s0 = std::sqrt(1.0 + k * k * b0 * b0);
        phi0 = b0 / s0;
        inv_slope0 = s0 * s0 * s0; // 1 / phi'(b0) = (1 + k^2 b0^2)^(3/2)
        b = 0.0;
        s = s0;
        rec = 0;
    }

    void reset_state() noexcept {
        b = 0.0;
        s = std::sqrt(1.0 + k * k * b0 * b0);
    }

    inline double tick(double x) noexcept {
        if (!std::isfinite(x) || !std::isfinite(b) || !std::isfinite(s)) {
            reset_state();
            ++rec;
            return 0.0;
        }
        const double b1 = b + a * (x - b);
        const double z0 = b0 + b;
        const double z1 = b0 + b1;
        const double s1 = std::sqrt(1.0 + k * k * z1 * z1);
        const double sec_raw = (1.0 + s1 * s - k * k * z0 * z1) / ((s1 + s) * s1 * s);
        const double sec = sec_raw * inv_slope0;
        const double phi_se = (z0 / s - phi0) * inv_slope0;
        const double out = (phi_se - b) + (sec - 1.0) * (x - b);
        b = b1;
        s = s1;
        if (!std::isfinite(out)) {
            reset_state();
            ++rec;
            return 0.0;
        }
        return out;
    }
};


} // namespace brand_dsp
