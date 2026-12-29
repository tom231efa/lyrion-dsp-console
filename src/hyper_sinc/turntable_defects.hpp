#pragma once

#include "turntable_core.hpp"

namespace brand_dsp {

// ============================================================
// Vinyl surface noise and groove echo, wow and flutter, seeded from the entropy of the CPU for every track.
// Without defects and wobble (both <= 1e-9) none of this runs.
// ============================================================
namespace tt_ext {
using U = std::uint64_t;
constexpr double PI_D = std::numbers::pi_v<double>;

inline U parse_strict_seed(std::string_view v) {
    U n = 0;
    if (v.empty()) throw std::invalid_argument("Invalid --turntable-seed: empty");
    for (char c : v) {
        if (c < '0' || c > '9') {
            throw std::invalid_argument("Invalid --turntable-seed (must be unsigned decimal digits): " + std::string(v));
        }
    }
    auto r = std::from_chars(v.data(), v.data() + v.size(), n, 10);
    if (r.ec != std::errc{} || r.ptr != v.data() + v.size()) {
        throw std::invalid_argument("Invalid --turntable-seed (overflow or syntax): " + std::string(v));
    }
    return n;
}

struct CpuEntropyCaps { bool seed = false; bool rand = false; };

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
inline CpuEntropyCaps detect_cpu_entropy_caps() noexcept {
    unsigned a = 0, b = 0, c = 0, d = 0;
    const bool has_rand = (__get_cpuid(1, &a, &b, &c, &d) != 0) && ((c & (1u << 30)) != 0);
    const bool has_seed = (__get_cpuid_count(7, 0, &a, &b, &c, &d) != 0) && ((b & (1u << 18)) != 0);
    return {has_seed, has_rand};
}
__attribute__((target("rdseed"), noinline)) inline bool try_cpu_rdseed(U& v) noexcept {
    unsigned long long t = 0;
    for (int k = 0; k < 64; ++k) {
        if (_rdseed64_step(&t)) { v = static_cast<U>(t); return true; }
        _mm_pause();
    }
    return false;
}
__attribute__((target("rdrnd"), noinline)) inline bool try_cpu_rdrand(U& v) noexcept {
    unsigned long long t = 0;
    for (int k = 0; k < 10; ++k) {
        if (_rdrand64_step(&t)) { v = static_cast<U>(t); return true; }
    }
    return false;
}
#else
inline CpuEntropyCaps detect_cpu_entropy_caps() noexcept { return {}; }
inline bool try_cpu_rdseed(U&) noexcept { return false; }
inline bool try_cpu_rdrand(U&) noexcept { return false; }
#endif

inline U os_getrandom_u64() {
    U u = 0;
    auto* buf = reinterpret_cast<unsigned char*>(&u);
    size_t got = 0;
    while (got < sizeof(u)) {
        const ssize_t r = ::getrandom(buf + got, sizeof(u) - got, 0);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) {
            throw std::system_error(r < 0 ? errno : EIO, std::generic_category(),
                                    "turntable getrandom failed (pass --turntable-seed for fixed seed)");
        }
        got += static_cast<size_t>(r);
    }
    return u;
}

struct EntropyRoot {
    U seed = 0;
    std::string source = "none";
};

inline EntropyRoot acquire_entropy(bool active, std::optional<U> fixed) {
    if (!active) return {0, "none"};
    if (fixed.has_value()) return {*fixed, "fixed_seed"};
    const auto caps = detect_cpu_entropy_caps();
    const U base = os_getrandom_u64();
    U cpu = 0;
    if (caps.seed && try_cpu_rdseed(cpu)) return {base ^ cpu, "cpu_rdseed+getrandom"};
    if (caps.rand && try_cpu_rdrand(cpu)) return {base ^ cpu, "cpu_rdrand+getrandom"};
    return {base, "os_getrandom"};
}

struct alignas(64) Rng {
    std::array<U, 4> s{};
    static constexpr U gamma = 0x9e3779b97f4a7c15ULL;
    static constexpr U mix(U z) noexcept {
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    }
    Rng() = default;
    Rng(U root, U stream_id) noexcept {
        U x = root + gamma * (4ULL * stream_id);
        for (auto& v : s) v = mix(x += gamma);
    }
    inline U next() noexcept {
        const U r = std::rotl(s[0] + s[3], 23) + s[0];
        const U t = s[1] << 17;
        s[2] ^= s[0]; s[3] ^= s[1]; s[1] ^= s[2]; s[0] ^= s[3];
        s[2] ^= t; s[3] = std::rotl(s[3], 45);
        return r;
    }
    inline double u() noexcept { return (static_cast<double>(next() >> 12) + 0.5) * 0x1p-52; }
    inline double white() noexcept { return (u() - 0.5) * 3.464101615137754587; }
};

inline double db2lin(double d) noexcept { return std::pow(10.0, d / 20.0); }

inline double aes6_weight(double f) noexcept {
    constexpr double h[] = {0.1, 0.2, 0.315, 0.4, 0.63, 0.8, 1.0, 1.6, 2.0, 4.0, 6.3, 10.0, 20.0, 40.0, 63.0, 100.0, 200.0};
    constexpr double d[] = {-48.0, -30.6, -19.7, -15.0, -8.4, -6.0, -4.2, -1.8, -0.9, 0.0, -0.9, -2.1, -5.9, -10.4, -14.2, -17.3, -23.0};
    if (f < h[0] || f > h[16]) return 0.0;
    for (int j = 1; j < 17; ++j) {
        if (f <= h[j]) {
            return db2lin(d[j - 1] + (d[j] - d[j - 1]) * std::log(f / h[j - 1]) / std::log(h[j] / h[j - 1]));
        }
    }
    return 0.0;
}

inline std::array<double, 4> cubic_lagrange(double x) noexcept {
    return {
        -x * (1.0 - x) * (2.0 - x) / 6.0,
         (1.0 + x) * (1.0 - x) * (2.0 - x) / 2.0,
         (1.0 + x) * x * (2.0 - x) / 2.0,
        -(1.0 + x) * x * (1.0 - x) / 6.0
    };
}

// Speed of the four players at half strength, peaks as a share of it. Hi-Fi News lab reports, peak weighted: LP12 0.04 %
// with sidebands at 12 and 100 Hz, SL-1300G (motor and platter of the SL-1200G) 0.02 % and 11 Hz, Garrard 301 0.04 % of
// flutter and, apart from it, 0.03 % of wow from the idler at 2.2 Hz; EMT 927: 0.05 % DIN (catalogue 1968).
struct SpeedLine { double hz, peak; };
struct SpeedDef {
    double wrms;           // of the part without a fixed pitch
    double centre, width;  // where that lies [Hz]
    std::array<SpeedLine, 2> line;
};
inline constexpr std::array<SpeedDef, 4> SPEED = {{
    {0.00020,  4.1, 1.05, {{{12.0, 0.00009}, {100.0, 0.00020}}}},
    {0.00010, 11.3, 1.25, {{{11.0, 0.00008}, {1.0, 0.0}}}},
    {0.00020,  7.6, 1.60, {{{2.2, 0.00033}, {1.0, 0.0}}}},
    {0.00025,  5.9, 1.20, {{{1.0, 0.0}, {1.0, 0.0}}}},
}};

struct WowMod {
    static constexpr double SPIN_HZ = 5.0 / 9.0;
    static constexpr double OFF_CENTRE_MM = 0.1; // at half strength; IEC 60098 allows the hole 0.2 mm

