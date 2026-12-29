#pragma once

#include "analog_math.hpp"

namespace brand_dsp {

// ============================================================
// Model 3: Pultec EQP-1A passive network and make-up amplifier; 0 dBFS = +18 dBu (EBU R68)
// Circuit: factory manual and drawing. Component values: fitted, from the nominal ones, to the Audio Precision plots of a
// Pulse Techniques EQP-1A (Sound On Sound, December 2018), figures 4 to 7. Second harmonic: figure 8.
//
//   source - Z1 - B - Z3 - OUT - Z6 - ground      Z1 treble boost, Z2 treble cut, Z3 bass cut, Z4 10k resistor,
//                 B - Z2 - C, OUT - Z4 - C          Z5 bass boost, Z6 input of the amplifier
//                          C - Z5 - ground
// ============================================================
struct PultecEQP1A {
    bool enabled = false;
    double peak_db = 0.0;
    int network_ratio = 1; // rate of the network and the amplifier relative to that of the samples
    int dry_delay = 0;
    // Response of the network over u = tan(pi f / F), F being its own rate. Every coefficient is a sum of positive terms.
    std::vector<LD> N_poly{1.0L};
    std::vector<LD> D_poly{1.0L};

    void configure(double fs_out, int lf_freq, double lf_boost, double lf_atten,
                   int hf_freq, double hf_boost, double hf_bw, int hf_atten_freq, double hf_atten) {
        static constexpr std::array<int, 4> LF{20, 30, 60, 100};
        static constexpr std::array<int, 7> HF{3000, 4000, 5000, 8000, 10000, 12000, 16000};
        static constexpr std::array<int, 3> CUT{5000, 10000, 20000};
        const auto position = [](const auto& steps, int hz, const char* error) {
            const auto it = std::find(steps.begin(), steps.end(), hz);
            if (it == steps.end()) throw std::invalid_argument(error);
            return static_cast<size_t>(it - steps.begin());
        };
        const size_t lf = position(LF, lf_freq, "Invalid Pultec lf_freq (must be 20, 30, 60, or 100)");
        const size_t hf = position(HF, hf_freq, "Invalid Pultec hf_freq (must be 3000..16000)");
        const size_t cut = position(CUT, hf_atten_freq, "Invalid Pultec hf_atten_freq (must be 5000, 10000, or 20000)");
        for (double knob : {lf_boost, lf_atten, hf_boost, hf_bw, hf_atten}) {
            if (!(std::isfinite(knob) && knob >= 0.0 && knob <= 10.0)) {
                throw std::invalid_argument("Invalid Pultec knob value (must be 0..10)");
            }
        }
        enabled = false;
        network_ratio = 1;
        dry_delay = 0;
        peak_db = 0.0;
        N_poly = D_poly = {1.0L};

        // The panel and the server treat knobs up to this position as zero as well.
        const auto turned = [](double knob) { return (knob <= 5e-6) ? 0.0L : static_cast<LD>(knob) / 10.0L; };
        const LD b = turned(lf_boost), a = turned(lf_atten), h = turned(hf_boost), c = turned(hf_atten);
        if (b == 0.0L && a == 0.0L && h == 0.0L && c == 0.0L) return;
        if (lf_freq >= 0.49 * fs_out || (h > 0.0L && hf_freq >= 0.49 * fs_out) || (c > 0.0L && hf_atten_freq >= 0.49 * fs_out)) {
            throw std::invalid_argument("Pultec active frequency exceeds Nyquist for output rate");
        }

        // The bilinear transform squeezes the network towards the Nyquist frequency, so it runs at the rate of the amplifier.
        fs = fs_out;
        network_ratio = ResidualOS::factor(fs_out);
        const LD F = static_cast<LD>(fs_out) * network_ratio;
        const auto warp = [F](LD hz) { return 2.0L * PI_LD * hz / std::tan(PI_LD * hz / F); };
        // Audio taper of the two bass controls, from the plots at 2.5 of 10; in between it is interpolated.
        const auto audio = [](LD x) { return (std::pow(10.62L, x) - 1.0L) / 9.62L; };

        static constexpr std::array<LD, 4> CB{2.0706e-6L, 1.0262e-6L, 522.93e-9L, 307.01e-9L};
        static constexpr std::array<LD, 4> CA{85.958e-9L, 41.364e-9L, 20.638e-9L, 11.775e-9L};
        static constexpr std::array<LD, 7> LH{158.48e-3L, 90.065e-3L, 107.24e-3L, 56.241e-3L, 36.866e-3L, 37.465e-3L, 59.804e-3L};
        static constexpr std::array<LD, 7> CH{17.713e-9L, 17.480e-9L, 9.4956e-9L, 7.0339e-9L, 6.9642e-9L, 4.7123e-9L, 1.6419e-9L};
        static constexpr std::array<LD, 7> RCOIL{130.0L, 105.2L, 119.0L, 103.9L, 91.3L, 106.2L, 195.7L};
        static constexpr std::array<LD, 3> CC{237.03e-9L, 135.55e-9L, 66.730e-9L};
        static constexpr std::array<LD, 3> CC_EXACT{8000.0L, 11500.0L, 14500.0L}; // where the least error remains around it
        // The boost circuit keeps its resonance and the slope of its reactance there, hence its width.
        const LD angle = 0.5L / (F * std::sqrt(LH[hf] * CH[hf]));
        const LD coil = 2.0L * F * LH[hf] * std::cos(angle) * std::cos(angle);
        const LD k_low = warp(LF[lf]), k_cut = warp(CC_EXACT[cut]);
        const Network net{
            .source = 130.4L + 10167.0L * (1.0L - h), .boost = 10167.0L * h,
            .tank_r = RCOIL[hf] + 2615.0L * static_cast<LD>(hf_bw) / 10.0L, .tank_l = coil, .tank_c = 1.0L / (coil * std::tan(angle) * std::tan(angle)),
            .cut_top = 1025.1L * (1.0L - c), .cut = 1025.1L * c, .cut_r = 84.0L, .cut_c = k_cut * CC[cut],
            .low_cut = 93799.0L * audio(a) + 965.5L, .low_cut_c = k_low * CA[lf],
            .link = 8753.6L, .low_boost = 9605.9L * audio(b), .low_boost_c = k_low * CB[lf],
            .load_r = 7068.5L, .load_c = warp(10000.0L) * 1.5682e-9L,
            // Level with every control at zero, and the 0.75 dB by which the measured unit is lower at full treble boost.
            .gain = std::pow(10.0L, (22.355L - 0.75L * h) / 20.0L)};
        net.polynomials(N_poly, D_poly);
        net.steps(step);
        peak_db = rational_u_peak_db_ld(N_poly, D_poly);
        enabled = true;
    }

