#pragma once

#include "otl_load.hpp"

namespace brand_dsp {

// ============================================================
// Model 4: Neve 1073 line stage at 0 dB gain; 0 dBFS = +18 dBu (EBU R68)
// Response: AMS Neve 1073N measured by Sound On Sound (2013). Core loss: LO1166-pattern output transformer measured from
// 20 Hz to 1 kHz and -36 to +16 dBu (Woods, Huddersfield), scaled to the 0.0027 % of the 1073N at 1 kHz and +4 dBu.
// BA283 output amplifier: H2 and H3 of the same circuit at +24 dBu (BAE 1073, Sound On Sound).
// ============================================================
struct Neve1073 {
    // The core and the amplifier need no oversampling: at full scale and 10 kHz they stay below -100 dB.
    static constexpr int os_factor = 1;
    static constexpr int dry_delay = 0;

    bool enabled = false;
    double peak_db = 0.0;
    std::vector<LD> N_poly{1.0L};
    std::vector<LD> D_poly{1.0L};

    void configure(double fs_out, double drive, double mix, double norm_gain) {
        if (!(std::isfinite(drive) && drive >= 0.0 && drive <= 1.0 && std::isfinite(mix) && mix >= 0.0 && mix <= 1.0)) {
            throw std::invalid_argument("Invalid Neve 1073 parameters (drive in 0..1, mix in 0..1)");
        }
        enabled = false;
        peak_db = 0.0;
        N_poly = D_poly = {1.0L};
        if (mix <= 1e-9) return;
        if (fs_out < 44100.0) {
            throw std::invalid_argument("Neve 1073 requires output sample rate >= 44100 Hz");
        }

        // `mix` moves the corners out of the band and scales the distortion. Adding the dry signal instead would cancel
        // treble, because the two differ in phase.
        const LD amount = std::max<LD>(mix, 1e-3L);
        const auto u_of = [&](LD hz) { return std::tan(PI_LD * hz / static_cast<LD>(fs_out)); };
        const LD low = u_of(8.64L * amount);
        const std::vector<LD> N_low{0.0L, u_of(6.79L * amount), 1.0L}, D_low{low * low, low / 0.7036L, 1.0L};
        const BQLd low_cut = make_bq2_from_u(0.0L, N_low[1], 1.0L, D_low[0], D_low[1], 1.0L);
        N_poly = N_low;
        D_poly = D_low;
        BQLd high_cut{1.0L, 0.0L, 0.0L, 0.0L, 0.0L, 0.0L, 0.0L};
        has_high_cut = fs_out >= 176400.0; // -3 dB at 85 kHz; within 0.08 dB below 48 kHz
        if (has_high_cut) {
            const LD high = 88770.0L / amount * u_of(40000.0L) / 40000.0L, sq = high * high;
            high_cut = make_bq2_from_u(sq, 0.0L, 0.0L, sq, high / 0.7562L, 1.0L);
            N_poly = poly_mul_ld(N_poly, {sq});
            D_poly = poly_mul_ld(D_poly, {sq, high / 0.7562L, 1.0L});
        }
        peak_db = rational_u_peak_db_ld(N_poly, D_poly);

        // At the drive of 0.45 the distortion is that of the machine.
        const double strength = drive / 0.45 * mix;
        norm_g = std::max(1e-6, norm_gain);
        inv_norm_g = 1.0 / norm_g;
        core_gain = norm_g * strength;
        amp_h2 = norm_g * strength * 1.95e-5;
        amp_h3 = norm_g * strength * -1.9e-5;
        flux_step = 2.0 * PI * 20.0 / fs_out;
        lag_step = -std::expm1(-2.0 * PI * 1535.0 / fs_out);
        for (int ch = 0; ch < 2; ++ch) chan[ch] = {{}, 0.0, low_cut, high_cut, 0};
        enabled = true;
    }

