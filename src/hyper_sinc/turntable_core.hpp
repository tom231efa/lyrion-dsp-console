#pragma once

#include "analog_math.hpp"

namespace brand_dsp {

struct SectionD {
    double b0 = 1.0, b1 = 0.0, b2 = 0.0, a1 = 0.0, a2 = 0.0, u = 0.0, v = 0.0;
    SectionD() = default;
    explicit SectionD(const BQLd& q) noexcept
        : b0(static_cast<double>(q.b0)), b1(static_cast<double>(q.b1)), b2(static_cast<double>(q.b2)),
          a1(static_cast<double>(q.a1)), a2(static_cast<double>(q.a2)) {}
    inline double tick(double x) noexcept {
        const double y = b0 * x + u;
        u = (b1 * x - a1 * y) + v;
        v = b2 * x - a2 * y;
        return y;
    }
    inline void reset() noexcept { u = 0.0; v = 0.0; }
    std::complex<double> gain(std::complex<double> z) const noexcept {
        return (b0 + (b1 + b2 * z) * z) / (1.0 + (a1 + a2 * z) * z);
    }
};

// Sections in series over a block. Several in one loop overlap where one alone would wait for its own result.
template<size_t K>
inline void run_sections(SectionD* f, double* y, size_t n) noexcept {
    std::array<SectionD, K> g;
    std::copy_n(f, K, g.begin());
    for (size_t i = 0; i < n; ++i) {
        double v = y[i];
        for (auto& s : g) v = s.tick(v);
        y[i] = v;
    }
    std::copy_n(g.begin(), K, f);
}
// All in one loop, or eight at a time if there are more.
template<size_t K = 8>
inline void run_sections(std::span<SectionD> f, double* y, size_t n) noexcept {
    for (; f.size() >= K; f = f.subspan(K)) run_sections<K>(f.data(), y, n);
    if constexpr (K > 1) run_sections<K - 1>(f, y, n);
}

// ============================================================
// Record player: cartridge response, tracing and generator distortion, channel separation. Each model stands for one
// measured specimen:
//   - lp12_mc     : Linn LP12 / Ekos SE / Kandid (Hi-Fi News lab report, Sept 2013)
//   - sl1200_mm   : Technics SL-1200G + Shure V15 Type V into 47 kOhm / 262 pF (B. Pisha, Audio, Nov 1982)
//   - garrard_spu : Garrard 301 + SPU 124, 8/18 um elliptical (HFN lab report of the SPU of the TD 124 DD, Aug 2021)
//   - emt_927     : EMT 927 + TSD 15 SPH (EMT data sheet; generator and separation: JSD 6, HFN, Aug 2019)
// ============================================================
struct TurntableStage {
    // Peak groove velocity of a 1 kHz tone at 0 dBFS: the most that Shure found there on commercial records ("What
    // signals are on records?"). The reference tone of a record then sits at -15.6 dBFS; needle drops leave 17 to 18 dB
    // above it for the loudest records (pspatialaudio.com, "Phono preamplifiers").
    static constexpr double FULL_SCALE_MPS = 0.30;
    static constexpr double REFERENCE_MPS = 0.05;

    struct Bell { LD hz, q, db; }; // a first-order shelf above `hz` when q is 0
    struct Tonearm {
        double length_mm, overhang_mm, offset_deg;
        // Angle from the cartridge axis to the tangent, positive when outward motion reads ahead.
        double error(double r) const noexcept {
            const double h = overhang_mm;
            return std::asin((r * r + h * (2.0 * length_mm - h)) / (2.0 * r * length_mm))
                 - offset_deg * std::numbers::pi / 180.0;
        }
    };
    struct ModelDef {
        const char* id;
        Tonearm geometry;
        LD arm;         // resonance of tonearm and cartridge [Hz]
        LD Q;
        std::array<std::array<Bell, 6>, 2> voice; // left and right, relative to 1 kHz
        LD balance_db;  // right over left at 1 kHz
        LD voice_mm;    // groove radius of that measurement, 0 if it leaves out the scanning loss
        LD tip_um;      // radius of the stylus along the groove
        LD wt;          // tracking force [g]
        LD trace_um;    // radius that still acts while the vinyl yields
        std::array<double, 2> own; // second harmonic of the generator from a channel's own motion, per 5 cm/s
        double vertical;           // the same from vertical motion
        double vta_deg;            // signed error on a commercial pressing, in the polarity of this model
        LD tip_hz, tip_q;          // resonance of the tip on the vinyl, beyond which harmonics fade; 0 where no sweep shows it
        double cube, cube_limit;   // third-order term per (5 cm/s)^2, and the level at which it stops growing
        LD fB;          // corner of the flux in the step-up transformer [Hz], 0 without one
        LD kappa;       // its saturation
        LD side_db;     // L-R over L+R at 1 kHz
        std::array<Bell, 3> side;
    };

