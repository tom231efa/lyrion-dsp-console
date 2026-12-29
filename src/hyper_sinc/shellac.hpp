#pragma once

#include "config_cache.hpp"
#include "shellac_groove.hpp"
#include "shellac_playback.hpp"
#include "tape_transport.hpp"

namespace brand_dsp {

struct ShellacStage {
    using Complex = shellac::Complex;
    using Era = shellac::Era;

    // A quadrature pair of all-passes on mid and side. Unity for both mono and opposite polarity,
    // equal power for diffuse sound. Poles fitted to 90 degrees within one degree at 80-11000 Hz.
    struct Phase {
        double a = 0, state = 0;
        double tick(double x) noexcept {
            const double y = a * x + state;
            state = x - a * y;
            return y;
        }
        Complex response(Complex z) const noexcept { return (a + z) / (1.0 + a * z); }
    };
    std::array<Phase, 8> phase{};
    bool enabled = false, noisy = false;
    double fs = 0, rate = 0, drive = 0, into = 0, out_of = 0, match = 1;
    double peak_db = 0, makeup_db = 0;
    uint64_t delay = 0, recoveries = 0;
    int64_t origin = 0, start_at = 0, stop_at = INT64_MAX;
    int64_t noise_rise = 0, noise_fall = 0, noise_end = INT64_MAX;
    static constexpr double JOIN_FADE = 0.001; // independent grooves on either side of a PCM cut
    int up = 1, down = 1, late = 0, read_back = 0;
    size_t block = SymmetricHalfBand::MAX_IN;
    std::vector<SymmetricHalfBand> filters;
    shellac::Recorder recorder;
    shellac::Player player;
    shellac::Curve input_guard, output_guard;
    std::vector<double> history;
    size_t write = 0;
    shellac::Motion motion;
    shellac::Trace trace;
    SectionD wear;
    shellac::Surface surface;

    double power(double f) const noexcept {
        if (f >= 0.5 * rate) return 0;
        const auto z = std::polar(1.0, -2 * PI * f / rate);
        return recorder.record.power(z) * std::norm(wear.gain(z)) * player.power(z) * input_guard.power(z) * output_guard.power(z) * match * match;
    }

    std::pair<Complex, Complex> response(double f) const noexcept {
        const auto z = std::polar(1.0, -2 * PI * f / fs);
        Complex m = 0.5 * std::sqrt(power(f)), s = m;
        for (size_t j = 0; j < phase.size(); j += 2) {
            m *= phase[j].response(z);
            s *= phase[j + 1].response(z);
        }
        return {m + s, m - s};
    }

    template<class OtherPower>
    double joint_peak_db(OtherPower other_power) {
        double deck = 0, chain = 0;
        for (double f = 5; f < 0.5 * fs; f *= 1.0015) {
            const double p = power(f);
            deck = std::max(deck, p);
            chain = std::max(chain, p * other_power(std::tan(PI * f / fs)));
        }
        const auto db = [](double p) { return std::max(0.0, 10 * std::log10(p)) + 0.01; };
        peak_db = db(deck);
        return db(chain);
    }