    inline double process_chan(double x, int ch) noexcept {
        Channel& c = chan[ch];
        const double u = soft_guard_c2(x * inv_norm_g);
        const LD amplified = static_cast<LD>(x) + static_cast<LD>(u * u * (amp_h2 + amp_h3 * u));
        LD y = tick_bq_safe_ld(c.low_cut, amplified, c.recoveries);

        // Hysteresis: the field is a sum of elements that follow the flux up to their reach and then slip.
        // It is taken off the drive of the core, so a magnetised core returns to zero field.
        const double step = flux_step * (static_cast<double>(y) * inv_norm_g - c.field);
        double field = 0.0;
        #pragma omp simd reduction(+:field)
        for (size_t i = 0; i < REACH.size(); ++i) {
            c.element[i] = std::min(std::max(c.element[i] + step, -REACH[i]), REACH[i]);
            field += STIFFNESS[i] * c.element[i];
        }
        c.field += lag_step * (field - c.field);
        if (std::abs(c.field) < 1e-30) c.field = 0.0;
        y -= static_cast<LD>(core_gain * c.field);
        if (has_high_cut) y = tick_bq_safe_ld(c.high_cut, y, c.recoveries);
        return static_cast<double>(y);
    }

    inline uint64_t total_recoveries() const noexcept { return chan[0].recoveries + chan[1].recoveries; }

private:
    // Flux in units of a full-scale sine at 20 Hz.
    static constexpr std::array<double, 8> REACH{0.0008, 0.0016, 0.0032, 0.0064, 0.0128, 0.0256, 0.0512, 0.1024};
    static constexpr std::array<double, 8> STIFFNESS{0.032085, 0.013406, 0.0089178, 0.0047978, 0.0039473, 0.0027905, 0.0021602, 0.0005928};

    struct Channel {
        alignas(64) std::array<double, 8> element{};
        double field = 0.0;
        BQLd low_cut{}, high_cut{};
        uint64_t recoveries = 0;
    };
    PerChannel<Channel> chan;
    bool has_high_cut = false;
    double norm_g = 1.0, inv_norm_g = 1.0;
    double core_gain = 0.0, amp_h2 = 0.0, amp_h3 = 0.0;
    double flux_step = 0.0, lag_step = 0.0;
};

// ============================================================
// Model 5: High-Z OTL Tube Amp Damping + Sennheiser HD 820 Glass-Chamber Correction
// Voltage divider H_damp(s) = Z_hp/(Z_hp + R_out) + 7-band chamber EQ
// ============================================================
// The OTL output stage sees the level at the headphones, including the room and the final gain.
// Schiit Valhalla 3 APx, May 2025, pp. 8, 21: H2 at 1 V, high (300 ohm) and low (32 ohm + multiplier).
struct OtlH2 {
    static constexpr double reference = 380.6; // HD 820, Howard's left capsule at 1 kHz

    // Crack, 5814 driver and 3 kohm cathode resistor. At fixed output voltage the follower's
    // second-order term scales as G^2 / (1 + r G), the opposing driver's as 1 + r G.
    // inferred: the 5998 THD sweep at 1 Vrms is mostly H2. Fitting +0.60, +0.09, -0.19 %
    // (300, 600, 100k) gives a/b = 441467 ohm^2 at 75 ohms. For the 6080, 0.92 % at 300
    // and -45 dBc at 380.6 give 624100. Only their ratios to the HD 820 set the load effect.
    static double load_scale(double r, double z) noexcept {
        // Valhalla 3 has a White cathode follower. The 32 ohm test also changes the gain
        // and engages the multiplier. inferred: hold H2 per volt fixed through 43 ohms,
        // then blend to the Crack on the same log resistance axis as the level calibration.
        if (r <= 43.0) return 1.0;
        const double ratio = std::lerp(441467.0, 624100.0, std::max(0.0, (r - 75.0) / 45.0));
        const auto distortion = [&](double load) {
            const double g = 1.0 / 3000.0 + 1.0 / load, d = 1.0 + r * g;
            return ratio * g * g / d - d;
        };
        const double mix = std::min(1.0, std::log(r / 43.0) / std::log(75.0 / 43.0));
        return std::lerp(1.0, distortion(z) / distortion(reference), mix);
    }

