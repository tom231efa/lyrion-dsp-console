#pragma once

#include "simd_kernels.hpp"

// Cache v6 stores only the FFT phases, in traversal order. Each group reuses
// 128 KiB of stereo history across phases, even on a machine with 256 KiB L2.
// The last tile includes Nyquist. Neither CPU nor thread count enters the layout.
struct WtaSpectra {
    static constexpr size_t tile = 128, group = 32;
    size_t block = 0, parts = 0, phases = 0;
    std::unique_ptr<double[]> history[2];

    size_t bins(size_t k) const noexcept {
        return k + tile >= block ? block + 1 - k : tile;
    }

    size_t doubles() const noexcept { return 2 * (block + 1) * parts * phases; }

    // phase is zero based, excluding the identity phase (a time-domain delay).
    size_t offset(size_t k, size_t phase, size_t part) const noexcept {
        const size_t base = part / group * group;
        const size_t rows = std::min(group, parts - base);
        return 2 * (k * parts * phases + (base * phases + phase * rows + part - base) * bins(k));
    }

    void put(double* filters, size_t phase, size_t part, const double* fft) const noexcept {
        for (size_t k = 0; k < block; k += tile)
            std::copy_n(fft + 2 * k, 2 * bins(k), filters + offset(k, phase, part));
    }

    void get(const double* filters, size_t phase, size_t part, double* fft) const noexcept {
        for (size_t k = 0; k < block; k += tile)
            std::copy_n(filters + offset(k, phase, part), 2 * bins(k), fft + 2 * k);
    }

    void push(int ch, size_t pos, const double* fft) noexcept {
        for (size_t k = 0; k < block; k += tile)
            std::copy_n(fft + 2 * k, 2 * bins(k), history[ch].get() + 2 * (k * parts + pos * bins(k)));
    }

    void accumulate(size_t k, const double* filters, size_t pos, size_t live,
                    double* left, double* right, size_t stride, size_t first, size_t count) const noexcept {
        const size_t n = bins(k);
        const double* x = history[0].get() + 2 * k * parts;
        const double* y = history[1].get() + 2 * k * parts;
        for (size_t base = 0; base < live; base += group) {
            const size_t end = std::min(live, base + group);
            for (size_t p = first; p < first + count; ++p) {
                double* l = left + p * stride + 2 * k;
                double* r = right + p * stride + 2 * k;
                if (!base) {
                    std::fill_n(l, 2 * n, 0.0);
                    std::fill_n(r, 2 * n, 0.0);
                }
                const double* h = filters + offset(k, p, base);
                size_t idx = pos + base;
                if (idx >= parts) idx -= parts;
                for (size_t part = base; part < end; ++part) {
                    simd::cmul_stereo(l, r, x + 2 * n * idx, y + 2 * n * idx, h, n);
                    h += 2 * n;
                    if (++idx == parts) idx = 0;
                }
            }
        }
    }
};
