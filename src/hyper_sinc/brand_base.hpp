#pragma once

#include "peq_convolver.hpp"

// ============================================================
// Filters and effects after published designs:
//   1. Esoteric RDOT / Luxman Fluency DAC (Katagishi/Toraichi 2009 m=3 spline)
//   2. Meridian-style minimum-phase apodization (Craven, JAES 2004)
//   3. RME ADI-2 Dynamic Loudness (70 Hz / 3500 Hz / Q=0.7, 17-bank convex smoother)
//   4. NOS R-2R Zero-Order Hold & Gaussian-Sinc (150 dB / 180 dB)
//   5. Linkwitz Transform (exact pre-warped bilinear biquad + analytical & L1 bounds)
//   6. Jan Meier Natural Crossfeed & Bauer BS2B (exact + flat-mono variants)
//   7. Open-reel tape machine (Sony APR-5000 with RTM SM911, see tape.hpp)
// ============================================================
namespace brand_dsp {

inline double fluency_m3(double u) noexcept {
    const double x = std::abs(u);
    if (x <= 0.5) return 1.0 - 1.75 * x * x;
    if (x <= 1.0) {
        const double d = 1.0 - x;
        return d * (0.5 + 1.25 * d);
    }
    if (x <= 1.5) {
        const double d = x - 1.0;
        return d * (0.75 * d - 0.5);
    }
    if (x < 2.0) {
        const double d = 2.0 - x;
        return -0.25 * d * d;
    }
    return 0.0;
}

// DV-50 figs. 2 and 4 constrain the m=3 correction and the first two step rebounds.
inline constexpr int kFluencyRadius = 6;
inline double fluency_tap(int n, int ratio) noexcept {
    // Zero-sum per phase, in billionths on a common 1/16 input-frame grid.
    static constexpr int correction[] = {
        54496332, 53820224, 51335294, 45659724, 34813392, 22721063, 16312105, 15003239,
        19257752, 22076986, 16695277, 4952119, -11616465, -27161147, -38383581, -45761004,
        -50561714, -53259052, -53938516, -53092478, -49719295, -45027006, -42302258, -40142367,
        -38138365, -33796620, -25127337, -13036899, 1376225, 15105277, 26526239, 34366078,
        38288548, 39514709, 39801666, 39906834, 39688113, 37957015, 34331742, 29256743,
        23217745, 16251491, 8828983, 615385, -8570290, -17096479, -24049358, -28587632,
        -29950000, -29327933, -28498846, -26992124, -24616921, -20670457, -14767127, -8451777,
        -2521433, 2946439, 7643723, 11963727, 16369186, 19818556, 21923190, 22763992,
        21993523, 20365484, 18501374, 15725606, 12062452, 7673464, 3055568, -715232,
        -3327406, -5078080, -6212856, -7087560, -8115934, -8620883, -8504404, -7996455,
        -7018523, -6012551, -4977528, -3670315, -2163645, -588038, 704554, 1416056,
        1511707, 1233122, 837626, 527187, 493182, 417429, 264470, 114140
    };
    static_assert(std::size(correction) == kFluencyRadius * 16);
    const int i = std::abs(n);
    if (i >= kFluencyRadius * ratio) return 0.0;
    return fluency_m3(static_cast<double>(i) / ratio) + 1e-9 * correction[i * 16 / ratio];
}

inline double fluency_mag(double cycles, int ratio) noexcept {
    if (ratio == 1) return 1.0;
    const double w = 2.0 * PI * cycles / ratio;
    double sum = fluency_tap(0, ratio);
    for (int n = 1; n < kFluencyRadius * ratio; ++n)
        sum += 2.0 * fluency_tap(n, ratio) * std::cos(w * n);
    return std::abs(sum) / ratio;
}

// Build linear-phase Gaussian-Sinc prototype of length 2*D + 1 (peak at D)
inline std::vector<double> build_gaussian_proto(int R, int D_in, double c, double alpha, bool global_norm = false) {
    const int D = D_in * R;
    std::vector<double> h(static_cast<size_t>(2 * D + 1), 0.0);
    for (int n = -D; n <= D; ++n) {
        const double t = static_cast<double>(n) / static_cast<double>(R);
        const double u = static_cast<double>(n) / static_cast<double>(D);
        h[static_cast<size_t>(D + n)] = c * sinc_norm(c * t) * std::exp(-0.5 * alpha * alpha * u * u);
    }
    if (global_norm) {
        const double sum = std::accumulate(h.begin(), h.end(), 0.0);
        if (std::abs(sum) > 1e-18) {
            for (double& v : h) v /= sum;
        }
    }
    return h;
}

// 808i.2 figs. 2, 3 and 11 constrain the decay, treble droop and first image band.
inline double apodizing_db(double cycles, double rate, int ratio) noexcept {
    const double high = std::clamp((rate - 48000.0) / (88200.0 - 48000.0), 0.0, 1.0);
    const double top = std::clamp((rate - 88200.0) / (96000.0 - 88200.0), 0.0, 1.0);
    const double width = (1.0 - high) * (2050.0 / 44100.0) +
                         (high - top) * (6100.0 / 88200.0) + top * (8470.0 / 96000.0);
    auto shoulder = [&](double f) {
        const double x = 1.0 + (f - 0.5) / width;
        if (x >= 1.5) return 0.0;
        const double t = f * std::min(rate, 96000.0) / 20000.0;
        const double t2 = t * t;
        const double droop = t2 * (0.17 + 0.0022 * t2 * t2 * t2);
        const double y = std::log1p(std::exp(16.0 * x)) / 16.0;
        const double y4 = y * y * y * y;
        const double y8 = y4 * y4;
        const double cd = 117.0 * y8 * y * y + 7.66 * std::erfc((0.2268 - x) / 0.115);
        const double hd = 136.0 * y8 + 9.5 * std::erfc((0.31 - x) / 0.082);
        return std::exp(-(droop + std::lerp(cd, hd, high)) / 8.0);
    };
    // Centre the extra rejection between the 19 and 20 kHz images. Fold the shoulder at 1x.
    const double z = (cycles * 44100.0 - 24600.0) / 650.0;
    const double base = std::lerp(106.2, 110.0, high);
    double depth = base + (1.0 - high) * 3.2 * std::exp(-0.5 * z * z);
    // Suppress DC images at multiples of Fs so all phases settle to the same level.
    if (cycles > 0.5) {
        const double offset = (cycles - std::round(cycles)) / 0.003;
        depth += 42.0 * std::exp(-0.5 * offset * offset);
    }
    const double level = shoulder(cycles) + (ratio == 1 ? shoulder(1.0 - cycles) : 0.0);
    return 8.0 * std::log((level + std::exp(-depth / 8.0)) / (1.0 + std::exp(-base / 8.0)));
}

inline constexpr int kApodizingSpan = 448;
inline std::vector<double> build_apodizing_minphase(int R, int rate) {
    const size_t N_out = static_cast<size_t>(kApodizingSpan * R + 1);
    const int N_fft = 8192 * R;
    std::vector<std::complex<double>> v(static_cast<size_t>(N_fft));
    for (int k = 0; k <= N_fft / 2; ++k) {
        const double cycles = static_cast<double>(k * R) / N_fft;
        v[k] = apodizing_db(cycles, rate, R) * (std::log(10.0) / 20.0);
        if (k) v[N_fft - k] = v[k];
    }

    fftw_plan_with_nthreads(std::max(1, omp_get_max_threads()));
    fftw_plan pf = fftw_plan_dft_1d(N_fft, reinterpret_cast<fftw_complex*>(v.data()),
                                    reinterpret_cast<fftw_complex*>(v.data()),
                                    FFTW_FORWARD, FFTW_ESTIMATE);
    fftw_plan pi = fftw_plan_dft_1d(N_fft, reinterpret_cast<fftw_complex*>(v.data()),
                                    reinterpret_cast<fftw_complex*>(v.data()),
                                    FFTW_BACKWARD, FFTW_ESTIMATE);
    const double inv_N = 1.0 / static_cast<double>(N_fft);

    // Causal real cepstrum. Keep DC and the half-period term once.
    fftw_execute(pi);
    for (int n = 0; n < N_fft; ++n) {
        const double factor = (n == 0 || n == N_fft / 2) ? 1.0 : ((n < N_fft / 2) ? 2.0 : 0.0);
        v[static_cast<size_t>(n)] = std::complex<double>(v[static_cast<size_t>(n)].real() * inv_N * factor, 0.0);
    }
    fftw_execute(pf);
    for (auto& z : v) z = std::exp(z);
    fftw_execute(pi);

    fftw_destroy_plan(pf);
    fftw_destroy_plan(pi);
    fftw_plan_with_nthreads(1);

    std::vector<double> b(N_out);
    for (size_t i = 0; i < N_out; ++i) {
        b[i] = v[i].real() * inv_N;
    }
    const double sum_min = std::accumulate(b.begin(), b.end(), 0.0);
    if (!std::isfinite(sum_min) || std::abs(sum_min - 1.0) > 1e-6) {
        throw std::runtime_error("Apodizing spectral factorization normalization failed");
    }
    const double scale = static_cast<double>(R) / sum_min;
    for (double& x : b) x *= scale;
    return b;
}

// Reusable 80-bit extended-precision DF-II Transposed Biquad (prevents high-rate low-pole rounding drift)
struct BQ {
    long double b0 = 1.0L, b1 = 0.0L, b2 = 0.0L;
    long double a1 = 0.0L, a2 = 0.0L;
    long double u = 0.0L, v = 0.0L;

