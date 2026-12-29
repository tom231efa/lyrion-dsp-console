#pragma once

#include "shellac_record.hpp"
#include <utility>

namespace brand_dsp::shellac {

using tt_ext::Rng;

// A lateral groove. Each flank displaces the point of contact by +/- k*v seconds,
// k = tip radius / (sqrt(2) * surface speed squared), due to the 45 degree walls.
// Averaging the two velocities cancels the even terms and leaves v + k^2/6 (v^3)''.
// Third harmonic 3/16 (r omega V / u^2)^2 (RDH4 p.758). The bounded continuation
// as curvature approaches that of the tip is inferred.
struct Trace {
    double k2 = 0, prev = 0, here = 0;

    void configure(double rate, double tip_um, double speed_mps) {
        const double k = 1e-8 * tip_um * rate / (speed_mps * speed_mps); // v is in cm/s
        k2 = 0.5 * k * k;
    }

    double tick(double next) noexcept {
        const double curvature = k2 * (here * here - prev * next);
        const double d = prev * prev * prev - 2 * here * here * here + next * next * next;
        const double out = here + (k2 / 6) * d / std::sqrt(1 + curvature * (0.9 + 0.35 * curvature));
        prev = here;
        here = next;
        return out;
    }
};

// No cumulative clock error: integrate each speed component analytically, in samples.
// The eccentricity produces a fractional peak speed error e/r once per turn.
struct Motion {
    struct Line { tt_ext::Osc wave; double excursion; };
    std::vector<Line> lines;
    int reach = 0, step = 0, phase = 0;
    double current = 0, slope = 0;
    uint32_t ticks = 0;

    void add(double rate, double hz, double peak, double angle) {
        const double amplitude = peak * rate / (2 * PI * hz);
        lines.push_back({tt_ext::Osc(hz, rate / step, angle), amplitude});
        reach += static_cast<int>(std::ceil(amplitude));
    }

    void configure(double fs, double turn, double amount, double eccentricity, double drift, double flutter, tt_ext::U seed) {
        if (!amount) return;
        Rng angles(seed, 340);
        step = 16;
        const auto line = [&](double hz, double peak) { add(fs, hz, peak * amount, 2 * PI * angles.u()); };
        line(turn, eccentricity);
        line(turn * 2, 0.12 * eccentricity);
        // Inferred: governor drift and flutter do not lock to the spindle.
        line(0.19 + 0.08 * angles.u(), 0.63 * drift);
        line(0.37 + 0.12 * angles.u(), 0.37 * drift);
        line(7 + angles.u(), 0.52 * flutter);
        line(11 + 2 * angles.u(), 0.31 * flutter);
        line(22 + 3 * angles.u(), 0.17 * flutter);
    }

    double position() noexcept {
        if (phase == 0) {
            double next = 0;
            for (auto& l : lines) {
                if ((ticks & 65535U) == 0U) l.wave.norm();
                next += l.wave.tick() * l.excursion;
            }
            slope = (next - current) / step;
            ++ticks;
            phase = step;
        }
        --phase;
        current += slope;
        return current;
    }
};

// Besides the independent grain, there are marks that reach a neighbouring turn,
// and scratches crossing several. Store only what the needle will meet again.
struct Surface {
    struct Site { double grain = 0, repeat = 0; };
    std::vector<Site> track;
    std::vector<double> tail;
    size_t at = 0, pos = 0;
    Rng dust, grit, scratch;
    double rate = 0, hiss = 0, crackle = 0;
    double gap = 0, level = 0, spacing = 0, undulation = 0;
    double median = 0, sigma = 0, repeat = 0;
    int next = 0, mark = 0, turns = 0;
    tt_ext::Osc swish{0, 1, 0}, ripple{0, 1, 0};
    std::vector<SectionD> shape;
    SectionD clicks, top;
    // 52 George Blood transfers: unclicked 100 Hz to 5 kHz bed relative to the loudest
    // 50 ms of programme. The reference passage at 0.125 full scale RMS is inferred
    // for a -14 LUFS stereo master. No gain following, even in digital silence.
    struct Pressing { double below, swish_db, median_db, sigma_db, repeat; };
    void configure(double fs, double turn, Era era, double full, double noise, double ticks, tt_ext::U seed) {
        if (noise == 0 && ticks == 0) return;
        // The log-normal marks and turn statistics fit 90 segments of the Gramophone
        // Record Noise Dataset. Scratch strength, decay and inter-turn grain mix inferred.
        const Pressing p = era == Era::Acoustic ? Pressing{27, 3.6, 4, 9.6, 0.16}
                         : era == Era::Orthophonic ? Pressing{30, 2.3, 9.5, 7.6, 0.08}
                         : Pressing{37, 3.9, 10, 7.7, 0.08};
        rate = fs;
        track.resize(static_cast<size_t>(std::llround(fs / turn)));
        dust = Rng(seed, 341);
        grit = Rng(seed, 342);
        scratch = Rng(seed, 343);
        const tt_ext::FilterBuilder b{rate};
        // One-sided velocity density in cm/s/sqrt(Hz). Moir fig.7.7 and Scroggie
        // (Wireless World Nov.1939) figs.1-2: bass rise and shallow presence lift.
        shape = {b.hp(20), b.shelf(62, -10), b.bell(405, 1.1, -1.6), b.bell(5000, 0.65, 2.8), b.lp(29000)};
        const auto power = [&](double f) {
            const auto z = std::polar(1.0, -2 * PI * f / rate);
            Complex h = 1;
            for (const auto& s : shape) h *= s.gain(z);
            return std::norm(h);
        };
        double area = 0;
        for (double f = 105; f < 5000; f += 10) area += 10 * power(f);
        const double scale = 0.125 * full * db2lin(-p.below) / std::sqrt(area);
        if (noise > 0) {
            // Halving either noise control reduces it by about 10 dB (inferred).
            undulation = p.swish_db * (0.5 * std::log(10.0) / 20) / std::hypot(1.0, 0.35);
            hiss = scale * std::sqrt(0.5 * rate) * std::pow(noise, 1.6);
            swish = tt_ext::Osc(turn, rate, 2 * PI * grit.u());
            ripple = tt_ext::Osc(turn * 2, rate, 2 * PI * grit.u());
        }
        if (ticks > 0) {
            // Preserve impulse area on either side of the 44.1 kHz measurements.
            crackle = scale * std::sqrt(power(1000) * 22050.0) * rate / 44100 * std::pow(ticks, 1.6);
            gap = rate / 450;
            spacing = 12 * rate; // inferred spacing between scratches
            median = p.median_db;
            sigma = p.sigma_db;
            repeat = p.repeat;
            next = 1 + static_cast<int>(-gap * std::log(dust.u()));
            mark = 1 + static_cast<int>(spacing * scratch.u());
            tail.resize(std::bit_ceil(static_cast<size_t>(0.061 * rate)));
            clicks = b.hp(280);
            top = b.lp2(15800, 0.7);
        }
    }


