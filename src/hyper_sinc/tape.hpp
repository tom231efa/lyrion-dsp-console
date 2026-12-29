#pragma once

#include "simd_kernels.hpp"
#include "tape_transport.hpp"

namespace brand_dsp {

// ============================================================
// Quarter-inch two-track tape machine: record equalisation -> coating -> motion and grain of the tape -> matching
// reproduce equalisation -> heads -> hiss of the tape -> crosstalk.
//
// Tape: RTM SM911 at its recommended bias (data sheet of 2022, page 3): third harmonic at 320 and 514 nWb/m, 1 % and 3 %
// points at 1 kHz, saturation at 10 and 16 kHz, for 15 ips NAB and 30 ips AES. Bias makes the magnetisation follow a
// curve without a loop, so the coating is a curve; the loop of `width` is what too little bias leaves over.
// Machine: Sony APR-5000, serial 11005, factory test sheet of 19 Sep 1989: response, crosstalk and flutter at both speeds.
// Level: 514 nWb/m, the programme peak of stereo tape in European broadcasting, is -9 dBFS (EBU R 68).
// ============================================================

// What differs between the speeds. Levels are relative to a sine of 320 nWb/m.
struct TapeSpeed {
    double soft_share, soft_db, hard_db; // the curve of the coating
    double zero_hz, bass_hz;             // record equalisation as the coating sees it; its bass rise only exists in NAB
    double contour;                      // the heads respond to wavelength, so their bass moves up with the speed
    double treble_hz, treble_q;
    double leak_db;
};

struct AnalogTape {
    static constexpr TapeSpeed IPS_15{0.1104, 10.989, 15.176, 5687.0, 50.05, 1.0, 27438.0, 0.7645, -56.9};
    static constexpr TapeSpeed IPS_30{0.0973, 14.288, 15.243, 6595.0, 0.0, 2.0, 31063.0, 0.7369, -55.2};
    static constexpr double POLE_HZ = 30000.0;  // where the record equalisation stops rising
    static constexpr double FULL_SCALE = 4.527; // 0 dBFS on tape against 320 nWb/m at the default settings: +13.1 dB
    static constexpr size_t TILE = 256;         // frames at the inner rate
    static constexpr size_t OS = 4;             // the coating works at four times that
    static constexpr double REACH = 14.0;       // room for flutter, in samples of the coating
    static constexpr size_t PAST = 192;

    using Section = SectionD;

    struct alignas(128) Channel {
        std::array<SymmetricHalfBand, 5> outer;
        std::array<SymmetricHalfBand, 2> inner;
        Section record, reproduce, rest;
        std::array<Section, 3> heads;
        double field = 0.0, lagging = 0.0;
        uint64_t recoveries = 0;
        std::array<double, PAST + OS * TILE> tape{};
        std::array<double, OS * TILE> a{}, b{};
    };

    bool enabled = false;
    double mix = 0.25;
    int stages = 0;       // doublings before the inner rate, which is at least 176.4 kHz
    int delay = 0;        // in frames of the stage
    double inner_rate = 0.0;
    double drive = 1.0;   // amplitude on tape at 0 dBFS
    double bias = 0.0, bias_level = 0.0; // of the static asymmetry, and what it makes of silence
    double straight = 1.0; // slope of tape and input together for a signal too quiet to distort
    double loop = 0.0;    // share of the hysteresis that is left over
    bool stays = false;   // either of them leaves some magnetisation behind, which is not heard below 5 Hz
    double leak = 0.0;
    double into = 1.0, out_of = 1.0;
    double hiss = 0.0;    // share of the noise of the tape
    int64_t hiss_late = 0; // from the heads to the output, in samples of the inner rate
    bool noisy = true;
    size_t read_back = 0; // samples of the coating
    double soft = 0.0, soft_rate = 0.0, hard = 0.0, hard_rate = 0.0;
    TapeTransport transport;
    std::array<Channel, 2> chan{};

