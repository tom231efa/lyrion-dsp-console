#pragma once

// Linear sound-field stage at the input rate. Every effect here is symmetric between the channels, so it is
// diagonal in mid/side: the stage designs one mid and one side response and runs them as a 2x2 convolution.
//   Crosstalk cancellation   RACE (Glasgal & Miller) or a constant-regularised inverse (Kirkeby & Nelson)
//   Stereo field             Blumlein/Gerzon bass shuffler, phantom-centre tone (Gunnarsson 2024)
//   Loudspeaker phase        inverse all-pass of Linkwitz-Riley crossovers and of a sealed/vented box
//   Headphone target         the sections of a correction curve, which the command line gives (see headphones/)

#include "brir_convolver.hpp"
#include <array>
#include <complex>
#include <span>
#include <string>
#include <vector>

namespace field {

using brir::Cplx;
using brir::CVec;
using brir::kPi;
using brir::Vec;

struct Crossover {
    double hz = 0.0;
    int order = 4; // Linkwitz-Riley 2, 4 or 8
};

struct Band {
    char type; // 'L' low shelf, 'P' peaking, 'H' high shelf
    double hz, gain_db, q;
};

struct Params {
    int xtc_mode = 0; // 0 off, 1 regularised, 2 race
    double xtc_span_deg = 30.0;
    double xtc_strength = 0.0;
    double xtc_sine = 0.0; // of half the angle; set by Stage::configure
    double bass_width_db = 0.0;
    double centre_tone = 0.0;
    std::vector<Crossover> crossovers;
    int box = 0; // 0 none, 1 sealed, 2 vented (fourth-order Butterworth alignment)
    double box_hz = 40.0;
    double box_q = 0.707;
    std::vector<Band> headphone; // sections of the correction for a headphone
    double headphone_strength = 1.0;
    double headphone_bass_db = 0.0;