    // Moliner & Välimäki, DAFx 2022 §2.3: a short break in contact followed by
    // a falling, damped note. Each encounter has a different impulse and tail.
    double scratch_hit() noexcept {
        if (!turns) {
            turns = 4 + static_cast<int>(6 * scratch.u());
            level = (scratch.u() < 0.5 ? -1 : 1) * (24 + 20 * scratch.u());
        }
        --turns;
        mark = static_cast<int>(track.size());
        if (!turns) mark += static_cast<int>(spacing * (0.25 + 1.5 * scratch.u()));
        const double pulse = level * (0.65 + 0.7 * scratch.u());
        const double decay = std::exp(-1 / (0.013 * rate)), glide = std::exp(-1 / (0.008 * rate));
        double a = pulse * 0.003, extra = 100 + 90 * scratch.u(), angle = -0.25 * PI;
        for (size_t j = 0; j < static_cast<size_t>(rate * 0.06); ++j) {
            tail[(pos + j) & (tail.size() - 1)] += a * std::sin(angle);
            a *= decay;
            angle += (2 * PI / rate) * (45 + extra);
            extra *= glide;
        }
        return pulse;
    }

    // Gramophone Record Noise Dataset (Moliner & Välimäki 2022), ninety excerpts:
    // cumulative rate above 8/16/32/64 times the robust RMS is 52/11/1.8/0.12 per
    // second. Random polarity, main lobe <= 23 us, median span to -20 dB 0.32 ms.
    double strike() noexcept {
        next = 1 + static_cast<int>(-gap * std::log(dust.u()));
        const double r = std::sqrt(-2 * std::log(dust.u())), phi = 2 * PI * dust.u();
        const double height = db2lin(std::min(38.5, median + sigma * r * std::cos(phi))) * (dust.u() < 0.5 ? 1 : -1);
        const double length = std::clamp(0.00032 * std::exp(1.05 * r * std::sin(phi)), 0.000045, 0.004) * rate;
        for (int j = 1; j <= 4; ++j) {
            const size_t dt = 1 + static_cast<size_t>(length * (j - 0.7 * dust.u()) / 4);
            tail[(pos + dt) & (tail.size() - 1)] += height * (dust.u() < 0.5 ? 1 : -1) * (0.45 - 0.08 * j);
        }
        if (dust.u() < repeat) track[at].repeat = height * (0.7 + 0.6 * dust.u());
        return height;
    }

    void render(double* out, size_t n) noexcept {
        alignas(64) double bed[SymmetricHalfBand::MAX_IN], pops[SymmetricHalfBand::MAX_IN];
        for (size_t i = 0; i < n; ++i) {
            auto& spot = track[at];
            if (hiss > 0) {
                spot.grain = 0.16 * spot.grain + std::sqrt(1 - 0.16 * 0.16) * grit.white();
                bed[i] = spot.grain * (1 + undulation * (swish.tick() + 0.35 * ripple.tick()));
            }
            if (crackle > 0) {
                double pulse = std::exchange(spot.repeat, 0);
                if (--next <= 0) pulse += strike();
                if (--mark <= 0) pulse += scratch_hit();
                pops[i] = top.tick(clicks.tick(pulse + std::exchange(tail[pos], 0)));
                pos = (pos + 1) & (tail.size() - 1);
            }
            if (++at == track.size()) {
                at = 0;
                swish.norm();
                ripple.norm();
            }
        }
        if (hiss > 0) {
            run_sections(shape, bed, n);
            for (size_t i = 0; i < n; ++i) out[i] = hiss * bed[i];
        } else std::fill_n(out, n, 0);
        if (crackle > 0) for (size_t i = 0; i < n; ++i) out[i] += crackle * pops[i];
    }
};

} // namespace brand_dsp::shellac
