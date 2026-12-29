#pragma once

#include "analog_math.hpp"

namespace brand_dsp {

// Single-ended Western Electric 300B amplifier, 8 ohm tap into 8 ohms.
//   Valve:     300A/300B data sheet, fig. 3 and the table on p. 851 (all 36 operating points).
//   Amplifier: Air Tight ATM-300R, Stereophile, February 2019, figs. 1-14. The load line, driver and plate-to-driver
//              feedback were fitted to its distortion against power into 8 and 4 ohms and from the 4 ohm tap.
struct Tube300B {
    // Plate current in mA of two parallel sections, each K * (w * ln(1 + exp((Vg + Vp / mu + shift) / w)))^x.
    struct Section { double k, x, mu, shift, w; };
    static constexpr Section VALVE[2] = {{0.072415, 1.9792, 4.1738, 4.0486, 1.4428}, {0.29059, 1.6531, 3.6693, 1.0207, 4.4595}};
    static constexpr double PLATE_V = 360.0, PLATE_MA = 78.73;
    static constexpr double LOAD = 2416.0, WINDING = 269.8;               // ohms at the primary
    static constexpr double FEEDBACK = 3.358;                             // loop gain
    static constexpr double DRIVER_2 = 6.027e-4, DRIVER_3 = -2.439e-6;    // driver curvature per volt at the grid
    static constexpr double GRID_ON = -2.216, GRID_SOFT = 1.037, GRID_HOLD = 0.9484; // grid current near 0 V
    static constexpr double DRIVER_LOW = -183.0, DRIVER_SOFT = 1.23;      // lowest grid voltage the driver reaches

    // Signals are peak volts across 8 ohms at the small-signal gain; a sine of 4 V is 1 W.
    static constexpr double FULL_DRIVE_V = 12.378; // drives the amplifier to 9 W, its rated power, 3% distortion
    static constexpr double WATT_V = 4.0;

    // Output transformer: magnetising current of the DC-biased core, and what the output stage adds in the treble.
    static constexpr double CORE_HZ = 20.0, CORE_BEND = 7.51e-3, TREBLE_RISE_HZ = 47000.0;
    // Response (fig. 1): s (s + zero) / (s^2 + width s + centre^2) and (1 + A x^2) / (1 + B x^2) with x = f / 20 kHz.
    static constexpr double BASS_ZERO_HZ = 17.457, BASS_WIDTH_HZ = 34.365, BASS_HZ = 20.581;
    static constexpr double TREBLE_A = 0.08933, TREBLE_B = 0.18015;

    // Crosstalk (fig. 4) into this channel: common supply below 1 kHz, resistive, capacitive (gain at 20 kHz).
    struct Leak { double supply, direct, treble; };
    static constexpr Leak LEAK[2] = {{0.02242, 1.120e-4, 4.150e-4}, {0.02138, 4.276e-5, 9.863e-4}};
    static constexpr double LEAK_SUPPLY_HZ = 10.0;

    // Residual hum in dB re 1 W, multiples of 60 Hz (figs. 5 and 12), and the noise between them in dB re 1 W per Hz.
    static constexpr int HUM_LINES = 15;
    static constexpr double HUM_DB[2][HUM_LINES] = {
        {-82.1, -71.4, -101.0, -99.5, -104.3, -200, -112.1, -200, -103.6, -200, -106.6, -200, -116.2, -200, -113.6},
        {-82.9, -77.7, -96.6, -94.3, -100.6, -105.8, -200, -106.9, -104.3, -115.8, -107.3, -117.3, -111.7, -200, -108.8}};
    static constexpr double HISS_DB = -138.0;

    static constexpr int LUT_N = 4096;
    static constexpr double LUT_V = 16.0; // both half-waves are flat beyond
    static constexpr size_t TILE = 256, CHUNK = 32768;

    bool enabled = false;
    bool noisy = true; // hum and noise of the amplifier itself
    int os_factor = 1;
    int dry_delay = 0;
    double full_scale_v = FULL_DRIVE_V; // of a sine at 0 dBFS
    std::vector<LD> D_poly{1.0L};
    std::vector<LD> Nm_poly{1.0L};
    LD K_mix = 1.0L;
    double opt_peak_db = 0.0;
    PerChannel<uint64_t> recoveries;
    uint64_t iter_exhausted = 0;