    using Voice = std::array<Bell, 6>;
    static constexpr Voice KANDID_LEFT = {{{446.8L, 0.841L, 0.125L}, {3647.1L, 1.702L, 0.380L}, {9277.5L, 0.775L, 2.985L},
        {11758.2L, 0.414L, -2.307L}, {14949.2L, 2.054L, 1.997L}}};
    static constexpr Voice KANDID_RIGHT = {{{896.8L, 0.300L, 0.152L}, {1256.7L, 1.155L, -0.205L}, {2270.8L, 1.224L, -0.641L},
        {11338.8L, 0.300L, 1.675L}, {14690.4L, 1.853L, 2.156L}, {20931.7L, 4.000L, 1.476L}}};
    static constexpr Voice V15 = {{{60.4L, 1.593L, 0.675L}, {71.6L, 0.420L, -0.361L}, {3327.4L, 2.236L, 0.352L},
        {4948.0L, 2.342L, -0.514L}}};
    static constexpr Voice SPU = {{{25.0L, 1.095L, 0.528L}, {103.1L, 1.646L, 0.261L}, {3796.6L, 2.697L, 0.433L},
        {9106.7L, 0.964L, 3.562L}, {10294.4L, 0.535L, -4.624L}, {18316.9L, 2.507L, -7.586L}}};
    static constexpr Voice TSD15 = {{{88.0L, 0.923L, 0.32L}, {2600.0L, 0.888L, 0.61L}, {16700.0L, 0.0L, -1.05L}}};
    // Inferred common cutting angle for ordinary records (Teldec, Audio Apr 1987, VTA converter).
    // Cartridge VTA: HFN Kandid 24°, Pisha V15 V 24.5°, SPU 124 spec 20°, TSD 15 SPH VTA23.
    // Signs inferred from generator polarity and single-wall distortion, not measured phase.
    static constexpr double CUT_DEG = 20.0;
    static constexpr std::array<ModelDef, 4> MODELS = {{
        // Ekos SE, Linn's common alignment (angle from the Krane specification).
        // Inferred split of the vertical H2 between flux and angle. HFN Fig. 2 includes the
        // test pressing (inferred 8.1°) and playback EQ. The 1 kHz figure in the text is unequalised.
        { "lp12_mc", {229, 18, 24}, 10.0L, 0.742L, {KANDID_LEFT, KANDID_RIGHT}, 0.46L, 127.0L, 3.0L, 1.75L, 4.2L,
          {-0.0040, -0.0095}, -0.002, -(24.0 - CUT_DEG), 28000.0L, 1.2L, 0.0, 1.0, 0.0L, 0.0L,
          -0.3311L, {{{7247.1L, 1.255L, -0.435L}, {22000.0L, 1.047L, -4.700L}, {19350.2L, 2.073L, 4.558L}}} },
        // SL-1200G owner's manual, Tone arm section.
        { "sl1200_mm", {230, 15, 22}, 9.6L, 0.74L, {V15, V15}, 0.54L, 127.0L, 5.0L, 1.0L, 4.0L,
          {0.002, 0.014}, 0.0025, 24.5 - CUT_DEG, 0.0L, 0.0L, -0.024, 1.5, 0.0L, 0.0L,
          -0.6437L, {{{9555.0L, 4.0L, -0.273L}, {17972.8L, 4.0L, -1.132L}}} },
        // Ortofon RS-309D, Johannsen's RS/AS-309 SPU G column. SPU 124, 3 g (Stereophile, TD 124 DD specs).
        // Effective radius inferred from 8 um along the groove with the same compliance factor as 11.9/18.
        { "garrard_spu", {329, 15, 19}, 8.5L, 1.18L, {SPU, SPU}, 0.0L, 127.0L, 8.0L, 3.0L, 5.3L,
          {0.0, 0.0}, 0.0, 20.0 - CUT_DEG, 0.0L, 0.0L, 0.0, 1.0, 26.0L, 0.110L,
          -0.9137L, {{{4387.1L, 2.573L, -0.429L}, {8838.7L, 0.849L, -2.378L}}} },
        // EMT 997 short shell, offset inferred from the 57.5 and 107 mm nulls (Stereophile, Listening #67).
        { "emt_927", {307, 10, 15.5}, 9.1L, 0.86L, {TSD15, TSD15}, 0.0L, 0.0L, 15.0L, 2.5L, 9.9L,
          {-0.006, -0.006}, 0.0, -(23.0 - CUT_DEG), 0.0L, 0.0L, 0.0, 1.0, 19.0L, 0.065L,
          -0.5988L, {{{19923.0L, 0.549L, -0.784L}}} }
    }};

    static int parse_model_id(const std::string& s) noexcept {
        for (int i = 0; i < static_cast<int>(MODELS.size()); ++i) {
            if (s == MODELS[static_cast<size_t>(i)].id) return i;
        }
        return -1;
    }

    using HBVar = std::variant<HalfBand2x<80>, HalfBand2x<24>>;