    static double coefficient(double r, double z) noexcept {
        if (r <= 1e-9) return 0.0;
        // inferred: Crack 6080 family into the HD 820 at 1 kHz, -45 dBc. Keep the reference sign
        // (V3 phase unknown) and interpolate dB against log R. Continue the low segment smoothly to zero.
        const double db = r <= 43.0 ? -66.3 + 10.1 * std::log(r / 25.0) / std::log(43.0 / 25.0)
                                    : -56.2 + 11.2 * std::log(r / 43.0) / std::log(120.0 / 43.0);
        // inferred: 0 dBFS sine = 0.5 Vrms. H2/fundamental = |c2| * peak / 2, so at 1 V it is |c2|.
        const double base = -std::pow(10.0, db / 20.0);
        // inferred: equal apparent power at 1 kHz, including custom loads of unknown sensitivity.
        if (z == reference) return base;
        return base * load_scale(r, z) * std::sqrt(z / reference);
    }

    double c2 = 0.0, knee = 4.0;
    size_t delay = 0;
    int64_t ramp = 0;
    double gain = 1.0, a1 = 0.0, a2 = 0.0;
    struct Channel {
        double u = 0.0, v = 0.0;
        std::array<double, 80> dry{};
        size_t pos = 0;
        HalfBand2x<80> wide;
        HalfBand2x<24> narrow;
    };
    PerChannel<Channel> state;

    void configure(double fs, double r, double z) {
        c2 = coefficient(r, z);
        // Limit the slope of the added term, even above full scale. At the lowest impedance
        // the soft knee is still above twice full scale, and |2 c2 x| stays below 0.625.
        knee = std::abs(c2) > 0.0625 ? 0.25 / std::abs(c2) : 4.0;
        delay = r <= 1e-9 || fs >= 176400.0 ? 0 : (fs < 64000.0 ? 80 : 24);
        ramp = r <= 1e-9 ? 0 : static_cast<int64_t>(fs / 1000.0); // 1 ms at unjoined cuts
        if (r <= 1e-9) return;
        // inferred: 15 Hz Butterworth, only on the added signal. -0.005 dB at the measured 80 Hz difference tone.
        const LD t = std::tan(15.0L * PI_LD / static_cast<LD>(fs));
        const auto hp = make_bq2_from_u(0.0L, 0.0L, 1.0L, t * t, std::numbers::sqrt2_v<LD> * t, 1.0L);
        gain = static_cast<double>(hp.b0);
        a1 = static_cast<double>(hp.a1);
        a2 = static_cast<double>(hp.a2);
        for (int ch = 0; ch < 2; ++ch) {
            auto& s = state[ch];
            s.u = s.v = 0.0;
            s.pos = 0;
            s.dry.fill(0.0);
            if (delay == 80) s.wide.init();
            if (delay == 24) s.narrow.init();
        }
    }