    // Output of a sine at 0 dBFS.
    double full_scale_watts() const noexcept {
        double added[64], peak = full_scale_v;
        for (int i = 0; i < 64; ++i) added[i] = full_scale_v * std::cos(PI * i / 32.0);
        bend(added, 64);
        for (int i = 0; i < 64; ++i) peak += added[i] * std::cos(PI * i / 32.0) / 32.0;
        return peak * peak / (WATT_V * WATT_V);
    }
    void set_drive_ref(double norm_gain) noexcept {
        if (std::isfinite(norm_gain) && norm_gain > 0.0) norm_g = std::max(1e-6, norm_gain);
    }

    void configure(double fs_out, double drive, double mix_in, uint64_t seed) {
        if (!(std::isfinite(drive) && drive >= 0.0 && drive <= 1.0 && std::isfinite(mix_in) && mix_in >= 0.0 && mix_in <= 1.0 &&
              std::isfinite(fs_out) && fs_out >= 8000.0 && fs_out <= 768000.0)) {
            throw std::invalid_argument("Invalid Tube 300B parameters (drive in 0..1, mix in 0..1)");
        }
        enabled = false;
        dry_delay = 0;
        os_factor = 1;
        mix = mix_in;
        full_scale_v = FULL_DRIVE_V * (0.080707 + 0.919293 * drive);
        D_poly = Nm_poly = {1.0L};
        K_mix = 1.0L;
        opt_peak_db = 0.0;
        recoveries[0] = recoveries[1] = 0;
        iter_exhausted = 0;
        if (mix_in <= 1e-9) return;

        fs = fs_out;
        os_factor = ResidualOS::factor(fs);
        dry_delay = fs < 64000.0 ? 92 : (fs < 88200.0 ? 36 : (os_factor == 2 ? 24 : 0));
        build_table();
        build_filters();
        build_noise(seed);
        for (auto& c : chan.slot) {
            c.v.wide.init(); c.v.narrow.init(); c.v.second.init();
            c.v.dry.assign(static_cast<size_t>(dry_delay) + TILE, 0.0);
            c.v.reset();
        }
        enabled = true;
    }

    // Where the noise is heard, in frames: silent at both edges, so that two conversions meet without a step.
    struct Span { int64_t at = 0, from = 0, until = std::numeric_limits<int64_t>::max(); };
    int64_t ramp() const noexcept { return static_cast<int64_t>(fs / 50.0); }
    // How much of it there is that many frames away from an edge.
    double share(int64_t frames) const noexcept {
        const double x = std::clamp(static_cast<double>(frames) / static_cast<double>(ramp()), 0.0, 1.0);
        return x * x * (3.0 - 2.0 * x);
    }

    // One block of interleaved stereo.
    void process_block(double* data, size_t n, int team, Span span) {
        if (!enabled) return;
        for (size_t off = 0; off < n; off += CHUNK) {
            double* frames = data + 2 * off;
            const size_t len = std::min(CHUNK, n - off);
            for (auto& c : chan.slot) if (c.v.wet.size() < len) { c.v.wet.resize(len); c.v.out.resize(len); }
            #pragma omp parallel num_threads(team) if (len >= 1024 && team >= 2)
            {
                #pragma omp for schedule(static)
                for (int c = 0; c < 2; ++c) amplify(c, frames, len);
                #pragma omp for schedule(static)
                for (int c = 0; c < 2; ++c) finish(c, len, {span.at + static_cast<int64_t>(off), span.from, span.until});
            }
            const double *l = chan[0].out.data(), *r = chan[1].out.data();
            for (size_t i = 0; i < len; ++i) {
                frames[2 * i] = l[i];
                frames[2 * i + 1] = r[i];
            }
        }
    }

    uint64_t total_recoveries() const noexcept { return recoveries[0] + recoveries[1]; }

private:
    struct Channel {
        HalfBand2x<80> wide{};
        HalfBand2x<24> narrow{}, second{};
        std::vector<double> dry, wet, out;
        double last_residual = 0.0, flux = 0.0, s1 = 0.0, s2 = 0.0, z = 0.0; // of the filters behind the valve
        double supply = 0.0, across = 0.0, neighbour = 0.0;                    // of the crosstalk
        size_t hum_pos = 0;
        std::vector<double> hum;
        alignas(32) std::array<uint32_t, 8> rng{};