    int F = 44100;
    int step = 1;
    int off = 0;
    U root = 0;
    double target_wrms_pct = 0.0;
    double a1 = 0.0, a2 = 0.0, p1 = 0.0, p2 = 0.0;
    std::array<double, 2> line_hz{}, line_amp{}, line_phase{};
    double bound = 0.0, vbound = 0.0;
    std::array<std::array<double, 12>, 5> amp{};
    std::array<std::array<double, 12>, 5> phases{};
    std::array<int64_t, 5> tag{};
    std::array<double, 4> z{};
    int64_t sample = 0;

    WowMod(int fs, int id, double strength, double radius_mm, U seed)
        : F(fs), step(std::max(1, fs / 4096)) {
        draw(seed);
        const SpeedDef& def = SPEED[static_cast<size_t>(id)];
        // A record off its centre turns past the stylus at a changing radius, twice around when it is not round either.
        const double spin = 2.0 * strength * OFF_CENTRE_MM / radius_mm;
        a1 = spin / (2.0 * PI_D * SPIN_HZ);
        a2 = 0.09 * spin / (4.0 * PI_D * SPIN_HZ);
        const double tv = 2.0 * strength * def.wrms * std::sqrt(2.0);
        double power = std::pow(spin * aes6_weight(SPIN_HZ), 2) + std::pow(0.09 * spin * aes6_weight(2.0 * SPIN_HZ), 2) + tv * tv;
        bound = a1 + a2;
        vbound = 1.09 * spin;
        for (size_t k = 0; k < 2; ++k) {
            const double v = 2.0 * strength * def.line[k].peak;
            line_hz[k] = def.line[k].hz;
            line_amp[k] = v / (2.0 * PI_D * line_hz[k]);
            power += std::pow(v * aes6_weight(line_hz[k]), 2);
            bound += line_amp[k];
            vbound += v;
        }
        target_wrms_pct = 100.0 * std::sqrt(0.5 * power);
        double maxA = 0.0, maxV = 0.0;
        for (int j = 0; j < 5; ++j) {
            double ss = 0.0;
            for (int k = 0; k < 12; ++k) {
                const double f = hz(j, k);
                const double x = (f - def.centre) / def.width;
                const double b = std::sqrt(0.015 + std::exp(-0.5 * x * x));
                amp[static_cast<size_t>(j)][static_cast<size_t>(k)] = b / (2.0 * PI_D * f);
                for (int h = -2; h <= 2; ++h) {
                    const double ch = (h == 0) ? (3.0 / 8.0) : ((std::abs(h) == 1) ? -0.25 : (1.0 / 16.0));
                    const double g = f + static_cast<double>(h) / 25.0;
                    ss += std::pow(ch * b * (g / f) * aes6_weight(g), 2);
                }
            }
            const double norm = tv / std::sqrt(5.0 * ss);
            double sa = 0.0, sv = 0.0;
            for (int k = 0; k < 12; ++k) {
                const double v = (amp[static_cast<size_t>(j)][static_cast<size_t>(k)] *= norm);
                sa += v;
                sv += v * (2.0 * PI_D * hz(j, k));
            }
            maxA = std::max(maxA, sa);
            maxV = std::max(maxV, sv);
        }
        bound += (15.0 / 8.0) * maxA;
        vbound += (15.0 / 8.0) * maxV + (20.0 * PI_D / 25.0) * maxA;
    }