    // Doubles or halves the rate of a block, `n` frames at the lower rate.
    static void upsample(HBVar& stage, const double* x, double* y, size_t n) noexcept {
        std::visit([&]<int N>(HalfBand2x<N>& hb) noexcept {
            constexpr size_t tile = HalfBand2x<N>::tile;
            double even[tile], odd[tile];
            for (size_t off = 0; off < n; off += tile) {
                const size_t m = std::min(tile, n - off);
                hb.up_tile(x + off, m, even, odd);
                for (size_t i = 0; i < m; ++i) {
                    y[2 * (off + i)] = even[i];
                    y[2 * (off + i) + 1] = odd[i];
                }
            }
        }, stage);
    }
    static void downsample(HBVar& stage, double* x, size_t n) noexcept {
        std::visit([&]<int N>(HalfBand2x<N>& hb) noexcept {
            constexpr size_t tile = HalfBand2x<N>::tile;
            double even[N + tile], odd[N + tile];
            for (size_t off = 0; off < n; off += tile) {
                const size_t m = std::min(tile, n - off);
                for (size_t i = 0; i < m; ++i) {
                    even[N + i] = x[2 * (off + i)];
                    odd[N + i] = x[2 * (off + i) + 1];
                }
                hb.down_tile(even + N, odd + N, m, x + off);
            }
        }, stage);
    }

    struct alignas(64) ChannelState {
        std::vector<SectionD> run{}, across{}; // W, separation
        std::array<SectionD, 2> cut{};  // from the signal to the groove, with its band limit
        std::array<SectionD, 3> play{}; // and back, with that of the tip
        SectionD sub{};
        std::vector<HBVar> hb{};
        std::vector<double> in{}, tmp{}; // the block at the high rate
        // The same behind the last `keep` samples of the previous one: signal of this wall, its velocity and displacement.
        std::vector<double> x{}, u{}, s{};
        size_t used = 0;
        double moved = 0.0, bent = 0.0; // displacement of the groove, and what the stylus adds to it, one sample ago
        double bb = 0.0, sb = 1.0;      // flux in the step-up transformer
        uint64_t recoveries = 0;
    };

    // Read-only during audio processing
    bool enabled = false;
    bool wet_on = false;
    bool ms_on = false;
    bool sub_on = false;
    int model_id = -1;
    std::string model_str = "off";
    double mix = 0.0;
    double groove = 0.0;
    double crosstalk = 0.0;
    int subsonic = 0;
    double radius_mm = 0.0;
    double velocity_mps = 0.0;
    double tracking_error_deg = 0.0;
    int os_factor = 1;
    int internal_rate = 0;
    int dry_delay = 0;  // latency in frames
    int down_delay = 0; // of the way back from the internal rate alone
    LD K_w = 1.0L;     // makes up for the response at 1 kHz
    LD K_m = 1.0L;     // makes up for the subsonic filter at 1 kHz
    std::array<double, 2> trim{1.0, 1.0}; // K_w of each channel, with the balance of the cartridge
    double peak_db = 0.0;
    std::string peak_method = "identity";
    double max_pole_radius = 0.0;

    // Responses at internal_rate: each channel, and L-R over L+R; the subsonic filter runs at the output rate
    std::array<std::vector<BQLd>, 2> W{};
    std::vector<BQLd> side{};
    BQLd deemphasis{}, sub{};

    // Each wall, including its trim, at the internal rate. IEC runs at the output rate.
    std::array<std::vector<double>, 2> wall_n{{{1.0}, {1.0}}}, wall_d{{{1.0}, {1.0}}};
    double iec_u = 0.0;

    double norm_g = 1.0;
    double inv_norm_g = 1.0;
    double tip_radius_um = 0.0;

    ChannelState chan[2]{};

    static inline double soft_lim(double x, double r) noexcept {
        const double z = x / r;
        return x / std::sqrt(1.0 + z * z);
    }

    void set_drive_ref(double norm_gain) {
        if (!(std::isfinite(norm_gain) && norm_gain > 0.0)) {
            throw std::invalid_argument("Invalid TurntableStage drive reference gain");
        }
        norm_g = norm_gain;
        inv_norm_g = 1.0 / norm_gain;
    }

    static double radius_of(double groove_in) noexcept { return 146.0 - 86.0 * groove_in; }
    static double velocity_at(double radius) noexcept { return 2.0 * std::numbers::pi * (radius * 1e-3) * (5.0 / 9.0); }

    // Time constant of the loss where the contact patch covers short waves (Hertz contact, 1st order).
    static LD scan_tau(const ModelDef& p, LD radius) noexcept {
        const LD patch = 2.5e-6L * std::cbrt((p.tip_um / 18.0L) * (p.wt / 4.0L));
        return patch / (std::sqrt(5.0L) * static_cast<LD>(velocity_at(static_cast<double>(radius))));
    }