    bool xtc_on() const noexcept { return xtc_mode != 0 && xtc_strength > 0.0; }
    bool stereo_on() const noexcept { return bass_width_db > 0.0 || centre_tone > 0.0; }
    bool phase_on() const noexcept { return !crossovers.empty() || box != 0; }
    bool headphone_on() const noexcept { return (!headphone.empty() && headphone_strength > 0.0) || headphone_bass_db > 0.0; }
    bool active() const noexcept { return xtc_on() || stereo_on() || phase_on() || headphone_on(); }
    // Filters that act ahead of time need a modelling delay.
    bool needs_lookahead() const noexcept { return xtc_on() || stereo_on() || phase_on(); }
};

// RBJ audio-EQ-cookbook section evaluated at z^-1.
inline Cplx rbj(const Band& b, double fs, Cplx z1) noexcept {
    const double a = std::pow(10.0, b.gain_db / 40.0), w = 2.0 * kPi * std::min(b.hz, 0.49 * fs) / fs;
    const double c = std::cos(w), al = std::sin(w) / (2.0 * b.q), sq = 2.0 * std::sqrt(a) * al;
    double n0, n1, n2, d0, d1, d2;
    if (b.type == 'P') {
        n0 = 1.0 + al * a; n1 = -2.0 * c; n2 = 1.0 - al * a;
        d0 = 1.0 + al / a; d1 = -2.0 * c; d2 = 1.0 - al / a;
    } else {
        const double s = b.type == 'L' ? 1.0 : -1.0;
        n0 = a * ((a + 1.0) - s * (a - 1.0) * c + sq);
        n1 = s * 2.0 * a * ((a - 1.0) - s * (a + 1.0) * c);
        n2 = a * ((a + 1.0) - s * (a - 1.0) * c - sq);
        d0 = (a + 1.0) + s * (a - 1.0) * c + sq;
        d1 = -s * 2.0 * ((a - 1.0) + s * (a + 1.0) * c);
        d2 = (a + 1.0) + s * (a - 1.0) * c - sq;
    }
    return (n0 + z1 * (n1 + z1 * n2)) / (d0 + z1 * (d1 + z1 * d2));
}

// Seconds in which the sections of a correction die away by 70 dB. Above 20 Hz a filter of that length keeps within 0.04 dB
// of them up to a Q of 4, and within 0.15 dB at a Q of 10. In a power below 1 the zeros of a section ring as its poles do.
inline double decay(const Params& p) noexcept {
    const auto resonance = [](double hz, double q) {
        return 3.5 * std::numbers::ln10 / (2.0 * kPi * hz) * (q > 0.5 ? 2.0 * q : (1.0 + std::sqrt(1.0 - 4.0 * q * q)) / (2.0 * q));
    };
    double longest = 0.0;
    for (const auto& b : p.headphone) {
        const double a = std::pow(10.0, b.gain_db / 40.0), r = b.type == 'L' ? 1.0 / std::sqrt(a) : std::sqrt(a);
        const double poles = b.type == 'P' ? resonance(b.hz, b.q * a) : resonance(b.hz * r, b.q);
        const double zeros = b.type == 'P' ? resonance(b.hz, b.q / a) : resonance(b.hz / r, b.q);
        longest = std::max({longest, poles, p.headphone_strength < 1.0 ? zeros : 0.0});
    }
    return p.headphone_strength > 0.0 ? longest : 0.0;
}

// Phase of a digital section with poles from s^2 + s/q + 1 (bilinear, pre-warped at hz): numerator over denominator,
// where the numerator mirrors the poles (all-pass) or sits at DC (high-pass). Returned as a unit-modulus factor.
inline Cplx section_phase(double hz, double q, double fs, double f, bool highpass) noexcept {
    const double r = std::tan(kPi * std::min(f / fs, 0.4999999)) / std::tan(kPi * std::min(hz / fs, 0.49));
    const Cplx s(0.0, r);
    const Cplx den = s * s + s / q + 1.0;
    const Cplx num = highpass ? s * s : s * s - s / q + 1.0;
    const Cplx h = num / den;
    const double m = std::abs(h);
    return m > 1e-300 ? h / m : Cplx{highpass ? -1.0 : 1.0, 0.0};
}

inline Cplx first_order_allpass(double hz, double fs, double f) noexcept {
    const double r = std::tan(kPi * std::min(f / fs, 0.4999999)) / std::tan(kPi * std::min(hz / fs, 0.49));
    return Cplx(1.0, -r) / Cplx(1.0, r);
}

// Excess phase of the summed Linkwitz-Riley crossover (one driver inverted for second order).
inline Cplx crossover_phase(const Crossover& x, double fs, double f) noexcept {
    switch (x.order) {
        case 2: return first_order_allpass(x.hz, fs, f);
        case 8: return section_phase(x.hz, 0.541196100146197, fs, f, false) * section_phase(x.hz, 1.306562964876377, fs, f, false);
        default: return section_phase(x.hz, std::numbers::sqrt2 / 2.0, fs, f, false);
    }
}

inline Cplx box_phase(const Params& p, double fs, double f) noexcept {
    if (p.box == 1) return section_phase(p.box_hz, p.box_q, fs, f, true);
    return section_phase(p.box_hz, 0.541196100146197, fs, f, true) * section_phase(p.box_hz, 1.306562964876377, fs, f, true);
}

inline double smooth_step(double x) noexcept {
    x = std::clamp(x, 0.0, 1.0);
    return x * x * (3.0 - 2.0 * x);
}

// The far ear against the near ear for a loudspeaker off centre: level loss (dB) and delay (us) per unit sine of its
// angle, ten nodes per decade from 200 Hz to 8 kHz. Mean of 114 measured heads at 5 to 35 degrees: SADIE II (20) and
// HUTUBS with FABIAN (94), each laboratory weighted equally. See THIRD_PARTY_NOTICES.md.
constexpr std::array<double, 17> kFarEarLossDb = {2.1, 2.4, 3.5, 5.7, 8.8, 8.9, 11.6, 19.0, 9.7, 11.8, 16.5, 16.3, 15.3, 20.4, 22.4, 28.5, 24.7};
constexpr std::array<double, 17> kFarEarDelayUs = {842, 859, 875, 859, 752, 672, 780, 513, 508, 567, 553, 501, 526, 511, 506, 501, 497};

// Loss (dB) and delay (s) at a frequency given as its binary logarithm.
inline std::pair<double, double> far_ear(double octave, double sine) noexcept {
    const double pos = std::clamp(octave * (10.0 * std::numbers::ln2 / std::numbers::ln10) - 23.0, 0.0, 16.0);
    const size_t i = std::min(static_cast<size_t>(pos), kFarEarLossDb.size() - 2);
    const double t = pos - static_cast<double>(i);
    const auto at = [&](const auto& v) { return sine * ((1.0 - t) * v[i] + t * v[i + 1]); };
    return {at(kFarEarLossDb), 1e-6 * at(kFarEarDelayUs)};
}

// Mid and side responses without the modelling delay.
inline std::pair<Cplx, Cplx> response(const Params& p, double fs, double f) noexcept {
    Cplx mid{1.0, 0.0}, side{1.0, 0.0};
    // Head shadow is weak in the bass and differs between people in the treble, so the assumed path fades out at both ends.
    if (constexpr double kLowHz = 180.0, kHighHz = 5500.0; p.xtc_on() && f > kLowHz && f < 5.0 * kHighHz) {
        const bool race = p.xtc_mode == 2;
        const double beta = race ? 0.0 : 0.05; // constant over frequency; bounds the loudspeaker boost
        const double octave = std::log2(f), treble = f / kHighHz;
        const auto [loss_db, delay_s] = far_ear(octave, p.xtc_sine);
        // RACE needs a loss at every pass (Glasgal & Miller advise 2 to 4 dB), or the bass of the side signal runs away.
        const double loss = std::max(loss_db, race ? 1.5 : 0.0) * (std::numbers::ln10 / 20.0) + 0.5 * treble * treble;
        // s(2-s) makes up for the weaker far ear assumed above 1 kHz than before, which would leave partial strengths shallow.
        const double level = p.xtc_strength * (2.0 - p.xtc_strength) * smooth_step(octave - std::log2(kLowHz)) * std::exp(-loss);
        const Cplx path = std::polar(level, -2.0 * kPi * f * delay_s), m = 1.0 + path, s = 1.0 - path;
        // Equaliser common to both responses, the complex square root of m: it takes back half of the colour of a centred
        // sound, in dB, and leaves the separation at each frequency alone. Taking back all of it would colour hard-panned
        // sounds by the full amount instead.
        const double power = std::norm(m), re = std::sqrt(0.5 * (std::sqrt(power) + m.real()));
        const Cplx eq((1.0 + beta) * re, (1.0 + beta) * 0.5 * m.imag() / re);
        mid = eq * std::conj(m) / (power + beta);
        side = eq * std::conj(s) / (std::norm(s) + beta);
    }
    if (p.bass_width_db > 0.0) {
        const double k = std::pow(10.0, p.bass_width_db / 40.0), x = f / 600.0;
        side *= std::sqrt((x * x + k * k) / (x * x + 1.0 / (k * k)));
    }
    if (p.centre_tone > 0.0) {
        // Figures 4 and 17 of the paper. The common loss it finds in the bass of a centred sound is left out.
        constexpr std::array<double, 16> centre_hz = {630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 14000, 16000};
        constexpr std::array<double, 16> centre = {0, -0.2, -0.3, 0.1, -0.1, 0.5, 0.2, 0.15, -0.85, -1.6, -1.4, -0.4, -0.2, 0.8, -0.4, -1.1};
        constexpr std::array<double, 26> wide_hz = {315, 400, 500, 630, 800, 1000, 1100, 1250, 1600, 2000, 2250, 2500, 3150, 4000, 4400, 5000, 5550, 6300, 7200, 8000, 10000, 10900, 12500, 14000, 16000, 19000};
        constexpr std::array<double, 26> wide = {0, 0.3, -0.1, -0.5, -0.35, 0.5, 0.84, 0.9, 0, -1.2, -1.72, -1.65, -1.0, -2.0, -2.17, -1.8, -0.96, 0.5, 1.49, 1.6, 1.1, 0.8, -1.6, -2.9, -2.65, -1.71};
        mid *= std::pow(10.0, p.centre_tone * brir::room::log_interp(centre_hz, centre, std::max(f, 1.0)) / 20.0);
        side *= std::pow(10.0, p.centre_tone * brir::room::log_interp(wide_hz, wide, std::max(f, 1.0)) / 20.0);
    }
    if (p.phase_on()) {
        Cplx ph{1.0, 0.0};
        for (const auto& x : p.crossovers) ph *= crossover_phase(x, fs, f);
        if (p.box != 0) ph *= box_phase(p, fs, f);
        mid *= std::conj(ph);
        side *= std::conj(ph);
    }
    if (p.headphone_on()) {
        const Cplx z1 = std::polar(1.0, -2.0 * kPi * f / fs);
        Cplx h{1.0, 0.0};
        if (p.headphone_strength > 0.0) {
            // Each section turns the phase by less than 90 degrees, so a real power is still minimum phase.
            for (const auto& b : p.headphone) h *= std::pow(rbj(b, fs, z1), p.headphone_strength);
        }
        if (p.headphone_bass_db > 0.0) h *= rbj({'L', 105.0, p.headphone_bass_db, 0.70}, fs, z1);
        mid *= h;
        side *= h;
    }
    return {mid, side};
}

class Stage {
public:
    bool enabled = false;
    Params params{};
    size_t delay = 0; // input samples
    size_t length = 0;
    double peak_db = 0.0;