    inline double tick(double x) noexcept {
        const long double xl = static_cast<long double>(x);
        const long double y = b0 * xl + u;
        u = (b1 * xl - a1 * y) + v;
        v = b2 * xl - a2 * y;
        return static_cast<double>(y);
    }

    inline void reset() noexcept { u = 0.0L; v = 0.0L; }
};

inline BQ ratio2(long double z, long double Qz, long double p, long double Qp, long double mult = 1.0L) noexcept {
    const long double d = 1.0L + p / Qp + p * p;
    return {
        mult * (1.0L + z / Qz + z * z) / d,
        2.0L * mult * (z * z - 1.0L) / d,
        mult * (1.0L - z / Qz + z * z) / d,
        2.0L * (p * p - 1.0L) / d,
        (1.0L - p / Qp + p * p) / d,
        0.0L, 0.0L
    };
}

inline BQ shelf_bq(double fs, double f, double gain_db, bool high, double Q = 0.7) noexcept {
    if (std::abs(gain_db) < 1e-12) return {};
    constexpr long double pi_ld = std::numbers::pi_v<long double>;
    const long double A = std::pow(10.0L, static_cast<long double>(gain_db) / 40.0L);
    const long double t = std::tan(pi_ld * static_cast<long double>(f) / static_cast<long double>(fs));
    const long double s = high ? (1.0L / std::sqrt(A)) : std::sqrt(A);
    const long double Ql = static_cast<long double>(Q);
    return ratio2(t * s, Ql, t / s, Ql, high ? (A * A) : 1.0L);
}

inline double biquad_pole_radius(const BQ& f) noexcept {
    if (!std::isfinite(f.a1) || !std::isfinite(f.a2) ||
        std::abs(f.a2) >= 1.0L || (1.0L + f.a1 + f.a2) <= 0.0L || (1.0L - f.a1 + f.a2) <= 0.0L) {
        return std::numeric_limits<double>::infinity();
    }
    const long double disc = std::fma(f.a1, f.a1, -4.0L * f.a2);
    if (disc <= 0.0L) {
        return static_cast<double>(std::sqrt(std::max<long double>(0.0L, f.a2)));
    }
    const long double sd = std::sqrt(disc);
    return static_cast<double>(0.5L * std::max(std::abs(-f.a1 + sd), std::abs(-f.a1 - sd)));
}

// Extended-precision (80-bit long double) biquad helper for rigorous rounding-safe L1 upper bounds (H5)
struct BQLd {
    long double b0 = 1.0L, b1 = 0.0L, b2 = 0.0L;
    long double a1 = 0.0L, a2 = 0.0L;
    long double u = 0.0L, v = 0.0L;