    void draw(U seed) noexcept {
        root = seed;
        Rng s(seed, 4);
        p1 = 2.0 * PI_D * s.u();
        p2 = 2.0 * p1 + (0.5 + s.u()) * PI_D;
        for (auto& v : line_phase) v = 2.0 * PI_D * s.u();
        tag.fill(std::numeric_limits<int64_t>::min());
    }

    static double hz(int j, int k) noexcept { return 2.5 + static_cast<double>(k) + 0.2 * static_cast<double>(j - 2); }

    double at(double t) noexcept {
        double y = a1 * std::sin(2.0 * PI_D * SPIN_HZ * t + p1)
                 + a2 * std::sin(4.0 * PI_D * SPIN_HZ * t + p2);
        for (size_t k = 0; k < 2; ++k) y += line_amp[k] * std::sin(2.0 * PI_D * line_hz[k] * t + line_phase[k]);
        const int64_t last = static_cast<int64_t>(std::floor(t / 5.0));
        for (int64_t r = last - 4; r <= last; ++r) {
            const int j = static_cast<int>(((r % 5) + 5) % 5);
            if (tag[static_cast<size_t>(j)] != r) {
                Rng rnd(Rng::mix(root ^ static_cast<U>(r)), 5);
                for (auto& v : phases[static_cast<size_t>(j)]) v = 2.0 * PI_D * rnd.u();
                tag[static_cast<size_t>(j)] = r;
            }
            const double u = t - static_cast<double>(r) * 5.0;
            const double w = std::sin(PI_D * u / 25.0);
            double m = 0.0;
            for (int k = 0; k < 12; ++k) {
                m += amp[static_cast<size_t>(j)][static_cast<size_t>(k)]
                   * std::sin((2.0 * PI_D * hz(j, k)) * u + phases[static_cast<size_t>(j)][static_cast<size_t>(k)]);
            }
            y += (w * w) * (w * w) * m;
        }
        return y;
    }