        void reset() noexcept {
            wide.reset_state(); narrow.reset_state(); second.reset_state();
            std::fill(dry.begin(), dry.end(), 0.0);
            last_residual = flux = s1 = s2 = z = supply = across = neighbour = 0.0;
        }
    };

    double fs = 48000.0, norm_g = 1.0, mix = 0.5;
    PerChannel<Channel> chan;
    std::vector<double> lut; // cubic coefficients of (output - input) for each interval
    double low_end = 0.0, high_end = 0.0;
    double rise = 0.0, core_a = 0.0, hiss = 0.0;
    double n0 = 0.0, n1 = 0.0, n2 = 0.0, d1 = 0.0, d2 = 0.0, t0 = 0.0, t1 = 0.0, tp = 0.0;
    double leak_a = 0.0, leak_p = 0.0;
    struct Cross { double now = 0.0, before = 0.0, supply = 0.0; };
    Cross cross[2];

    // Plate current in A with its slopes against plate and grid voltage.
    static double current(double v, double g, double& per_v, double& per_g) noexcept {
        double i = 0.0;
        per_v = per_g = 0.0;
        for (const auto& s : VALVE) {
            const double z = (g + v / s.mu + s.shift) / s.w;
            const double soft = s.w * (std::max(z, 0.0) + std::log1p(std::exp(-std::abs(z))));
            const double part = 1e-3 * s.k * std::pow(soft, s.x);
            const double slope = part * s.x / soft / (1.0 + std::exp(-z));
            i += part;
            per_g += slope;
            per_v += slope / s.mu;
        }
        return i;
    }

    struct Point { double in, out, d_in, d_out; };
    // The amplifier at `e` volts of driver input. `plate` is the last solution, which starts the next one.
    static Point solve(double e, double bias, double per_plate, double& plate, uint64_t& failed) noexcept {
        constexpr double R = LOAD + WINDING;
        constexpr double top = PLATE_V + R * PLATE_MA * 1e-3;
        const auto soft = [](double z) { return std::max(z, 0.0) + std::log1p(std::exp(-std::abs(z))); };
        const auto step = [](double z) { return 1.0 / (1.0 + std::exp(-z)); };
        const double x = bias + e * (1.0 + e * (DRIVER_2 + e * DRIVER_3));
        const double on = (x - GRID_ON) / GRID_SOFT, low = (DRIVER_LOW - x) / DRIVER_SOFT;
        const double grid = x - GRID_HOLD * GRID_SOFT * soft(on) + DRIVER_SOFT * soft(low);
        const double grid_e = (1.0 - GRID_HOLD * step(on) - step(low)) * (1.0 + e * (2.0 * DRIVER_2 + 3.0 * e * DRIVER_3));
        double lo = 0.0, hi = top, v = std::clamp(plate, 1.0, top - 1e-6), per_v = 0.0, per_g = 0.0;
        for (int it = 0;; ++it) {
            const double f = v + R * current(v, grid, per_v, per_g) - top;
            (f > 0.0 ? hi : lo) = v;
            const double next = v - f / (1.0 + R * per_v);
            const double was = v;
            v = (next > lo && next < hi) ? next : 0.5 * (lo + hi);
            if (std::abs(v - was) < 1e-9) break;
            if (it == 80) { ++failed; break; }
        }
        plate = v;
        const double swing = PLATE_V - v, swing_e = R * per_g / (1.0 + R * per_v) * grid_e; // plate volts
        return {(e + FEEDBACK * swing * per_plate) / (1.0 + FEEDBACK), swing * per_plate,
                (1.0 + FEEDBACK * swing_e * per_plate) / (1.0 + FEEDBACK), swing_e * per_plate};
    }