    void configure(double fs_out, const std::string& model_in,
                   double mix_in, double groove_in, double crosstalk_in,
                   int subsonic_in, bool worn = false, bool uneven = false) {
        const int fs_int = static_cast<int>(std::llround(fs_out));
        const int mid = parse_model_id(model_in);
        if (mid < 0) {
            throw std::invalid_argument("Invalid --turntable model (expected lp12_mc|sl1200_mm|garrard_spu|emt_927): " + model_in);
        }
        if (!(std::isfinite(fs_out) && fs_out >= 8000.0 && fs_out <= 768000.0 &&
              std::isfinite(mix_in) && mix_in >= 0.0 && mix_in <= 1.0 &&
              std::isfinite(groove_in) && groove_in >= 0.0 && groove_in <= 1.0 &&
              std::isfinite(crosstalk_in) && crosstalk_in >= 0.0 && crosstalk_in <= 1.0 &&
              (subsonic_in == 0 || subsonic_in == 1))) {
            throw std::invalid_argument("Invalid --turntable parameters (mix,groove,crosstalk in [0,1], subsonic in {0,1})");
        }

        *this = TurntableStage{};
        internal_rate = fs_int;
        if (mix_in <= 1e-9 && crosstalk_in <= 1e-9 && subsonic_in == 0 && !worn && !uneven) return;

        const ModelDef& p = MODELS[static_cast<size_t>(mid)];
        const LD F = static_cast<LD>(fs_out);
        const LD m_ld = static_cast<LD>(mix_in);

        enabled = true;
        ms_on = (crosstalk_in > 0.0);
        wet_on = mix_in > 0.0 || ms_on || worn; // noise is added at the internal rate
        sub_on = (subsonic_in == 1);
        model_id = mid;
        model_str = p.id;
        mix = mix_in;
        groove = groove_in;
        crosstalk = crosstalk_in;
        subsonic = subsonic_in;
        radius_mm = radius_of(groove_in);
        velocity_mps = velocity_at(radius_mm);
        const double angle = p.geometry.error(radius_mm);
        tracking_error_deg = angle * 180.0 / std::numbers::pi;

        const auto keep_stable = [&](const BQLd& bq) {
            const LD r = biquad_pole_radius_ld(bq);
            if (!(std::isfinite(r) && r < 1.0L - 1e-9L)) {
                throw std::invalid_argument("TurntableStage filter pole instability");
            }
            max_pole_radius = std::max(max_pole_radius, static_cast<double>(r));
            return bq;
        };
        const auto db2lin = [](LD db_v) noexcept { return std::pow(10.0L, db_v / 20.0L); };
        const auto section = [&](std::vector<LD> num, std::vector<LD> den) {
            num.resize(3, 0.0L);
            return keep_stable(den.size() == 3 ? make_bq2_from_u(num[0], num[1], num[2], den[0], den[1], den[2])
                                               : make_bq1_from_u(num[0], num[1], den[0], den[1]));
        };

        // Optional IEC 60098 7950 us (20 Hz) subsonic filter
        if (sub_on) {
            const LD ie = std::tan(1.0L / (2.0L * 0.00795L * F));
            sub = section({0.0L, 1.0L}, {ie, 1.0L});
            iec_u = static_cast<double>(ie);
            K_m = std::hypot(1.0L, ie / std::tan(PI_LD * 1000.0L / F));
        }

        if (!wet_on) {
            if (sub_on) for (auto& c : chan) c.sub = SectionD(sub);
            return;
        }

        std::vector<HBVar> stages;
        size_t both_ways = 0;
        while (internal_rate < 352800) { // loud treble in a tight groove would fold back below that
            if (os_factor == 1 && fs_int < 64000) stages.emplace_back(HalfBand2x<80>{});
            else stages.emplace_back(HalfBand2x<24>{});
            size_t half = 0;
            std::visit([&](auto& hb) noexcept {
                hb.init();
                half = static_cast<size_t>(hb.HALF);
            }, stages.back());
            both_ways = 2 * (both_ways + half); // up and down again, in samples at the high rate
            os_factor *= 2;
            internal_rate *= 2;
        }
        const LD H = static_cast<LD>(internal_rate);
        const auto tH = [&](LD f_hz) noexcept { return std::tan(PI_LD * f_hz / H); };

        // Numerator and denominator of a bell, the same in cut and boost, or of a shelf
        const auto parts = [&](const Bell& b, LD share) -> std::array<std::vector<LD>, 2> {
            const LD a = tH(b.hz);
            if (b.q <= 0.0L) return {{{a, db2lin(share * b.db)}, {a, 1.0L}}};
            const LD g = db2lin(0.5L * share * b.db);
            return {{{a * a, a * g / b.q, 1.0L}, {a * a, a / (g * b.q), 1.0L}}};
        };

        // Separation: what is missing from L-R also crosses over to the other channel. The bass of a record comes
        // together below 40 Hz, 12 dB of separation there (pspatialaudio.com), which is 19 dB at 100 Hz (V15 V: 21).
        std::vector<SectionD> across;
        if (ms_on) {
            const LD low = tH(20.6L);
            side.push_back(section({0.0L, db2lin(p.side_db)}, {low, 1.0L}));
            for (const Bell& b : p.side) {
                if (b.hz <= 0.0L) continue;
                const auto [num, den] = parts(b, 1.0L);
                side.push_back(section(num, den));
            }
            for (const auto& bq : side) across.emplace_back(bq);
        }

        // Everything scales with the share of the effect in decibels, so that nothing is ever mixed with a copy of itself.
        for (size_t ch = 0; ch < 2; ++ch) {
            std::vector<LD> N_W{1.0L}, D_W{1.0L};
            const auto add = [&](const std::vector<LD>& num, const std::vector<LD>& den) {
                N_W = poly_mul_ld(N_W, num);
                D_W = poly_mul_ld(D_W, den);
                W[ch].push_back(section(num, den));
            };
            if (mix_in > 0.0) {
                // In decibels a high-pass goes with the square of its corner, the scanning loss with that of its delay.
                const LD a = tH(p.arm * std::max(std::sqrt(m_ld), 0.01L));
                add({0.0L, 0.0L, 1.0L}, {a * a, a / p.Q, 1.0L});
                const LD k = 2.0L * PI_LD * 18000.0L / tH(18000.0L) * std::sqrt(m_ld);
                const LD before = p.voice_mm > 0.0L ? scan_tau(p, p.voice_mm) : 0.0L;
                add({1.0L, k * before}, {1.0L, k * scan_tau(p, static_cast<LD>(radius_mm))});
            }
            for (const Bell& b : p.voice[ch]) {
                if (b.hz <= 0.0L) continue;
                const auto [num, den] = parts(b, m_ld);
                add(num, den);
            }

            const LD at_1k = poly_mag_u_ld(N_W, tH(1000.0L)) / poly_mag_u_ld(D_W, tH(1000.0L));
            if (ch == 0) K_w = 1.0L / at_1k;
            const LD gain = db2lin((ch == 0 ? -0.5L : 0.5L) * m_ld * p.balance_db) / at_1k;
            trim[ch] = static_cast<double>(gain * K_m);

            for (auto& c : N_W) c *= gain;
            wall_n[ch].assign(N_W.begin(), N_W.end());
            wall_d[ch].assign(D_W.begin(), D_W.end());
        }

        // Recording characteristic, 1 at 1 kHz (IEC 60098: 3180, 318, 75 us), its inverse, and the limits of the groove
        const auto tcH = [&](LD tau_s) noexcept { return std::tan(1.0L / (2.0L * tau_s * H)); };
        const LD a1 = tcH(0.003180L), a2 = tcH(0.000075L), a3 = tcH(0.000318L), a4 = tH(23000.0L);
        const std::vector<LD> cut{a1 * a2, a1 + a2, 1.0L}, flat{a3 * a4, a3 + a4, 1.0L};
        const LD E_gain = poly_mag_u_ld(flat, tH(1000.0L)) / poly_mag_u_ld(cut, tH(1000.0L));
        const BQLd E_bq = keep_stable(make_bq2_from_u(cut[0], cut[1], 1.0L, flat[0], flat[1], 1.0L, E_gain));
        deemphasis = keep_stable(make_bq2_from_u(flat[0], flat[1], 1.0L, cut[0], cut[1], 1.0L, 1.0L / E_gain));
        // Playback knows nothing of the limits of cutting, so distortion passes the plain curve. Noise was fitted with the other.
        const LD D_gain = poly_mag_u_ld(cut, tH(1000.0L)) / std::hypot(a3, tH(1000.0L));
        const BQLd D_bq = keep_stable(make_bq2_from_u(a3, 1.0L, 0.0L, cut[0], cut[1], 1.0L, D_gain));
        // The groove ends near 28 kHz: so that its delay, with those of the cut and the tip, comes to a whole number of
        // samples, as distortion has to stay in step with the music.
        const auto low_pass = [&](LD a, LD Q) { return section({a * a}, {a * a, a / Q, 1.0L}); };
        const LD top = tH(p.tip_hz), behind = p.tip_hz > 0.0L ? 0.5L / (top * p.tip_q) : 0.0L; // [samples]
        const LD rest = 0.5L / a4 + behind, Q_lp = std::sqrt(0.5L);
        const size_t whole = static_cast<size_t>(std::lround(Q_lp / tH(28000.0L) + rest));
        const BQLd lp_bq = low_pass(Q_lp / (static_cast<LD>(whole) - rest), Q_lp);
        lag_after = static_cast<size_t>(std::lround(behind));
        lag = whole - lag_after;
        late = static_cast<double>(behind + 0.5L) - static_cast<double>(lag_after);
        const BQLd ac_bq = section({0.0L, 1.0L}, {tH(12.0L), 1.0L});

        const double to_ref = FULL_SCALE_MPS / REFERENCE_MPS;
        tip_radius_um = static_cast<double>(p.tip_um);
        slope = FULL_SCALE_MPS / velocity_mps;
        reach = mix * static_cast<double>(p.trace_um) * 1e-6 / velocity_mps * static_cast<double>(H);
        for (size_t ch = 0; ch < 2; ++ch) own_gain[ch] = 0.5 * mix * p.own[ch] * to_ref;
        vertical_gain = 0.25 * mix * p.vertical * to_ref;
        vta_gain = mix * std::tan(p.vta_deg * std::numbers::pi / 180.0) * slope * std::sqrt(0.5);
        lateral_gain = mix * std::tan(angle) * slope * std::sqrt(0.5);
        leak = std::exp(-2.0 * std::numbers::pi * 5.0 / static_cast<double>(H));
        cube = mix * p.cube * to_ref * to_ref;
        cube_bend = to_ref * to_ref / (p.cube_limit * p.cube_limit);
        sut_kappa = static_cast<double>(p.kappa);
        sut_alpha = (p.fB > 0.0L) ? static_cast<double>(-std::expm1(-2.0L * PI_LD * p.fB / H)) : 0.0;

        // The stylus touches the groove up to `reach` samples ahead of its tip or behind it.
        const size_t M = static_cast<size_t>(os_factor);
        // Allow even 0.5 mm lateral excursions. Bound reads for overloads and subsonic signals.
        travel = std::ceil(std::abs(lateral_gain) * std::sqrt(2.0) * 0.0005 * static_cast<double>(H) / FULL_SCALE_MPS);
        ahead = static_cast<size_t>(std::max(std::ceil(reach), travel)) + lag + lag_after + 3;
        ahead += (M - (both_ways + ahead) % M) % M;
        keep = 2 * ahead;
        dry_delay = static_cast<int>((both_ways + ahead) / M);
        down_delay = static_cast<int>(both_ways / (2 * M));

        for (size_t ch = 0; ch < 2; ++ch) {
            ChannelState& c = chan[ch];
            for (const auto& bq : W[ch]) c.run.emplace_back(bq);
            c.cut = {SectionD(E_bq), SectionD(lp_bq)};
            c.play = {SectionD(D_bq), SectionD(ac_bq), lag_after ? SectionD(low_pass(top, p.tip_q)) : SectionD()};
            c.sub = SectionD(sub);
            c.across = across;
            c.hb = stages;
            for (auto* v : {&c.x, &c.u, &c.s}) v->assign(keep, 0.0);
        }
    }