    void configure(double fs, double drive_knob, double sat, double width, double dry_wet, double asym, int ips,
                   std::optional<tt_ext::U> seed) {
        if (!(std::isfinite(drive_knob) && drive_knob >= 0.0 && drive_knob <= 1.0 &&
              std::isfinite(sat) && sat >= 0.0 && sat <= 1.0 &&
              std::isfinite(width) && width >= 0.0 && width <= 0.96 &&
              std::isfinite(dry_wet) && dry_wet >= 0.0 && dry_wet <= 1.0 &&
              std::isfinite(asym) && asym >= -0.15 && asym <= 0.15 &&
              (ips == 0 || ips == 15 || ips == 30))) {
            throw std::invalid_argument("Invalid Analog Tape parameters");
        }
        mix = dry_wet;
        enabled = mix > 1e-9;
        const TapeSpeed& tape = ips == 30 ? IPS_30 : IPS_15;
        const auto hardness = [](double d, double s) { return (0.01 + 6.0 * d) / (2.0 - 1.5 * s); };
        drive = FULL_SCALE * hardness(drive_knob, sat) / hardness(0.5, 0.8);
        hiss = std::min(1.0, drive / FULL_SCALE); // a hotter recording buries it; a weaker one does not bring it up
        soft = tape.soft_share;
        soft_rate = std::pow(10.0, -tape.soft_db / 10.0);
        hard = 1.0 - soft;
        hard_rate = std::pow(10.0, -tape.hard_db / 5.0);
        // Up to its default, `width` stands for the recommended bias. At its end bias is 5.5 dB lower, and the third
        // harmonic at 320 nWb/m has risen from 0.1 to 1 % (SM911 data sheet, page 2).
        loop = 0.15 * std::pow(std::max(0.0, (width - 0.17) / 0.79), 1.5);
        bias = asym * drive;
        bias_level = magnetise(simd::V4::set1(bias)).v[0];
        const double b2 = bias * bias;
        straight = (1.0 - mix) + mix * (soft / std::pow(1.0 + soft_rate * b2, 1.5) + hard / std::pow(1.0 + hard_rate * b2 * b2, 1.25));
        leak = ips == 0 ? 0.0 : mix * std::pow(10.0, tape.leak_db / 20.0);

        stages = 0;
        for (inner_rate = fs; inner_rate < 176400.0 && stages < 5; inner_rate *= 2.0) ++stages;
        Channel c;
        // Without images or aliases below 20 kHz: the first stage of a 44.1 kHz signal has to be steep for that.
        for (int i = 0; i < stages; ++i) c.outer[static_cast<size_t>(i)].init(i > 0 ? 12 : (fs < 88200.0 ? 48 : 24));
        c.inner[0].init(10);
        c.inner[1].init(5);
        size_t late = 2 * c.inner[0].round_trip() + c.inner[1].round_trip();
        hiss_late = 0;
        for (int i = 0; i < stages; ++i) {
            const size_t round_trip = c.outer[static_cast<size_t>(i)].round_trip() << (stages - 1 - i);
            late += OS * round_trip;
            hiss_late += static_cast<int64_t>(round_trip / 2);
        }
        const size_t frame = OS << stages;
        for (read_back = static_cast<size_t>(REACH) + 4; (late + read_back) % frame != 0;) ++read_back;
        delay = static_cast<int>((late + read_back) / frame);

        if (ips != 0) equalise(c, tape);
        stays = bias != 0.0 || loop > 0.0;
        c.rest = tt_ext::FilterBuilder{inner_rate}.lp(5.0);
        chan.fill(c);
        transport.configure(inner_rate, inner_rate * static_cast<double>(OS), REACH, ips, mix, seed);
        set_drive_ref(1.0);
    }

    void set_drive_ref(double full_scale) noexcept {
        if (!(std::isfinite(full_scale) && full_scale > 0.0)) return;
        into = drive / full_scale;
        out_of = full_scale / drive;
    }

