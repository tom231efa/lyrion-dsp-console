#pragma once

#include "voicing.hpp"
#include "simd_kernels.hpp"
#include <complex>

// ============================================================
// 64-bit Stereo UPOLS Convolver (Input-Rate Room Correction FIR &/or Linear-Phase PEQ)
// ============================================================
class StereoInputConvolver {
public:
    bool enabled = false;
    bool has_room_ir = false;
    size_t B = 16384;
    size_t F = 32768;
    size_t K = 16385;
    size_t P = 0;
    size_t ir_len = 0, room_ir_len = 0;
    size_t linear_delay_samples = 0;
    size_t main_delay = 0; // what is not made up for: from there to the largest coefficient of the channel that comes first
    std::vector<double> ir[2];
    double fir_l1_db = 0.0;
    double fir_peak_db = 0.0;
    int target_fs_saved = 0;
    size_t mag_fft_n = 0;
    std::vector<double> mag_spec[2];

    std::vector<double> H;
    std::vector<double> X_hist;
    std::vector<double> prev_in[2];
    std::vector<double> fft_in;
    std::vector<double> fft_out;
    std::vector<double> acc;
    fftw_plan plan_fwd = nullptr;
    fftw_plan plan_inv = nullptr;
    size_t hist_pos = 0;

    ~StereoInputConvolver() {
        if (plan_fwd) fftw_destroy_plan(plan_fwd);
        if (plan_inv) fftw_destroy_plan(plan_inv);
    }

    struct ResampledLength {
        size_t len, pad;  // without and beside what the resampler adds on each side
        int half_w;       // what it looks at, in input samples
    };

    static ResampledLength resampled_length(size_t src_len, int src_fs, int dst_fs) {
        const double ratio = static_cast<double>(dst_fs) / static_cast<double>(src_fs);
        const int half_w = (ratio >= 1.0) ? 64 : static_cast<int>(std::ceil(64.0 / ratio));
        return {static_cast<size_t>(std::ceil(static_cast<double>(src_len) * ratio)),
                static_cast<size_t>(std::ceil(static_cast<double>(half_w) * ratio)), half_w};
    }

    static std::vector<double> resample_ir(const std::vector<double>& src, int src_fs, int dst_fs, size_t& out_delay) {
        out_delay = 0;
        if (src_fs == dst_fs || src.empty()) return src;
        const double ratio = static_cast<double>(dst_fs) / static_cast<double>(src_fs);
        const double inv_ratio = static_cast<double>(src_fs) / static_cast<double>(dst_fs);
        const auto [dst_len, pad_out, half_w] = resampled_length(src.size(), src_fs, dst_fs);
        const size_t full_len = dst_len + 2 * pad_out;
        out_delay = pad_out;

        std::vector<double> dst(full_len, 0.0);
        const double beta = 14.0;
        const double inv_i0 = 1.0 / bessel_i0(beta);
        const double cutoff = std::min(1.0, ratio) * 0.96;

        #pragma omp parallel for schedule(static)
        for (size_t i = 0; i < full_len; ++i) {
            double pos = (static_cast<double>(i) - static_cast<double>(pad_out)) * inv_ratio;
            int center = static_cast<int>(std::floor(pos));
            int k_lo = std::max(0, center - half_w);
            int k_hi = std::min(static_cast<int>(src.size()) - 1, center + half_w);
            double sum = 0.0;
            for (int k = k_lo; k <= k_hi; ++k) {
                double d = pos - static_cast<double>(k);
                double u = d / static_cast<double>(half_w);
                if (std::abs(u) >= 1.0) continue;
                double w = bessel_i0(beta * std::sqrt(1.0 - u * u)) * inv_i0;
                sum += src[k] * sinc_norm(d * cutoff) * w * cutoff;
            }
            // Compensate sampling-density factor (src_fs / dst_fs) with full pre/post pad so
            // even first-tap and last-tap boundary impulses preserve exact 0.000 dB gain (H1).
            dst[i] = sum * inv_ratio;
        }
        return dst;
    }