    void configure(int analog_rate, const ShellacParams& p, std::optional<tt_ext::U> seed) {
        enabled = true;
        fs = analog_rate;
        const Era era = p.model == "acoustic_1910" ? Era::Acoustic :
                        p.model == "orthophonic_1926" ? Era::Orthophonic : Era::Radio;
        constexpr double poles[] = {34.07, 123.72, 290.53, 637.15, 1381.26, 3029.17, 7113.07, 25832.52};
        for (size_t i = 0; i < phase.size(); ++i) {
            const double k = PI * poles[i] / fs;
            phase[i].a = (k - 1) / (k + 1);
        }

        // Both conversions together have an integral delay in units of the higher of the two rates.
        rate = fs;
        // At +6 dB the ninth and higher harmonics of a hot 8 kHz groove must stay
        // above the passband, even before the loudspeaker rolls them off.
        while (rate < 176400) {
            auto& h = filters.emplace_back();
            h.init(rate <= 48000 ? 48 : 16);
            rate *= 2;
            up *= 2;
            late = 2 * late + static_cast<int>(h.round_trip());
        }
        while (rate >= 352800) {
            auto& h = filters.emplace_back();
            h.init(10);
            late += down * static_cast<int>(h.round_trip());
            rate *= 0.5;
            down *= 2;
        }

        recorder.configure(rate, era);
        player.configure(rate, era, p.needle);
        noisy = p.noise > 0 || p.crackle > 0;
        noise_rise = noise_fall = std::llround(fs * up * TapeTransport::HISS_FADE);
        const auto root = tt_ext::acquire_entropy(noisy || p.wow > 0, seed).seed;
        // BBC report 1939-02 p.6: peaks around 10 cm/s. Acoustic and late RCA
        // mappings inferred. Fixed reference, not a compressor following the master.
        const double full = era == Era::Radio ? 11 : 10;
        drive = full * tt_ext::db2lin(p.level_db);
        constexpr double turn = 78.26 / 60, radius = 85; // mid-side, mm
        const double speed = 2 * PI * turn * (radius * 0.001);
        trace.configure(rate, 76.2, speed); // 3 mil
        // RDH4 p.761: -3 dB at a wear flat of 0.275 wavelength. 13 um inferred.
        wear = tt_ext::FilterBuilder{rate}.lp(0.275 * speed / 13e-6);
        surface.configure(rate, turn, era, full, p.noise, p.crackle, root);
        // 0.2 mm from measured eccentricity on 78s. Drift and flutter inferred (Wilson &
        // Webb pp.238-40,252; Moir pp.166-9 give no spring-motor spectrum).
        const double drift = era == Era::Acoustic ? 0.002 : era == Era::Orthophonic ? 0.0012 : 0.00055;
        motion.configure(rate, turn, p.wow, 0.2 / radius, drift, 0.00045, root);
        const int reach = motion.reach;
        for (read_back = reach ? reach + 4 : 0; (late + (read_back + 1) * down) % up; ++read_back) {}
        delay = static_cast<uint64_t>((late + (read_back + 1) * down) / up);
        history.resize(std::bit_ceil(static_cast<size_t>(read_back + reach + 4)));
        // BS.1770 pink reference shared by all pressings and rates, independent of recording level.
        double reference = 0, played = 0;
        for (double f = 20; f < 20000; f *= 1.004) {
            const double w = brir::kw_power(f, 48000);
            reference += w;
            played += w * power(f);
        }
        match = std::sqrt(reference / played);
        if (fs < 44100) {
            input_guard.at.H = rate;
            input_guard.guard(fs);
            output_guard = input_guard;
        }
    }

    void set_drive_ref(double full_scale) noexcept {
        into = drive / full_scale;
        out_of = match / into;
    }

    bool hisses() const noexcept { return noisy; }
    int64_t join_notice(int64_t memory) const noexcept { return memory + static_cast<int64_t>(fs * 0.5); }
    void start(int64_t at, int64_t edge, bool joined) noexcept {
        start_at = (at + edge) * up;
        if (joined && !edge) noise_rise = std::llround(fs * up * JOIN_FADE);
    }
    void finish(int64_t at, int64_t memory, int64_t edge) noexcept {
        stop_at = (at - edge - memory) * up;
    }

    // at, start_at and stop_at are on the faster clock, referred to the original music.
    // No variation through the whole overlap or while the room can still remember it.
    double motion_share(int64_t at) const noexcept {
        const double t = static_cast<double>(std::min(at - start_at, stop_at == INT64_MAX ? INT64_MAX : stop_at - at)) / (fs * up);
        return TapeTransport::fade((t - 0.08) / 0.4);
    }

    void end_surface(int64_t at, bool room_tail) noexcept {
        // With no room tail the needle and horn must already have rung down at the cut.
        noise_end = at * up - (room_tail ? 0 : noise_fall);
    }

    void add_surface(double* x, size_t n, int64_t at) noexcept {
        alignas(64) double noise[SymmetricHalfBand::MAX_IN];
        surface.render(noise, n);
        const int64_t end = at + static_cast<int64_t>(n) * down;
        if (end <= start_at || at >= noise_end) return;
        if (at < start_at + noise_rise || end > noise_end - noise_fall) {
            for (size_t i = 0; i < n; ++i, at += down) {
                if (at < start_at + noise_rise) noise[i] *= TapeTransport::fade(double(at - start_at) / noise_rise);
                if (at > noise_end - noise_fall) noise[i] *= TapeTransport::fade(double(noise_end - at) / noise_fall);
            }
        }
        for (size_t i = 0; i < n; ++i) x[i] += noise[i];
    }

