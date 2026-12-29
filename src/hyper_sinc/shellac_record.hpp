#pragma once

#include "turntable_defects.hpp"

namespace brand_dsp::shellac {

enum class Era { Acoustic, Orthophonic, Radio };
using Complex = std::complex<double>;
using tt_ext::db2lin;

// Constant sound pressure to groove velocity, or constant velocity to sound pressure. Bell Q is the
// geometric mean of pole and zero Q. The panel evaluates the same sections at the same internal rate.
struct Curve {
    tt_ext::FilterBuilder at;
    std::vector<SectionD> sections;
    double scale = 1.0;

    void bell(double hz, double q, double db) {
        sections.push_back(at.bell(hz, q * db2lin(db * 0.5), db));
    }
    void shelf(double hz, double db) {
        const LD t = at.a(hz) * db2lin(db * 0.5);
        sections.emplace_back(make_bq1_from_u(t, db2lin(db), t, 1));
    }
    void hp(double hz, double q) {
        const LD t = at.a(hz);
        sections.emplace_back(make_bq2_from_u(0, 0, 1, t * t, t / q, 1));
    }
    void lowpass(double hz, int order) {
        for (int i = order / 2; i > 0; --i) {
            sections.push_back(at.lp2(hz, 0.5 / std::sin(PI * (i - 0.5) / order)));
        }
    }
    // At low output rates the harmonics can land right on the Nyquist edge of the last half-band.
    // Chebyshev I, 0.003 dB ripple up to 0.43 fs and over 90 dB rejection by 0.5 fs.
    void guard(double fs) {
        constexpr int n = 28;
        const LD a = std::asinh(1 / std::sqrt(std::expm1(0.0003L * std::log(10.0L)))) / n;
        const LD w = at.a(0.43 * fs);
        for (int j = n / 2; j > 0; --j) {
            const LD angle = PI_LD * (j - 0.5L) / n;
            const LD re = w * std::sinh(a) * std::sin(angle), im = w * std::cosh(a) * std::cos(angle);
            const LD p = re * re + im * im;
            sections.emplace_back(make_bq2_from_u(p, 0, 0, p, 2 * re, 1));
        }
        normalise();
    }
    double power(Complex z) const noexcept {
        double p = scale * scale;
        for (const auto& b : sections) p *= std::norm(b.gain(z));
        return p;
    }
    void normalise() noexcept { scale /= std::sqrt(power(std::polar(1.0, -2 * PI * 1000 / at.H))); }
    void run(double* x, size_t n) noexcept {
        run_sections(sections, x, n);
        for (size_t i = 0; i < n; ++i) x[i] *= scale;
    }
};

struct Recorder {
    Curve record;
    double stroke = 0.0, leak = 0.0, displacement = 0.0;
    double attack = 0.0, release = 0.0, envelope = 0.0, reduction = 0.0;
    bool limiter = false;

    void configure(double fs, Era era) {
        auto& c = record;
        c.at.H = fs;
        if (era == Era::Acoustic) {
            // Envelope of Weege et al., DAGA 2018 pp.1707-10, Brock-Nannestad, SMAC 83 fig.4,
            // Wilson & Webb (1929) fig.16a, Vollmer & Bolles (2024) fig.11 and Ashby (2019) fig.3c.
            // Above 3 kHz inferred. Do not smooth across the steep 250-315 Hz transition.
            c.hp(381.02, 1.068);
            c.bell(250.95, 0.9677, -11.47);
            c.bell(331.18, 2.701, 5.45);
            c.bell(1578.94, 1.2552, -4.38);
            c.sections.push_back(c.at.lp2(2802.58, 1.263));
            c.sections.push_back(c.at.lp2(1555.2, 0.5979));
            // Patti (1906), SMAC 83 p.108: ripples zero-mean in dB, 300-2500 Hz. Loaded Q
            // inferred from DAGA fig.6. Radial null inferred from missing notes (Copeland p.268).
            c.bell(387, 12, 2.68);
            c.bell(444, 10, -3.12);
            c.bell(519, 10, 6.41);
            c.bell(614, 8, -4.44);
            c.bell(722, 12, 2.06);
            c.bell(817, 10, -3.63);
            c.bell(912, 11, 5.9);
            c.bell(978, 13, -2.25);
            c.bell(1091, 11, 4.55);
            c.bell(1204, 10, -6.32);
            c.bell(1275, 11, 6.58);
            c.bell(1393, 10, -2.96);
            c.bell(2343, 15, -4.8);
        } else if (era == Era::Orthophonic) {
            // Moyer, Audio Engineering July 1953 fig.4 A (including the microphone). Above
            // 4.4 kHz, slope inferred between the drawn edge and Maxfield & Harrison fig.14.
            c.hp(125.49, 0.4958);
            c.bell(142.25, 3.089, 2.9);
            c.bell(477.29, 2.2362, -1.08);
            c.shelf(4581.97, 14);
            c.bell(1589.73, 1.0042, 1.18);
            c.bell(6771.33, 1.1263, 7.04);
            c.lowpass(4420, 6);
        } else {
            // Moyer fig.4 C: RCA from 1938, including pre-emphasis and the 8.5 kHz filter.
            c.sections.push_back(c.at.hp(608.35));
            c.bell(322.34, 0.753, 1.11);
            c.shelf(3157.64, 10.21);
            c.bell(5825.15, 2.3028, 1.22);
            c.bell(8562.77, 7.6435, 6.07);
            c.bell(9399.39, 5.5725, -11.1);
            c.lowpass(8480, 10);
        }
        c.normalise();
        // JSMPE 22 (1934) p.181: +/-2 mil. Integrate cm/s in units of 50.8 um, leaking
        // below 8 Hz. Compliance near that excursion inferred.
        stroke = 1e4 / (fs * 50.8);
        leak = -std::expm1(-2 * PI * 8 / fs);
        // Copeland §11.6 p.239: no electronic limiting until 1936. RDH4 pp.682-3: 1-2 ms,
        // 0.5-1.5 s recovery. Inferred exponential times to recover 99% in one second.
        limiter = era == Era::Radio;
        attack = -std::expm1(-1 / (0.0015 * fs));
        release = -std::expm1(-4.6 / fs);
    }

    void cut(double* x, size_t n) noexcept {
        record.run(x, n);
        for (size_t i = 0; i < n; ++i) {
            double v = x[i];
            if (limiter) {
                // Inferred onset at 14 cm/s peak. Smooth the rectified signal before a
                // fourth-power knee. Bound gain reduction at 6 dB (RDH4 pp.682-3).
                envelope += attack * (v * v / (0.5 * 14 * 14) - envelope);
                const double square = envelope * envelope;
                const double over = std::sqrt(std::sqrt(std::sqrt(1 + square * square))) - 1;
                reduction += (over > reduction ? attack : release) * (std::min(1.0, over) - reduction);
                v /= 1 + reduction;
            }
            const double d = stroke * v - leak * displacement;
            const double mid = displacement + 0.5 * d;
            displacement += d;
            // Slope of a bounded displacement curve, virtually flat well inside the groove.
            const double u = mid * mid;
            v /= 1 + u * u;
            // RDH4 p.769: below 2% on transcription masters. Moyer pp.19-22: 2-3%
            // full-level intermodulation. Inferred soft saturation of the cutter.
            x[i] = v / std::sqrt(1 + 0.00025 * v * v);
        }
    }
};

} // namespace brand_dsp::shellac
