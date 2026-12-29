#pragma once

#include "brir_synth.hpp"
#include "cache_store.hpp"
#include "simd_kernels.hpp"
#include <atomic>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <numeric>
#include <omp.h>
#include <sndfile.h>
#include <sstream>
#include <sys/stat.h>
#include <unistd.h>

namespace brir {

constexpr const char* kDefaultBrirDir = "/opt/hifi-dsp/filters/brir";
constexpr uint32_t kBrirCacheMagic = 0x42524952u; // "BRIR"
constexpr uint32_t kBrirCacheVer = 8u;

inline bool basename_ok(const std::string& s) noexcept {
    if (s.size() < 5 || s.size() > 128) return false;
    const unsigned char c0 = static_cast<unsigned char>(s[0]);
    const bool first_alnum = (c0 >= 'a' && c0 <= 'z') || (c0 >= 'A' && c0 <= 'Z') || (c0 >= '0' && c0 <= '9');
    if (!first_alnum) return false;
    if (s.find("..") != std::string::npos) return false;
    const size_t n = s.size();
    const bool wav_ext = (s[n - 4] == '.')
                      && (s[n - 3] == 'w' || s[n - 3] == 'W')
                      && (s[n - 2] == 'a' || s[n - 2] == 'A')
                      && (s[n - 1] == 'v' || s[n - 1] == 'V');
    if (!wav_ext) return false;
    for (unsigned char c : s) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
                     || (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.';
        if (!ok) return false;
    }
    return true;
}

inline IR resample_kaiser_ir(const IR& a, int fi, int fo, size_t& out_pad) {
    out_pad = 0;
    if (fi == fo) return a;
    const int64_t g = std::gcd(fi, fo);
    const int r = static_cast<int>(fo / g);
    const double fmin = static_cast<double>(std::min(fi, fo));
    const double h = fmin / static_cast<double>(fi);
    const double gain = static_cast<double>(fi) / static_cast<double>(fo);
    const double cut = (0.5 + 20000.0 / fmin) * h;
    const int M = static_cast<int>(std::ceil(160.0 / h));
    const size_t pad_out = static_cast<size_t>(std::ceil(static_cast<double>(M) * static_cast<double>(fo) / static_cast<double>(fi)));
    out_pad = pad_out;

    const size_t src_n = a[0].size();
    const size_t core_n = (src_n * static_cast<size_t>(fo) + static_cast<size_t>(fi) - 1) / static_cast<size_t>(fi);
    const size_t dst_n = core_n + 2 * pad_out;
    if (dst_n > static_cast<size_t>(fo) * 3ULL + 65536ULL) {
        throw std::runtime_error("Resampled BRIR length exceeds safety cap");
    }

    IR out;
    for (auto& row : out) row.assign(dst_n, 0.0);
    Vec src(4 * src_n); // the four responses side by side, summed together
    for (size_t i = 0; i < src_n; ++i) {
        for (size_t c = 0; c < 4; ++c) src[4 * i + c] = a[c][i];
    }
    const double scale = bessel_i0(12.0);
    const bool use_phase_table = (r <= 4096);

    auto eval_phase = [&](double u, Vec& p_out) {
        p_out.assign(static_cast<size_t>(2 * M + 1), 0.0);
        double psum = 0.0;
        for (int j = -M; j <= M; ++j) {
            const double x = static_cast<double>(j) - u;
            const double l = x / static_cast<double>(M);
            if (std::abs(l) >= 1.0) continue;
            const double t = kPi * cut * x;
            const double val = cut * (t == 0.0 ? 1.0 : (std::sin(t) / t))
                             * (bessel_i0(12.0 * std::sqrt(std::max(0.0, 1.0 - l * l))) / scale);
            p_out[static_cast<size_t>(j + M)] = val;
            psum += val;
        }
        const double mul = (std::abs(psum) > 1e-18) ? (gain / psum) : 0.0;
        for (double& x : p_out) x *= mul;
    };

    const auto resample_at = [&](size_t i, int64_t k, const Vec& p) {
        const int j_lo = static_cast<int>(std::max<int64_t>(-M, -k));
        const int j_hi = static_cast<int>(std::min<int64_t>(M, static_cast<int64_t>(src_n) - 1 - k));
        simd::V4 sum = simd::V4::zero();
        for (int j = j_lo; j <= j_hi; ++j) {
            sum = simd::fma(simd::V4::set1(p[static_cast<size_t>(j + M)]), simd::V4::load(&src[4 * static_cast<size_t>(k + j)]), sum);
        }
        double y[4];
        sum.store(y);
        for (size_t c = 0; c < 4; ++c) out[c][i] = y[c];
    };

    if (use_phase_table) {
        #pragma omp parallel for schedule(static) if (r >= 4)
        for (int b = 0; b < r; ++b) {
            if (static_cast<size_t>(b) >= dst_n) continue;
            Vec p;
            const int64_t base_i = static_cast<int64_t>(b) - static_cast<int64_t>(pad_out);
            int64_t rem = (base_i * static_cast<int64_t>(fi)) % static_cast<int64_t>(fo);
            if (rem < 0) rem += fo;
            const double u = static_cast<double>(rem) / static_cast<double>(fo);
            eval_phase(u, p);
            for (size_t i = static_cast<size_t>(b); i < dst_n; i += static_cast<size_t>(r)) {
                const int64_t num = (static_cast<int64_t>(i) - static_cast<int64_t>(pad_out)) * static_cast<int64_t>(fi);
                resample_at(i, (num >= 0) ? (num / fo) : ((num - fo + 1) / fo), p);
            }
        }
    } else {
        #pragma omp parallel for schedule(static)
        for (size_t i = 0; i < dst_n; ++i) {
            Vec p;
            const int64_t num = (static_cast<int64_t>(i) - static_cast<int64_t>(pad_out)) * static_cast<int64_t>(fi);
            const int64_t k = (num >= 0) ? (num / fo) : ((num - fo + 1) / fo);
            const double u = static_cast<double>(num - k * static_cast<int64_t>(fo)) / static_cast<double>(fo);
            eval_phase(u, p);
            resample_at(i, k, p);
        }
    }
    return out;
}

inline void load_wav_parts(const std::string& dir_path, const std::string& basename,
                           int out_fs, bool legacy_14ch,
                           IR& direct_out, IR& tail_out,
                           size_t& out_delay, int& out_channels,
                           bool& ic_valid, double& out_ic_1khz) {
    if (!basename_ok(basename)) {
        throw std::invalid_argument("Invalid BRIR WAV filename: " + basename);
    }
    if (out_fs < 44100 || out_fs > 768000) {
        throw std::invalid_argument("BRIR unsupported sample rate");
    }
    int dir_fd = ::open(dir_path.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dir_fd < 0) {
        throw std::runtime_error("BRIR filter directory unavailable: " + dir_path);
    }
    int fd = ::openat(dir_fd, basename.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    ::close(dir_fd);
    if (fd < 0) {
        throw std::runtime_error("Cannot open BRIR WAV file: " + basename);
    }
    struct stat st{};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 || st.st_size > 128LL * 1024LL * 1024LL) {
        ::close(fd);
        throw std::runtime_error("BRIR WAV file rejected (not regular file or >128 MiB)");
    }
    SF_INFO sfinfo{};
    std::unique_ptr<SNDFILE, decltype(&sf_close)> sf(sf_open_fd(fd, SFM_READ, &sfinfo, SF_TRUE), sf_close);
    if (!sf) {
        ::close(fd);
        throw std::runtime_error("Failed decoding BRIR WAV header");
    }
    const int typ = sfinfo.format & SF_FORMAT_TYPEMASK;
    const int sub = sfinfo.format & SF_FORMAT_SUBMASK;
    const bool fmt_ok = (typ == SF_FORMAT_WAV || typ == SF_FORMAT_WAVEX || typ == SF_FORMAT_RF64)
                     && (sub == SF_FORMAT_PCM_16 || sub == SF_FORMAT_PCM_24 || sub == SF_FORMAT_PCM_32
                         || sub == SF_FORMAT_FLOAT || sub == SF_FORMAT_DOUBLE);
    const bool geom_ok = (sfinfo.channels == 2 || sfinfo.channels == 4 || sfinfo.channels == 7 || sfinfo.channels == 14)
                      && sfinfo.samplerate >= 44100 && sfinfo.samplerate <= 384000
                      && sfinfo.frames > 0 && sfinfo.frames <= static_cast<sf_count_t>(sfinfo.samplerate) * 5 / 2;
    if (!fmt_ok || !geom_ok) {
        throw std::runtime_error("BRIR WAV format, channel count, rate, or duration (>2.5s) unsupported");
    }

    out_channels = sfinfo.channels;
    std::array<int, 4> idx = {0, 1, 1, 0};
    if (sfinfo.channels == 4) idx = {0, 1, 2, 3};
    else if (sfinfo.channels == 14) idx = {0, 1, 8, legacy_14ch ? 9 : 7};

    IR raw;
    for (auto& v : raw) v.resize(static_cast<size_t>(sfinfo.frames));
    Vec chunk(static_cast<size_t>(4096) * static_cast<size_t>(sfinfo.channels));
    double peak = 0.0;
    for (sf_count_t pos = 0; pos < sfinfo.frames; pos += 4096) {
        const sf_count_t n = std::min<sf_count_t>(4096, sfinfo.frames - pos);
        if (sf_readf_double(sf.get(), chunk.data(), n) != n) {
            throw std::runtime_error("BRIR WAV truncated read");
        }
        for (sf_count_t j = 0; j < n; ++j) {
            for (int c = 0; c < 4; ++c) {
                const double x = chunk[static_cast<size_t>(j) * static_cast<size_t>(sfinfo.channels) + static_cast<size_t>(idx[static_cast<size_t>(c)])];
                if (!std::isfinite(x) || std::abs(x) > 16.0) {
                    throw std::runtime_error("BRIR WAV contains non-finite or out-of-range sample");
                }
                peak = std::max(peak, std::abs(x));
                raw[static_cast<size_t>(c)][static_cast<size_t>(pos + j)] = x;
            }
        }
    }
    if (!(peak > 1e-10)) {
        throw std::runtime_error("BRIR WAV is silent");
    }

    size_t first = 0;
    for (; first < raw[0].size(); ++first) {
        if (std::any_of(raw.begin(), raw.end(), [&](const Vec& v) { return std::abs(v[first]) >= peak * 1e-4; })) {
            break;
        }
    }
    const size_t pre_keep = static_cast<size_t>(static_cast<double>(sfinfo.samplerate) * 0.005);
    const size_t trim = (first > pre_keep) ? (first - pre_keep) : 0;
    for (auto& v : raw) v.erase(v.begin(), v.begin() + static_cast<std::ptrdiff_t>(trim));

    size_t res_pad = 0;
    IR res = resample_kaiser_ir(raw, sfinfo.samplerate, out_fs, res_pad);
    const size_t n_len = res[0].size();
    const auto frames = [&](double sec) { return static_cast<size_t>(sec * static_cast<double>(out_fs)); };
    const auto strongest = [](const Vec& v, size_t from, size_t to) {
        return static_cast<size_t>(std::max_element(v.begin() + static_cast<std::ptrdiff_t>(from), v.begin() + static_cast<std::ptrdiff_t>(to),
                                                    [](double a, double b) { return std::abs(a) < std::abs(b); }) - v.begin());
    };
    size_t search_end = std::min(n_len, res_pad + static_cast<size_t>(static_cast<int64_t>(first - trim) * out_fs / sfinfo.samplerate) + frames(0.006) + 1);
    // Noise ahead of the sound, more than 20 dB below it: look for the direct sound after that.
    double top = 0.0, found = 0.0;
    for (const auto& v : res) {
        top = std::max(top, std::abs(v[strongest(v, 0, n_len)]));
        found = std::max(found, std::abs(v[strongest(v, 0, search_end)]));
    }
    if (found < 0.1 * top) {
        size_t start = search_end;
        while (std::none_of(res.begin(), res.end(), [&](const Vec& v) { return std::abs(v[start]) >= 0.1 * top; })) ++start;
        search_end = std::min(n_len, start + frames(0.006) + 1);
    }
    std::array<size_t, 4> direct_at{};
    for (const size_t near : {0, 3}) {
        // A reflection may be stronger than the direct sound, but it cannot arrive first.
        const auto& v = res[near];
        size_t at = strongest(v, 0, search_end), start = 0;
        while (std::abs(v[start]) < 0.35 * std::abs(v[at])) ++start;
        if (at - start > frames(0.0015)) at = strongest(v, 0, start + frames(0.0015) + 1);
        // Nor can the sound be more than 1.2 ms apart at the two ears.
        const size_t far = near == 0 ? 1 : 2, reach = frames(0.0012);
        direct_at[near] = at;
        direct_at[far] = strongest(res[far], at - std::min(at, reach), std::min(search_end, at + reach + 1));
    }

    for (auto* arr : {&direct_out, &tail_out}) {
        for (auto& v : *arr) v.assign(n_len, 0.0);
    }

    out_delay = n_len;
    for (int c = 0; c < 4; ++c) {
        const auto& v = res[static_cast<size_t>(c)];
        const size_t d_c = direct_at[static_cast<size_t>(c)];
        if (c == 0 || c == 3) {
            if (!(std::abs(v[d_c]) > 1e-10)) {
                throw std::runtime_error("BRIR WAV missing valid ipsilateral direct peak");
            }
            out_delay = std::min(out_delay, d_c);
        }
        for (size_t i = 0; i < n_len; ++i) {
            const double dt_s = std::abs(static_cast<double>(i) - static_cast<double>(d_c)) / static_cast<double>(out_fs);
            const double w = 0.5 + 0.5 * std::cos(kPi * std::clamp((dt_s - 0.002) / 0.0005, 0.0, 1.0));
            direct_out[static_cast<size_t>(c)][i] = v[i] * w;
            tail_out[static_cast<size_t>(c)][i] = v[i] * (1.0 - w);
        }
    }
    const size_t ic_start = std::min(n_len, out_delay + static_cast<size_t>(0.010 * static_cast<double>(out_fs)));
    ic_valid = estimate_tail_ic_1khz(tail_out, out_fs, ic_start, out_ic_1khz);
}

// 64-bit Double-Precision 2x2 UPOLS Matrix Convolver (FFTW3 + deterministic static OpenMP)
class Matrix {
public:
    size_t P = 0;
    size_t Mbin = 0;
    size_t K = 0;
    int nth = 1;
    uint64_t recoveries = 0;