    // The two maxima (deck alone for telemetry, whole chain for headroom) are on the
    // same frequency grid. Either wall can be louder from one frequency to the next.
    template<class OtherPower>
    double joint_peak_db(OtherPower other_power, bool narrow_peaks) {
        const auto walls = [&](double x) {
            return std::max(poly_power_u(wall_n[0], x) / poly_power_u(wall_d[0], x),
                            poly_power_u(wall_n[1], x) / poly_power_u(wall_d[1], x));
        };
        const double k2 = static_cast<double>(K_m * K_m);
        double deck = 0.0, chain = 0.0;
        // The Pultec at maximum boost and minimum bandwidth needs finer sampling.
        const double step = narrow_peaks ? 1.002 : 1.007;
        for (double u = 1e-7; u < 1e3; u *= step) {
            const double iec = sub_on ? k2 * (u * u) / (u * u + iec_u * iec_u) : 1.0;
            const double power = iec * walls(rate_u_squared(u, os_factor));
            deck = std::max(deck, power);
            chain = std::max(chain, power * other_power(u));
        }
        // Preserve the cartridge's full audio-band reserve on narrow-band files too.
        if (os_factor > 1 && internal_rate / os_factor < 44100) {
            const double end = std::tan(std::numbers::pi * 22050.0 / internal_rate);
            for (double w = std::tan(std::numbers::pi / (2.0 * os_factor)); w <= end; w *= step) {
                deck = std::max(deck, k2 * walls(w * w));
            }
            chain = std::max(chain, deck);
        }
        // Allow for the spacing of the grid and the ripple of the half-band filters.
        const auto db = [](double p) { return std::max(0.0, 10.0 * std::log10(p)) + 0.005; };
        peak_method = "joint";
        peak_db = db(deck);
        return db(chain);
    }