    // `upstream`: frames that come in before the first one of the input.
    void starts_after(int64_t upstream) noexcept { transport.origin = (upstream + delay) << stages; }
    // Two conversions meet at `at`, in frames from the start of the input, in front of a room that goes on for `memory`.
    void join(int side, int64_t at, int64_t memory, int64_t edge = 0) {
        transport.join(side, at << stages, memory << stages, edge << stages);
    }
    // How far ahead of a join it has to be known.
    int64_t join_notice(int64_t memory) const noexcept {
        return transport.on ? memory + (static_cast<int64_t>(transport.rate * (TapeTransport::STILL_BEFORE + TapeTransport::RISE)) >> stages) : 0;
    }

    // Before the channels of a block, which can then run side by side. The hiss is heard in the frames of the output from
    // `from` until `until`, if that is known yet.
    void prepare(uint64_t first, size_t frames, int64_t from, std::optional<int64_t> until) {
        transport.prepare(static_cast<int64_t>(first) << stages, frames << stages);
        const int64_t unit = int64_t{1} << stages;
        transport.hiss_from = std::max<int64_t>(from * unit - hiss_late, 0);
        transport.hiss_until = until ? *until * unit - hiss_late : std::numeric_limits<int64_t>::max();
    }

    void process_channel(double* x, size_t n, int ch) noexcept {
        const size_t step = TILE >> stages;
        for (size_t at = 0; at < n; at += step) run_tile(static_cast<size_t>(ch), x + at, std::min(step, n - at), at << stages);
    }

    void crosstalk(double* frames, size_t n) const noexcept {
        if (leak == 0.0) return;
        for (size_t i = 0; i < n; ++i) {
            const double l = frames[2 * i], r = frames[2 * i + 1];
            frames[2 * i] = l + leak * r;
            frames[2 * i + 1] = r + leak * l;
        }
    }

    bool hisses() const noexcept { return enabled && noisy && transport.on; }
    // A-weighted level of its hiss, if there is any: 0 is a sine at full scale.
    std::optional<double> hiss_dbfs_a() const noexcept {
        if (!enabled || !transport.on) return std::nullopt;
        return transport.hiss[0].weighted_db + 20.0 * std::log10(mix * hiss / drive);
    }

    // Of a signal too quiet to distort.
    std::complex<double> response(double f) const noexcept {
        const auto z = std::polar(1.0, -2.0 * PI * f / inner_rate);
        std::complex<double> h{straight, 0.0};
        for (const auto& s : chan[0].heads) h *= s.gain(z);
        return h;
    }

