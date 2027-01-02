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

    // Both channels, which have the same length, at another rate. Returns the delay that this adds.
    static size_t resample(std::vector<double> (&ir)[2], int src_fs, int dst_fs) {
        if (src_fs == dst_fs || ir[0].empty()) return 0;
        const double ratio = static_cast<double>(dst_fs) / static_cast<double>(src_fs);
        const double inv_ratio = static_cast<double>(src_fs) / static_cast<double>(dst_fs);
        const int src_len = static_cast<int>(ir[0].size());
        const auto [dst_len, pad_out, half_w] = resampled_length(ir[0].size(), src_fs, dst_fs);
        const size_t full_len = dst_len + 2 * pad_out;

        std::vector<double> dst[2] = {std::vector<double>(full_len), std::vector<double>(full_len)};
        const double beta = 14.0;
        const double inv_i0 = 1.0 / bessel_i0(beta);
        const double cutoff = std::min(1.0, ratio) * 0.96;

        #pragma omp parallel
        {
            std::vector<double> sinc(2 * static_cast<size_t>(half_w) + 1), arg(sinc.size()), window(sinc.size());
            #pragma omp for schedule(static)
            for (size_t i = 0; i < full_len; ++i) {
                double pos = (static_cast<double>(i) - static_cast<double>(pad_out)) * inv_ratio;
                int center = static_cast<int>(std::floor(pos));
                int k_lo = std::max(0, center - half_w);
                int k_hi = std::min(src_len - 1, center + half_w);
                while (k_lo <= k_hi && std::abs((pos - static_cast<double>(k_lo)) / static_cast<double>(half_w)) >= 1.0) ++k_lo;
                while (k_lo <= k_hi && std::abs((pos - static_cast<double>(k_hi)) / static_cast<double>(half_w)) >= 1.0) --k_hi;
                if (k_lo > k_hi) continue;
                const size_t n = static_cast<size_t>(k_hi - k_lo + 1);
                for (size_t j = 0; j < n; ++j) {
                    double d = pos - static_cast<double>(k_lo + static_cast<int>(j));
                    double u = d / static_cast<double>(half_w);
                    arg[j] = beta * std::sqrt(1.0 - u * u);
                    sinc[j] = sinc_norm(d * cutoff);
                }
                bessel_i0_of(arg.data(), window.data(), n);
                for (size_t ch = 0; ch < 2; ++ch) {
                    const double* src = ir[ch].data() + k_lo;
                    double sum = 0.0;
                    for (size_t j = 0; j < n; ++j) {
                        double w = window[j] * inv_i0;
                        sum += src[j] * sinc[j] * w * cutoff;
                    }
                    // Compensate sampling-density factor (src_fs / dst_fs) with full pre/post pad so
                    // even first-tap and last-tap boundary impulses preserve exact 0.000 dB gain.
                    dst[ch][i] = sum * inv_ratio;
                }
            }
        }
        for (size_t ch = 0; ch < 2; ++ch) ir[ch] = std::move(dst[ch]);
        return pad_out;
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

    // Whether the samples of a WAVE file end before its header says so, as when copying was interrupted. libsndfile takes what
    // there is, and half of a linear-phase correction is next to silence. The size of the whole file is not looked at, since
    // some programs get it wrong, nor what stands for an unknown size: 0x7ffff000 or more, or a few bytes less to fill whole frames.
    static bool cut_short(int fd, uint64_t has) {
        std::array<unsigned char, 12> h{};
        const auto read = [&](size_t n, uint64_t at) { return pread(fd, h.data(), n, static_cast<off_t>(at)) == static_cast<ssize_t>(n); };
        if (!read(12, 0) || std::memcmp(h.data(), "RIFF", 4) != 0 || std::memcmp(h.data() + 8, "WAVE", 4) != 0) return false;
        for (uint64_t at = 12; read(8, at);) {
            const uint64_t size = h[4] | uint64_t{h[5]} << 8 | uint64_t{h[6]} << 16 | uint64_t{h[7]} << 24;
            at += 8 + size;
            if (std::memcmp(h.data(), "data", 4) == 0) return size < 0x7fffef00 && at > has;
            at += size & 1;
        }
        return false;
    }

    // Why the file of a room correction cannot be used, or nothing. The music goes on without it.
    static std::string read_room(const std::string& wav, SF_INFO& info, std::vector<double>& raw) {
        struct File {
            int fd;
            ~File() { if (fd >= 0) close(fd); }
        };
        struct stat st{};
        const auto get = [&] { return open(wav.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC); }; // without waiting, for it may be a pipe
        int fd = get();
        for (int tries = 0; fd < 0 && errno == EWOULDBLOCK && tries < 5000; ++tries) { // a file server hands it over in a moment, after 45 seconds at the latest
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
            fd = get();
        }
        const File file{fd};
        if (file.fd < 0 || fstat(file.fd, &st) != 0) return "cannot be read";
        if (!S_ISREG(st.st_mode)) return "is not a file";
        const std::unique_ptr<SNDFILE, decltype(&sf_close)> sf(sf_open_fd(file.fd, SFM_READ, &info, SF_FALSE), sf_close);
        if (!sf || info.frames <= 0) return "cannot be read";
        if (info.samplerate < 8000 || info.samplerate > 1'536'000) return "has a sample rate of " + std::to_string(info.samplerate) + " Hz"; // 48 for 48000 would take minutes, a billion no end of memory
        if (cut_short(file.fd, static_cast<uint64_t>(st.st_size))) return "is cut short";
        if (info.channels < 1 || info.channels > 2) return "has " + std::to_string(info.channels) + " channels, not one or two"; // such as LL, LR, RL and RR
        raw.resize(static_cast<size_t>(info.frames) * info.channels);
        if (sf_readf_double(sf.get(), raw.data(), info.frames) != info.frames) return "is cut short";
        if (!std::all_of(raw.begin(), raw.end(), [](double v) { return std::abs(v) < 1e12; })) return "contains values that are not numbers";
        if (std::all_of(raw.begin(), raw.end(), [](double v) { return v == 0.0; })) return "is silent";
        return "";
    }

    // How loud each frequency gets, from 0 Hz to half the sample rate.
    static std::vector<double> magnitudes(const std::vector<double>& taps) {
        const size_t n_fft = std::bit_ceil(std::max<size_t>(4096, taps.size() * 2));
        std::vector<double> tbuf(n_fft, 0.0), fbuf((n_fft / 2 + 1) * 2, 0.0), found(n_fft / 2 + 1);
        std::copy(taps.begin(), taps.end(), tbuf.begin());
        const fftw_plan plan = fftw_plan_dft_r2c_1d(static_cast<int>(n_fft), tbuf.data(), reinterpret_cast<fftw_complex*>(fbuf.data()), FFTW_ESTIMATE | FFTW_UNALIGNED);
        fftw_execute(plan);
        fftw_destroy_plan(plan);
        for (size_t k = 0; k < found.size(); ++k) found[k] = std::hypot(fbuf[2 * k], fbuf[2 * k + 1]);
        return found;
    }

    // Where the largest coefficient of the channel that comes first is, or behind the end if all are 0.
    static size_t main_tap(const std::vector<double> (&ir)[2]) {
        size_t first = ir[0].size();
        for (const auto& one : ir) {
            const auto peak = std::max_element(one.begin(), one.end(), [](double a, double b) { return std::abs(a) < std::abs(b); });
            if (*peak != 0.0) first = std::min(first, static_cast<size_t>(peak - one.begin()));
        }
        return first;
    }

    // When two channels of several are played: what the pairs are filtered with that the room correction is not for, and whether
    // these are such a pair. It is heard as late as the others, and all of them leave room for the one that is the loudest.
    struct OtherPairs {
        std::vector<double> fir;
        bool this_is_one;
    };

    // `fir` is a linear-phase filter of the same length for each channel, or empty.
    bool init(const std::string& room_wav, const std::array<std::vector<double>, 2>& fir, int target_fs, size_t block_size,
              const OtherPairs* others = nullptr) {
        std::vector<double> ch_ir[2];
        bool has_room = false;

        size_t resample_delay = 0, room_at = 0;
        std::error_code unknown;  // else a path that cannot be followed would throw
        if (!room_wav.empty() && fs::exists(room_wav, unknown)) {
            SF_INFO sfinfo{};
            std::vector<double> raw;
            if (const std::string why = read_room(room_wav, sfinfo, raw); !why.empty()) {
                std::cerr << "hyper-sinc: room-correction WAV " << why << ", ignoring the file\n";
            } else {
                for (auto& ir : ch_ir) ir.resize(sfinfo.frames);
                for (sf_count_t i = 0; i < sfinfo.frames; ++i) {
                    ch_ir[0][i] = raw[i * sfinfo.channels];
                    ch_ir[1][i] = (sfinfo.channels >= 2) ? raw[i * sfinfo.channels + 1] : raw[i * sfinfo.channels];
                }
                resample_delay = resample(ch_ir, sfinfo.samplerate, target_fs);
                room_at = main_tap(ch_ir);
                has_room = true;
                has_room_ir = true;
                room_ir_len = (ch_ir[0].size() > resample_delay)
                    ? (ch_ir[0].size() - resample_delay) : ch_ir[0].size();
            }
        }

        linear_delay_samples = resample_delay;
        if (!fir[0].empty()) {
            linear_delay_samples += (fir[0].size() - 1) / 2;
            for (size_t ch = 0; ch < 2; ++ch) ch_ir[ch] = has_room ? linear_convolve_1d(ch_ir[ch], fir[ch]) : fir[ch];
        } else if (!has_room) {
            return false;
        }

        // The exact peak of the passband
        target_fs_saved = target_fs;
        double max_mag = 1.0;
        for (size_t ch = 0; ch < 2; ++ch) {
            mag_spec[ch] = magnitudes(ch_ir[ch]);
            max_mag = std::max(max_mag, *std::max_element(mag_spec[ch].begin(), mag_spec[ch].end()));
        }
        mag_fft_n = 2 * (mag_spec[0].size() - 1);
        if (others && !others->fir.empty()) {
            const auto theirs = magnitudes(others->fir);
            max_mag = std::max(max_mag, *std::max_element(theirs.begin(), theirs.end()));
        }
        fir_peak_db = 20.0 * std::log10(max_mag);

        const size_t first = main_tap(ch_ir);
        main_delay = first == ch_ir[0].size() ? 0 : first - std::min(first, linear_delay_samples);
        if (others && others->this_is_one) {
            std::vector<double> only_late(room_at, 0.0);
            if (others->fir.empty()) only_late.push_back(1.0);
            only_late.insert(only_late.end(), others->fir.begin(), others->fir.end());
            ch_ir[0] = ch_ir[1] = only_late;
        }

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
        for (size_t ch = 0; ch < 2; ++ch) ir[ch] = std::move(ch_ir[ch]);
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

    // With `history_only` it takes note of the block, but nothing comes out: little to do, however long the filter is.
    void process_block(double* ch0, double* ch1, int team, bool history_only = false) {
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
            if (history_only) continue;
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
