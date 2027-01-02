#pragma once

#include "simd_kernels.hpp"
#include <tuple>

// ============================================================
// Final word-length reduction: peak/clip metering, dither or noise shaping, PCM packing.
// The two channels run as two SIMD lanes; the random sequence is drawn in the original
// per-frame order (L,L,R,R), so the result does not depend on how the audio is split into blocks.
// ============================================================
struct OutputQuantizer {
    enum class Mode { Ns192, Ns768, Tpdf, None24, Pcm32 };

    Mode mode = Mode::Pcm32;
    uint64_t overloads = 0;
    uint64_t clips = 0;
    double peak = 0.0;

    bool mono = false; // the same dither on both copies of a single groove
    void configure(const std::string& shaper, int out_bits, bool common_dither = false) {
        mono = common_dither;
        if (out_bits != 24) mode = Mode::Pcm32;
        else if (shaper == "ns192") mode = Mode::Ns192;
        else if (shaper == "ns768") mode = Mode::Ns768;
        else if (shaper == "tpdf") mode = Mode::Tpdf;
        else mode = Mode::None24;
        overloads = clips = 0;
        peak = 0.0;
        hist.assign(2 * (kSlice + kMaxOrder), 0.0);
        rng.seed(0x9E3779B97F4A7C15ULL);
    }

    static constexpr size_t bytes_per_frame(int out_bits) noexcept { return 2 * static_cast<size_t>(out_bits / 8); }
    static constexpr size_t kPadBytes = 8; // 24-bit packing may write up to 4 spare bytes

    // Convert `frames` interleaved stereo frames. `out` needs frames*bytes_per_frame + kPadBytes bytes.
    // The audio of a neighbouring track is not `counted`.
    void process(const double* x, size_t frames, uint8_t* out, bool counted = true) noexcept {
        const size_t bpf = (mode == Mode::Pcm32) ? 8 : 6;
        each_slice(x, frames, counted, [&](const double*, size_t n) {
            switch (mode) {
                case Mode::Ns192:  shape(WTA_NS_192, n, out); break;
                case Mode::Ns768:  shape(WTA_NS_768, n, out); break;
                case Mode::Tpdf:   flat<24, true>(n, out); break;
                case Mode::None24: flat<24, false>(n, out); break;
                case Mode::Pcm32:  flat<32, false>(n, out); break;
            }
            out += n * bpf;
        });
    }

    // The metering alone: `take` gets one slice after the other, without what is no number or beyond full scale.
    template<class Take>
    void each_slice(const double* x, size_t frames, bool counted, Take&& take) {
        const auto stats = std::make_tuple(peak, clips, overloads);
        for (size_t i = 0; i < frames; i += kSlice) {
            const size_t n = std::min(kSlice, frames - i);
            meter(x + 2 * i, n);
            take(static_cast<const double*>(buf), n);
        }
        if (!counted) std::tie(peak, clips, overloads) = stats;
    }

private:
    static constexpr size_t kSlice = 256;
    static constexpr size_t kMaxOrder = 15;
    std::mt19937_64 rng{0x9E3779B97F4A7C15ULL};
    alignas(32) double buf[2 * kSlice]{};
    std::vector<double> hist; // newest error first, two lanes per tap

    // Copy the slice into buf with non-finite and over-range samples replaced, updating the meters
    void meter(const double* x, size_t n) noexcept {
        const double hi = (mode == Mode::Pcm32) ? 1.0 : 0.99999988;
        double mx = 0.0;
        int finite = 1;
        #pragma omp simd reduction(max:mx) reduction(&:finite)
        for (size_t i = 0; i < 2 * n; ++i) {
            const double av = std::abs(x[i]);
            finite &= (av <= std::numeric_limits<double>::max());
            mx = std::max(mx, av);
            buf[i] = x[i];
        }
        if (finite && mx < 1.0) {
            peak = std::max(peak, mx);
            return;
        }
        for (size_t i = 0; i < 2 * n; ++i) {
            double v = x[i];
            if (!std::isfinite(v)) { ++clips; v = 0.0; }
            const double av = std::abs(v);
            peak = std::max(peak, av);
            if (av >= 1.0) { ++clips; v = std::clamp(v, -1.0, hi); }
            buf[i] = v;
        }
    }

    // One TPDF value in [-1, 1) LSB per sample
    double draw() noexcept {
        const double u1 = static_cast<double>(rng() >> 11) * 0x1.0p-53;
        const double u2 = static_cast<double>(rng() >> 11) * 0x1.0p-53;
        return u1 + u2 - 1.0;
    }

    static void put24(uint8_t* p, int32_t q) noexcept {
        const uint32_t u = static_cast<uint32_t>(q);
        std::memcpy(p, &u, 4); // little-endian; the 4th byte is overwritten by the next sample
    }