    uint64_t total_recoveries() const noexcept { return chan[0].recoveries + chan[1].recoveries; }

private:
    void equalise(Channel& c, const TapeSpeed& tape) const {
        const auto t = [&](double hz) { return std::tan(PI_LD * static_cast<LD>(hz) / static_cast<LD>(inner_rate)); };
        const auto at_1k = std::polar(1.0, -2.0 * PI * 1000.0 / inner_rate);
        const auto to_unity = [&](const BQLd& q) { return 1.0L / static_cast<LD>(std::abs(Section(q).gain(at_1k))); };
        const auto first = [&](LD n0, LD n1, LD d0, LD d1) {
            return Section(make_bq1_from_u(n0, n1, d0, d1, to_unity(make_bq1_from_u(n0, n1, d0, d1))));
        };
        // Mixed with its own input by power, not by amplitude: the section turns the phase, and the two would cancel each
        // other in part. The numerator is the minimum-phase one with that power.
        const auto section = [&](double amount, LD n0, LD n1, LD n2, LD d0, LD d1, LD d2) {
            const LD g = to_unity(make_bq2_from_u(n0, n1, n2, d0, d1, d2));
            const LD wet = static_cast<LD>(amount), dry = (1.0L - wet) / (g * g);
            const LD m0 = std::sqrt(dry * d0 * d0 + wet * n0 * n0), m2 = std::sqrt(dry * d2 * d2 + wet * n2 * n2);
            const LD m1 = std::sqrt(dry * d1 * d1 + wet * n1 * n1 + 2.0L * (m0 * m2 - dry * d0 * d2 - wet * n0 * n2));
            return Section(make_bq2_from_u(m0, m1, m2, d0, d1, d2, g));
        };
        // Reproduction undoes the record equalisation exactly. The NAB bass rise ends at 5 Hz.
        const LD zero = 1.0L / t(tape.zero_hz), pole = 1.0L / t(POLE_HZ), bass = t(tape.bass_hz), end = tape.bass_hz > 0.0 ? t(5.0) : 0.0L;
        if (tape.bass_hz > 0.0) {
            c.record = section(1.0, bass, 1.0L + bass * zero, zero, end, 1.0L + end * pole, pole);
            c.reproduce = section(1.0, end, 1.0L + end * pole, pole, bass, 1.0L + bass * zero, zero);
        } else {
            c.record = first(1.0L, zero, 1.0L, pole);
            c.reproduce = first(1.0L, pole, 1.0L, zero);
        }
        // Within 0.2 dB of the mean of both channels of the APR-5000 from 31 Hz to 27 kHz. Both speeds lie on one curve
        // against wavelength; the sheet has no points between 40 and 65 Hz, so there it is the simplest one that fits.
        const LD low = t(29.295 * tape.contour), dip = t(71.42 * tape.contour), high = t(tape.treble_hz);
        const LD A = std::pow(10.0L, -1.0L / 40.0L);
        c.heads[0] = section(mix, 0.0L, 0.0L, 1.0L, low * low, low / 0.893L, 1.0L);
        c.heads[1] = section(mix, dip * dip, dip * A / 1.5L, 1.0L, dip * dip, dip / (A * 1.5L), 1.0L);
        c.heads[2] = section(mix, high * high, 0.0L, 0.0L, high * high, high / static_cast<LD>(tape.treble_q), 1.0L);
    }

    // Flux for a field: linear when small, with a soft and a hard way to saturate.
    simd::V4 magnetise(simd::V4 x) const noexcept {
        using namespace simd;
        const V4 one = V4::set1(1.0), x2 = mul(x, x), h = mul(x2, V4::set1(hard_rate));
        const V4 a = root(fma(x2, V4::set1(soft_rate), one)), b = root(root(fma(x2, h, one)));
        return mul(x, over(fma(V4::set1(soft), b, mul(V4::set1(hard), a)), mul(a, b)));
    }
#if defined(__AVX2__) && defined(__FMA__)
    static simd::V4 root(simd::V4 a) noexcept { return {_mm256_sqrt_pd(a.v)}; }
    static simd::V4 over(simd::V4 a, simd::V4 b) noexcept { return {_mm256_div_pd(a.v, b.v)}; }
    static double sum(simd::V4 a) noexcept {
        const __m128d two = _mm_add_pd(_mm256_castpd256_pd128(a.v), _mm256_extractf128_pd(a.v, 1));
        return _mm_cvtsd_f64(_mm_add_sd(two, _mm_unpackhi_pd(two, two)));
    }
#else
    static simd::V4 root(simd::V4 a) noexcept { for (double& v : a.v) v = std::sqrt(v); return a; }
    static simd::V4 over(simd::V4 a, simd::V4 b) noexcept { for (int i = 0; i < 4; ++i) a.v[i] /= b.v[i]; return a; }
    static double sum(simd::V4 a) noexcept { return (a.v[0] + a.v[2]) + (a.v[1] + a.v[3]); }
#endif

    // What the bias does not erase: part of the field goes into a magnetisation that follows it with a lag (Jiles and
    // Atherton 1986, without their coupling), so that the way up is not the way down.
    double with_loop(double& before, double& lagging, double x) const noexcept {
        const double t = std::abs(x - before) * (1.0 / 1.2);
        before = x;
        lagging += (x - lagging) * (t * (1.0 + 0.5 * t) / (1.0 + t * (1.0 + 0.5 * t)));
        return (x - loop * (x - lagging)) / (1.0 - loop);
    }