    // Output against input, both in volts across the load. Small signals pass at a gain of exactly 1.
    void build_table() {
        double bias = -PLATE_V / 4.0, per_v = 0.0, per_g = 0.0;
        for (int it = 0; it < 60; ++it) {
            const double i = current(PLATE_V, bias, per_v, per_g);
            bias -= (i - 1e-3 * PLATE_MA) / per_g;
        }
        uint64_t failed = 0;
        double plate = PLATE_V;
        const Point rest = solve(0.0, bias, 1.0, plate, failed);
        const double per_plate = 1.0 / rest.d_out; // driver volts per plate volt: feedback compares them one to one
        // d_in is 1 at rest and the output is as large as the input there. Volts across 8 ohms per driver volt:
        const double volts = std::sqrt(8.0 * LOAD) / (LOAD + WINDING) / per_plate;

        constexpr double h = 2.0 * LUT_V / LUT_N;
        std::vector<double> y(LUT_N + 1), dy(LUT_N + 1);
        for (const int dir : {1, -1}) {
            double e = 0.0;
            plate = PLATE_V;
            Point p = solve(e, bias, per_plate, plate, failed);
            for (int k = 0; k <= LUT_N / 2; ++k) {
                const double want = dir * k * h / volts;
                double lo = dir > 0 ? e : -4000.0, hi = dir > 0 ? 4000.0 : e;
                for (int it = 0; std::abs(p.in - want) > 1e-8; ++it) {
                    (p.in > want ? hi : lo) = e;
                    const double next = e + (want - p.in) / p.d_in;
                    e = (next > lo && next < hi) ? next : 0.5 * (lo + hi);
                    p = solve(e, bias, per_plate, plate, failed);
                    if (it == 80) { ++failed; break; }
                }
                const size_t at = static_cast<size_t>(LUT_N / 2 + dir * k);
                y[at] = (p.out - rest.out) * volts - dir * k * h;
                dy[at] = (p.d_out / p.d_in - 1.0) * h;
            }
        }
        if (failed) {
            iter_exhausted += failed;
            throw std::runtime_error("Tube 300B operating points failed to converge during table initialization");
        }
        y[LUT_N / 2] = dy[LUT_N / 2] = 0.0;
        lut.resize(4 * LUT_N);
        for (size_t i = 0; i < LUT_N; ++i) {
            const double up = y[i + 1] - y[i];
            double* c = &lut[4 * i];
            c[0] = y[i];
            c[1] = dy[i];
            c[2] = 3.0 * up - 2.0 * dy[i] - dy[i + 1];
            c[3] = dy[i] + dy[i + 1] - 2.0 * up;
        }
    }