    void reset(int64_t n) noexcept {
        sample = n;
        off = 0;
        for (int k = -1; k <= 2; ++k) {
            z[static_cast<size_t>(k + 1)] = at(static_cast<double>(sample + static_cast<int64_t>(k) * step) / static_cast<double>(F));
        }
    }

    inline double tick() noexcept {
        const auto c = cubic_lagrange(static_cast<double>(off) / static_cast<double>(step));
        const double y = c[0] * z[0] + c[1] * z[1] + c[2] * z[2] + c[3] * z[3];
        if (++off == step) {
            off = 0;
            sample += step;
            z = {z[1], z[2], z[3], at(static_cast<double>(sample + 2LL * step) / static_cast<double>(F))};
        }
        return y;
    }
};

struct WowRead {
    int integer = 0;
    int row = 0;
    std::array<double, 4> c{};
};

struct WowSinc {
    static constexpr int Q = 512;
    int R = 32;
    int N = 64;
    int D = 34;
    double cut = 0.75;
    std::vector<double> bank{};

    WowSinc(int F, double B) {
        if (F >= 176400) { R = 32; cut = 0.75; }
        else if (F >= 88200 && F < 94000) { R = 192; cut = 0.95; }
        else { R = 120; cut = 0.93; }
        N = R * 2;
        D = R + 2 + static_cast<int>(std::ceil(B * static_cast<double>(F)));
        bank.resize(static_cast<size_t>(Q + 3) * static_cast<size_t>(N));
        const double base = std::cyl_bessel_i(0.0, 20.0);
        for (int p = -1; p <= Q + 1; ++p) {
            double* h = &bank[static_cast<size_t>(p + 1) * static_cast<size_t>(N)];
            double sum = 0.0;
            for (int k = 0; k < N; ++k) {
                const double x = static_cast<double>(k - R + 1) - static_cast<double>(p) / static_cast<double>(Q);
                const double t = x / static_cast<double>(R);
                const double v = (std::abs(x) < 1e-14) ? cut : (std::sin(PI_D * cut * x) / (PI_D * x));
                h[k] = (std::abs(t) >= 1.0) ? 0.0 : (v * std::cyl_bessel_i(0.0, 20.0 * std::sqrt(1.0 - t * t)) / base);
                sum += h[k];
            }
            for (int k = 0; k < N; ++k) h[k] /= sum;
        }
    }

    inline WowRead position(double advance, uint64_t& recoveries) const noexcept {
        if (!std::isfinite(advance)) {
            ++recoveries;
            return {-D - R + 1, 0, {0.0, 1.0, 0.0, 0.0}};
        }
        const double a = std::floor(advance);
        const int ai = static_cast<int>(a);
        if (ai - D + R > -1 || ai - D - R + 1 < -2 * D - 4) {
            ++recoveries;
            return {-D - R + 1, 0, {0.0, 1.0, 0.0, 0.0}};
        }
        const double x = (advance - a) * static_cast<double>(Q);
        const int p = std::clamp(static_cast<int>(x), 0, Q - 1);
        return {ai - D - R + 1, p, cubic_lagrange(x - static_cast<double>(p))};
    }

    inline double read(const double* base, const WowRead& p) const noexcept {
        const double* h = bank.data() + static_cast<size_t>(p.row) * static_cast<size_t>(N);
        const double* v = base + p.integer;
        double a = 0.0, b = 0.0, c = 0.0, d = 0.0;
        #pragma omp simd reduction(+:a,b,c,d)
        for (int k = 0; k < N; ++k) {
            const double vk = v[k];
            a += vk * h[k];
            b += vk * h[N + k];
            c += vk * h[2 * N + k];
            d += vk * h[3 * N + k];
        }
        return (a * p.c[0] + b * p.c[1]) + (c * p.c[2] + d * p.c[3]);
    }
};

struct alignas(64) WowHistory {
    size_t cap = 0;
    size_t at = 0;
    std::vector<double> h{};
    uint64_t recoveries = 0;

    explicit WowHistory(int D)
        : cap(std::bit_ceil(static_cast<size_t>(2 * D + 8))), h(2 * cap, 0.0) {}