    static std::vector<double> linear_convolve_1d(const std::vector<double>& a, const std::vector<double>& b) {
        if (a.empty()) return b;
        if (b.empty()) return a;
        size_t out_len = a.size() + b.size() - 1;
        size_t nfft = 1;
        while (nfft < out_len) nfft <<= 1;
        size_t kbins = nfft / 2 + 1;

        std::vector<double> ta(nfft, 0.0), tb(nfft, 0.0);
        std::vector<double> fa(kbins * 2, 0.0), fb(kbins * 2, 0.0);
        std::memcpy(ta.data(), a.data(), a.size() * sizeof(double));
        std::memcpy(tb.data(), b.data(), b.size() * sizeof(double));

        fftw_plan pf = fftw_plan_dft_r2c_1d(static_cast<int>(nfft), ta.data(),
                                            reinterpret_cast<fftw_complex*>(fa.data()),
                                            FFTW_ESTIMATE | FFTW_UNALIGNED);
        fftw_plan pi = fftw_plan_dft_c2r_1d(static_cast<int>(nfft),
                                            reinterpret_cast<fftw_complex*>(fa.data()), ta.data(),
                                            FFTW_ESTIMATE | FFTW_UNALIGNED);
        fftw_execute_dft_r2c(pf, ta.data(), reinterpret_cast<fftw_complex*>(fa.data()));
        fftw_execute_dft_r2c(pf, tb.data(), reinterpret_cast<fftw_complex*>(fb.data()));

        const double inv_n = 1.0 / static_cast<double>(nfft);
        for (size_t k = 0; k < kbins; ++k) {
            double ar = fa[2 * k], ai = fa[2 * k + 1];
            double br = fb[2 * k], bi = fb[2 * k + 1];
            fa[2 * k]     = (ar * br - ai * bi) * inv_n;
            fa[2 * k + 1] = (ar * bi + ai * br) * inv_n;
        }
        fftw_execute_dft_c2r(pi, reinterpret_cast<fftw_complex*>(fa.data()), ta.data());
        fftw_destroy_plan(pf);
        fftw_destroy_plan(pi);

        ta.resize(out_len);
        return ta;
    }