    void build_filters() {
        const LD F = static_cast<LD>(fs);
        const auto warp = [F](LD f) { return std::tan(PI_LD * f / F); };
        // Treble: |H| of the amplifier at two frequencies, whatever the rate.
        const auto treble = [](LD f) { const LD x2 = f * f / 4e8L; return (1.0L + TREBLE_A * x2) / (1.0L + TREBLE_B * x2); };
        const LD f2 = std::min(50000.0L, 0.4535L * F), f1 = std::min(20000.0L, 0.5L * f2);
        const LD g1 = (1.0L - treble(f1)) / (warp(f1) * warp(f1)), g2 = (1.0L - treble(f2)) / (warp(f2) * warp(f2));
        const LD B = (g1 - g2) / (treble(f1) - treble(f2)), A = std::max(0.0L, B * treble(f1) - g1);
        const std::vector<LD> N_treble{1.0L, std::sqrt(A)}, D_treble{1.0L, std::sqrt(B)};
        const std::vector<LD> N_bass{0.0L, warp(BASS_ZERO_HZ), 1.0L}, D_bass{warp(BASS_HZ) * warp(BASS_HZ), warp(BASS_WIDTH_HZ), 1.0L};
        const std::vector<LD> N = poly_mul_ld(N_bass, N_treble);
        D_poly = poly_mul_ld(D_bass, D_treble);
        const LD u1k = warp(1000.0L), m = static_cast<LD>(mix);
        const LD K_opt = poly_mag_u_ld(D_poly, u1k) / poly_mag_u_ld(N, u1k);
        Nm_poly = poly_add_ld(poly_mul_ld({1.0L - m}, D_poly), poly_mul_ld({m * K_opt}, N));
        K_mix = poly_mag_u_ld(D_poly, u1k) / poly_mag_u_ld(Nm_poly, u1k);
        opt_peak_db = rational_u_peak_db_ld(Nm_poly, D_poly, K_mix);

        const BQLd bass = make_bq2_from_u(N_bass[0], N_bass[1], N_bass[2], D_bass[0], D_bass[1], D_bass[2], K_opt);
        const BQLd top = make_bq1_from_u(N_treble[0], N_treble[1], D_treble[0], D_treble[1]);
        n0 = static_cast<double>(bass.b0); n1 = static_cast<double>(bass.b1); n2 = static_cast<double>(bass.b2);
        d1 = static_cast<double>(bass.a1); d2 = static_cast<double>(bass.a2);
        t0 = static_cast<double>(top.b0); t1 = static_cast<double>(top.b1); tp = static_cast<double>(top.a1);

        core_a = -std::expm1(-2.0 * PI * CORE_HZ / fs);
        // |1 + g - g / z|^2 = 1 + (f / TREBLE_RISE_HZ)^2 at 20 kHz
        const double ref = std::min(20000.0, 0.4535 * fs);
        rise = 0.5 * (std::sqrt(1.0 + 2.0 * std::pow(ref / TREBLE_RISE_HZ, 2.0) / (1.0 - std::cos(2.0 * PI * ref / fs))) - 1.0);

        // Crosstalk. The capacitive part, which rises by 6 dB per octave, is the difference of two samples; a pole makes up
        // for what that lacks towards `ref`.
        leak_a = -std::expm1(-2.0 * PI * LEAK_SUPPLY_HZ / fs);
        const double u2 = std::tan(PI * ref / fs), u1 = std::tan(0.5 * PI * ref / fs), q = std::pow(0.5 * u2 / u1, 2.0);
        const double uc = std::sqrt((u2 * u2 - q * u1 * u1) / (q - 1.0));
        leak_p = (1.0 - uc) / (1.0 + uc);
        // Seen from the half sample between the two, their difference leads by 90 degrees at any rate, their sum is in phase,
        // and the supply lags by 90 degrees if it ends with the earlier one. So the resistive part is matched where the other
        // two cancel, or as near as the rate allows, and the capacitive part by the size of the whole at `ref`.
        const auto pole = [this](double f) { return std::abs(1.0 - leak_p * std::polar(1.0, -2.0 * PI * f / fs)); };
        for (size_t c = 0; c < 2; ++c) {
            const Leak& k = LEAK[c];
            const double lag = k.supply * LEAK_SUPPLY_HZ, notch = std::min(std::sqrt(lag * 20000.0 / k.treble), 0.32 * fs);
            const double sum = k.direct * pole(notch) / std::cos(PI * notch / fs);
            const double whole = std::hypot(k.direct, k.treble * ref / 20000.0 - lag / ref) * pole(ref);
            const double half = PI * ref / fs, resistive = sum * std::cos(half), supply = (1.0 - leak_p) * k.supply;
            const double lead = std::sqrt(std::max(0.0, whole * whole - resistive * resistive)) + supply * leak_a / (2.0 * std::sin(half));
            const double difference = lead / std::sin(half);
            cross[c] = {0.5 * (sum + difference), 0.5 * (sum - difference), supply};
        }
    }

    void build_noise(uint64_t seed) {
        const auto draw = [&seed]() noexcept { // splitmix64
            uint64_t z = seed += 0x9e3779b97f4a7c15ULL;
            z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
            z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
            return z ^ (z >> 31);
        };
        const int64_t rate = std::llround(fs);
        const size_t period = static_cast<size_t>(rate / std::gcd<int64_t>(rate, 60));
        const size_t start = static_cast<size_t>(draw() % period);
        for (int c = 0; c < 2; ++c) {
            Channel& ch = chan[c];
            ch.hum.assign(period, 0.0);
            ch.hum_pos = start;
            for (int k = 1; k <= HUM_LINES; ++k) {
                if (60.0 * k >= 0.45 * fs || HUM_DB[c][k - 1] < -150.0) continue;
                const double a = WATT_V * std::pow(10.0, HUM_DB[c][k - 1] / 20.0);
                const double w = 2.0 * PI * 60.0 * k / fs, phase = 2.0 * PI * std::fmod(0.618034 * k * k, 1.0);
                for (size_t i = 0; i < period; ++i) ch.hum[i] += a * std::cos(w * static_cast<double>(i) + phase);
            }
            for (auto& r : ch.rng) r = static_cast<uint32_t>(draw()) | 1U;
        }
        // Uniform 32-bit integers with the power of the noise up to fs / 2.
        hiss = WATT_V * std::pow(10.0, HISS_DB / 20.0) * std::sqrt(0.25 * fs) * std::sqrt(3.0) / 2147483648.0;
    }