    inline double tick(double x, const WowSinc& s, const WowRead& p) noexcept {
        bool rec = false;
        if (!std::isfinite(x)) {
            std::fill(h.begin(), h.end(), 0.0);
            at = 0;
            ++recoveries;
            rec = true;
            x = 0.0;
        }
        h[at] = h[cap + at] = x;
        const double y = s.read(h.data() + cap + at, p);
        at = (at + 1) & (cap - 1);
        if (!std::isfinite(y)) {
            std::fill(h.begin(), h.end(), 0.0);
            at = 0;
            if (!rec) ++recoveries;
            return 0.0;
        }
        return y;
    }
};

struct FilterBuilder {
    double H = 176400.0;
    LD a(LD f) const noexcept { return std::tan(PI_LD * f / static_cast<LD>(H)); }
    SectionD lp(double f) const noexcept { return SectionD(make_bq1_from_u(a(f), 0.0L, a(f), 1.0L)); }
    SectionD hp(double f) const noexcept { return SectionD(make_bq1_from_u(0.0L, 1.0L, a(f), 1.0L)); }
    SectionD shelf(double f, double d) const noexcept { return SectionD(make_bq1_from_u(a(f), static_cast<LD>(db2lin(d)), a(f), 1.0L)); }
    SectionD lp2(double f, double q) const noexcept {
        const LD t = a(f);
        return SectionD(make_bq2_from_u(t * t, 0.0L, 0.0L, t * t, t / static_cast<LD>(q), 1.0L));
    }
    SectionD bell(double f, double q, double d) const noexcept {
        const LD t = a(f), w = t / static_cast<LD>(q);
        return SectionD(make_bq2_from_u(t * t, w * static_cast<LD>(db2lin(d)), 1.0L, t * t, w, 1.0L));
    }
};

inline double a_weight_mag(double f) noexcept {
    const double x = f * f;
    return db2lin(2.0) * 12194.0 * 12194.0 * x * x /
           ((x + 20.6 * 20.6) * (x + 12194.0 * 12194.0) * std::sqrt((x + 107.7 * 107.7) * (x + 737.9 * 737.9)));
}

inline double pvc_target_dbfs_a(double d) noexcept {
    // A-weighted rms of hiss before the cartridge. Teldec, Audio April 1987 Fig. 4: DMM TP467
    // to lacquer DIN 45544, about 6 dB apart. Wear mapping inferred, with a quiet new pressing.
    if (d <= 0.25) return -86.0 + 20.0 * std::log10(d / 0.25);
    if (d <= 0.55) {
        const double wear = (d - 0.25) / 0.30;
        return -86.0 + 6.0 * wear * wear;
    }
    return -80.0 + 16.0 * (d - 0.55) / 0.45;
}

struct Osc {
    double x = 1.0, y = 0.0, co = 1.0, si = 0.0;
    Osc(double f, double F, double phi) noexcept
        : x(std::cos(phi)), y(std::sin(phi)), co(std::cos(2.0 * PI_D * f / F)), si(std::sin(2.0 * PI_D * f / F)) {}
    inline double tick() noexcept {
        const double v = x;
        x = x * co - y * si;
        y = y * co + v * si;
        return v;
    }
    inline void norm() noexcept {
        const double a = 1.0 / std::hypot(x, y);
        x *= a; y *= a;
    }
};

struct DustPulse {
    int64_t n = 0;
    double phase = 0.0;
    double T = 20.0;
    double g = 0.0;
    int wall = 2;
    int kind = 0;
};

struct DustGen {
    Rng r, rs;
    int H = 176400;
    double d = 0.0, lambda = 0.0, grain = 0.0, tickrate = 0.0, spread = 0.0, gain = 1.0;
    int64_t now = 0, epoch = 0;
    DustPulse next{};
    std::array<DustPulse, 14> spots{};
    int ns = 0, cur = 0;
    std::vector<std::array<double, 2>> ring{};
    size_t mask = 0;
    std::array<U, 4> counts{};

    DustGen(int h, double level, U seed)
        : r(seed, 8), rs(seed, 9), H(h), d(level),
          ring(std::bit_ceil(static_cast<size_t>(std::ceil(0.0004 * static_cast<double>(h)) + 8))),
          mask(ring.size() - 1) {
        grain = 3.0 * d + 80.0 * d * d;
        tickrate = 3.6 * d * d;
        lambda = grain + tickrate + 0.2 * d * d * d;
        draw();
        schedule();
    }