    struct Past { // what is remembered of an input
        size_t pos = 0;
        std::array<CVec, 2> X;
        std::array<Vec, 2> in_buf;
    };

    std::array<CVec, 4> H;
    Past own;
    std::array<CVec, 2> Y;
    std::array<Vec, 2> out_buf;
    fftw_plan fw = nullptr;
    fftw_plan iv = nullptr;

    Matrix() = default;
    Matrix(const Matrix&) = delete;
    Matrix& operator=(const Matrix&) = delete;
    ~Matrix() { destroy(); }

    void destroy() noexcept {
        if (fw) { fftw_destroy_plan(fw); fw = nullptr; }
        if (iv) { fftw_destroy_plan(iv); iv = nullptr; }
    }

    void init(const IR& ir, size_t part, int threads) {
        destroy();
        P = part;
        Mbin = P + 1;
        K = (ir[0].size() + P - 1) / P;
        recoveries = 0;
        nth = std::max(1, threads);
        if (!K || !std::has_single_bit(P)) {
            throw std::runtime_error("Invalid BRIR partition layout");
        }
        // Guard against runaway memory usage (> 256 MiB for FFT arrays)
        const uint64_t mem_bytes = 6ULL * static_cast<uint64_t>(K) * static_cast<uint64_t>(Mbin) * 16ULL;
        if (mem_bytes > 256ULL * 1024ULL * 1024ULL) {
            throw std::runtime_error("BRIR frequency-domain memory budget exceeded (>256 MiB)");
        }
        own = silent_past();
        auto& X = own.X;
        auto& in_buf = own.in_buf;
        for (int c = 0; c < 2; ++c) {
            Y[static_cast<size_t>(c)].assign(Mbin, Cplx{});
            out_buf[static_cast<size_t>(c)].assign(2 * P, 0.0);
        }
        fftw_plan_with_nthreads(1);
        fw = fftw_plan_dft_r2c_1d(static_cast<int>(2 * P), in_buf[0].data(), raw_cplx(X[0].data()),
                                  FFTW_ESTIMATE | FFTW_UNALIGNED);
        iv = fftw_plan_dft_c2r_1d(static_cast<int>(2 * P), raw_cplx(Y[0].data()), out_buf[0].data(),
                                  FFTW_ESTIMATE | FFTW_UNALIGNED);
        if (!fw || !iv) throw std::runtime_error("BRIR FFTW plan creation failed");

        const double inv_f = 1.0 / static_cast<double>(2 * P);
        for (int j = 0; j < 4; ++j) {
            if (ir[static_cast<size_t>(j)].size() != ir[0].size()) {
                throw std::runtime_error("BRIR channel length mismatch");
            }
            H[static_cast<size_t>(j)].assign(K * Mbin, Cplx{});
            for (size_t b = 0; b < K; ++b) {
                std::fill(in_buf[0].begin(), in_buf[0].end(), 0.0);
                const size_t len = std::min(P, ir[static_cast<size_t>(j)].size() - b * P);
                for (size_t i = 0; i < len; ++i) {
                    const double v = ir[static_cast<size_t>(j)][b * P + i];
                    if (!std::isfinite(v)) throw std::runtime_error("Non-finite BRIR tap");
                    in_buf[0][i] = v * inv_f;
                }
                fftw_execute_dft_r2c(fw, in_buf[0].data(), raw_cplx(H[static_cast<size_t>(j)].data() + b * Mbin));
            }
        }
        std::fill(in_buf[0].begin(), in_buf[0].end(), 0.0);
    }