    // x becomes what the valve adds to it.
    void bend(double* __restrict__ x, size_t n) const noexcept {
        const double* table = lut.data();
        constexpr double inv_h = LUT_N / (2.0 * LUT_V);
        size_t i = 0;
#if defined(__AVX2__) && defined(__FMA__)
        const __m256d lim = _mm256_set1_pd(LUT_V), neg = _mm256_set1_pd(-LUT_V), scale = _mm256_set1_pd(inv_h);
        const __m128i last = _mm_set1_epi32(LUT_N - 1);
        for (; i + 4 <= n; i += 4) {
            const __m256d v = _mm256_loadu_pd(x + i), in = _mm256_max_pd(neg, _mm256_min_pd(lim, v));
            const __m256d t = _mm256_mul_pd(_mm256_add_pd(in, lim), scale);
            const __m128i k = _mm_min_epi32(_mm256_cvttpd_epi32(t), last);
            const __m256d z = _mm256_sub_pd(t, _mm256_cvtepi32_pd(k));
            const __m256d a = _mm256_loadu_pd(table + 4 * _mm_extract_epi32(k, 0)), b = _mm256_loadu_pd(table + 4 * _mm_extract_epi32(k, 1));
            const __m256d c = _mm256_loadu_pd(table + 4 * _mm_extract_epi32(k, 2)), d = _mm256_loadu_pd(table + 4 * _mm_extract_epi32(k, 3));
            const __m256d ab_lo = _mm256_unpacklo_pd(a, b), ab_hi = _mm256_unpackhi_pd(a, b);
            const __m256d cd_lo = _mm256_unpacklo_pd(c, d), cd_hi = _mm256_unpackhi_pd(c, d);
            const __m256d c0 = _mm256_permute2f128_pd(ab_lo, cd_lo, 0x20), c1 = _mm256_permute2f128_pd(ab_hi, cd_hi, 0x20);
            const __m256d c2 = _mm256_permute2f128_pd(ab_lo, cd_lo, 0x31), c3 = _mm256_permute2f128_pd(ab_hi, cd_hi, 0x31);
            const __m256d r = _mm256_fmadd_pd(_mm256_fmadd_pd(_mm256_fmadd_pd(c3, z, c2), z, c1), z, c0);
            _mm256_storeu_pd(x + i, _mm256_add_pd(r, _mm256_sub_pd(in, v)));
        }
#endif
        for (; i < n; ++i) {
            const double in = std::clamp(x[i], -LUT_V, LUT_V), t = (in + LUT_V) * inv_h;
            const int k = std::min(static_cast<int>(t), LUT_N - 1);
            const double z = t - k, *c = table + 4 * k;
            x[i] = std::fma(std::fma(std::fma(c[3], z, c[2]), z, c[1]), z, c[0]) + (in - x[i]);
        }
    }

    // x becomes what the valve adds to it, computed at the higher rate and delayed by dry_delay frames.
    void residual(Channel& c, double* x, size_t n) const noexcept {
        if (os_factor == 1) return bend(x, n);
        const auto once = [this](double* even, double* odd, size_t len) noexcept { bend(even, len); bend(odd, len); };
        if (os_factor == 2) return c.narrow.round_trip(x, n, [&](double* even, double* odd) noexcept { once(even, odd, n); });
        const auto twice = [&](double* even, double* odd) noexcept {
            double y[TILE];
            for (size_t i = 0; i < n; ++i) { y[2 * i] = even[i]; y[2 * i + 1] = odd[i]; }
            c.second.round_trip(y, 2 * n, [&](double* a, double* b) noexcept { once(a, b, 2 * n); });
            for (size_t i = 0; i < n; ++i) { even[i] = y[2 * i]; odd[i] = y[2 * i + 1]; }
        };
        if (dry_delay == 92) c.wide.round_trip(x, n, twice);
        else c.narrow.round_trip(x, n, twice);
    }