    // One block of a channel, in three steps. Each looks at what the one before did to the other channel, so both channels
    // have to be through a step before either takes the next.
    void read_signal(const double* x, size_t n, int ch) {
        if (!wet_on) return;
        ChannelState& c = chan[ch];
        const size_t high = n * static_cast<size_t>(os_factor);
        if (c.in.size() < high) for (auto* v : {&c.in, &c.tmp}) v->resize(high);
        for (size_t i = 0; i < n; ++i) c.in[i] = sane(x[i], c) * inv_norm_g;
        for (auto& stage : c.hb) {
            std::copy_n(c.in.data(), n, c.tmp.data());
            upsample(stage, c.tmp.data(), c.in.data(), n);
            n *= 2;
        }
    }

    void cut_groove(size_t n, int ch) {
        if (!wet_on) return;
        ChannelState& c = chan[ch];
        const size_t high = n * static_cast<size_t>(os_factor);
        for (auto* v : {&c.x, &c.u, &c.s}) {
            if (v->size() < keep + high) v->resize(keep + high);
            std::copy_n(v->data() + c.used, keep, v->data());
        }
        c.used = high;
        double *x = c.x.data() + keep, *u = c.u.data() + keep, *s = c.s.data() + keep;
        const double *in = c.in.data(), *other = chan[1 - ch].in.data();
        if (ms_on) { // the tip moves less vertically, and then distorts less
            for (size_t i = 0; i < high; ++i) x[i] = u[i] = 0.5 * (in[i] - other[i]);
            run_sections(c.across, x, high);
            for (size_t i = 0; i < high; ++i) x[i] = in[i] + crosstalk * (x[i] - u[i]);
        } else {
            std::copy_n(in, high, x);
        }
        std::copy_n(x, high, u);
        run_sections<2>(c.cut.data(), u, high);
        double moved = c.moved;
        for (size_t i = 0; i < high; ++i) s[i] = moved = leak * moved + u[i];
        c.moved = moved;
    }