    static inline double clean_sample(double v, uint64_t& bad) noexcept {
        if (std::abs(v) < 1e60) return v; // false for NaN and Inf as well
        ++bad;
        return 0.0;
    }

    // Frames after which an input sample no longer influences the output.
    size_t memory_frames() const noexcept { return (K + 1) * P; }

    Past silent_past() const {
        Past past;
        for (auto& x : past.X) x.assign(K * Mbin, Cplx{});
        for (auto& in : past.in_buf) in.assign(2 * P, 0.0);
        return past;
    }

    void process(double* io, size_t frames) { process(io, frames, own); }

    // Another input can take the same way with a past of its own. Without `wanted` it is only remembered.
    void process(double* io, size_t frames, Past& past, bool wanted = true) {
        if (!K || !P) return;
        auto& X = past.X;
        auto& in_buf = past.in_buf;
        size_t& pos = past.pos;
        if (frames % P != 0) throw std::runtime_error("BRIR block not divisible by partition size");
        constexpr size_t kBinTile = 256;
        const size_t tiles = (Mbin + kBinTile - 1) / kBinTile;
        uint64_t bad[2] = {0, 0};
        #pragma omp parallel num_threads(nth) if (nth > 1 && P * (K + 4) >= 16384)
        for (size_t offset = 0; offset < frames; offset += P) {
            #pragma omp for schedule(static)
            for (int c = 0; c < 2; ++c) {
                const size_t ch = static_cast<size_t>(c);
                double* t = in_buf[ch].data();
                std::memcpy(t, t + P, P * sizeof(double));
                for (size_t j = 0; j < P; ++j) t[P + j] = clean_sample(io[2 * (offset + j) + ch], bad[ch]);
                fftw_execute_dft_r2c(fw, t, raw_cplx(X[ch].data() + Mbin * pos));
            }
            if (!wanted) {
                #pragma omp single
                pos = (pos + 1) % K;
                continue;
            }
            #pragma omp for schedule(static)
            for (size_t w = 0; w < tiles; ++w) {
                const size_t k0 = w * kBinTile;
                const size_t n = std::min(kBinTile, Mbin - k0);
                for (size_t c = 0; c < 2; ++c) {
                    std::fill_n(Y[c].begin() + static_cast<std::ptrdiff_t>(k0), n, Cplx{});
                }
                for (size_t b = 0; b < K; ++b) {
                    const size_t s = Mbin * ((pos + K - b) % K) + k0;
                    const size_t d = Mbin * b + k0;
                    for (size_t ear = 0; ear < 2; ++ear) {
                        double* acc = reinterpret_cast<double*>(Y[ear].data() + k0);
                        for (size_t src = 0; src < 2; ++src) {
                            simd::cmul_acc(acc, reinterpret_cast<const double*>(X[src].data() + s),
                                           reinterpret_cast<const double*>(H[2 * src + ear].data() + d), n);
                        }
                    }
                }
            }
            #pragma omp for schedule(static)
            for (int c = 0; c < 2; ++c) {
                const size_t ch = static_cast<size_t>(c);
                fftw_execute_dft_c2r(iv, raw_cplx(Y[ch].data()), out_buf[ch].data());
                for (size_t j = 0; j < P; ++j) {
                    io[2 * (offset + j) + ch] = clean_sample(out_buf[ch][P + j], bad[ch]);
                }
            }
            #pragma omp single
            pos = (pos + 1) % K;
        }
        recoveries += bad[0] + bad[1];
    }
};

struct Stage {
    bool enabled = false;
    Params params{};
    int fs = 0;
    int src_channels = 0;
    size_t delay = 0;
    size_t ir_len = 0;
    double norm_db = 0.0;
    bool ic_valid = false;
    double ic_1khz = 0.0;
    IR active_ir{}; // kept until loudness calibration finishes, then released
    Matrix mat;

