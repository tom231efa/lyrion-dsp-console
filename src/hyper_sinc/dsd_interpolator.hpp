#pragma once

#include "simd_kernels.hpp"

// ============================================================
// From the rate of the engine to that of the DSD bits, by any whole ratio from 4 to 192
//
// The engine has already upsampled the music, to 88.2 kHz or more, which leaves a wide gap between it and its first image. So a
// short filter is enough: a sinc of 20 taps under a Kaiser window. Up to 0.2268 of the input rate, which is 20 kHz at 88.2 kHz,
// the level is right within 0.0001 dB, and the images of everything below that stay under -150 dB.
// ============================================================
class DsdInterpolator {
public:
    static constexpr size_t kTaps = 20, kMaxRatio = 192;
    static constexpr size_t kDelay = kTaps / 2; // input frames

private:
    size_t ratio;
    alignas(32) double taps[kTaps][kMaxRatio]{}; // first by the age of an input sample, then by the output sample within a frame
    double past[2][2 * kTaps]{};                 // every sample is there twice, so that the last kTaps are always in one piece
    size_t newest = 0;                           // where that piece begins

public:
    explicit DsdInterpolator(size_t whole_ratio) : ratio(whole_ratio) {
        if (ratio < 4 || ratio > kMaxRatio) throw std::invalid_argument("DsdInterpolator supports only ratios from 4 to 192");
        for (size_t i = 0; i < ratio; ++i) {
            double sum = 0.0;
            for (size_t j = 0; j < kTaps; ++j) {
                const double x = (static_cast<double>(j) - static_cast<double>(kDelay)) + static_cast<double>(i) / static_cast<double>(ratio);
                const double sinc = i > 0 ? sinc_norm(x) : j == kDelay ? 1.0 : 0.0; // the first output sample is the input itself
                taps[j][i] = sinc * bessel_i0(16.0 * std::sqrt(std::max(0.0, 1.0 - x * x / 100.0)));
                sum += taps[j][i];
            }
            // Full scale comes out as 0.5, which is 0 dB in DSD. The 2^-17 keep a full-scale tone below that between its samples too.
            for (auto& tap : taps) tap[i] = tap[i] / sum * (0.5 * (1.0 - 0x1p-17));
        }
    }

    // Takes interleaved stereo and gives `ratio` samples of each channel for every frame. What is no number or far too large
    // counts as silence, and so does the last of a fade, at -600 dB: to compute with the tiniest numbers takes much longer.
    void run(const double* in, size_t frames, double* left, double* right) noexcept {
        for (; frames > 0; --frames, in += 2, left += ratio, right += ratio) {
            newest = (newest > 0 ? newest : kTaps) - 1;
            for (size_t ch = 0; ch < 2; ++ch) {
                const double size = std::abs(in[ch]);
                past[ch][newest] = past[ch][newest + kTaps] = size >= 1e-30 && size <= 8.0 ? in[ch] : 0.0;
            }
            const double *l = past[0] + newest, *r = past[1] + newest;
            for (size_t k = 0; k < ratio; k += 4) {
                const size_t i = std::min(k, ratio - 4);
                // The even and the odd taps are added up on their own: two sums need not wait for each other.
                simd::V4 l0 = simd::V4::zero(), l1 = l0, r0 = l0, r1 = l0;
                for (size_t j = 0; j < kTaps; j += 2) {
                    const simd::V4 even = simd::V4::load(taps[j] + i), odd = simd::V4::load(taps[j + 1] + i);
                    l0 = simd::fma(even, simd::V4::set1(l[j]), l0);
                    l1 = simd::fma(odd, simd::V4::set1(l[j + 1]), l1);
                    r0 = simd::fma(even, simd::V4::set1(r[j]), r0);
                    r1 = simd::fma(odd, simd::V4::set1(r[j + 1]), r1);
                }
                simd::add(l0, l1).store(left + i);
                simd::add(r0, r1).store(right + i);
            }
        }
    }
};
