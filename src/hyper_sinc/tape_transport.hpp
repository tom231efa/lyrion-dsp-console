#pragma once

#include "turntable_defects.hpp"

namespace brand_dsp {

// The noise of the tape itself, in one channel: RTM SM911 with bias and without a signal (data sheet of 2022, page 3), -60.5 dB
// at 15 and -63.5 dB at 30 ips against 320 nWb/m, A-weighted. Its modulation noise comes on top; together they are the DC
// noise of the sheet.
// Spectrum: behind the reproduce equalisation it is white at 15 ips, as J. McKnight measured on an Ampex 350 (JAES, January
// 1959, figure 6), and as the second weighting of the sheet, CCIR 468, confirms. What is on the tape keeps its wavelengths, so
// that at 30 ips, with the other equalisation, the treble is up to 3 dB weaker. Below a few hundred hertz it rises by 6 dB per
// octave, as in McKnight's figure, down to where the heads of the Sony APR-5000 below end; how much of that there is follows
// from the unweighted noise of that machine, 3.25 and 3.15 dB above the weighted one.
struct alignas(128) TapeHiss {
    // Against a sine of 320 nWb/m, A-weighted and, where it is white, in a band of 1 Hz; a zero of the treble, if any, and a
    // pole; where the bass is as strong as the white noise, and where it ends.
    struct Speed { double weighted_db, white_db, zero_hz, pole_hz, bass_hz, low_hz; };
    static constexpr Speed IPS_15{-60.5, -101.77, 0.0, 50000.0, 455.4, 29.295}, IPS_30{-63.5, -103.96, 10340.0, 6970.0, 612.7, 58.59};
    static constexpr size_t STEP = 8; // the bass is worked out once in that many frames, and runs straight between them

    double weighted_db = 0.0, scale = 0.0;
    double b0 = 1.0, b1 = 0.0, a1 = 0.0, last = 0.0, treble = 0.0;
    double bass_scale = 0.0, bass = 0.0;
    SectionD low;
    tt_ext::Rng slow;
    alignas(32) std::array<uint32_t, STEP> fast{};

    void configure(double rate, const Speed& speed, tt_ext::U root, tt_ext::U stream) {
        const auto t = [](double hz, double fs) { return std::tan(PI_LD * static_cast<LD>(hz) / static_cast<LD>(fs)); };
        const LD zero = speed.zero_hz > 0.0 ? 1.0L / t(speed.zero_hz, rate) : 0.0L;
        const BQLd high = make_bq1_from_u(1.0L, zero, 1.0L, 1.0L / t(speed.pole_hz, rate));
        b0 = static_cast<double>(high.b0); b1 = static_cast<double>(high.b1); a1 = static_cast<double>(high.a1);
        const double ticks = rate / STEP;
        const LD end = t(speed.low_hz, ticks);
        low = SectionD(make_bq2_from_u(0.0L, t(speed.bass_hz, ticks), 0.0L, end * end, end / 0.893L, 1.0L));
        slow = tt_ext::Rng(root, stream);
        for (auto& v : fast) v = static_cast<uint32_t>(slow.next() >> 32) | 1U;
        weighted_db = speed.weighted_db;
        // Random numbers with the power of the noise up to half their rate; the fast ones are uniform 32-bit integers.
        bass_scale = tt_ext::db2lin(speed.white_db) * std::sqrt(0.25 * ticks);
        scale = bass_scale * std::sqrt(3.0 * STEP) / 2147483648.0;
    }