    static BQLd from_bq(const BQ& f) noexcept {
        return {f.b0, f.b1, f.b2, f.a1, f.a2, 0.0L, 0.0L};
    }
    static BQLd from_sos(const voice::SOS& s) noexcept {
        return {s.b0, s.b1, s.b2, s.a1, s.a2, 0.0L, 0.0L};
    }
    inline long double tick(long double x) noexcept {
        const long double y = b0 * x + u;
        u = (b1 * x - a1 * y) + v;
        v = b2 * x - a2 * y;
        return y;
    }
    inline void reset() noexcept { u = 0.0L; v = 0.0L; }
};

inline long double biquad_pole_radius_ld(const BQLd& f) noexcept {
    if (!std::isfinite(f.a1) || !std::isfinite(f.a2) ||
        std::abs(f.a2) >= 1.0L || (1.0L + f.a1 + f.a2) <= 0.0L || (1.0L - f.a1 + f.a2) <= 0.0L) {
        return std::numeric_limits<long double>::infinity();
    }
    const long double disc = std::fma(f.a1, f.a1, -4.0L * f.a2);
    if (disc <= 0.0L) return std::sqrt(std::max<long double>(0.0L, f.a2));
    const long double sd = std::sqrt(disc);
    return 0.5L * std::max(std::abs(-f.a1 + sd), std::abs(-f.a1 - sd));
}

// Exact rigorous pole-residue upper bound on sum_{k=1..inf} |h[N+k]| in 80-bit long double
inline long double biquad_tail_bound_ld(const BQLd& f, long double h_prev, long double h_cur) noexcept {
    if (!std::isfinite(f.a1) || !std::isfinite(f.a2) ||
        std::abs(f.a2) >= 1.0L || (1.0L + f.a1 + f.a2) <= 0.0L || (1.0L - f.a1 + f.a2) <= 0.0L) {
        return std::numeric_limits<long double>::infinity();
    }
    const long double disc = std::fma(f.a1, f.a1, -4.0L * f.a2);
    if (disc < 0.0L) {
        const long double rho = std::sqrt(std::max<long double>(0.0L, f.a2));
        if (rho >= 1.0L - 1e-9L) return std::numeric_limits<long double>::infinity();
        if (rho <= 1e-18L) return 0.0L;
        const long double p = -0.5L * f.a1;
        const long double q = 0.5L * std::sqrt(std::max<long double>(0.0L, -disc));
        const long double cos_t = std::clamp<long double>(p / rho, -1.0L, 1.0L);
        const long double sin_t = q / rho;
        if (sin_t >= 1e-6L) {
            const long double env = std::hypot(h_cur, (rho * h_prev - h_cur * cos_t) / sin_t);
            return env * rho / (1.0L - rho);
        }
        // Exact complex pole factorization d[N] = h[N] - (p + i*q)*h[N-1] (zero division by sin_t!)
        return std::abs(h_cur) * rho / (1.0L - rho)
             + std::hypot(h_cur - p * h_prev, q * h_prev) * rho / ((1.0L - rho) * (1.0L - rho));
    }
    const long double sd = std::sqrt(std::max<long double>(0.0L, disc));
    const long double r1 = 0.5L * (-f.a1 + sd);
    const long double r2 = 0.5L * (-f.a1 - sd);
    const long double a1 = std::abs(r1);
    const long double a2 = std::abs(r2);
    if (a1 >= 1.0L - 1e-9L || a2 >= 1.0L - 1e-9L) return std::numeric_limits<long double>::infinity();
    // Exact singular-free factorization valid for both distinct AND repeated real poles
    const long double dN = h_cur - r1 * h_prev;
    return std::abs(h_cur) * a1 / (1.0L - a1)
         + std::abs(dN) * a2 / ((1.0L - a1) * (1.0L - a2));
}

// Strict worst-case L1 upper bound for a single stable biquad (80-bit long double + runtime rounding safety)
// Returns +infinity if pole radius >= 1 - 1e-9 or coefficients non-finite (never underestimates!).
inline long double biquad_impulse_l1_ld(const BQLd& f) noexcept {
    if (!std::isfinite(f.b0) || !std::isfinite(f.b1) || !std::isfinite(f.b2) ||
        !std::isfinite(f.a1) || !std::isfinite(f.a2)) {
        return std::numeric_limits<long double>::infinity();
    }
    const long double rho = biquad_pole_radius_ld(f);
    if (!std::isfinite(rho) || rho >= 1.0L - 1e-9L) return std::numeric_limits<long double>::infinity();
    const long double one_m_rho = 1.0L - rho;
    const long double max_n_ld = std::clamp<long double>(std::ceil(20.0L / one_m_rho), 4096.0L, 8000000.0L);
    const int max_n = static_cast<int>(max_n_ld);
    BQLd sim = f;
    sim.reset();
    long double l1 = 0.0L;
    long double h_prev = 0.0L;
    long double h_cur = 0.0L;
    long double res = 0.0L;
    bool stopped = false;
    for (int n = 0; n < max_n; ++n) {
        h_prev = h_cur;
        h_cur = sim.tick(n == 0 ? 1.0L : 0.0L);
        l1 += std::abs(h_cur);
        if (n >= 32 && (n & 255) == 0) {
            const long double tail = biquad_tail_bound_ld(f, h_prev, h_cur);
            if (tail <= 1e-7L * std::max<long double>(1.0L, l1)) {
                res = l1 + tail;
                stopped = true;
                break;
            }
        }
    }
    if (!stopped) res = l1 + biquad_tail_bound_ld(f, h_prev, h_cur);
    if (!std::isfinite(res)) return std::numeric_limits<long double>::infinity();
    // Exact DC & Nyquist lower-bound invariants + rigorous runtime state-rounding margin
    const long double den_dc = std::abs(1.0L + f.a1 + f.a2);
    const long double den_nyq = std::abs(1.0L - f.a1 + f.a2);
    if (den_dc > 1e-18L) res = std::max(res, std::abs(f.b0 + f.b1 + f.b2) / den_dc);
    if (den_nyq > 1e-18L) res = std::max(res, std::abs(f.b0 - f.b1 + f.b2) / den_nyq);
    const long double rt_err = 32.0L * std::numeric_limits<long double>::epsilon() / (one_m_rho * one_m_rho);
    return res * (1.0L + std::max<long double>(1e-7L, rt_err));
}

inline double biquad_impulse_l1(const BQ& f) noexcept {
    return static_cast<double>(biquad_impulse_l1_ld(BQLd::from_bq(f)));
}

// Strict worst-case L1 upper bound for ANY cascade of M stable biquads (covers boosts, cut transients & rounding!)
inline double cascade_biquads_l1(const std::vector<BQLd>& secs) noexcept {
    const size_t M = secs.size();
    if (M == 0) return 1.0;
    if (M == 1) return static_cast<double>(biquad_impulse_l1_ld(secs[0]));

    std::vector<long double> l1_each(M, 1.0L);
    long double max_rho = 0.0L;
    long double prod_bound = 1.0L;
    for (size_t k = 0; k < M; ++k) {
        max_rho = std::max(max_rho, biquad_pole_radius_ld(secs[k]));
        l1_each[k] = biquad_impulse_l1_ld(secs[k]);
        if (!std::isfinite(l1_each[k])) return std::numeric_limits<double>::infinity();
        prod_bound *= l1_each[k];
    }
    if (!std::isfinite(max_rho) || max_rho >= 1.0L - 1e-9L) return std::numeric_limits<double>::infinity();

    const long double one_m_rho = 1.0L - max_rho;
    const long double margin = 1.0L + std::max<long double>(
        1e-7L, 32.0L * static_cast<long double>(M) * std::numeric_limits<long double>::epsilon() / (one_m_rho * one_m_rho)
    );

    if (M > 8) {
        return static_cast<double>(prod_bound * margin);
    }

    std::vector<long double> excl_prod(M, 1.0L);
    for (size_t k = 0; k < M; ++k) {
        long double p = 1.0L;
        for (size_t j = 0; j < M; ++j) if (j != k) p *= l1_each[j];
        excl_prod[k] = p;
    }

    const long double half_max_ld = std::clamp<long double>(
        std::ceil(18.0L / one_m_rho),
        2048.0L, 1000000.0L
    );
    const int half_max = static_cast<int>(half_max_ld);

    std::vector<BQLd> cas = secs;
    std::vector<BQLd> indiv = secs;
    for (auto& s : cas) s.reset();
    for (auto& s : indiv) s.reset();
    std::vector<long double> hp(M, 0.0L), hc(M, 0.0L);

    long double l1 = 0.0L;
    auto eval_tail = [&]() noexcept -> long double {
        long double t = 0.0L;
        for (size_t k = 0; k < M; ++k) {
            t += excl_prod[k] * biquad_tail_bound_ld(secs[k], hp[k], hc[k]);
        }
        return t;
    };

    for (int m = 0; m < half_max; ++m) {
        for (size_t k = 0; k < M; ++k) {
            hp[k] = hc[k];
            hc[k] = indiv[k].tick(m == 0 ? 1.0L : 0.0L);
        }
        for (size_t step = 0; step < M; ++step) {
            long double y = (m == 0 && step == 0) ? 1.0L : 0.0L;
            for (size_t k = 0; k < M; ++k) y = cas[k].tick(y);
            l1 += std::abs(y);
        }
        if (m >= 32 && (m & 255) == 0) {
            const long double tail = eval_tail();
            if (tail <= 1e-6L * std::max<long double>(1.0L, l1)) {
                return static_cast<double>(std::min(prod_bound * margin, (l1 + tail) * margin));
            }
        }
    }
    const long double tail = eval_tail();
    return static_cast<double>(std::min(prod_bound * margin, (l1 + tail) * margin));
}

inline double cascade_2bq_impulse_l1(const BQ& f1, const BQ& f2) noexcept {
    return cascade_biquads_l1({BQLd::from_bq(f1), BQLd::from_bq(f2)});
}

inline double cascade_biquads_peak_db(const std::vector<BQLd>& secs, double fs) noexcept {
    if (secs.empty() || !(fs > 0.0)) return 0.0;
    constexpr long double pi_ld = std::numbers::pi_v<long double>;
    const long double fs_ld = static_cast<long double>(fs);
    const long double f_min = 1.0L;
    const long double f_max = 0.4999L * fs_ld;
    const long double log_ratio = std::log(f_max / f_min);
    constexpr int STEPS = 1024;
    long double max_mag_sq = 1.0L;
    auto eval_w = [&](long double w) noexcept {
        const long double c1 = std::cos(w), s1 = std::sin(w);
        const long double c2 = std::cos(2.0L * w), s2 = std::sin(2.0L * w);
        long double mag_sq = 1.0L;
        for (const auto& s : secs) {
            const long double nr = s.b0 + s.b1 * c1 + s.b2 * c2;
            const long double ni = -(s.b1 * s1 + s.b2 * s2);
            const long double dr = 1.0L + s.a1 * c1 + s.a2 * c2;
            const long double di = -(s.a1 * s1 + s.a2 * s2);
            const long double den = dr * dr + di * di;
            if (den <= 1e-36L) return;
            mag_sq *= (nr * nr + ni * ni) / den;
        }
        if (std::isfinite(mag_sq) && mag_sq > max_mag_sq) max_mag_sq = mag_sq;
    };
    eval_w(0.0L);
    eval_w(pi_ld);
    for (int i = 0; i <= STEPS; ++i) {
        const long double f = f_min * std::exp(log_ratio * static_cast<long double>(i) / static_cast<long double>(STEPS));
        eval_w(2.0L * pi_ld * f / fs_ld);
    }
    return 20.0 * std::log10(std::max(1.0, std::sqrt(static_cast<double>(max_mag_sq))));
}

template<std::size_t N>
inline double sos_bank_peak_db(const voice::Bank<N>& bk, double fs) noexcept {
    if (!bk.active) return 0.0;
    std::vector<BQLd> secs;
    secs.reserve(N);
    for (const auto& s : bk.s) {
        if (s.on) secs.push_back(BQLd::from_sos(s));
    }
    return cascade_biquads_peak_db(secs, fs);
}

template<std::size_t N>
inline double sos_bank_l1_db(const voice::Bank<N>& bk) noexcept {
    if (!bk.active) return 0.0;
    std::vector<BQLd> secs;
    secs.reserve(N);
    for (const auto& s : bk.s) {
        if (s.on) secs.push_back(BQLd::from_sos(s));
    }
    if (secs.empty()) return 0.0;
    const double l1 = cascade_biquads_l1(secs);
    return 20.0 * std::log10(std::max(1.0, l1));
}


} // namespace brand_dsp