    // Valve and output transformer of one channel, in volts. `out` receives the delayed input.
    void amplify(int side, const double* frames, size_t len) noexcept {
        Channel& c = chan[side];
        const double volts = full_scale_v / norm_g;
        const size_t delay = static_cast<size_t>(dry_delay), tile = os_factor == 4 ? TILE / 2 : TILE;
        double *in = c.dry.data() + delay, *out = c.out.data(), *wet = c.wet.data();
        for (size_t off = 0; off < len; off += tile) {
            const size_t n = std::min(tile, len - off);
            double r[TILE];
            bool finite = true;
            for (size_t i = 0; i < n; ++i) {
                const double v = frames[2 * (off + i) + static_cast<size_t>(side)] * volts;
                const bool good = std::abs(v) < 1e100;
                finite &= good;
                in[i] = r[i] = good ? v : 0.0;
            }
            residual(c, r, n);
            double last = c.last_residual, flux = c.flux, s1 = c.s1, s2 = c.s2, z = c.z;
            for (size_t i = 0; i < n; ++i) {
                const double x = in[static_cast<ptrdiff_t>(i) - dry_delay];
                out[off + i] = x;
                const double v = x + r[i] + rise * (r[i] - last);
                last = r[i];
                flux += core_a * (v - flux);
                const double y = v - CORE_BEND * flux * flux;
                const double b = n0 * y + s1;
                s1 = n1 * y - d1 * b + s2;
                s2 = n2 * y - d2 * b;
                wet[off + i] = t0 * b + z;
                z = t1 * b - tp * wet[off + i];
            }
            c.last_residual = last; c.flux = flux; c.s1 = s1; c.s2 = s2; c.z = z;
            std::copy(in + n - delay, in + n, c.dry.data());
            if (!finite || !std::isfinite(flux + s1 + s2 + z)) {
                c.reset();
                std::fill_n(wet + off, n, 0.0);
                ++recoveries[side];
            }
        }
    }

    // Crosstalk, hum and noise of one channel, and the mix with the input.
    void finish(int side, size_t len, Span span) noexcept {
        Channel& c = chan[side];
        const Cross& k = cross[side];
        const double *wet = c.wet.data(), *other = chan[1 - side].wet.data();
        double* out = c.out.data();
        const double back = static_cast<double>(K_mix) * norm_g / full_scale_v, w = mix * back, dry = (1.0 - mix) * back;
        // Below 1 W at full scale the noise keeps its distance to the signal: that is where it was measured.
        const double level = noisy ? w * std::min(1.0, full_scale_v / WATT_V) : 0.0, white = level * hiss;
        double supply = c.supply, across = c.across, neighbour = c.neighbour;
        for (size_t off = 0; off < len; off += TILE) {
            const size_t n = std::min(TILE, len - off);
            const int64_t at = span.at + static_cast<int64_t>(off), last = at + static_cast<int64_t>(n);
            double noise[TILE + 8];
            for (size_t i = 0; i < n; i += 8) {
                for (size_t j = 0; j < 8; ++j) {
                    uint32_t v = c.rng[j];
                    v ^= v << 13; v ^= v >> 17; v ^= v << 5;
                    c.rng[j] = v;
                    noise[i + j] = white * static_cast<double>(static_cast<int32_t>(v));
                }
            }
            for (size_t i = 0; i < n;) {
                const size_t run = std::min(n - i, c.hum.size() - c.hum_pos);
                const double* h = c.hum.data() + c.hum_pos;
                for (size_t j = 0; j < run; ++j) noise[i + j] += level * h[j];
                i += run;
                c.hum_pos = (c.hum_pos + run) % c.hum.size();
            }
            if (last <= span.from || at >= span.until) {
                std::fill_n(noise, n, 0.0);
            } else if (at < span.from + ramp() || last > span.until - ramp()) {
                for (size_t i = 0; i < n; ++i) {
                    const int64_t f = at + static_cast<int64_t>(i);
                    noise[i] *= share(std::min(f - span.from, span.until - f));
                }
            }
            for (size_t i = off; i < off + n; ++i) {
                const double x = other[i];
                across = k.now * x + k.before * neighbour + k.supply * supply + leak_p * across;
                supply += leak_a * (x - supply);
                neighbour = x;
                out[i] = dry * out[i] + w * (wet[i] + across) + noise[i - off];
            }
        }
        c.supply = supply; c.across = across; c.neighbour = neighbour;
    }
};

} // namespace brand_dsp