    static std::string room_cache_path(const std::string& cache_dir, int room_id, int head_id, double angle_deg, int fs_val) {
        return cache_dir + "/brir_v" + std::to_string(kBrirCacheVer) + "_r" + std::to_string(room_id) + "_h" + std::to_string(head_id)
            + "_a" + std::to_string(std::llround(angle_deg * 100.0)) + "_fs" + std::to_string(fs_val) + ".bin";
    }

    // Synthesised room from the disk cache, or freshly built and, for playback, stored.
    static void load_room(const std::string& cache_dir, int room_id, int head_id, double angle_deg, int fs_val,
                          IR& direct_out, IR& tail_out, size_t& out_delay, bool& ic_val, double& out_ic, bool store = true) {
        if (try_load_room_cache(cache_dir, room_id, head_id, angle_deg, fs_val, direct_out, tail_out, out_delay, ic_val, out_ic)) return;
        synthesize_room_parts(room_id, head_id, angle_deg, fs_val, direct_out, tail_out, out_delay, ic_val, out_ic);
        if (store) save_room_cache(cache_dir, room_id, head_id, angle_deg, fs_val, direct_out, tail_out, out_delay, ic_val, out_ic);
    }

    static bool try_load_room_cache(const std::string& cache_dir, int room_id, int head_id, double angle_deg, int fs_val,
                                    IR& direct_out, IR& tail_out, size_t& out_delay, bool& ic_val, double& out_ic) {
        if (cache_dir.empty()) return false;
        const std::string path = room_cache_path(cache_dir, room_id, head_id, angle_deg, fs_val);
        std::ifstream in(path, std::ios::binary);
        if (!in) return false;
        uint32_t magic = 0, ver = 0, ic_flag = 0;
        uint64_t n_len = 0, del = 0;
        double ic_v = 0.0;
        in.read(reinterpret_cast<char*>(&magic), 4);
        in.read(reinterpret_cast<char*>(&ver), 4);
        in.read(reinterpret_cast<char*>(&n_len), 8);
        in.read(reinterpret_cast<char*>(&del), 8);
        in.read(reinterpret_cast<char*>(&ic_flag), 4);
        in.read(reinterpret_cast<char*>(&ic_v), 8);
        if (!in || magic != kBrirCacheMagic || ver != kBrirCacheVer || n_len == 0 || n_len > 2400000ULL || del >= n_len) {
            return false;
        }
        for (auto* arr : {&direct_out, &tail_out}) {
            for (auto& v : *arr) {
                v.resize(static_cast<size_t>(n_len));
                in.read(reinterpret_cast<char*>(v.data()), static_cast<std::streamsize>(n_len * sizeof(double)));
                if (!in) return false;
                for (double x : v) if (!std::isfinite(x)) return false;
            }
        }
        out_delay = static_cast<size_t>(del);
        cache_store::touch(path);
        ic_val = (ic_flag != 0) && std::isfinite(ic_v);
        out_ic = ic_val ? ic_v : 0.0;
        return true;
    }