    // Absolute frames at this stage's output. Only taper the added signal at a real cut, never across a join.
    struct Span { int64_t pos, first, end; };
    void process(double* x, size_t count, int ch, double post_gain, Span span) noexcept {
        auto& s = state[ch];
        double u = s.u, v = s.v;
        // G (x + c2 G HP[x^2]) = G x + c2 HP[(G x)^2]. G may have changed for a neighbour.
        const double scale = c2 * post_gain * gain;
        const double limit = knee / post_gain; // inferred: limit what an overload leaves in the servo
        const auto square = [limit](double in) {
            const double a = std::abs(in);
            if (a <= limit) return in * in;
            const double z = limit * (1.0 + 0.25 * std::tanh(4.0 * (a / limit - 1.0)));
            return z * z;
        };
        const auto add = [&](double dry, double power) {
            const double y = power + u;
            u = std::fma(-a1, y, v - 2.0 * power);
            v = std::fma(-a2, y, power);
            return std::fma(scale, y, dry);
        };
        constexpr size_t tile = HalfBand2x<80>::tile;
        for (size_t off = 0; off < count; off += tile) {
            const size_t n = std::min(tile, count - off);
            double* const p = x + off;
            double wet[tile];
            if (delay) {
                std::copy_n(p, n, wet);
                const auto nonlinear = [&](double* even, double* odd) {
                    for (size_t i = 0; i < n; ++i) {
                        even[i] = square(even[i]);
                        odd[i] = square(odd[i]);
                    }
                };
                if (delay == 80) s.wide.round_trip(wet, n, nonlinear);
                else s.narrow.round_trip(wet, n, nonlinear);
                for (size_t i = 0; i < n; ++i) {
                    std::swap(p[i], s.dry[s.pos]);
                    if (++s.pos == delay) s.pos = 0;
                }
            }
            const int64_t at = span.pos + static_cast<int64_t>(off);
            if (at < span.first + ramp || at + static_cast<int64_t>(n) > span.end - ramp) {
                for (size_t i = 0; i < n; ++i) {
                    const int64_t j = at + static_cast<int64_t>(i);
                    const double f = static_cast<double>(std::clamp<int64_t>(std::min(j - span.first, span.end - 1 - j), 0, ramp)) / static_cast<double>(ramp);
                    const double y = add(p[i], delay ? wet[i] : square(p[i]));
                    p[i] += f * f * (3.0 - 2.0 * f) * (y - p[i]);
                }
            } else if (delay) {
                for (size_t i = 0; i < n; ++i) p[i] = add(p[i], wet[i]);
            } else {
                for (size_t i = 0; i < n; ++i) p[i] = add(p[i], square(p[i]));
            }
        }
        s.u = std::abs(u) < 1e-30 ? 0.0 : u;
        s.v = std::abs(v) < 1e-30 ? 0.0 : v;
    }
};

struct OtlHd820 {
    OtlH2 h2;
    struct ChamberBand { LD fc; LD gain_db; LD q; };
    static constexpr std::array<ChamberBand, 7> CHAMBER_BANDS = {{
        { 110.0L, -1.40L, 1.10L },
        { 165.0L, -1.40L, 1.40L },
        { 280.0L, +3.60L, 1.45L },
        { 990.0L, -0.50L, 1.20L },
        { 2050.0L, +0.75L, 1.10L },
        { 4300.0L, -0.50L, 2.00L },
        { 6000.0L, -0.80L, 2.80L },
    }};

    bool enabled = false;
    double peak_db = 0.0;
    std::vector<LD> N_poly{1.0L};
    std::vector<LD> D_poly{1.0L};
    LD total_gain = 1.0L;
    PerChannel<std::vector<BQLd>> sec;
    PerChannel<uint64_t> recoveries;

    // One section per analogue root at most.
    static constexpr size_t STAGES = 7;
    size_t stage_count = 0;
    int64_t decay = 0; // analogue frames for a very broad custom resonance to die away
    struct Stage { double b0, b1, b2, a1, a2; };
    template<size_t count> struct Memory { std::array<double, count> u{}, v{}; };
    std::array<Stage, STAGES> damp{};
    PerChannel<Memory<STAGES>> damp_mem;
    bool damp_on = false;

    // HD 820 only: a polynomial of degree 7 that has two complex pairs and three real zeros, as the impedance and the divider
    // have for every output impedance. Three quadratics c + b*s + s^2 {c, b} and the frequency of the highest zero.
    struct Factors { std::array<std::array<LD, 2>, 3> quad; LD top; };
    static Factors hd820_factors(const std::vector<LD>& p) {
        using C = std::complex<LD>;
        std::array<C, 7> z;
        if (p.size() != z.size() + 1) throw std::logic_error("Unexpected impedance network");
        for (size_t i = 0; i < z.size(); ++i) z[i] = std::pow(C{0.4L, 0.9L}, static_cast<int>(i)); // Durand-Kerner
        for (int round = 0; round < 500; ++round) {
            LD moved = 0.0L;
            for (size_t i = 0; i < z.size(); ++i) {
                C num = 0.0L, den = p.back();
                for (size_t k = p.size(); k-- > 0;) num = num * z[i] + p[k];
                for (size_t k = 0; k < z.size(); ++k) if (k != i) den *= z[i] - z[k];
                const C step = num / den;
                z[i] -= step;
                moved = std::max(moved, std::abs(step) / std::abs(z[i]));
            }
            if (moved < 1e-17L) break;
        }
        std::vector<LD> real;
        std::vector<std::array<LD, 2>> pair;
        for (const C& r : z) {
            if (std::abs(r.imag()) < 1e-9L * std::abs(r)) real.push_back(-r.real());
            else if (r.imag() > 0.0L) pair.push_back({std::norm(r), -2.0L * r.real()});
        }
        std::sort(real.begin(), real.end());
        std::sort(pair.begin(), pair.end());
        if (real.size() != 3 || pair.size() != 2 || !(real[0] > 0.0L)) throw std::logic_error("Unexpected impedance network");
        return {{{{real[0] * real[1], real[0] + real[1]}, pair[0], pair[1]}}, real[2]};
    }

