#pragma once

#include "common.hpp"

// ============================================================
// Small fixed-width SIMD layer for the hot loops.
//
// Every kernel in this file performs, per output sample, exactly the same
// sequence of IEEE-754 operations (including fused multiply-adds) as the scalar
// code it replaced. Vector lanes only run independent samples side by side, so
// results are bit-identical with and without AVX2 and for any thread count.
// ============================================================
namespace simd {

#if defined(__AVX2__) && defined(__FMA__)
struct V4 {
    __m256d v;
    static V4 zero() noexcept { return {_mm256_setzero_pd()}; }
    static V4 set1(double x) noexcept { return {_mm256_set1_pd(x)}; }
    static V4 load(const double* p) noexcept { return {_mm256_loadu_pd(p)}; }
    void store(double* p) const noexcept { _mm256_storeu_pd(p, v); }
};
inline V4 fma(V4 a, V4 b, V4 c) noexcept { return {_mm256_fmadd_pd(a.v, b.v, c.v)}; }
inline V4 add(V4 a, V4 b) noexcept { return {_mm256_add_pd(a.v, b.v)}; }
inline V4 mul(V4 a, V4 b) noexcept { return {_mm256_mul_pd(a.v, b.v)}; }
inline V4 max(V4 a, V4 b) noexcept { return {_mm256_max_pd(a.v, b.v)}; }
inline V4 abs(V4 a) noexcept { return {_mm256_andnot_pd(_mm256_set1_pd(-0.0), a.v)}; }
#else
struct V4 {
    double v[4];
    static V4 zero() noexcept { return {{0.0, 0.0, 0.0, 0.0}}; }
    static V4 set1(double x) noexcept { return {{x, x, x, x}}; }
    static V4 load(const double* p) noexcept { return {{p[0], p[1], p[2], p[3]}}; }
    void store(double* p) const noexcept { for (int i = 0; i < 4; ++i) p[i] = v[i]; }
};
inline V4 fma(V4 a, V4 b, V4 c) noexcept {
    V4 r; for (int i = 0; i < 4; ++i) r.v[i] = std::fma(a.v[i], b.v[i], c.v[i]); return r;
}
inline V4 add(V4 a, V4 b) noexcept { V4 r; for (int i = 0; i < 4; ++i) r.v[i] = a.v[i] + b.v[i]; return r; }
inline V4 mul(V4 a, V4 b) noexcept { V4 r; for (int i = 0; i < 4; ++i) r.v[i] = a.v[i] * b.v[i]; return r; }
inline V4 max(V4 a, V4 b) noexcept { V4 r; for (int i = 0; i < 4; ++i) r.v[i] = a.v[i] > b.v[i] ? a.v[i] : b.v[i]; return r; }
inline V4 abs(V4 a) noexcept { V4 r; for (int i = 0; i < 4; ++i) r.v[i] = std::abs(a.v[i]); return r; }
#endif

// acc[k] += x[k] * h[k] for n_bins interleaved complex bins:
//   re = fma(xr, hr, fma(-xi, hi, re)),  im = fma(xr, hi, fma(xi, hr, im))
inline void cmul_acc(double* __restrict__ acc, const double* __restrict__ x,
                     const double* __restrict__ h, size_t n_bins) noexcept {
    size_t k = 0;
#if defined(__AVX2__) && defined(__FMA__)
    const __m256d neg_re = _mm256_set_pd(0.0, -0.0, 0.0, -0.0);
    for (; k + 2 <= n_bins; k += 2) {
        const __m256d xv = _mm256_loadu_pd(x + 2 * k);
        const __m256d hv = _mm256_loadu_pd(h + 2 * k);
        const __m256d xi = _mm256_xor_pd(_mm256_permute_pd(xv, 0xF), neg_re);
        const __m256d t = _mm256_fmadd_pd(xi, _mm256_permute_pd(hv, 0x5), _mm256_loadu_pd(acc + 2 * k));
        _mm256_storeu_pd(acc + 2 * k, _mm256_fmadd_pd(_mm256_movedup_pd(xv), hv, t));
    }
#endif
    for (; k < n_bins; ++k) {
        const double xr = x[2 * k], xi = x[2 * k + 1];
        const double hr = h[2 * k], hi = h[2 * k + 1];
        acc[2 * k]     = std::fma(xr, hr, std::fma(-xi, hi, acc[2 * k]));
        acc[2 * k + 1] = std::fma(xr, hi, std::fma(xi, hr, acc[2 * k + 1]));
    }
}

// Both channels use the same filter. Swap and sign the imaginary multiplier
// once, keeping the two FMAs in cmul_acc order for each lane.
inline void cmul_stereo(double* __restrict__ left, double* __restrict__ right,
                        const double* __restrict__ l, const double* __restrict__ r,
                        const double* __restrict__ h, size_t n) noexcept {
    size_t k = 0;
#if defined(__AVX2__) && defined(__FMA__)
    const __m256d neg_re = _mm256_set_pd(0.0, -0.0, 0.0, -0.0);
    for (; k + 2 <= n; k += 2) {
        const __m256d hv = _mm256_loadu_pd(h + 2 * k);
        const __m256d hi = _mm256_xor_pd(_mm256_permute_pd(hv, 0x5), neg_re);
        const auto apply = [&](double* dst, const double* src) {
            const __m256d x = _mm256_loadu_pd(src);
            const __m256d t = _mm256_fmadd_pd(_mm256_permute_pd(x, 0xF), hi, _mm256_loadu_pd(dst));
            _mm256_storeu_pd(dst, _mm256_fmadd_pd(_mm256_movedup_pd(x), hv, t));
        };
        apply(left + 2 * k, l + 2 * k);
        apply(right + 2 * k, r + 2 * k);
    }
#endif
    if (k < n) {
        cmul_acc(left + 2 * k, l + 2 * k, h + 2 * k, n - k);
        cmul_acc(right + 2 * k, r + 2 * k, h + 2 * k, n - k);
    }
}

// Transpose 2*L planar streams (stream s starts at src + s*stride) into interleaved
// stereo polyphase frames. One cache line is consumed per stream at a time: a plain
// sample-by-sample gather touches 2*L lines that alias to the same L1 set.
inline void interleave_polyphase(const double* __restrict__ src, size_t stride, size_t L,
                                 double* __restrict__ dst, size_t frames) noexcept {
    constexpr size_t kTile = 8;
    #pragma omp for schedule(static) nowait
    for (size_t i0 = 0; i0 < frames; i0 += kTile) {
        const size_t n = std::min(kTile, frames - i0);
        double* d0 = dst + i0 * L * 2;
        for (size_t p = 0; p < L; ++p) {
            const double* __restrict__ l = src + p * stride + i0;
            const double* __restrict__ r = src + (L + p) * stride + i0;
            for (size_t i = 0; i < n; ++i) {
                d0[i * L * 2 + 2 * p]     = l[i];
                d0[i * L * 2 + 2 * p + 1] = r[i];
            }
        }
    }
}

} // namespace simd