    // `out` has room for a multiple of STEP.
    void make(double* __restrict__ out, size_t n) noexcept {
        TapeHiss h = *this; // the compiler can keep it in registers
        double white[STEP + 1], shaped[STEP];
        for (size_t i = 0; i < n; i += STEP) {
            white[0] = h.last;
            for (size_t k = 0; k < STEP; ++k) {
                uint32_t v = h.fast[k];
                v ^= v << 13; v ^= v >> 17; v ^= v << 5;
                h.fast[k] = v;
                white[k + 1] = h.scale * static_cast<double>(static_cast<int32_t>(v));
            }
            h.last = white[STEP];
            for (size_t k = 0; k < STEP; ++k) shaped[k] = h.b0 * white[k + 1] + h.b1 * white[k];
            const double from = h.bass;
            h.bass = h.low.tick(h.bass_scale * h.slow.white());
            const double slope = (h.bass - from) / STEP;
            for (size_t k = 0; k < STEP; ++k) {
                h.treble = shaped[k] - h.a1 * h.treble;
                out[i + k] = h.treble + from + slope * static_cast<double>(k);
            }
        }
        *this = h;
    }
};

// How evenly the tape runs, which is the same for both channels, and how evenly it is coated, which is not. Every track
// draws its own random numbers, and tape and coating are even where tracks begin, end and meet.
//
// Speed: the weighted flutter is that of a Sony APR-5000 (serial 11005, factory test sheet of 19 Sep 1989): 0.016 % at 15 ips and
// 0.017 % at 30 ips, DIN 45507 quasi-peak. The sheet has no spectrum. The lines, and the noise of the tape scraping over
// the heads up to 5 kHz, have the proportions that J. Chester measured on an Ampex ATR-102 at 15 ips (2018); what turns
// with the tape turns twice as fast at 30 ips.
// Level: modulation noise of RTM SM911, which is the DC noise less the bias noise of its data sheet of 2022: -57.9 dB at 15
// and -54.5 dB at 30 ips, A-weighted, against the signal. Its spectrum is that of BBC report 1956/7, figure 4, which moves
// with the speed.
struct TapeTransport {
    static constexpr int STEP = 8; // the motion is worked out once in that many frames, and runs straight between them
    struct Line { double hz, level; };
    static constexpr std::array<Line, 5> LINES = {{{4.5, 1.0}, {12.0, 0.41}, {20.0, 0.41}, {29.0, 0.78}, {38.5, 0.83}}};
    static constexpr double SCRAPE = 3.75, SCRAPE_FROM = 100.0, SCRAPE_TO = 5000.0; // RMS against the first line, and its band
    static constexpr double GRAIN_HZ = 150.0, GRAIN_15 = 0.692e-2, GRAIN_30 = 0.519e-2; // corner at 15 ips, and RMS of the level
    // Seconds of rest around a join, and to get back into motion. The level rests for longer: how loud a track begins must
    // not depend on the tape.
    static constexpr double STILL_BEFORE = 0.05, STILL_AFTER = 0.05, EVEN_AFTER = 1.0, RISE = 0.1;
    static constexpr double HISS_FADE = 0.02; // seconds at either end of the span in which the hiss is heard
    // From 0 to 1 and no further.
    static double fade(double u) noexcept {
        u = std::clamp(u, 0.0, 1.0);
        return u * u * (3.0 - 2.0 * u);
    }

    struct Join { int64_t at = 0, memory = 0, edge = 0; };

    bool on = false;
    double rate = 0.0;      // frames per second
    double reach = 0.0;     // the most `shift` can be
    int64_t origin = 0;     // the frame that carries the first one of the input
    std::array<double, LINES.size()> swing{};
    std::vector<tt_ext::Osc> osc;
    double scrape_gain = 0.0, scrape_pole = 0.0, scrape = 0.0;
    double grain_gain = 0.0;
    std::array<SectionD, 2> grain{};
    std::array<tt_ext::Rng, 3> rng{};
    std::array<TapeHiss, 2> hiss{};
    int64_t hiss_from = 0, hiss_until = 0, block_at = 0;
    std::optional<Join> joins[2]; // with the previous track and with the next one
    std::array<double, 3> from{}, to{}; // of the shift and both levels
    int phase = STEP;
    int64_t due = 0;        // the frame `to` belongs to
    uint32_t ticks = 0;
    std::vector<double> shift;    // how much later each frame is read; one more than there are frames
    std::vector<double> level[2]; // of each frame, for either channel

