#pragma once

#include "dsd_loop.hpp"

// ============================================================
// Two short runs that tell a modulator that works from one that does not
//
// A file may keep every rule and still make a loop that runs away, or one that stays calm and hisses. So the loop gets a low tone
// for a fraction of a second, a quiet one and then one at full level, and what it adds up to 20 kHz is measured. That takes about
// 20 ms. It finds nearly every file that is wrong, but it does not prove that the loop holds with all music.
// ============================================================
struct DsdTrial {
    static constexpr double kMost = -90.0; // dB of full scale. A CD with dither has -93

    double error = -400.0; // of the worse run: all that is not the signal, up to 20 kHz, in dB of full scale
    bool stable;

    bool passed() const noexcept { return stable && error <= kMost; }

    explicit DsdTrial(const DsdCoefficients& c) : stable(forgets(c)) {
        constexpr size_t kSamples = size_t{1} << 18, kSettled = size_t{1} << 16, kPart = kSamples - kSettled;
        const double rate = 44100.0 * c.rate;
        std::vector<double> u(kSamples), part(kPart);
        std::vector<std::complex<double>> spectrum(kPart / 2 + 1);
        std::vector<uint8_t> bytes(kSamples / 4);
        fftw_plan_with_nthreads(1);
        const fftw_plan plan = fftw_plan_dft_r2c_1d(static_cast<int>(kPart), part.data(), reinterpret_cast<fftw_complex*>(spectrum.data()), FFTW_ESTIMATE);
        for (const double level : {0.0158, 0.5}) { // -30 and 0 dB of full scale
            for (size_t i = 0; i < kSamples; ++i) u[i] = level * std::sin(2.0 * PI * 200.0 / rate * static_cast<double>(i));
            DsdLoop loop(c, 1);
            loop.run(u.data(), u.data(), kSamples, bytes.data());
            if (loop.damped > 0) stable = false; // it was about to run away
            for (size_t i = 0; i < kPart; ++i) {
                const size_t n = kSettled + i;
                const double bit = bytes[n / 8 * 2] >> (7 - n % 8) & 1 ? 1.0 : -1.0;
                part[i] = (bit - u[n]) * (1.0 - std::cos(2.0 * PI / static_cast<double>(kPart) * static_cast<double>(i))); // a Hann window
            }
            fftw_execute(plan);
            double sum = 0.0;
            for (size_t k = 0; static_cast<double>(k) * rate <= 20000.0 * static_cast<double>(kPart); ++k) sum += std::norm(spectrum[k]);
            // Full scale is a tone of 0.5, which has the power 1/8. The window makes 3/2 of every power.
            const double n = static_cast<double>(kPart);
            error = std::max(error, 10.0 * std::log10(sum * 2.0 / (n * n * 1.5) / 0.125));
        }
        fftw_destroy_plan(plan);
    }

private:
    // What some steps of the loop make of an error in x, p0, q0, p1, q1, p2 and q2. In `double`, rounding would decide the closest cases.
    using Matrix = std::array<std::array<long double, 7>, 7>;

    // A slow resonance needs seconds to grow, and runs as short as these do not show it. So the loop is looked at on paper as well, in
    // silence: with a plain gain in the place of the decision about the next bit, an error has to die away. The fast resonances find the
    // gain that suits them by themselves, so one that works is enough. A slow one that grows does so with all of them.
    static bool forgets(const DsdCoefficients& c) noexcept {
        const auto weight = [&](size_t k) { return c.sum[k] + (k < 2 ? c.adapt[k] : 0.0); };
        size_t used = 7;
        for (size_t i = 3; i-- > 0;) { // nothing holds the last ones if nothing hears them
            const bool q = weight(2 * i + 2) != 0.0;
            if (q || weight(2 * i + 1) != 0.0) {
                if (!q && c.zeros[i] == 0.0) --used;
                break;
            }
            used -= 2;
        }
        for (const double gain : {0.25, 0.35, 0.5, 0.7, 1.0, 1.4, 2.0, 2.8}) {
            Matrix step{};
            step[0][0] = 1.0;
            for (size_t k = 0; k < used; ++k) step[0][k] -= gain * weight(k);
            for (size_t p = 1; p < used; p += 2) { // and q behind it, as in DsdLoop::step
                step[p][p] = 1.0;
                step[p][p == 1 ? 0 : p - 1] = 1.0;
                if (p + 1 == used) break;
                step[p][p + 1] = -4.0 * std::pow(std::sin(PI * c.zeros[p / 2] / (44100.0 * c.rate)), 2);
                step[p + 1] = step[p];
                step[p + 1][p + 1] += 1.0;
            }
            if (growth(step, used) <= 1e-14) return true; // rounding can make that of 0, and at this pace nothing grows within hours
        }
        return false;
    }

    // How much an error grows with every step in the end, as a logarithm: below 0 it dies away. 50 times twice as many steps are made of
    // one, and the last half of them counts. After each time the largest number becomes 1, and its logarithm goes into `sum`.
    static long double growth(Matrix step, size_t used) noexcept {
        long double sum = 0.0, before = 0.0; // for each step so far
        for (double steps = 2.0; steps <= 0x1p50; steps *= 2.0) {
            Matrix twice{};
            long double most = 0.0;
            for (size_t i = 0; i < used; ++i) for (size_t j = 0; j < used; ++j) {
                for (size_t k = 0; k < used; ++k) twice[i][j] += step[i][k] * step[k][j];
                most = std::max(most, std::abs(twice[i][j]));
            }
            if (most == 0.0) return -std::numeric_limits<long double>::infinity(); // nothing is left of it
            before = sum;
            sum += std::log(most) / steps;
            for (size_t i = 0; i < used; ++i) for (size_t j = 0; j < used; ++j) step[i][j] = twice[i][j] / most;
        }
        return 2.0L * sum - before;
    }
};