    // `fir` is a linear-phase filter of the same length for each channel, or empty.
    bool init(const std::string& room_wav, const std::array<std::vector<double>, 2>& fir, int target_fs, size_t block_size) {
        std::vector<double> ch_ir[2];
        bool has_room = false;

        size_t resample_delay = 0;
        if (!room_wav.empty() && fs::exists(room_wav)) {
            SF_INFO sfinfo{};
            SNDFILE* sf = sf_open(room_wav.c_str(), SFM_READ, &sfinfo);
            if (sf && sfinfo.frames > 0 && sfinfo.channels >= 1) {
                std::vector<double> raw(static_cast<size_t>(sfinfo.frames) * sfinfo.channels);
                const bool complete = sf_readf_double(sf, raw.data(), sfinfo.frames) == sfinfo.frames;
                sf_close(sf);
                if (!complete || !std::all_of(raw.begin(), raw.end(), [](double v) { return std::isfinite(v); })) {
                    throw std::runtime_error("Room-correction WAV is truncated or contains non-finite samples: " + room_wav);
                }
                for (auto& ir : ch_ir) ir.resize(sfinfo.frames);
                for (sf_count_t i = 0; i < sfinfo.frames; ++i) {
                    ch_ir[0][i] = raw[i * sfinfo.channels];
                    ch_ir[1][i] = (sfinfo.channels >= 2) ? raw[i * sfinfo.channels + 1] : raw[i * sfinfo.channels];
                }
                if (sfinfo.samplerate != target_fs) {
                    size_t d0 = 0, d1 = 0;
                    ch_ir[0] = resample_ir(ch_ir[0], sfinfo.samplerate, target_fs, d0);
                    ch_ir[1] = resample_ir(ch_ir[1], sfinfo.samplerate, target_fs, d1);
                    resample_delay = std::max(d0, d1);
                }
                has_room = true;
                has_room_ir = true;
                room_ir_len = (ch_ir[0].size() > resample_delay)
                    ? (ch_ir[0].size() - resample_delay) : ch_ir[0].size();
            } else {
                if (sf) sf_close(sf);
                throw std::runtime_error("Cannot read room-correction WAV: " + room_wav);
            }
        }

        linear_delay_samples = resample_delay;
        if (!fir[0].empty()) {
            linear_delay_samples += (fir[0].size() - 1) / 2;
            for (size_t ch = 0; ch < 2; ++ch) ch_ir[ch] = has_room ? linear_convolve_1d(ch_ir[ch], fir[ch]) : fir[ch];
        } else if (!has_room) {
            return false;
        }

        // Compute both time-domain L1 norm and exact passband frequency-domain peak (H_inf)
        target_fs_saved = target_fs;
        mag_fft_n = 0;
        mag_spec[0].clear();
        mag_spec[1].clear();
        long double max_l1 = 1.0L;
        double max_mag = 1.0;
        for (int ch = 0; ch < 2; ++ch) {
            long double l1 = 0.0L;
            for (double v : ch_ir[ch]) l1 += std::abs(static_cast<long double>(v));
            if (l1 > max_l1) max_l1 = l1;

            const size_t n_fft = std::bit_ceil(std::max<size_t>(4096, ch_ir[ch].size() * 2));
            std::vector<double> tbuf(n_fft, 0.0);
            std::vector<double> fbuf((n_fft / 2 + 1) * 2, 0.0);
            std::copy(ch_ir[ch].begin(), ch_ir[ch].end(), tbuf.begin());
            fftw_plan p_mag = fftw_plan_dft_r2c_1d(
                static_cast<int>(n_fft), tbuf.data(),
                reinterpret_cast<fftw_complex*>(fbuf.data()),
                FFTW_ESTIMATE | FFTW_UNALIGNED
            );
            if (p_mag) {
                fftw_execute(p_mag);
                fftw_destroy_plan(p_mag);
                const size_t k_cnt = n_fft / 2 + 1;
                mag_fft_n = n_fft;
                mag_spec[ch].resize(k_cnt);
                for (size_t k = 0; k < k_cnt; ++k) {
                    const double m = std::hypot(fbuf[2 * k], fbuf[2 * k + 1]);
                    mag_spec[ch][k] = m;
                    if (m > max_mag) max_mag = m;
                }
            }
        }
        fir_l1_db = 20.0 * std::log10(static_cast<double>(max_l1));
        fir_peak_db = 20.0 * std::log10(std::max(1.0, max_mag));

        B = block_size;
        F = 2 * B;
        K = B + 1;
        ir_len = ch_ir[0].size();
        P = (ir_len + B - 1) / B;
        if (P == 0) return false;

        H.assign(2 * P * K * 2, 0.0);
        X_hist.assign(2 * P * K * 2, 0.0);
        prev_in[0].assign(B, 0.0);
        prev_in[1].assign(B, 0.0);
        fft_in.assign(2 * F, 0.0);
        fft_out.assign(K * 2, 0.0);
        acc.assign(2 * K * 2, 0.0);

        plan_fwd = fftw_plan_dft_r2c_1d(static_cast<int>(F), fft_in.data(),
                                        reinterpret_cast<fftw_complex*>(fft_out.data()),
                                        FFTW_ESTIMATE | FFTW_UNALIGNED);
        plan_inv = fftw_plan_dft_c2r_1d(static_cast<int>(F),
                                        reinterpret_cast<fftw_complex*>(acc.data()), fft_in.data(),
                                        FFTW_ESTIMATE | FFTW_UNALIGNED);

        double inv_F = 1.0 / static_cast<double>(F);
        for (int ch = 0; ch < 2; ++ch) {
            for (size_t p = 0; p < P; ++p) {
                std::fill(fft_in.begin(), fft_in.end(), 0.0);
                size_t start = p * B;
                size_t cnt = std::min(B, ir_len - start);
                for (size_t i = 0; i < cnt; ++i) fft_in[i] = ch_ir[ch][start + i] * inv_F;
                fftw_execute(plan_fwd);
                double* dst = &H[((ch * P + p) * K) * 2];
                std::memcpy(dst, fft_out.data(), K * 2 * sizeof(double));
            }
        }
        size_t first = ir_len;
        for (int ch = 0; ch < 2; ++ch) {
            ir[ch] = std::move(ch_ir[ch]);
            const auto peak = std::max_element(ir[ch].begin(), ir[ch].end(), [](double a, double b) { return std::abs(a) < std::abs(b); });
            if (*peak != 0.0) first = std::min(first, static_cast<size_t>(peak - ir[ch].begin()));
        }
        main_delay = first == ir_len ? 0 : first - std::min(first, linear_delay_samples);
        enabled = true;
        return true;
    }