    static int pick_wall(Rng& v) noexcept {
        const double u = v.u();
        return (u < 0.36) ? 0 : ((u < 0.72) ? 1 : 2);
    }

    void draw() noexcept {
        const double dt = (0.00018 - std::log(r.u()) / lambda) * static_cast<double>(H);
        const int64_t delay = static_cast<int64_t>(std::min(dt, 1.0e17));
        const double q = r.u() * lambda;
        const int k = (q < grain) ? 0 : ((q < grain + tickrate) ? 1 : 2);
        constexpr double bottom[3] = {0.0015, 0.021, 0.105};
        constexpr double limit[3]  = {0.020,  0.103, 0.440};
        const double m = std::pow(1.0 - r.u() * (1.0 - std::pow(bottom[k] / limit[k], 1.45)), -1.0 / 1.45);
        const double u_phase = r.u();
        const double u_w = r.u();
        const double u_pol = r.u();
        const int w = pick_wall(r);
        const int64_t t_next = (now <= std::numeric_limits<int64_t>::max() - delay)
            ? (now + delay)
            : std::numeric_limits<int64_t>::max();
        next = {
            t_next, u_phase,
            10.0 + 70.0 * std::pow(u_w, (k == 2) ? 0.65 : 1.65),
            bottom[k] * m * std::pow(d, 0.8) * (u_pol < 0.5 ? -1.0 : 1.0),
            w, k
        };
    }

    void schedule() noexcept {
        const double period = 1.8 * static_cast<double>(H);
        ns = cur = 0;
        const int n = (rs.u() < 0.82 * d) ? ((rs.u() < 0.30 * d) ? 2 : 1) : 0;
        for (int j = 0; j < n; ++j) {
            const double pos = (0.20 + 0.55 * static_cast<double>(j) + 0.22 * rs.u()) * period;
            const double phase = rs.u();
            const int times = 4 + static_cast<int>(4.0 * rs.u());
            const int side = pick_wall(rs);
            const double T = 13.0 + 33.0 * rs.u();
            const double u_pol = rs.u();
            const double u_amp = rs.u();
            const double a = (u_pol < 0.5 ? -1.0 : 1.0) * (0.032 + 0.055 * u_amp) * d;
            for (int k = 0; k < times && ns < static_cast<int>(spots.size()); ++k) {
                const double t = std::round((static_cast<double>(epoch * 10 + k)) * period + pos);
                spots[static_cast<size_t>(ns++)] = {
                    static_cast<int64_t>(t), phase, T,
                    a * std::pow(0.90, k) * (0.94 + 0.12 * rs.u()),
                    side, 3
                };
            }
        }
        for (int j = 1; j < ns; ++j) {
            for (int k = j; k > 0 && spots[static_cast<size_t>(k)].n < spots[static_cast<size_t>(k - 1)].n; --k) {
                std::swap(spots[static_cast<size_t>(k)], spots[static_cast<size_t>(k - 1)]);
            }
        }
        ++epoch;
    }

    void fire(const DustPulse& p, bool count_event) noexcept {
        if (count_event) ++counts[static_cast<size_t>(p.kind)];
        const double sig = std::hypot(0.25 * p.T, 6.5, spread) * 1.0e-6 * static_cast<double>(H);
        const double mid = 7.0 * sig + p.phase;
        const int max_i = std::min(static_cast<int>(std::ceil(14.0 * sig + 1.0)), static_cast<int>(ring.size() - 2));
        for (int i = 0; i <= max_i; ++i) {
            const double x = (static_cast<double>(i) - mid) / sig;
            const double v = gain * p.g * x * std::exp(0.5 * (1.0 - x * x));
            auto& y = ring[static_cast<size_t>(now + i) & mask];
            if (p.wall != 1) y[0] += v;
            if (p.wall != 0) y[1] += v;
        }
    }