    static void save_room_cache(const std::string& cache_dir, int room_id, int head_id, double angle_deg, int fs_val,
                                const IR& direct_in, const IR& tail_in, size_t delay_val, bool ic_val, double ic_v) {
        const uint32_t magic = kBrirCacheMagic, ver = kBrirCacheVer, ic_flag = ic_val ? 1u : 0u;
        const uint64_t n_len = direct_in[0].size(), del = delay_val;
        write_cache(cache_dir, room_cache_path(cache_dir, room_id, head_id, angle_deg, fs_val), [&](const auto& write_all) {
            bool ok = write_all(&magic, 4) && write_all(&ver, 4) && write_all(&n_len, 8)
                   && write_all(&del, 8) && write_all(&ic_flag, 4) && write_all(&ic_v, 8);
            for (const auto* arr : {&direct_in, &tail_in}) {
                for (const auto& v : *arr) ok = ok && write_all(v.data(), static_cast<size_t>(n_len) * sizeof(double));
            }
            return ok;
        });
    }

    // K-weighted level of a room. It takes four transforms over seconds of audio, so it is kept too, under a name made
    // of the very samples it belongs to.
    static double room_gk_db(const std::string& cache_dir, int fs_val, const IR& wet, size_t nfft) {
        const auto mix = [](uint64_t h, uint64_t v) { h = (h ^ v) * 0x9e3779b97f4a7c15ULL; return h ^ (h >> 29); };
        struct Kept { uint64_t about[6]; double db; uint64_t check; } want{{1, 2, 3, 4, static_cast<uint64_t>(fs_val), nfft}, 0.0, 0}, kept{};
        uint64_t name = kBrirCacheMagic;
        std::string path;
        if (!cache_dir.empty()) {
            for (size_t i = 0; i < wet[0].size(); ++i) {
                for (size_t c = 0; c < 4; ++c) want.about[c] = mix(want.about[c], std::bit_cast<uint64_t>(wet[c][i]));
            }
            for (const uint64_t v : want.about) name = mix(name, v);
            path = cache_dir + "/brir_v" + std::to_string(kBrirCacheVer) + "_level_" + std::to_string(name) + ".bin";
            std::ifstream in(path, std::ios::binary);
            if (in.read(reinterpret_cast<char*>(&kept), sizeof kept) && std::equal(std::begin(kept.about), std::end(kept.about), want.about)
                && kept.check == mix(name, std::bit_cast<uint64_t>(kept.db))) {
                cache_store::touch(path);
                return kept.db;
            }
        }
        want.db = compute_matrix_gk_db(wet, fs_val, nfft);
        want.check = mix(name, std::bit_cast<uint64_t>(want.db));
        write_cache(cache_dir, path, [&](const auto& write_all) { return write_all(&want, sizeof want); });
        return want.db;
    }