    double mono(double l, double r) noexcept {
        double m = l + r, s = l - r;
        if (!std::isfinite(m) || !std::isfinite(s)) {
            ++recoveries;
            m = s = 0;
        }
        for (size_t j = 0; j < phase.size(); j += 2) {
            m = phase[j].tick(m);
            s = phase[j + 1].tick(s);
        }
        return (m + s) * (0.5 * into);
    }

    double read(double velocity, double shift) noexcept {
        const size_t mask = history.size() - 1;
        history[write] = velocity;
        const double offset = read_back + shift;
        const size_t base = static_cast<size_t>(offset);
        // Eight-point Lagrange interpolation keeps the loss at the top of the groove
        // band below -100 dB as the fractional part of the delay varies.
        const size_t i = write - base;
        write = (write + 1) & mask;
        const double u = offset - static_cast<double>(base), v = 1 - u, p = u * v;
        const auto pair = [&](size_t k) {
            const double j = static_cast<double>(k);
            return (v + j) * history[(i + k) & mask] + (u + j) * history[(i - 1 - k) & mask];
        };
        return (2 + p) * (6 + p) * (12 + p) * (1.0 / 144) * pair(0)
             - p * (6 + p) * (12 + p) * (1.0 / 240) * pair(1)
             + p * (2 + p) * (12 + p) * (1.0 / 720) * pair(2)
             - p * (2 + p) * (6 + p) * (1.0 / 5040) * pair(3);
    }

    void groove(double* x, size_t n, int64_t at) noexcept {
        if (!input_guard.sections.empty()) input_guard.run(x, n);
        recorder.cut(x, n);
        for (size_t i = 0; i < n; ++i) x[i] = wear.tick(trace.tick(x[i]));
        if (noisy) add_surface(x, n, at + read_back * down);
        // Even at a fixed delay the oscillators keep running. The two ramps meet
        // at a maximum, so a whole block is at full speed if both ends are.
        const int64_t end = at + static_cast<int64_t>(n) * down;
        if (!motion.reach || end <= start_at || at >= stop_at) {
            if (motion.reach) for (size_t i = 0; i < n; ++i) motion.position();
            const size_t mask = history.size() - 1;
            if (read_back) for (size_t i = 0; i < n; ++i) {
                history[write] = x[i];
                x[i] = history[(write - read_back) & mask];
                write = (write + 1) & mask;
            }
        } else if (motion_share(at) == 1 && motion_share(end) == 1) {
            for (size_t i = 0; i < n; ++i) x[i] = read(x[i], motion.position());
        } else {
            for (size_t i = 0; i < n; ++i, at += down) x[i] = read(x[i], motion.position() * motion_share(at));
        }
        player.play(x, n);
        if (!output_guard.sections.empty()) output_guard.run(x, n);
    }

    // Blocks consist of whole decimation periods, even at 768 kHz (at most four frames per period).
    void process(double* frames, size_t count, int64_t first) noexcept {
        constexpr size_t tile = SymmetricHalfBand::MAX_IN;
        alignas(64) double a[tile], b[tile];
        const size_t size = std::min(block, tile / up);
        for (size_t i = 0; i < count; i += size) {
            size_t n = std::min(size, count - i);
            double* y = frames + 2 * i;
            double *x = a, *tmp = b;
            for (size_t j = 0; j < n; ++j) x[j] = mono(y[2 * j], y[2 * j + 1]);
            for (auto& h : filters) {
                if (up > 1) { h.up(x, tmp, n); n *= 2; }
                else { n /= 2; h.down(x, tmp, n); }
                std::swap(x, tmp);
            }
            groove(x, n, (first + static_cast<int64_t>(i) - origin) * up - late / 2 - (read_back + 1) * down);
            for (auto h = filters.rbegin(); h != filters.rend(); ++h) {
                if (up > 1) { n /= 2; h->down(x, tmp, n); }
                else { h->up(x, tmp, n); n *= 2; }
                std::swap(x, tmp);
            }
            for (size_t j = 0; j < n; ++j) y[2 * j] = y[2 * j + 1] = x[j] * out_of;
        }
    }
};

} // namespace brand_dsp