    // `samples` is what a second of delay counts in `shift`.
    void configure(double rate_, double samples, double reach_, int ips, double amount, std::optional<tt_ext::U> seed) {
        *this = {};
        on = ips != 0 && amount > 0.0;
        if (!on) return;
        rate = rate_;
        reach = reach_;
        const tt_ext::U root = tt_ext::acquire_entropy(true, seed).seed;
        for (size_t i = 0; i < rng.size(); ++i) rng[i] = tt_ext::Rng(root, 100 + i);
        for (size_t i = 0; i < hiss.size(); ++i) hiss[i].configure(rate, ips == 30 ? TapeHiss::IPS_30 : TapeHiss::IPS_15, root, 103 + i);

        const double speed = ips / 15.0, tick_rate = rate / STEP, two_pi = 2.0 * PI, band = SCRAPE_TO - SCRAPE_FROM;
        double weighted = 0.0;
        for (const auto& l : LINES) weighted += std::pow(l.level * tt_ext::aes6_weight(l.hz * speed), 2);
        for (double f = SCRAPE_FROM + 0.5; f < 200.0; f += 1.0) weighted += SCRAPE * SCRAPE / band * std::pow(tt_ext::aes6_weight(f), 2);
        const double quasi_peak = ips == 30 ? 0.017e-2 : 0.016e-2; // taken as two standard deviations
        const double unit = samples * amount * quasi_peak / 2.0 / std::sqrt(weighted); // of the speed of the first line
        for (size_t i = 0; i < LINES.size(); ++i) {
            const double hz = LINES[i].hz * speed;
            swing[i] = unit * LINES[i].level * std::numbers::sqrt2 / (two_pi * hz);
            osc.emplace_back(hz, tick_rate, two_pi * rng[2].u());
        }
        // Through a one-pole low-pass, white noise becomes a position whose speed is flat from its corner up.
        scrape_pole = std::exp(-two_pi * SCRAPE_FROM / tick_rate);
        scrape_gain = unit * SCRAPE / (two_pi * SCRAPE_FROM) / std::sqrt(2.0 * band / tick_rate) * (1.0 - scrape_pole);

        // White noise behind a second-order low-pass has the power of a band that is 1.11 times as wide.
        const double corner = GRAIN_HZ * speed;
        grain.fill(tt_ext::FilterBuilder{tick_rate}.lp2(corner, std::numbers::sqrt2 / 2.0));
        grain_gain = amount * (ips == 30 ? GRAIN_30 : GRAIN_15) / std::sqrt(PI / std::numbers::sqrt2 * corner / tick_rate);
        to = next();
    }

    // In frames from the start of the input. A room behind the tape still plays what came in `memory` frames earlier.
    void join(int side, int64_t at, int64_t memory, int64_t edge) { joins[side] = Join{at, memory, edge}; }

    // From 0 around a join, and for `after` seconds behind it, where both conversions have to play the same, to 1.
    double away(double after) const noexcept {
        double v = 1.0;
        for (const auto& j : joins) {
            if (!j) continue;
            const double t = static_cast<double>(due - origin - j->at) / rate;
            // Both conversions must run evenly across the entire overlap, including the transport filter tails.
            const double overlap = static_cast<double>(j->edge) / rate;
            const double extra = overlap > STILL_BEFORE ? overlap : 0.0;
            const double d = (t < 0.0 ? -t - STILL_BEFORE - static_cast<double>(j->memory) / rate : t - after) - extra;
            v *= fade(d / RISE);
        }
        return v;
    }

    std::array<double, 3> next() noexcept {
        if ((ticks++ & 65535U) == 0U) for (auto& o : osc) o.norm();
        scrape = scrape * scrape_pole + scrape_gain * rng[2].white();
        double s = scrape;
        for (size_t i = 0; i < osc.size(); ++i) s += swing[i] * osc[i].tick();
        const double share = grain_gain * away(EVEN_AFTER);
        const auto uneven = [&](size_t ch) { return 1.0 + share * grain[ch].tick(rng[ch].white()); };
        return {std::clamp(s * away(STILL_AFTER), -reach, reach), uneven(0), uneven(1)};
    }

    // For the `frames` that start at frame `first`.
    void prepare(int64_t first, size_t frames) {
        if (!on) return;
        block_at = first;
        if (shift.size() < frames + 1) {
            shift.resize(frames + 1);
            for (auto& l : level) l.resize(frames);
        }
        const auto now = [&](size_t k) { return from[k] + (to[k] - from[k]) * static_cast<double>(phase) / STEP; };
        for (size_t i = 0; i < frames; ++i, ++phase) {
            if (phase == STEP) {
                from = to;
                due = first + static_cast<int64_t>(i) + STEP;
                to = next();
                phase = 0;
            }
            shift[i] = now(0);
            for (size_t ch = 0; ch < 2; ++ch) level[ch][i] = now(1 + ch);
        }
        shift[frames] = now(0);
    }

    // The hiss of `n` frames, the first of which is number `first` of the prepared ones; false if there is none.
    bool hiss_of(size_t ch, double* out, size_t n, size_t first) noexcept {
        const int64_t at = block_at + static_cast<int64_t>(first), end = at + static_cast<int64_t>(n);
        if (!on || end <= (hiss_from & ~int64_t{255}) || at >= hiss_until) return false; // begins alike in blocks of any size
        hiss[ch].make(out, n);
        const auto ramp = static_cast<int64_t>(rate * HISS_FADE);
        if (at >= hiss_from + ramp && end <= hiss_until - ramp) return true;
        for (size_t i = 0; i < n; ++i) {
            const int64_t f = at + static_cast<int64_t>(i);
            out[i] *= fade(static_cast<double>(std::min(f - hiss_from, hiss_until - f)) / static_cast<double>(ramp));
        }
        return true;
    }
};

} // namespace brand_dsp