    template <class Fill>
    static void write_cache(const std::string& dir, const std::string& path, Fill&& fill) {
        cache_store::write(dir, path, "brir_v", cache_store::kRoomBytes, fill);
    }

    void configure(const Params& p, int ana_fs, size_t host_ana_block, int threads,
                   const std::string& cache_dir, const std::string& brir_dir = kDefaultBrirDir) {
        enabled = false;
        params = p;
        params.angle = std::round(p.angle * 100.0) / 100.0;
        fs = ana_fs;
        src_channels = 0;
        delay = 0;
        ir_len = 0;
        norm_db = 0.0;
        ic_valid = false;
        ic_1khz = 0.0;
        for (auto& v : active_ir) v.clear();
        if (!p.active()) return;

        IR direct_ir, tail_ir;
        if (p.room == "custom") {
            load_wav_parts(brir_dir, p.wav_file, ana_fs, p.legacy_14ch,
                           direct_ir, tail_ir, delay, src_channels, ic_valid, ic_1khz);
        } else {
            const int rid = parse_room_id(p.room);
            if (rid < 0) throw std::invalid_argument("Unknown BRIR room: " + p.room);
            src_channels = 4;
            const int hid = hrtf::parse_head_id(p.head);
            if (hid < 0) throw std::invalid_argument("Unknown BRIR head: " + p.head);
            load_room(cache_dir, rid, hid, params.angle, ana_fs, direct_ir, tail_ir, delay, ic_valid, ic_1khz);
        }
        if (params.ambience <= 0.0) {
            ic_valid = false;
            ic_1khz = 0.0;
        }

        ir_len = direct_ir[0].size();
        IR wet;
        for (int c = 0; c < 4; ++c) {
            wet[static_cast<size_t>(c)].resize(ir_len);
            for (size_t i = 0; i < ir_len; ++i) {
                wet[static_cast<size_t>(c)][i] = direct_ir[static_cast<size_t>(c)][i]
                                               + p.ambience * tail_ir[static_cast<size_t>(c)][i];
            }
        }
        const size_t nfft = std::bit_ceil(std::max<size_t>(2 * ir_len, static_cast<size_t>(4 * ana_fs)));
        norm_db = -room_gk_db(cache_dir, ana_fs, wet, nfft);
        if (!std::isfinite(norm_db) || std::abs(norm_db) > 30.0) {
            throw std::runtime_error("BRIR normalization out of safe [-30, +30] dB bounds");
        }
        const double s = std::pow(10.0, norm_db / 20.0);
        for (int c = 0; c < 4; ++c) {
            active_ir[static_cast<size_t>(c)].resize(ir_len);
            for (size_t i = 0; i < ir_len; ++i) {
                active_ir[static_cast<size_t>(c)][i] = p.mix * s * wet[static_cast<size_t>(c)][i];
            }
        }
        if (p.mix < 1.0 && delay < ir_len) {
            active_ir[0][delay] += (1.0 - p.mix);
            active_ir[3][delay] += (1.0 - p.mix);
        }

        // The host already delivers audio in blocks of this size, so a partition up to one block adds no
        // latency; larger partitions cut the spectral MAC work roughly in proportion.
        constexpr size_t kMaxPart = 65536;
        const size_t part = std::bit_floor(std::min(host_ana_block, kMaxPart));
        mat.init(active_ir, std::max<size_t>(64, part), threads);
        enabled = true;
    }