    template<int Bits, bool Tpdf>
    void flat(size_t n, uint8_t* out) noexcept {
        constexpr double scale = static_cast<double>(1ULL << (Bits - 1));
        alignas(32) double noise[2 * kSlice];
        if constexpr (Tpdf) {
            for (size_t i = 0; i < 2 * n; ++i) noise[i] = draw();
            if (mono) for (size_t i = 0; i < n; ++i) noise[2 * i + 1] = noise[2 * i];
        }
        size_t i = 0;
#if defined(__AVX2__)
        for (; i + 4 <= 2 * n; i += 4) {
            __m256d s = _mm256_mul_pd(_mm256_load_pd(buf + i), _mm256_set1_pd(scale));
            if constexpr (Tpdf) s = _mm256_add_pd(s, _mm256_load_pd(noise + i));
            // Ties away from zero, including the two doubles next to each half-integer.
            const __m256d sign = _mm256_and_pd(s, _mm256_set1_pd(-0.0));
            const __m256d half = _mm256_or_pd(sign, _mm256_set1_pd(0.49999999999999994));
            const __m256d r = _mm256_add_pd(s, half);
            const __m128i q = _mm256_cvttpd_epi32(_mm256_min_pd(_mm256_set1_pd(scale - 1),
                                                   _mm256_max_pd(_mm256_set1_pd(-scale), r)));
            if constexpr (Bits == 32) {
                std::memcpy(out + 4 * i, &q, 16);
            } else {
                const __m128i bytes = _mm_shuffle_epi8(q, _mm_setr_epi8(0,1,2,4,5,6,8,9,10,12,13,14,15,-1,-1,-1));
                std::memcpy(out + 3 * i, &bytes, 16); // four spare bytes fit in kPadBytes
            }
        }
#endif
        for (; i < 2 * n; ++i) {
            const double s = Tpdf ? buf[i] * scale + noise[i] : buf[i] * scale;
            const int32_t q = static_cast<int32_t>(std::llround(std::clamp(s, -scale, scale - 1)));
            if constexpr (Bits == 32) std::memcpy(out + 4 * i, &q, 4);
            else put24(out + 3 * i, q);
        }
    }

    template<size_t K>
    void shape(const std::array<double, K>& c, size_t n, uint8_t* out) noexcept {
        double* e = hist.data() + 2 * kSlice; // e[2k+ch] = error k+1 frames ago; grows downwards
#if defined(__AVX2__) && defined(__FMA__)
        __m128d newest = _mm_loadu_pd(e);
#endif
        for (size_t i = 0; i < n; ++i) {
            double q[2];
#if defined(__AVX2__) && defined(__FMA__)
            __m128d u = _mm_mul_pd(_mm_load_pd(buf + 2 * i), _mm_set1_pd(8388608.0));
            u = _mm_fmadd_pd(_mm_set1_pd(c[0]), newest, u);
            for (size_t k = 1; k < K; ++k) u = _mm_fmadd_pd(_mm_set1_pd(c[k]), _mm_loadu_pd(e + 2 * k), u);
            // Draw in channel order while the independent feedback FMAs are in flight.
            const double left = draw(), right = draw();
            const __m128d s = _mm_add_pd(u, _mm_set_pd(mono ? left : right, left));
            // std::round: truncate after adding the largest double below 0.5 with the sign of the operand
            const __m128d half = _mm_or_pd(_mm_and_pd(s, _mm_set1_pd(-0.0)), _mm_set1_pd(0.49999999999999994));
            const __m128d r = _mm_round_pd(_mm_add_pd(s, half), _MM_FROUND_TO_ZERO | _MM_FROUND_NO_EXC);
            e -= 2;
            newest = _mm_sub_pd(r, u);
            _mm_storeu_pd(e, newest);
            _mm_storeu_pd(q, r);
#else
            double err[2], left = 0.0;
            for (size_t ch = 0; ch < 2; ++ch) {
                double u = buf[2 * i + ch] * 8388608.0;
                for (size_t k = 0; k < K; ++k) u = std::fma(c[k], e[2 * k + ch], u);
                if (!ch) left = draw();
                q[ch] = std::round(u + (!ch || mono ? left : draw()));
                err[ch] = q[ch] - u;
            }
            e -= 2;
            e[0] = err[0];
            e[1] = err[1];
#endif
            for (size_t ch = 0; ch < 2; ++ch) {
                if (q[ch] < -8388608.0 || q[ch] > 8388607.0) {
                    for (size_t k = 0; k < K; ++k) e[2 * k + ch] = 0.0;
#if defined(__AVX2__) && defined(__FMA__)
                    newest = _mm_loadu_pd(e);
#endif
                    ++overloads;
                    q[ch] = std::clamp(q[ch], -8388608.0, 8388607.0);
                }
                put24(out + 6 * i + 3 * ch, static_cast<int32_t>(q[ch]));
            }
        }
        std::memmove(hist.data() + 2 * kSlice, e, 2 * K * sizeof(double));
    }
};