    using Part = std::array<std::vector<LD>, 2>;
    // Keep this fit and its section order for the HD 820, down to the rounding of the last bit.
    static std::vector<Part> hd820_parts(const OtlLoad::Poly& num, const OtlLoad::Poly& den, LD F) {
        const Factors zero = hd820_factors(num), pole = hd820_factors(den);
        std::vector<Part> part(4);
        for (size_t i = 0; i < zero.quad.size(); ++i) {
            const LD t = std::tan(PI_LD * 1000.0L * std::sqrt(pole.quad[i][0]) / F) / std::sqrt(pole.quad[i][0]);
            part[i] = {{{zero.quad[i][0] * t * t, zero.quad[i][1] * t, 1.0L}, {pole.quad[i][0] * t * t, pole.quad[i][1] * t, 1.0L}}};
        }
        // The voice coil works in the treble, where the bilinear transform bends the curve at low rates. Its magnitude
        // is made to fit at two frequencies up there instead.
        const LD hi = std::min(20000.0L, 0.46L * F), lo = 0.5L * hi;
        const auto tilt = [&](LD f) {
            const LD a = f / (1000.0L * zero.top), b = f / (1000.0L * pole.top);
            return (1.0L + a * a) / (1.0L + b * b);
        };
        const auto u2 = [F](LD f) { const LD u = std::tan(PI_LD * f / F); return u * u; };
        const LD g_lo = tilt(lo), g_hi = tilt(hi);
        const LD p2 = ((g_lo - 1.0L) / u2(lo) - (g_hi - 1.0L) / u2(hi)) / (g_hi - g_lo);
        const LD z2 = (g_lo - 1.0L) / u2(lo) + g_lo * p2;
        part[3] = {{{1.0L, std::sqrt(z2)}, {1.0L, std::sqrt(p2)}}};
        return part;
    }

    static std::vector<Part> load_parts(const OtlLoad& load, const OtlLoad::Poly& num, const OtlLoad::Poly& den, LD r, LD F) {
        if (load.name == "hd820") return hd820_parts(num, den, F);
        const auto n = OtlLoad::digital(load.factor(num, 0), F);
        const auto d = OtlLoad::digital(load.factor(den, r), F);
        std::vector<Part> part;
        for (size_t i = 0; i < n.size(); ++i) part.push_back({n[i], d[i]});
        return part;
    }