    // For how many frames a track, of which `frames` is the last part, is louder than `quiet` behind these filters and those
    // of `ahead`, counted from `earlier` frames before its end. `quiet` is given the same count.
    template <class Quiet>
    size_t rings_on(const std::vector<double>& frames, Quiet&& quiet, size_t earlier, const StereoInputConvolver& ahead) const {
        size_t longest = 0;
        for (size_t ch = 0; ch < 2; ++ch) {
            const auto both = linear_convolve_1d(ahead.ir[ch], ir[ch]);
            const size_t n = std::min(frames.size() / 2, both.size() + earlier);
            const size_t skip = n + ahead.linear_delay_samples + linear_delay_samples - std::min(n, earlier);
            if (n == 0) continue;
            std::vector<double> end(n);
            for (size_t i = 0; i < n; ++i) end[i] = frames[frames.size() - 2 * (n - i) + ch];
            if (std::all_of(end.begin(), end.end(), [](double v) { return v == 0.0; })) continue;
            const auto out = linear_convolve_1d(both, end); // just `end` without a filter
            size_t last = out.size();
            while (last > skip && std::abs(out[last - 1]) <= quiet(last - skip)) --last;
            longest = std::max(longest, last - std::min(last, skip));
        }
        return longest;
    }

    double eval_mag_at(int ch, double f_hz) const noexcept {
        if (!enabled || mag_fft_n == 0 || target_fs_saved <= 0 || mag_spec[ch].empty()) return 1.0;
        const double bin = std::clamp(f_hz * static_cast<double>(mag_fft_n) / static_cast<double>(target_fs_saved),
                                      0.0, static_cast<double>(mag_spec[ch].size() - 1));
        const size_t b0 = static_cast<size_t>(bin);
        const size_t b1 = std::min(b0 + 1, mag_spec[ch].size() - 1);
        const double frac = bin - static_cast<double>(b0);
        return mag_spec[ch][b0] * (1.0 - frac) + mag_spec[ch][b1] * frac;
    }

    void process_block(double* ch0, double* ch1, int team) {
        if (!enabled) return;
        double* chs[2] = {ch0, ch1};
        // Long FIRs have independent channel histories. Keep their accumulation order and reuse the plans
        // with disjoint input/output arrays. Short filters cost less than a parallel region. The team keeps its full
        // size, see run_analog_block().
        #pragma omp parallel for num_threads(team) schedule(static) if(ir_len >= 262144 && team > 1)
        for (int ch = 0; ch < 2; ++ch) {
            double* time = fft_in.data() + ch * F;
            std::memcpy(time, prev_in[ch].data(), B * sizeof(double));
            std::memcpy(time + B, chs[ch], B * sizeof(double));
            std::memcpy(prev_in[ch].data(), chs[ch], B * sizeof(double));

            double* slot = &X_hist[((ch * P + hist_pos) * K) * 2];
            fftw_execute_dft_r2c(plan_fwd, time, reinterpret_cast<fftw_complex*>(slot));
            double* __restrict__ A = acc.data() + ch * K * 2;
            std::fill_n(A, K * 2, 0.0);
            for (size_t p = 0; p < P; ++p) {
                size_t idx = (hist_pos + P - p) % P;
                const double* __restrict__ X = &X_hist[((ch * P + idx) * K) * 2];
                const double* __restrict__ Hp = &H[((ch * P + p) * K) * 2];
                simd::cmul_acc(A, X, Hp, K);
            }
            fftw_execute_dft_c2r(plan_inv, reinterpret_cast<fftw_complex*>(A), time);
            std::memcpy(chs[ch], time + B, B * sizeof(double));
        }
        hist_pos = (hist_pos + 1) % P;
    }
};
