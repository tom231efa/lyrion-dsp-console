#pragma once

#include "loudness_eval.hpp"

// Gain of the first stage at multiples of 50 Hz up to half its output rate, out of the coefficients that play.
inline std::vector<double> gains_by_50_hz(const PolyphaseUltraSincWTA& up, int in_rate) {
    const int out_rate = in_rate * up.L, common = std::gcd(out_rate, 50);
    if (up.fast_mode == PolyphaseUltraSincWTA::FastMode::Bypass) return std::vector<double>(static_cast<size_t>(out_rate / 100) + 1, 1.0);
    const auto bins = loudness::build_exact_stage1_src_mag_bins(up, static_cast<size_t>(out_rate / common));
    std::vector<double> gains;
    for (size_t b = 0; b < bins.size(); b += static_cast<size_t>(50 / common)) gains.push_back(bins[b]);
    return gains;
}

struct StyleLevels {
    double peak_db = 0.0;     // the highest above 0 dB; less than 0.1 is ripple
    double over_db = 0.0;     // what a tone can rise beyond it above its highest sample, as its images add to it
    double stopband_db = 0.0; // how far the images of what lies below 20 kHz are kept down at least; without upsampling, half the input rate
};

inline StyleLevels style_levels(const PolyphaseUltraSincWTA& up, const UpsamplerConfig& cfg) {
    StyleLevels out;
    if (!up.is_style(up.resolved_window) || up.fast_mode != PolyphaseUltraSincWTA::FastMode::UPOLS) return out;
    const size_t n = std::min(std::bit_ceil(16 * up.N), size_t{1} << 21), turn = n / static_cast<size_t>(up.L); // the bins, and the input rate in them
    const auto gains = loudness::build_exact_stage1_src_mag_bins(up, n);
    const double rate = cfg.in_rate, image = std::min(std::max(rate - 20000.0, rate / 2.0) / (rate * up.L), 0.5); // of the output rate
    if (const double db = 20.0 * std::log10(*std::max_element(gains.begin(), gains.end())); db >= 0.1) out.peak_db = db;
    // A tone and its images come to the sum of their levels again and again, if not at a sample then between two of them, which
    // counts for a rate conversion that follows. The bins can miss a few hundredths of a dB.
    const auto with_images = [&](size_t i) {
        double sum = 0.0;
        for (size_t k = i; k < n; k += turn) sum += gains[std::min(k, n - k)];
        return sum;
    };
    double most = 0.0;
    for (size_t i = 0; i <= turn / 2; ++i) most = std::max(most, with_images(i));
    // At p / q of the input rate the samples can all miss the crest, at a quarter by 3 dB.
    for (size_t q = 3; q <= 16; ++q) {
        for (size_t p = 1; 2 * p < q; ++p) { // between two bins
            most = std::max(most, std::max(with_images(turn * p / q), with_images((turn * p + q - 1) / q)) / std::cos(PI / static_cast<double>(q % 2 ? 2 * q : q)));
        }
    }
    out.over_db = 20.0 * std::log10(most) + 0.05 - out.peak_db;
    // The first image lies between two bins, on a slope.
    std::complex<double> first;
    for (size_t i = 0; i < cfg.style->taps.size(); ++i) first += std::polar(cfg.style->taps[i] / up.L, -2.0 * PI * image * static_cast<double>(i));
    const auto others = gains.begin() + static_cast<std::ptrdiff_t>(std::ceil(image * static_cast<double>(n)));
    out.stopband_db = -20.0 * std::log10(std::max({std::abs(first), *std::max_element(others, gains.end()), 1e-15}));
    return out;
}

// The answer to --style-response, for the page.
inline int emit_style_response(UpsamplerConfig cfg) {
    if (!cfg.style) return 1; // the reason has been given
    omp_set_num_threads(cfg.threads > 0 ? cfg.threads : 1); // music may be playing
    fftw_init_threads();
    cfg.cache_dir.clear();
    cfg.ratio = cfg.style->ratio; // of the stage that it runs in
    PolyphaseUltraSincWTA up;
    double design_ms = 0.0;
    bool cache_hit = false;
    up.init(cfg, design_ms, cache_hit);
    const auto gains = gains_by_50_hz(up, cfg.in_rate);
    std::cout << "{\"step_hz\":50,\"db\":[" << std::fixed << std::setprecision(3);
    for (size_t i = 0; i < std::min<size_t>(gains.size(), 100000 / 50 + 1); ++i) {
        const double db = std::max(20.0 * std::log10(std::max(gains[i] / gains[0], 1e-15)), -200.0);
        std::cout << (i ? "," : "") << (std::abs(db) < 0.0005 ? 0.0 : db);
    }
    std::cout << "],\"span\":" << up.delay_in_samples + up.tail_in_samples << ",\"delay\":" << up.delay_in_samples << "}\n" << std::flush;
    return std::cout ? 0 : 1;
}