    void configure(double fs_out, double r_out_in, double chamber_pct_in, const OtlLoad& load) {
        if (!(std::isfinite(r_out_in) && r_out_in >= 0.0 && r_out_in <= 120.0 &&
              std::isfinite(chamber_pct_in) && chamber_pct_in >= 0.0 && chamber_pct_in <= 100.0)) {
            throw std::invalid_argument("Invalid OTL/HD820 parameters (r_out in 0..120, chamber_pct in 0..100)");
        }
        enabled = false;
        peak_db = 0.0;
        N_poly = {1.0L};
        D_poly = {1.0L};
        total_gain = 1.0L;
        sec[0].clear();
        sec[1].clear();
        recoveries[0] = recoveries[1] = 0;
        stage_count = 0;
        decay = 0;
        damp_on = r_out_in > 1e-9;
        damp_mem[0] = damp_mem[1] = {};

        if (!damp_on) h2.configure(fs_out, 0, OtlH2::reference);
        if (!damp_on && chamber_pct_in <= 1e-9) return;
        const LD r_out = (r_out_in <= 1e-9) ? 0.0L : static_cast<LD>(r_out_in);
        const LD ch_pct = (chamber_pct_in <= 1e-9) ? 0.0L : static_cast<LD>(chamber_pct_in);

        const LD F = static_cast<LD>(fs_out);
        const LD t1k = std::tan(1000.0L * PI_LD / F);
        std::vector<BQLd> built;

        if (damp_on) {
            if (load.name == "custom" && load.bass.r > 0) {
                // For widely separated real poles, the slow time constant approaches
                // (peak + r) / ((R + r) Q 2 pi f). Keep 18 time constants (156 dB).
                const LD ratio = 1.0L + load.bass.r / (load.ohms + r_out);
                decay = static_cast<int64_t>(std::ceil(18.0L * F * ratio / (2 * PI_LD * load.bass.q * load.bass.fc)));
            }
            const auto [z_num, z_den] = load.impedance();
            const double z = load.name == "hd820" ? OtlH2::reference
                : static_cast<double>(poly_mag_u_ld(z_num, 1) / poly_mag_u_ld(z_den, 1));
            h2.configure(fs_out, r_out_in, z);
            const auto part = load_parts(load, z_num, poly_add_ld(z_num, poly_mul_ld({r_out}, z_den)), r_out, F);
            stage_count = part.size(); // zero for a resistive load, which still drives the output stage
            LD mag1k = 1.0L;
            for (const auto& [n, d] : part) {
                mag1k *= poly_mag_u_ld(n, t1k) / poly_mag_u_ld(d, t1k);
                N_poly = poly_mul_ld(N_poly, n);
                D_poly = poly_mul_ld(D_poly, d);
            }
            const LD G = 1.0L / mag1k;
            for (size_t i = 0; i < stage_count; ++i) {
                const auto& [n, d] = part[i];
                const BQLd q = n.size() == 3 ? make_bq2_from_u(n[0], n[1], n[2], d[0], d[1], d[2], i + 1 == stage_count ? G : 1.0L)
                                             : make_bq1_from_u(n[0], n[1], d[0], d[1], G);
                damp[i] = {static_cast<double>(q.b0), static_cast<double>(q.b1), static_cast<double>(q.b2),
                           static_cast<double>(q.a1), static_cast<double>(q.a2)};
            }
            total_gain *= G;
        }

        if (chamber_pct_in > 1e-9) {
            LD eq_mag_1k = 1.0L;
            std::vector<BQLd> eq_secs;
            for (const auto& band : CHAMBER_BANDS) {
                if (band.fc >= 0.48L * F) continue;
                const LD A = std::pow(10.0L, band.gain_db * ch_pct / 4000.0L);
                const LD ti = std::tan(PI_LD * band.fc / F);
                const LD ti2 = ti * ti;
                const std::vector<LD> Nb{ti2, (A * ti) / band.q, 1.0L};
                const std::vector<LD> Db{ti2, ti / (A * band.q), 1.0L};
                eq_mag_1k *= poly_mag_u_ld(Nb, t1k) / poly_mag_u_ld(Db, t1k);
                eq_secs.push_back(make_bq2_from_u(Nb[0], Nb[1], Nb[2], Db[0], Db[1], Db[2], 1.0L));
                N_poly = poly_mul_ld(N_poly, Nb);
                D_poly = poly_mul_ld(D_poly, Db);
            }
            if (!eq_secs.empty()) {
                const LD G_eq = 1.0L / eq_mag_1k;
                eq_secs[0].b0 *= G_eq;
                eq_secs[0].b1 *= G_eq;
                eq_secs[0].b2 *= G_eq;
                total_gain *= G_eq;
                for (const auto& s : eq_secs) built.push_back(s);
            }
        }

        if (built.empty() && !damp_on) return;
        // At high rates the seven chamber factors can put even a healthy denominator below
        // the loudness evaluator's 1e-30 floor. Use unit DC denominator for the new networks.
        if (damp_on && load.name != "hd820" && !built.empty()) {
            const LD dc = D_poly.front();
            for (auto& a : N_poly) a /= dc;
            for (auto& a : D_poly) a /= dc;
        }
        peak_db = rational_u_peak_db_ld(N_poly, D_poly, total_gain);
        for (int ch = 0; ch < 2; ++ch) {
            sec[ch].reserve(built.size() + 2); // the states of the two channels must not share a cache line
            sec[ch] = built;
        }
        enabled = true;
    }