    void set_drive_ref(double norm_gain) noexcept {
        if (!enabled) return;
        norm_g = std::max(1e-6, norm_gain);
        for (int ch = 0; ch < 2; ++ch) {
            Channel& c = chan[ch];
            c.os.configure(fs);
            c.iron.configure(fs * network_ratio, 22.0, IRON);
            c.q = {};
            c.offset = 0.0;
            c.recoveries = 0;
        }
        dry_delay = chan[0].os.d;
        offset_step = -std::expm1(-2.0 * PI * 5.0 / (fs * network_ratio));
    }

    // Peak of this network, which runs at a higher rate, in a row with N / D at the rate of the samples. The polynomials
    // cannot be multiplied then, so this goes through all frequencies: 0.01 dB more is enough for what lies in between and
    // for the ripple of the half-band filters.
    static constexpr double GRID_MARGIN_DB = 0.01;
    double peak_db_with(const std::vector<LD>& N, const std::vector<LD>& D, LD gain) const {
        const auto doubles = [](const std::vector<LD>& p) { return std::vector<double>(p.begin(), p.end()); };
        const auto n = doubles(N), d = doubles(D), own_n = doubles(N_poly), own_d = doubles(D_poly);
        double peak = 0.0;
        for (double u = 1e-5; u < 1e3; u *= 1.002) {
            const double x = u * u, own_x = rate_u_squared(u, network_ratio);
            peak = std::max(peak, poly_power_u(n, x) * poly_power_u(own_n, own_x) / (poly_power_u(d, x) * poly_power_u(own_d, own_x)));
        }
        return std::max(0.0, 10.0 * std::log10(peak * static_cast<double>(gain * gain))) + GRID_MARGIN_DB;
    }

    void process_channel(double* x, size_t count, int ch) noexcept {
        Channel& c = chan[ch];
        const auto tick = [&](double in) {
            const double v = network(in, c.q);
            const double added = amplifier_adds(v, c.iron);
            c.offset += offset_step * (added - c.offset);
            if (std::abs(c.offset) < 1e-30) c.offset = 0.0;
            return v + (added - c.offset);
        };
        // Only the two FIRs can run across samples. Feed the network in
        // chronological order and restart just after any non-finite output.
        double buf[ResidualOS::tile];
        for (size_t off = 0; off < count;) {
            const size_t n = std::min(ResidualOS::tile, count - off);
            for (size_t i = 0; i < n; ++i) buf[i] = x[off + i] / norm_g;
            c.os.process(buf, n, tick);
            for (size_t i = 0; i < n; ++i) {
                const double out = norm_g * buf[i];
                if (std::isfinite(out)) {
                    x[off++] = out;
                } else {
                    x[off++] = 0.0;
                    c.os.reset_state();
                    c.iron.reset_state();
                    c.q = {};
                    c.offset = 0.0;
                    ++c.recoveries;
                    break;
                }
            }
        }
    }