    void configure(const Params& p, int fs, size_t block, int threads) {
        enabled = false;
        params = p;
        params.xtc_sine = std::sin(p.xtc_span_deg * kPi / 360.0);
        delay = length = 0;
        peak_db = 0.0;
        if (!p.active()) return;
        rate_ = fs;
        const size_t n = length = std::bit_ceil(static_cast<size_t>(std::max(0.35, decay(p)) * fs));
        const size_t bins = n / 2 + 1;
        delay = p.needs_lookahead() ? n / 2 : 0;
        CVec spec[2] = {CVec(bins), CVec(bins)};
        double peak = 0.0;
        #pragma omp parallel for schedule(static) reduction(max:peak) // tens of thousands of bins, 2 us each
        for (size_t k = 0; k < bins; ++k) {
            auto [m, s] = response(params, fs, static_cast<double>(k) * fs / static_cast<double>(n));
            // Headroom for the loudest hard-panned tone. With crosstalk cancellation, full-scale tones equal in both
            // channels (in phase or in opposite polarity) can reach up to 5 dB more; the base headroom and the limiter
            // behind this stage cover those.
            peak = std::max(peak, 0.5 * (std::abs(m) + std::abs(s)));
            const double turn = delay ? ((k & 1) ? -1.0 : 1.0) : 1.0; // half a period: exp(-j pi k)
            spec[0][k] = m * turn / static_cast<double>(n);
            spec[1][k] = s * turn / static_cast<double>(n);
        }
        for (auto& v : spec) v.front() = v.front().real(), v.back() = v.back().real();
        if (!std::isfinite(peak)) throw std::invalid_argument("Sound-field stage has unbounded gain");
        peak_db = 20.0 * std::log10(std::max(1.0, peak));

        Vec time[2] = {Vec(n), Vec(n)};
        fftw_plan_with_nthreads(1);
        fftw_plan inv = fftw_plan_dft_c2r_1d(static_cast<int>(n), brir::raw_cplx(spec[0].data()), time[0].data(),
                                             FFTW_ESTIMATE | FFTW_UNALIGNED);
        if (!inv) throw std::runtime_error("Sound-field FFTW plan failed");
        for (int i = 0; i < 2; ++i) fftw_execute_dft_c2r(inv, brir::raw_cplx(spec[i].data()), time[i].data());
        fftw_destroy_plan(inv);

        const size_t edge = n / 16;
        for (size_t i = 0; i < edge; ++i) {
            const double w = 0.5 - 0.5 * std::cos(kPi * (static_cast<double>(i) + 0.5) / static_cast<double>(edge));
            for (auto& t : time) {
                t[n - 1 - i] *= w;
                if (delay) t[i] *= w;
            }
        }
        brir::IR ir;
        for (auto& v : ir) v.resize(n);
        for (size_t i = 0; i < n; ++i) {
            ir[0][i] = ir[3][i] = 0.5 * (time[0][i] + time[1][i]);
            ir[1][i] = ir[2][i] = 0.5 * (time[0][i] - time[1][i]);
        }
        mat_.init(ir, std::bit_floor(block), threads);
        interleaved_.assign(2 * block, 0.0);
        enabled = true;
    }

    std::pair<Cplx, Cplx> evaluate(double f) const noexcept { return response(params, rate_, f); }

    void process_block(double* left, double* right, size_t frames) {
        if (!enabled) return;
        for (size_t i = 0; i < frames; ++i) {
            interleaved_[2 * i] = left[i];
            interleaved_[2 * i + 1] = right[i];
        }
        mat_.process(interleaved_.data(), frames);
        for (size_t i = 0; i < frames; ++i) {
            left[i] = interleaved_[2 * i];
            right[i] = interleaved_[2 * i + 1];
        }
    }

    uint64_t recoveries() const noexcept { return mat_.recoveries; }

private:
    double rate_ = 0.0;
    brir::Matrix mat_;
    Vec interleaved_;
};

} // namespace field