    void process_channel(double* x, size_t n, int ch) noexcept {
        if (damp_on) {
            // Fixed-size inner loops keep the filter state in registers.
            switch (stage_count) {
                case 4: run_damping<4>(x, n, ch); break;
                case 2: run_damping<2>(x, n, ch); break;
                case 3: run_damping<3>(x, n, ch); break;
                case 5: run_damping<5>(x, n, ch); break;
                case 7: run_damping<7>(x, n, ch); break;
                default: run_damping<0>(x, n, ch); break; // resistive
            }
            // Damping has already checked the input. Keep the chamber in extended precision and flush tiny
            // states once per block. The 0 ohm path below retains its original per-sample rounding and checks.
            if (sec[ch].empty()) return;
            run_chamber(x, n, ch, [](BQLd& bq, LD v) noexcept { return bq.tick(v); });
            for (size_t i = 0; i < n; ++i) {
                if (std::isfinite(x[i])) continue;
                for (auto& bq : sec[ch]) bq.reset();
                ++recoveries[ch];
                x[i] = 0.0;
            }
            for (auto& bq : sec[ch]) {
                if (std::abs(bq.u) < 1e-30L) bq.u = 0.0L;
                if (std::abs(bq.v) < 1e-30L) bq.v = 0.0L;
            }
            return;
        }
        run_chamber(x, n, ch, [&](BQLd& bq, LD v) noexcept { return tick_bq_safe_ld(bq, v, recoveries[ch]); });
    }

    // One section after the other over a tile, on a copy that stays in registers. Taking turns for every sample, they
    // would spend most of the time on loading and storing 80-bit numbers.
    template<class Tick>
    void run_chamber(double* x, size_t n, int ch, Tick tick) noexcept {
        constexpr size_t tile = 256;
        LD y[tile];
        for (size_t off = 0; off < n; off += tile) {
            const size_t m = std::min(tile, n - off);
            std::copy_n(x + off, m, y);
            for (auto& section : sec[ch]) {
                BQLd bq = section;
                for (size_t i = 0; i < m; ++i) y[i] = tick(bq, y[i]);
                section = bq;
            }
            for (size_t i = 0; i < m; ++i) x[off + i] = static_cast<double>(y[i]);
        }
    }

    template<size_t count>
    void run_damping(double* x, size_t n, int ch) noexcept {
        std::array<Stage, count> s;
        std::copy_n(damp.begin(), count, s.begin());
        Memory<count> m;
        auto& state = damp_mem[ch];
        std::copy_n(state.u.begin(), count, m.u.begin());
        std::copy_n(state.v.begin(), count, m.v.begin());
        for (size_t i = 0; i < n; ++i) {
            double v = x[i];
            if (!std::isfinite(v)) { m = {}; v = 0.0; ++recoveries[ch]; }
            for (size_t k = 0; k < count; ++k) {
                const double y = std::fma(s[k].b0, v, m.u[k]);
                m.u[k] = std::fma(s[k].b1, v, std::fma(-s[k].a1, y, m.v[k]));
                m.v[k] = std::fma(s[k].b2, v, -s[k].a2 * y);
                v = y;
            }
            x[i] = v;
        }
        for (size_t k = 0; k < count; ++k) { // a long silence must not end in denormal numbers
            if (std::abs(m.u[k]) < 1e-30) m.u[k] = 0.0;
            if (std::abs(m.v[k]) < 1e-30) m.v[k] = 0.0;
        }
        std::copy_n(m.u.begin(), count, state.u.begin());
        std::copy_n(m.v.begin(), count, state.v.begin());
    }

    inline uint64_t total_recoveries() const noexcept { return recoveries[0] + recoveries[1]; }
};

} // namespace brand_dsp