    inline uint64_t tube_recoveries() const noexcept { return chan[0].iron.rec + chan[1].iron.rec; }
    inline uint64_t total_recoveries() const noexcept { return chan[0].recoveries + chan[1].recoveries + tube_recoveries(); }

private:
    static constexpr size_t STATES = 6;
    using Row = std::array<LD, STATES + 1>; // weights of the states and of the input
    using Steps = std::array<std::array<double, 8>, STATES + 1>; // per state and input: change of each state, then the output

    // Resistances in ohms; reactances as the factors of u, so `_l` in ohms and `_c` in siemens.
    struct Network {
        LD source, boost, tank_r, tank_l, tank_c;
        LD cut_top, cut, cut_r, cut_c;
        LD low_cut, low_cut_c, link, low_boost, low_boost_c, load_r, load_c, gain;

        // Sum over the spanning trees of the network (Kirchhoff, Maxwell).
        void polynomials(std::vector<LD>& N, std::vector<LD>& D) const {
            struct Ratio { std::vector<LD> n, d; };
            const auto shunted = [](LD r, const Ratio& z) -> Ratio {
                return {poly_mul_ld({r}, z.n), poly_add_ld(z.n, poly_mul_ld({r}, z.d))};
            };
            const auto in_series = [](LD r, const Ratio& z) -> Ratio { return {poly_add_ld(z.n, poly_mul_ld({r}, z.d)), z.d}; };
            const std::array<Ratio, 6> z{
                in_series(source, shunted(boost, {{1.0L, tank_r * tank_c, tank_l * tank_c}, {0.0L, tank_c}})),
                in_series(cut_top, shunted(cut, {{1.0L, cut_r * cut_c}, {0.0L, cut_c}})),
                shunted(low_cut, {{1.0L}, {0.0L, low_cut_c}}),
                Ratio{{link}, {1.0L}},
                shunted(low_boost, {{1.0L}, {0.0L, low_boost_c}}),
                Ratio{{1.0L, load_r * load_c}, {0.0L, load_c}}};
            N = D = {0.0L};
            for (unsigned tree = 0; tree < 64; ++tree) {
                if (std::popcount(tree) != 3 || tree == 0b010011 || tree == 0b100101 || tree == 0b001110 || tree == 0b111000) continue;
                std::vector<LD> term{1.0L};
                for (size_t i = 0; i < 6; ++i) term = poly_mul_ld(term, ((tree >> i) & 1U) ? z[i].d : z[i].n);
                D = poly_add_ld(D, term);
                if (tree == 0b000111 || tree == 0b001101 || tree == 0b010101 || tree == 0b001011) N = poly_add_ld(N, term);
            }
            N = poly_mul_ld(N, {gain});
        }