    // `noise`: what the record adds, at the internal rate.
    void play_groove(double* x, size_t n, int ch, const double* noise = nullptr) noexcept {
        ChannelState& c = chan[ch];
        if (!wet_on) {
            if (sub_on) for (size_t i = 0; i < n; ++i) x[i] = static_cast<double>(K_m) * c.sub.tick(sane(x[i], c));
            return;
        }
        const size_t M = static_cast<size_t>(os_factor);
        const double out = trim[static_cast<size_t>(ch)] * norm_g;
        double y[tile];
        for (size_t off = 0; off < n;) {
            const size_t m = std::min(n - off, tile / M);
            stylus(c, chan[1 - ch], ch, keep - ahead + off * M, m * M, y, noise ? noise + off * M : nullptr);
            size_t frames = m * M;
            for (size_t j = c.hb.size(); j > 0; --j) {
                frames /= 2;
                downsample(c.hb[j - 1], y, frames);
            }
            for (size_t i = 0; i < m; ++i) y[i] *= out;
            if (sub_on) for (size_t i = 0; i < m; ++i) y[i] = c.sub.tick(y[i]);
            std::copy_n(y, m, x + off);
            off += m;
        }
    }

    inline uint64_t total_recoveries() const noexcept {
        return chan[0].recoveries + chan[1].recoveries;
    }

private:
    static constexpr size_t tile = 1024;
    size_t ahead = 0, keep = 0, lag = 0, lag_after = 0; // samples at the high rate
    double late = 0.5; // the signal that belongs to a displacement stands this far behind its sample
    double slope = 0.0, reach = 0.0;
    double lateral_gain = 0.0, travel = 0.0;
    std::array<double, 2> own_gain{};
    double vertical_gain = 0.0, vta_gain = 0.0, leak = 0.0;
    double cube = 0.0, cube_bend = 0.0;
    double sut_kappa = 0.0, sut_alpha = 0.0;

    // Nothing behind this can overflow.
    static double sane(double x, ChannelState& c) noexcept {
        if (std::abs(x) < 1e9) return x;
        ++c.recoveries;
        return 0.0;
    }

    // What the round tip adds to the displacement of a wall. Touching the groove at one point puts its centre on the
    // parallel curve of the groove (Corrington, JAES 1949; Lewis & Hunt, JASA 1941). Where the groove bends more tightly
    // than the tip this curve folds back; the tip then rests on two flanks, on whichever branch stands out further.
    void trace(const double* s, double mirror, size_t n, double* y) const noexcept {
        std::fill_n(y, n, 0.0); // never inside the wall
        if (reach <= 0.0) return;
        const double lead = reach * slope, rise = reach / slope;
        const auto edge = static_cast<int>(std::ceil(reach)), end = static_cast<int>(n);
        double at0 = 0.0, z0 = 0.0, v0 = 0.0;
        int first = end;
        // The candidate circles are independent. Only picking the envelope has to be done in order.
        constexpr int chunk = 64;
        double speed[chunk], time[chunk], level[chunk];
        for (int base = -edge; base < end + edge; base += chunk) {
            const auto count = std::min(chunk, end + edge - base);
            #pragma omp simd
            for (int j = 0; j < count; ++j) {
                const int p = base + j;
                const double v = mirror * (8.0 * (s[p + 1] - s[p - 1]) - (s[p + 2] - s[p - 2])) / 12.0;
                // The sum is positive anyway. `abs` tells the compiler so, which would not vectorise the loop otherwise.
                const double w = slope * v, bow = 1.0 / std::sqrt(std::abs(1.0 + w * w));
                speed[j] = v;
                time[j] = static_cast<double>(p) - lead * v * bow;
                level[j] = mirror * s[p] + rise * (bow - 1.0);
            }
            for (int j = 0; j < count; ++j) {
                const double at1 = time[j], v1 = speed[j], z1 = level[j];
                const auto next = std::clamp(static_cast<int>(std::floor(at1)) + 1, 0, end);
                if (first < next) { // cubic with the slope of the groove at both ends
                    const double span = at1 - at0;
                    const double inv = 1.0 / span, a = span * v0, b = span * v1, d = z1 - z0;
                    for (int i = first; i < next; ++i) {
                        const double t = (static_cast<double>(i) - at0) * inv;
                        const double z = z0 + t * (a + t * (3.0 * d - 2.0 * a - b + t * (a + b - 2.0 * d)));
                        y[i] = std::max(y[i], z - mirror * s[i]);
                    }
                }
                first = next;
                at0 = at1; z0 = z1; v0 = v1;
            }
        }
        if (mirror < 0.0) for (size_t i = 0; i < n; ++i) y[i] = -y[i];
    }