    inline double tick(int wall, bool count_event) noexcept {
        const int64_t next_epoch_sample = static_cast<int64_t>(std::llround(static_cast<double>(epoch) * 18.0 * static_cast<double>(H)));
        if (now >= next_epoch_sample) schedule();
        if (now == next.n) { fire(next, count_event); draw(); }
        while (cur < ns && now == spots[static_cast<size_t>(cur)].n) {
            fire(spots[static_cast<size_t>(cur++)], count_event);
        }
        auto& s = ring[static_cast<size_t>(now) & mask];
        const double y = s[static_cast<size_t>(wall)];
        s = {0.0, 0.0};
        if (now < std::numeric_limits<int64_t>::max()) ++now;
        return y;
    }
};

// What a record and its player add to one channel, as it leaves the RIAA stage and before the voice of the cartridge.
// Both channels draw the same numbers for what they have in common.
struct SurfaceNoise {
    // Hi-Fi News silent groove, DIN B / unweighted re 5 cm/s: Majik LP12 -70.1/-55,
    // SL-1300G -75.9/-65.2, Garrard 301 Advanced -70.9/-57. EMT inferred from the other idler.
    // The through-bearing fixture bypasses the mat. Its figures are not an extra noise source.
    // Inferred split into two overlapping bands: white input gains at 5512 Hz, fitted to both
    // totals with the arm, hum and new pressing included (20 Hz to 20 kHz unweighted, inferred).
    static constexpr double GROUND_DB[4] = {-34.8, -54.1, -37.5, -37.3};
    static constexpr double RUMBLE_DB[4] = {-54.8, -59.4, -55.1, -55.1};
    // Hum at 50 Hz re 5 cm/s; 10 and 11 dB less at 100 and 150 Hz (Garrard 301 there; only the ratio between the others).
    static constexpr double HUM_DB[4]    = {-85.0, -92.0, -79.0, -88.0};
    static constexpr double WARP_DB      = -58.0; // about 10 Hz re 5 cm/s, silent groove at d = 0.25 there
    static constexpr double REFERENCE    = 0.707106781186548 * TurntableStage::REFERENCE_MPS / TurntableStage::FULL_SCALE_MPS; // rms

    int wall = 0;
    int step = 32, off = 0;
    double level = 0.0, kg = 0.0, kr = 0.0, kw = 0.0, kh = 0.0;
    Rng hiss, ground, motor, warp;
    SectionD low, low_riaa, low_top, bearing, bearing_top, lift, play;
    std::vector<SectionD> shape;
    Osc spin, spin2, hum50, hum100, hum150;
    std::vector<std::array<double, 4>> weight;
    std::array<double, 4> slow{}, swell{};
    U n = 0;
    DustGen dust;

    SurfaceNoise(const TurntableStage& deck, int channel, double d, U root)
        : SurfaceNoise(deck, channel, d, root, Rng(root, 7)) {}