        // Trapezoidal rule: a capacitor is a resistor in series with its state, v = i / g + q and then q += 2 i / g;
        // the coil has v = z i - q and then q += 2 v. The states are L, C of the boost, C of both cuts, C of the bass boost, load.
        void steps(Steps& out) const {
            struct Port { LD z; Row e; };
            const auto mix = [](const Row& x, LD g, const Row& y) { Row r; for (size_t i = 0; i < r.size(); ++i) r[i] = x[i] + g * y[i]; return r; };
            const auto unit = [](size_t i, LD v = 1.0L) { Row r{}; r[i] = v; return r; };
            const auto shunted = [&](LD r, const Port& p) -> Port { const LD k = r / (r + p.z); return {k * p.z, mix({}, k, p.e)}; };
            const Port tank{tank_l + tank_r + 1.0L / tank_c, mix(unit(1), -1.0L, unit(0))}, cut_branch{cut_r + 1.0L / cut_c, unit(2)};
            const Port low_cut_branch{1.0L / low_cut_c, unit(3)}, low_boost_branch{1.0L / low_boost_c, unit(4)}, z6{load_r + 1.0L / load_c, unit(5)};
            const Port z1 = shunted(boost, tank), z2 = shunted(cut, cut_branch), z3 = shunted(low_cut, low_cut_branch);
            const Port z5 = shunted(low_boost, low_boost_branch);
            const LD g1 = 1.0L / (source + z1.z), g2 = 1.0L / (cut_top + z2.z), g3 = 1.0L / z3.z, g4 = 1.0L / link, g6 = 1.0L / z6.z;

            // Currents into B, OUT and C, with the voltages at B and OUT and the current of Z5 unknown.
            LD m[3][3]{{g1 + g2 + g3, -g3, -g2 * z5.z}, {-g3, g3 + g4 + g6, -g4 * z5.z}, {-g2, -g4, 1.0L + (g2 + g4) * z5.z}};
            const Row from_source = mix(unit(STATES), -1.0L, z1.e);
            Row x[3]{mix(mix(mix({}, g1, from_source), g2, mix(z2.e, 1.0L, z5.e)), g3, z3.e),
                     mix(mix(mix({}, -g3, z3.e), g4, z5.e), g6, z6.e),
                     mix(mix({}, -g2, z2.e), -(g2 + g4), z5.e)};
            for (size_t i = 0; i < 3; ++i) { // diagonally dominant enough for elimination without a pivot search
                for (size_t j = 0; j < 3; ++j) {
                    if (j == i) continue;
                    const LD f = m[j][i] / m[i][i];
                    for (size_t k = i; k < 3; ++k) m[j][k] -= f * m[i][k];
                    x[j] = mix(x[j], -f, x[i]);
                }
            }
            for (size_t i = 0; i < 3; ++i) x[i] = mix({}, 1.0L / m[i][i], x[i]);

            const Row &at_b = x[0], &at_out = x[1];
            const Row at_c = mix(z5.e, z5.z, x[2]);
            const auto across = [&](const Row& from, const Row& to) { return mix(from, -1.0L, to); };
            const auto current = [&](const Row& v, const Port& p) { return mix(mix({}, 1.0L / p.z, v), -1.0L / p.z, p.e); };
            const Row i1 = mix({}, g1, across(from_source, at_b)), i2 = mix({}, g2, across(across(at_b, at_c), z2.e));
            const Row i_tank = current(mix(z1.e, z1.z, i1), tank), i_cut = current(mix(z2.e, z2.z, i2), cut_branch);
            const std::array<Row, STATES + 1> rows{
                mix(unit(0, -2.0L), 2.0L * tank_l, i_tank), mix({}, 2.0L / tank_c, i_tank), mix({}, 2.0L / cut_c, i_cut),
                mix({}, 2.0L / low_cut_c, current(across(at_b, at_out), low_cut_branch)),
                mix({}, 2.0L / low_boost_c, current(at_c, low_boost_branch)),
                mix({}, 2.0L / load_c, current(at_out, z6)), mix({}, gain, at_out)};
            out = {};
            for (size_t i = 0; i < rows.size(); ++i) {
                for (size_t j = 0; j < rows[i].size(); ++j) out[j][i] = static_cast<double>(rows[i][j]);
            }
        }
    };

    struct Channel {
        ResidualOS os;
        IronCore iron;
        alignas(64) std::array<double, 8> q{};
        double offset = 0.0; // of what the amplifier adds
        uint64_t recoveries = 0;
    };

    inline double network(double x, std::array<double, 8>& q) const noexcept {
        static_assert(STATES == 6);
        alignas(64) std::array<double, 8> sum;
        const auto [q0, q1, q2, q3, q4, q5, unused0, unused1] = q;
        #pragma omp simd
        for (size_t i = 0; i < 8; ++i) {
            sum[i] = ((step[0][i] * q0 + step[1][i] * q1) + (step[2][i] * q2 + step[3][i] * q3)) +
                     ((step[4][i] * q4 + step[5][i] * q5) + step[6][i] * x);
        }
        const double out = sum[STATES];
        sum[STATES] = 0.0;
        #pragma omp simd
        for (size_t i = 0; i < 8; ++i) {
            const double v = q[i] + sum[i];
            q[i] = (std::abs(v) < 1e-30) ? 0.0 : v;
        }
        return out;
    }

    // What the tubes and the output transformer add: 0.049 % second harmonic at full scale. The transformer keeps the
    // proportion to the tubes that it had, as there are no measurements of it.
    static constexpr double SECOND = 9.7e-4, THIRD = 6.9e-5, IRON = 0.0485;
    static inline double amplifier_adds(double v, IronCore& iron) noexcept {
        const double u = soft_guard_c2(v);
        const double nl = u * u * (SECOND - THIRD * u);
        return nl + iron.tick(u + nl);
    }

    double fs = 48000.0;
    double norm_g = 1.0, offset_step = 0.0;
    alignas(64) Steps step{};
    PerChannel<Channel> chan;
};


} // namespace brand_dsp