    void release_time_ir() noexcept {
        for (auto& v : active_ir) Vec{}.swap(v);
    }
};

// Samples the response keeps ringing after the direct sound at the given rate.
inline size_t tail_length(const Params& p, int fs, const std::string& brir_dir = kDefaultBrirDir) {
    if (p.room != "custom") {
        const int rid = parse_room_id(p.room);
        if (rid < 0) throw std::invalid_argument("Unknown BRIR room: " + p.room);
        const auto len = detail::room_length(kRooms[static_cast<size_t>(rid)], fs);
        return len.total - 1 - len.lead;
    }
    IR direct_ir, tail_ir;
    size_t delay = 0;
    int ch = 0;
    bool ic_ok = false;
    double ic_val = 0.0;
    load_wav_parts(brir_dir, p.wav_file, fs, p.legacy_14ch, direct_ir, tail_ir, delay, ch, ic_ok, ic_val);
    return direct_ir[0].size() - 1 - delay;
}

// Smoothed power of a room as JSON for the panel, in terms from which it draws every mix and ambience.
inline int emit_preview_json(const Params& p, int fs, const std::string& cache_dir,
                             const std::string& brir_dir = kDefaultBrirDir) {
    IR direct_ir, tail_ir;
    size_t delay = 0;
    int ch = 4;
    bool ic_ok = false;
    double ic_val = 0.0;
    const double q_angle = std::round(p.angle * 100.0) / 100.0;
    if (p.room == "custom") {
        load_wav_parts(brir_dir, p.wav_file, fs, false, direct_ir, tail_ir, delay, ch, ic_ok, ic_val);
    } else {
        const int rid = parse_room_id(p.room);
        if (rid < 0) throw std::invalid_argument("Invalid BRIR preview room: " + p.room);
        const int hid = hrtf::parse_head_id(p.head);
        if (hid < 0) throw std::invalid_argument("Invalid BRIR preview head: " + p.head);
        Stage::load_room(cache_dir, rid, hid, q_angle, fs, direct_ir, tail_ir, delay, ic_ok, ic_val, false);
    }
    const size_t n_len = direct_ir[0].size();
    const size_t nfft = std::bit_ceil(std::max<size_t>(2 * n_len, static_cast<size_t>(4 * fs)));
    const auto hd = compute_ir_spectra(direct_ir, nfft);
    const auto ht = compute_ir_spectra(tail_ir, nfft);

    const double fmax = std::min(20000.0, 0.5 * static_cast<double>(fs));
    double norm = 0.0, ed = 0.0, edt = 0.0, et = 0.0;
    for (size_t i = 1; i <= nfft / 2; ++i) {
        const double f = static_cast<double>(i) * static_cast<double>(fs) / static_cast<double>(nfft);
        if (f < 20.0 || f > fmax) continue;
        const double w = kw_power(f, static_cast<double>(fs)) / f;
        norm += w;
        for (int c = 0; c < 4; ++c) {
            const Cplx d0 = hd[static_cast<size_t>(c)][i];
            const Cplx t0 = ht[static_cast<size_t>(c)][i];
            ed  += 0.5 * w * std::norm(d0);
            edt += 0.5 * w * std::real(d0 * std::conj(t0));
            et  += 0.5 * w * std::norm(t0);
        }
    }
    if (norm > 0.0) { ed /= norm; edt /= norm; et /= norm; }

    // Enforce identical [-30, +30] dB normalization safety across ALL valid ambience in [0, 1]
    auto check_amb_bounds = [&](double amb) {
        const double e_wet = ed + 2.0 * edt * amb + et * amb * amb;
        const double ndb = (e_wet > 1e-30) ? (-10.0 * std::log10(e_wet)) : 1e9;
        if (!std::isfinite(ndb) || std::abs(ndb) > 30.0) {
            throw std::runtime_error("BRIR normalization out of safe [-30, +30] dB bounds");
        }
    };
    check_amb_bounds(0.0);
    check_amb_bounds(0.5);
    check_amb_bounds(1.0);
    if (et > 1e-30) {
        const double a_star = -edt / et;
        if (a_star > 0.0 && a_star < 1.0) check_amb_bounds(a_star);
    }

    // Power around 300 frequencies per decade from 20 Hz up, averaged under a raised cosine over the logarithm of frequency
    // that is a sixth of an octave wide at half height. Mean power of both ears = (mix * level)^2 * (direct + 2 * ambience *
    // cross + ambience^2 * tail) + 2 * mix * level * (1 - mix) * (direct_dry + ambience * tail_dry) + (1 - mix)^2.
    constexpr double kPerDecade = 300.0, kReach = 1.0 / 6.0; // octaves to either side
    const double top = std::min(80000.0, 0.5 * static_cast<double>(fs));
    Vec hz;
    for (int i = 0; hz.empty() || hz.back() < top; ++i) hz.push_back(std::min(top, 20.0 * std::pow(10.0, i / kPerDecade)));
    using Terms = std::array<double, 6>; // the last one counts
    std::vector<Terms> at(hz.size(), Terms{});
    const double df = static_cast<double>(fs) / static_cast<double>(nfft);
    const size_t last = std::min(nfft / 2, static_cast<size_t>(top * std::exp2(kReach) / df));
    const auto turn = [&](size_t bin) { return std::polar(1.0, 2.0 * kPi * static_cast<double>(bin * delay % nfft) / static_cast<double>(nfft)); };
    const Cplx step = turn(1);
    for (size_t i = 1; i <= last;) {
        // Bins much closer together than the average is wide are summed first.
        Terms sum{};
        const double from = static_cast<double>(i) * df, to = from * std::exp2(kReach / 64.0);
        Cplx dry = turn(i);
        size_t n = 0;
        for (; i <= last && (n == 0 || static_cast<double>(i) * df < to); ++i, ++n, dry *= step) {
            Terms v{};
            for (size_t c = 0; c < 4; ++c) {
                const Cplx d = hd[c][i], t = ht[c][i];
                v[0] += std::norm(d), v[1] += std::real(d * std::conj(t)), v[2] += std::norm(t);
                if (c == 0 || c == 3) v[3] += std::real(d * dry), v[4] += std::real(t * dry);
            }
            v[5] = 2.0;
            for (size_t j = 0; j < v.size(); ++j) sum[j] += 0.5 * v[j] / static_cast<double>(i);
        }
        const double f = from + 0.5 * static_cast<double>(n - 1) * df;
        for (auto k = std::lower_bound(hz.begin(), hz.end(), f * std::exp2(-kReach)); k != hz.end() && *k < f * std::exp2(kReach); ++k) {
            const double w = 0.5 + 0.5 * std::cos(kPi / kReach * std::log2(f / *k));
            for (size_t j = 0; j < sum.size(); ++j) at[static_cast<size_t>(k - hz.begin())][j] += w * sum[j];
        }
    }

    std::ostringstream o;
    o << std::setprecision(9);
    o << "{\"rate\":" << fs << ",\"nfft\":" << nfft << ",\"delay\":" << delay
      << ",\"taps\":" << n_len << ",\"channels\":" << ch << ",\"ic_1khz\":";
    if (ic_ok) o << ic_val; else o << "null";
    o << ",\"energy\":[" << ed << "," << edt << "," << et << "],\"hz\":[" << std::setprecision(7);
    for (size_t i = 0; i < hz.size(); ++i) o << (i ? "," : "") << hz[i];
    o << "],\"power\":[";
    for (size_t i = 0; i < at.size(); ++i) {
        for (size_t j = 0; j < 5; ++j) o << (j ? "," : i ? ",[" : "[") << at[i][j] / at[i][5];
        o << "]";
    }
    o << "]}\n";
    std::cout << o.str();
    return 0;
}

} // namespace brir