    // `y`: n samples at the internal rate. All but the hiss is scaled by `share` for every M of them.
    void render(double* y, size_t count, const double* share, size_t M, size_t count_from, size_t count_to) noexcept {
        for (size_t i = 0; i < count; ++i) y[i] = level * hiss.white();
        run_sections(shape, y, count);
        for (size_t i = 0; i < count; ++i) y[i] += dust.tick(wall, i >= count_from && i < count_to);
        run_sections<1>(&play, y, count);
        for (size_t i = 0; i < count; ++i) {
            const auto& c = weight[static_cast<size_t>(off)];
            const double lift_now = c[0] * slow[0] + c[1] * slow[1] + c[2] * slow[2] + c[3] * slow[3];
            const double loud_now = c[0] * swell[0] + c[1] * swell[1] + c[2] * swell[2] + c[3] * swell[3];
            y[i] = y[i] * loud_now + lift_now * share[i / M];
            if (++off == step) {
                off = 0;
                advance();
            }
        }
    }

private:
    SurfaceNoise(const TurntableStage& deck, int channel, double d, U root, Rng ph)
        : wall(channel), step(std::max(1, deck.internal_rate / 5512)),
          hiss(root, static_cast<U>(1 + channel)), ground(root, 14), motor(root, 6), warp(root, 11), play(deck.deemphasis),
          spin(5.0 / 9.0, slow_rate(deck), 2.0 * PI_D * ph.u()), spin2(10.0 / 9.0, slow_rate(deck), 2.0 * PI_D * ph.u()),
          hum50(50.0, slow_rate(deck), 2.0 * PI_D * ph.u()), hum100(100.0, slow_rate(deck), 2.0 * PI_D * ph.u()),
          hum150(150.0, slow_rate(deck), 2.0 * PI_D * ph.u()),
          dust(deck.internal_rate, d, root) {
        const size_t id = static_cast<size_t>(deck.model_id);
        const auto& def = TurntableStage::MODELS[id];
        dust.spread = 0.21 * std::max(0.0, static_cast<double>(def.tip_um) - 5.0) / deck.velocity_mps;
        // Inferred: on a clean pressing dust transients are faint even relative to the hiss.
        dust.gain = d * std::sqrt(d);
        const FilterBuilder b{static_cast<double>(deck.internal_rate)};
        const double low_rate = slow_rate(deck);
        const FilterBuilder slowly{low_rate};
        low = slowly.lp(53.4);
        low_riaa = slowly.shelf(50.05, -20.0);
        low_top = slowly.lp(2122.0);
        bearing = slowly.hp(125.0);
        bearing_top = slowly.lp2(315.0, std::sqrt(0.5));
        const double arm = static_cast<double>(def.arm), q = static_cast<double>(def.Q);
        lift = slowly.lp2(arm, 2.5);
        // Leave the long wavelengths to the two common bands. Hiss on the walls is independent.
        const LD t = b.a(350.0L);
        shape = {SectionD(make_bq2_from_u(0, 0, 1, t * t, std::sqrt(2.0L) * t, 1)),
                 b.shelf(8322.0, 30.0), b.bell(800.0, 1.15, 9.2), b.lp2(17004.0, 0.459)};
        double es = 0.0, ew = 0.0;
        constexpr int J = 1024;
        const double width = std::log(20000.0) / J;
        for (int i = 0; i < J; ++i) {
            const double hz = std::exp((i + 0.5) * width), df = 2.0 * hz * width;
            if (hz >= 20.0) {
                const auto z = std::polar(1.0, -2.0 * PI_D * hz / b.H);
                auto g = play.gain(z);
                for (const auto& f : shape) g *= f.gain(z);
                es += df / b.H * std::norm(g) * std::pow(a_weight_mag(hz), 2);
            }
            if (hz < 0.4 * low_rate) {
                const double u = hz / arm, z = 1.0 - u * u;
                ew += df / low_rate * u * u * u * u / ((z * z + u * u / 6.25) * (z * z + u * u / (q * q)));
            }
        }
        // Fade in from bypass, then leave platter, warp and hum independent of surface wear.
        const double worn = std::min(1.0, 4.0 * d);
        const double rms = worn * REFERENCE * std::sqrt(low_rate / 5512.0);
        level = db2lin(pvc_target_dbfs_a(d)) / std::sqrt(es);
        kg = rms * db2lin(GROUND_DB[id]);
        kr = rms * db2lin(RUMBLE_DB[id]);
        kw = worn * REFERENCE * db2lin(WARP_DB) / std::sqrt(ew);
        kh = worn * std::sqrt(2.0) * REFERENCE * db2lin(HUM_DB[id]);
        for (int i = 0; i < step; ++i) weight.push_back(cubic_lagrange(static_cast<double>(i) / step));
        for (int i = 0; i < 4; ++i) advance();
    }

    static double slow_rate(const TurntableStage& deck) noexcept {
        return static_cast<double>(deck.internal_rate) / std::max(1, deck.internal_rate / 5512);
    }

    void advance() noexcept {
        if ((n++ & 4095ULL) == 0ULL) for (auto* o : {&spin, &spin2, &hum50, &hum100, &hum150}) o->norm();
        // Rumble, warp and waves in the vinyl, centimetres long, lift the stylus: the channels get opposite signs. Hum is
        // electrical.
        const double up = kr * bearing_top.tick(bearing.tick(motor.white())) + kw * lift.tick(warp.white())
                        + kg * low_top.tick(low_riaa.tick(low.tick(ground.white())));
        const double hum = kh * (hum50.tick() + 0.32 * hum100.tick() + 0.28 * hum150.tick());
        slow = {slow[1], slow[2], slow[3], (wall == 0 ? up : -up) + hum};
        swell = {swell[1], swell[2], swell[3], 1.0 + 0.051 * spin.tick() + 0.019 * spin2.tick()};
    }
};

} // namespace tt_ext
} // namespace brand_dsp