    // `added` receives how far the coating is off a straight line, once for each inner frame.
    void coat(Channel& c, const double* x, double* y, double* added, size_t n) const noexcept {
        using namespace simd;
        double field[4], before = c.field, lagging = c.lagging; // the compiler can keep these in registers
        const V4 offset = V4::set1(bias), silence = V4::set1(-bias_level), wet = V4::set1(mix), dry = V4::set1(1.0 - mix), linear = V4::set1(-straight);
        for (size_t i = 0; i < n; i += 4) {
            const V4 in = V4::load(x + i);
            V4 v = in;
            if (loop > 0.0) {
                for (size_t k = 0; k < 4; ++k) field[k] = with_loop(before, lagging, x[i + k]);
                v = V4::load(field);
            }
            const V4 m = add(magnetise(add(v, offset)), silence);
            const V4 out = fma(wet, m, mul(dry, in));
            out.store(y + i);
            if (stays) added[i / 4] = 0.25 * sum(fma(linear, in, out));
        }
        c.field = before;
        c.lagging = lagging;
    }

    // Reads the tape where the flutter has moved it, between samples with the cubic through four of them: 90 dB below the
    // signal at 20 kHz.
    void play(size_t ch, double* y, size_t frames, size_t first) const noexcept {
        const double* now = chan[ch].tape.data() + PAST - read_back;
        if (!transport.on) {
            std::copy_n(now, OS * frames, y);
            return;
        }
        const double *shift = transport.shift.data() + first, *level = transport.level[ch].data() + first;
        for (size_t i = 0; i < frames; ++i) {
            const double whole = std::floor(-shift[i]), part = -shift[i] - whole, slope = (shift[i] - shift[i + 1]) / OS;
            const double* p = now + OS * i + static_cast<std::ptrdiff_t>(whole) - 1;
            #pragma omp simd
            for (size_t k = 0; k < OS; ++k) {
                const double u = part + slope * static_cast<double>(k), v = 1.0 - u, w = 2.0 - u, z = 1.0 + u;
                const double side = p[k] * v * w * (-1.0 / 6.0) * u + p[k + 3] * z * v * (-1.0 / 6.0) * u;
                y[OS * i + k] = level[i] * (side + 0.5 * z * w * (p[k + 1] * v + p[k + 2] * u));
            }
        }
    }

    void run_tile(size_t ch, double* x, size_t n, size_t first) noexcept {
        Channel& c = chan[ch];
        double *a = c.a.data(), *b = c.b.data();
        for (size_t i = 0; i < n; ++i) {
            const bool fine = std::isfinite(x[i]);
            c.recoveries += !fine;
            a[i] = fine ? std::clamp(x[i] * into, -1e6, 1e6) : 0.0;
        }
        for (int s = 0; s < stages; ++s) {
            c.outer[static_cast<size_t>(s)].up(a, b, n << s);
            std::swap(a, b);
        }
        const size_t m = n << stages;
        for (size_t i = 0; i < m; ++i) a[i] = c.record.tick(a[i]);
        c.inner[0].up(a, b, m);
        c.inner[1].up(b, a, 2 * m);
        double *tape = c.tape.data(), added[TILE];
        coat(c, a, tape + PAST, added, OS * m);
        play(ch, b, m, first);
        std::memmove(tape, tape + OS * m, PAST * sizeof(double));
        c.inner[1].down(b, a, 2 * m);
        c.inner[0].down(a, b, m);
        for (size_t i = 0; i < m; ++i) {
            if (stays) b[i] -= c.rest.tick(added[i]); // the signal keeps its bass
            a[i] = c.heads[2].tick(c.heads[1].tick(c.heads[0].tick(c.reproduce.tick(b[i]))));
        }
        if (noisy && transport.hiss_of(ch, b, m, first)) {
            const double level = mix * hiss;
            for (size_t i = 0; i < m; ++i) a[i] += level * b[i];
        }
        for (int s = stages - 1; s >= 0; --s) {
            c.outer[static_cast<size_t>(s)].down(a, b, n << s);
            std::swap(a, b);
        }
        for (size_t i = 0; i < n; ++i) x[i] = a[i] * out_of;
    }
};

} // namespace brand_dsp