    // Both walls are read at the same point q. In samples, q-i = lateral_gain * (L(q)+R(q)).
    // One Newton step about sample i+j, then cubic interpolation of this wall. Guard against
    // a folded time axis on overcut grooves. Unlike the pinch term, the shift has no mirror sign.
    double lateral(const double* s, const double* so, double j) const noexcept {
        const double k = lateral_gain;
        const auto p = static_cast<ptrdiff_t>(j);
        const double v = 0.5 * (s[p + 1] - s[p - 1]), w = 0.5 * (so[p + 1] - so[p - 1]);
        const double square = 0.5 * ((s[p + 1] - s[p]) - (s[p] - s[p - 1]));
        const double cubic = (s[p + 2] - s[p - 2] - 4.0 * v) / 12.0;
        const double t = std::clamp((k * (s[p] + so[p]) - j) / std::max(0.5, 1.0 - k * (v + w)), -1.0, 1.0);
        return s[p] - *s + t * (v + t * square + (t * t - 1.0) * cubic);
    }

    void track(const double* s, const double* so, size_t n, double* y) const noexcept {
        if (lateral_gain == 0.0) return;
        // Most music moves the read point by less than half an oversampled interval.
        for (size_t off = 0; off < n; off += 32) {
            const size_t end = std::min(n, off + 32);
            double peak = 0.0;
            #pragma omp simd reduction(max:peak)
            for (size_t i = off; i < end; ++i) peak = std::max(peak, std::abs(s[i] + so[i]));
            if (peak * std::abs(lateral_gain) < 0.5) {
                #pragma omp simd
                for (size_t i = off; i < end; ++i) y[i] += lateral(s + i, so + i, 0.0);
            } else {
                for (size_t i = off; i < end; ++i) {
                    const double j = std::nearbyint(std::clamp(lateral_gain * (s[i] + so[i]), -travel, travel));
                    y[i] += lateral(s + i, so + i, j);
                }
            }
        }
    }

    // `at`: where the output of this tile stands in the buffers, `ahead` samples before the newest one it needs.
    void stylus(ChannelState& c, const ChannelState& other, int ch, size_t at, size_t n, double* y,
                const double* noise) const noexcept {
        const double *x = c.x.data() + at + lag_after, *u = c.u.data() + at + lag_after + lag, *s = c.s.data() + at + lag_after + lag;
        const double *xo = other.x.data() + at + lag_after, *so = other.s.data() + at + lag_after + lag;
        const double mirror = ch == 0 ? 1.0 : -1.0; // the walls face each other
        trace(s, mirror, n, y);
        track(s, so, n, y);
        // Flux of the generator over its displacement, and the wrong vertical angle.
        const double own = mirror * own_gain[static_cast<size_t>(ch)], vert = mirror * vertical_gain, vta = mirror * vta_gain;
        double bent = c.bent;
        const double early = 1.0 - late;
        for (size_t i = 0; i < n; ++i) { // the displacement stands half a sample after the velocity
            const double height = s[i] - so[i], mine = early * x[i] + late * x[i + 1], others = early * xo[i] + late * xo[i + 1];
            const double now = y[i] + own * mine * s[i]
                             + height * (vert * (mine - others) + vta * 0.5 * (u[i] + u[i + 1]));
            y[i] = now - bent;
            bent = now;
        }
        c.bent = bent;
        if (cube != 0.0) {
            for (size_t i = 0; i < n; ++i) y[i] += cube * u[i] * x[i] * x[i] / (1.0 + cube_bend * x[i] * x[i]);
        }
        if (sut_kappa > 0.0) {
            const double k2 = sut_kappa * sut_kappa;
            double bb = c.bb, sb = c.sb;
            for (size_t i = 0; i < n; ++i) {
                const double v = soft_lim(u[i] + y[i], 4.0);
                const double b1 = std::fma(sut_alpha, v - bb, bb);
                const double s1 = std::sqrt(1.0 + k2 * b1 * b1);
                const double sec = (1.0 + s1 * sb - k2 * b1 * bb) / ((s1 + sb) * s1 * sb);
                y[i] += mix * ((bb / sb - bb) + (sec - 1.0) * (v - bb));
                bb = b1;
                sb = s1;
            }
            c.bb = bb;
            c.sb = sb;
        }
        if (lag_after) run_sections<3>(c.play.data(), y, n);
        else run_sections<2>(c.play.data(), y, n);
        x -= lag_after;
        for (size_t i = 0; i < n; ++i) y[i] += x[i];
        if (noise) for (size_t i = 0; i < n; ++i) y[i] += noise[i];
        run_sections(c.run, y, n);
    }
};

} // namespace brand_dsp
