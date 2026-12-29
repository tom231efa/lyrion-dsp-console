#pragma once

#include "stage2_limiter.hpp"

// The four converters. Each one is a particular machine with published measurements:
// - tda1541a  : Philips CD960 (SAA7220 4x filter + TDA1541A). Hi-Fi News lab report: distortion against level, low-level
//               linearity, response, S/N; SAA7220 data sheet (April 1987) fig. 16 for the filter; TDA1541A data sheet for
//               the crosstalk.
// - pcm63k    : Burr-Brown PCM63P-K and DF1700 8x filter (data sheets) with the output stage and the noise of a Theta
//               DS Pro Generation III (Stereophile, October 1992).
// - holo_may  : Holo Audio May Level 3 (Stereophile, August 2020, Audio Precision SYS2722).
// - msb_select: MSB Premier (Hi-Fi News, August 2019). No measurement of the Select or the Reference has been published.
namespace r2r {
using C = std::complex<double>;
constexpr double pi = std::numbers::pi;

struct Model {
    const char* id;
    int bits;
    bool halves;        // one ladder for each polarity instead of one for the whole range
    double f0, b, f1;   // output stage 1 / ((1 + j b f/f0 - (f/f0)^2) (1 + j f/f1))
    double a2, a3;      // curvature of the output stage at full scale
    double white, pink; // noise in dB below a full-scale sine: white from 20 Hz to 20 kHz, pink per third of an octave
    double cross, cross20; // crosstalk in dB: at every frequency, and rising with frequency up to this at 20 kHz
    int oversampling, top_rate; // of the digital filter: it does less with a faster input
    bool saturates;     // the filter fills the whole word, so peaks between two samples are cut off at full scale
};

constexpr double none = -400.0;
constexpr Model models[] = {
    {"tda1541a",   16, false, 50930.0,  1.447,   46540.0,  4.0e-6,  4.0e-6,   -109.6, none,   -98.0, none,   4, 192000, true},
    {"pcm63k",     20, true,  285000.0, 1.7321,  420000.0, 0.0,     0.0,      -112.6, -125.3, -128.0, -118.5, 8, 384000, true},
    {"holo_may",   24, false, 52448.7,  1.68444, 420000.0, 1.73e-6, 2.86e-6,  -131.3, none,   none,  -115.0, 8, 384000, false},
    {"msb_select", 24, true,  500000.0, 1.7321,  500000.0, 0.0,     5.419e-5, -105.7, none,   none,  none,   8, 384000, false},
};

// How far each bit is from its nominal weight, in steps of the ladder, lowest bit first. Fitted to the published
// distortion at all levels together with the published gain at low levels.
constexpr double tda1541a_bits[2][16] = {
    {0.033, 0.048, -0.022, -0.062, 0.028, 0.074, -0.147, 0.118, -0.22, 0.181, -0.239, -0.068, 0.231, -0.039, -0.097, 0.038},
    {0.034, 0.048, -0.024, -0.061, 0.025, 0.079, -0.146, 0.124, -0.22, 0.185, -0.244, -0.121, 0.167, -0.186, -0.313, -0.463},
};
constexpr double pcm63k_bits[2][2][19] = { // every code is above the one before it (data sheet, "Monotonicity")
    {{-0.109, -0.608, 0.418, -0.456, 0.917, -0.688, -1.137, 0.411, -2.102, 1.684, -1.698, -2.039, -1.087, 0.105, -1.371, -0.307, -3.208, -3.679, 4.787},
     {-0.352, -0.326, 0.275, -0.192, 0.681, -0.01, -0.774, 0.756, -0.758, 1.063, -0.426, -0.826, -0.497, -0.787, -0.292, -3.314, -3.165, -3.11, 3.786}},
    {{-0.39, -0.158, 0.417, -0.362, 0.728, -0.602, -0.306, 0.296, -1.227, 1.625, -0.506, -1.334, -0.532, -0.861, 0.683, -2.586, -1.938, -3.027, 5.328},
     {-0.516, -0.284, 0.552, -0.363, 0.725, -0.639, -1.374, 0.467, -1.048, 1.96, -1.353, -0.953, -0.439, -1.913, -0.346, -1.094, -5.091, -3.574, 3.206}},
};
constexpr double holo_may_bits[5] = {9.61, 28.4, 45.85, 69.4, 153.27}; // bits 19 to 23
constexpr double msb_bits[15] = {-0.2, -0.1, -0.2, -0.1, -0.5, -0.1, -2.4, 23.7, 12.3, 7.6, -27.4, 121.2, 219.2, 471.3, 1028.5}; // bits 8 to 22

inline double bit_error(int id, int channel, int half, int bit) noexcept {
    const size_t c = static_cast<size_t>(channel), h = static_cast<size_t>(half);
    if (id == 0) return bit < 16 ? tda1541a_bits[c][bit] : 0.0;
    if (id == 1) return bit < 19 ? pcm63k_bits[c][h][bit] : 0.0;
    if (id == 2) return bit >= 19 ? holo_may_bits[bit - 19] : 0.0;
    return bit >= 8 && bit < 23 ? msb_bits[bit - 8] : 0.0;
}

// `out` is the output stage setting: 0.5 is the machine, 0 leaves the second-order network alone.
inline C output_stage(const Model& m, double f, double out) noexcept {
    const double u = f / m.f0;
    return 1.0 / (C(1.0 - u * u, m.b * u) * C(1.0, 2.0 * out * f / m.f1));
}
inline double output_stage_delay(const Model& m, double out) noexcept {
    return (m.b / m.f0 + 2.0 * out / m.f1) / (2.0 * pi);
}

inline double kaiser(double x, double beta) noexcept { // x from -1 to 1, 1 / I0(beta) at the ends
    return bessel_i0(beta * std::sqrt(std::max(0.0, 1.0 - x * x))) / bessel_i0(beta);
}

// SAA7220: half of the 120 coefficients, from the centre outwards. Its output is cut off to 16 bits without dither and lies
// 5 % of full scale off centre; the gain leaves room for peaks between two samples.
constexpr int saa7220[60] = {
    1659, 1321, 767, 190, -231, -395, -316, -100, 115, 223, 192, 65, -73, -149, -132,
    -46, 52, 108, 97, 35, -38, -80, -73, -26, 29, 61, 55, 20, -22, -46,
    -42, -15, 16, 34, 31, 11, -12, -26, -23, -9, 9, 19, 18, 7, -6,
    -14, -13, -5, 4, 9, 8, 2, -4, -6, -5, -2, 1, 1, 9, 2,
};
constexpr double saa7220_gain = 6522.0 / 8192.0, saa7220_offset = 1638.0;

struct DigitalFilter {
    std::vector<double> taps; // at `ticks` per input sample; the sum is `ticks`
    double delay = 0.0;       // of low frequencies, in ticks
    bool compensates = false; // rises towards 20 kHz by what the output stage loses there
};

// The filter that follows from |H| with the least delay.
inline void make_minimum_phase(std::vector<double>& h) {
    constexpr int N = 1 << 15;
    std::vector<C> a(N / 2 + 1);
    std::vector<double> x(N, 0.0);
    std::copy(h.begin(), h.end(), x.begin());
    const auto spectrum = reinterpret_cast<fftw_complex*>(a.data());
    fftw_plan there = fftw_plan_dft_r2c_1d(N, x.data(), spectrum, FFTW_ESTIMATE);
    fftw_plan back = fftw_plan_dft_c2r_1d(N, spectrum, x.data(), FFTW_ESTIMATE);
    if (!there || !back) throw std::runtime_error("R2R FFTW plan creation failed");
    fftw_execute(there);
    for (auto& v : a) v = std::log(std::max(std::abs(v), 1e-7)) / static_cast<double>(N);
    fftw_execute(back);
    for (int i = 1; i < N / 2; ++i) x[static_cast<size_t>(i)] *= 2.0;
    std::fill(x.begin() + N / 2 + 1, x.end(), 0.0);
    fftw_execute(there);
    for (auto& v : a) v = std::exp(v) / static_cast<double>(N);
    fftw_execute(back);
    fftw_destroy_plan(there);
    fftw_destroy_plan(back);
    std::copy_n(x.begin(), h.size(), h.begin());
}

inline DigitalFilter design_filter(int id, int rate, int ticks) {
    DigitalFilter f;
    auto& h = f.taps;
    if (id == 0 && ticks == 4 && rate <= 48000) {
        for (int i = 59; i >= 0; --i) h.push_back(saa7220[i]);
        for (int v : saa7220) h.push_back(v);
        f.compensates = true;
    } else {
        // DF1700 (also for the rates the SAA7220 does not know): 0.4535 to 0.5465 of the sample rate, more than 110 dB.
        double cut = 1.0, half = 40.0, beta = 11.7;
        if (id == 2) cut = 0.98906845, half = 50.9501745, beta = 13.28016764; // Holo May: response, impulse response
        if (id == 3) {
            half = 47.5;
            beta = 13.9;
            // Hi-Fi News, Premier lab report and Discrete "Prime Time" inset. The -1 dB
            // frequencies (27/30 kHz) include the hold and output stage. No curve at other rates.
            if (rate == 96000) cut = 2.0 * 28536 / rate;
            if (rate == 192000) cut = 2.0 * 33103 / rate;
        }
        const int n = static_cast<int>(std::floor(half * ticks));
        for (int i = -n; i <= n; ++i) {
            const double t = static_cast<double>(i) / ticks;
            h.push_back(sinc_norm(cut * t) * kaiser(t / half, beta));
        }
        if (id == 2) make_minimum_phase(h);
    }
    double sum = 0.0, moment = 0.0;
    for (size_t i = 0; i < h.size(); ++i) {
        sum += h[i];
        moment += static_cast<double>(i) * h[i];
    }
    for (double& v : h) v *= ticks / sum;
    f.delay = moment / sum;
    return f;
}

} // namespace r2r
