#pragma once

#include "brir_file.hpp"
#include "cache_store.hpp"
#include "simd_kernels.hpp"
#include <atomic>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <omp.h>
#include <span>
#include <sstream>

namespace brir {

constexpr uint32_t kBrirCacheMagic = 0x42524952u; // "BRIR"
constexpr uint32_t kBrirCacheVer = 8u;

// 64-bit Double-Precision UPOLS Matrix Convolver from two or more sources to two ears (FFTW3 + deterministic static OpenMP)
class Matrix {
public:
    size_t stride = 2;                 // channels of the input
    std::vector<size_t> from = {0, 1}; // which of them each source is
    size_t P = 0;
    size_t Mbin = 0;
    size_t K = 0;
    int nth = 1;
    uint64_t recoveries = 0;

    struct Past { // what is remembered of an input
        size_t pos = 0;
        std::vector<CVec> X; // of each source
        std::vector<Vec> in_buf;
    };

    std::vector<CVec> H; // from each source to the left and to the right ear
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

    // `ir` has the responses of both ears to each source.
    void init(std::span<const Vec> ir, size_t part, int threads) {
        destroy();
        P = part;
        Mbin = P + 1;
        K = (ir[0].size() + P - 1) / P;
        recoveries = 0;
        nth = std::max(1, threads);
        if (!K || !std::has_single_bit(P)) {
            throw std::runtime_error("Invalid BRIR partition layout");
        }
        if (ir.size() != 2 * from.size()) throw std::runtime_error("BRIR channel count mismatch");
        // Guard against runaway memory usage (> 128 MiB for the FFT arrays of a source)
        const uint64_t mem_bytes = 3ULL * from.size() * static_cast<uint64_t>(K) * static_cast<uint64_t>(Mbin) * 16ULL;
        if (mem_bytes > from.size() * 128ULL * 1024ULL * 1024ULL) {
            throw std::runtime_error("BRIR frequency-domain memory budget exceeded (>128 MiB for a source)");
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
        H.resize(ir.size());
        for (size_t j = 0; j < ir.size(); ++j) {
            if (ir[j].size() != ir[0].size()) {
                throw std::runtime_error("BRIR channel length mismatch");
            }
            H[j].assign(K * Mbin, Cplx{});
            for (size_t b = 0; b < K; ++b) {
                std::fill(in_buf[0].begin(), in_buf[0].end(), 0.0);
                const size_t len = std::min(P, ir[j].size() - b * P);
                for (size_t i = 0; i < len; ++i) {
                    const double v = ir[j][b * P + i];
                    if (!std::isfinite(v)) throw std::runtime_error("Non-finite BRIR tap");
                    in_buf[0][i] = v * inv_f;
                }
                fftw_execute_dft_r2c(fw, in_buf[0].data(), raw_cplx(H[j].data() + b * Mbin));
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
        return {0, std::vector<CVec>(from.size(), CVec(K * Mbin)), std::vector<Vec>(from.size(), Vec(2 * P, 0.0))};
    }

    void process(double* io, size_t frames) { process(io, frames, own); }

    // `io` holds the frames of the input and then, from its start on, those of both ears. Another input can take the same way
    // with a past of its own. Without `wanted` it is only remembered.
    void process(double* io, size_t frames, Past& past, bool wanted = true) {
        if (!K || !P) return;
        auto& X = past.X;
        auto& in_buf = past.in_buf;
        size_t& pos = past.pos;
        if (frames % P != 0) throw std::runtime_error("BRIR block not divisible by partition size");
        constexpr size_t kBinTile = 256;
        const size_t tiles = (Mbin + kBinTile - 1) / kBinTile;
        const int sources = static_cast<int>(from.size());
        uint64_t bad = 0;
        #pragma omp parallel num_threads(nth) if (nth > 1 && P * (K + 4) >= 16384) reduction(+:bad)
        for (size_t offset = 0; offset < frames; offset += P) {
            #pragma omp for schedule(static)
            for (int c = 0; c < sources; ++c) {
                const size_t ch = static_cast<size_t>(c);
                double* t = in_buf[ch].data();
                const double* in = io + stride * offset + from[ch];
                std::memcpy(t, t + P, P * sizeof(double));
                for (size_t j = 0; j < P; ++j) t[P + j] = clean_sample(in[stride * j], bad);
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
                        for (size_t src = 0; src < X.size(); ++src) {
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
                    io[2 * (offset + j) + ch] = clean_sample(out_buf[ch][P + j], bad);
                }
            }
            #pragma omp single
            pos = (pos + 1) % K;
        }
        recoveries += bad;
    }
};

// For names made of the very samples that a file belongs to.
inline uint64_t stirred(uint64_t h, uint64_t v) noexcept {
    h = (h ^ v) * 0x9e3779b97f4a7c15ULL;
    return h ^ (h >> 29);
}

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

    // `more` tells apart what else there is of the same room.
    static std::string room_cache_path(const std::string& cache_dir, int room_id, int head_id, double angle_deg, int fs_val,
                                       const std::string& more = "") {
        return cache_dir + "/brir_v" + std::to_string(kBrirCacheVer) + "_r" + std::to_string(room_id) + "_h" + std::to_string(head_id)
            + "_a" + std::to_string(std::llround(angle_deg * 100.0)) + more + "_fs" + std::to_string(fs_val) + ".bin";
    }

    static std::string room_cache_path(const std::string& cache_dir, uint64_t file, const std::string& more, int fs_val) {
        return cache_dir + "/brir_v" + std::to_string(kBrirCacheVer) + "_own_" + std::to_string(file) + more + "_fs" + std::to_string(fs_val) + ".bin";
    }

    // Synthesised room from the disk cache, or freshly built and, for playback, stored.
    static void load_room(const std::string& cache_dir, int room_id, int head_id, double angle_deg, int fs_val,
                          IR& direct_out, IR& tail_out, size_t& out_delay, bool& ic_val, double& out_ic, bool store = true) {
        load_room(cache_dir, room_cache_path(cache_dir, room_id, head_id, angle_deg, fs_val), direct_out, tail_out, out_delay, ic_val, out_ic, [&] {
            synthesize_room_parts(room_id, head_id, angle_deg, fs_val, direct_out, tail_out, out_delay, ic_val, out_ic);
        }, store);
    }
    template <class Make>
    static void load_room(const std::string& cache_dir, const std::string& path, IR& direct_out, IR& tail_out, size_t& out_delay,
                          bool& ic_val, double& out_ic, Make&& make, bool store = true) {
        if (!cache_dir.empty() && try_load_room_cache(path, direct_out, tail_out, out_delay, ic_val, out_ic)) return;
        make();
        if (store) save_room_cache(cache_dir, path, direct_out, tail_out, out_delay, ic_val, out_ic);
    }

    static bool try_load_room_cache(const std::string& path, IR& direct_out, IR& tail_out, size_t& out_delay, bool& ic_val, double& out_ic) {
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

    static void save_room_cache(const std::string& cache_dir, const std::string& path,
                                const IR& direct_in, const IR& tail_in, size_t delay_val, bool ic_val, double ic_v) {
        const uint32_t magic = kBrirCacheMagic, ver = kBrirCacheVer, ic_flag = ic_val ? 1u : 0u;
        const uint64_t n_len = direct_in[0].size(), del = delay_val;
        write_cache(cache_dir, path, [&](const auto& write_all) {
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
    static double room_gk_db(const std::string& cache_dir, int fs_val, const IR& wet, size_t nfft, int meter_fs) {
        struct Kept { uint64_t about[6]; double db; uint64_t check; } want{{1, 2, 3, 4, static_cast<uint64_t>(fs_val), nfft}, 0.0, 0}, kept{};
        if (meter_fs != fs_val) want.about[4] += static_cast<uint64_t>(meter_fs) << 32;
        uint64_t name = kBrirCacheMagic;
        std::string path;
        if (!cache_dir.empty()) {
            for (size_t i = 0; i < wet[0].size(); ++i) {
                for (size_t c = 0; c < 4; ++c) want.about[c] = stirred(want.about[c], std::bit_cast<uint64_t>(wet[c][i]));
            }
            for (const uint64_t v : want.about) name = stirred(name, v);
            path = cache_dir + "/brir_v" + std::to_string(kBrirCacheVer) + "_level_" + std::to_string(name) + ".bin";
            std::ifstream in(path, std::ios::binary);
            if (in.read(reinterpret_cast<char*>(&kept), sizeof kept) && std::equal(std::begin(kept.about), std::end(kept.about), want.about)
                && kept.check == stirred(name, std::bit_cast<uint64_t>(kept.db))) {
                cache_store::touch(path);
                return kept.db;
            }
        }
        want.db = compute_matrix_gk_db(wet, fs_val, nfft, meter_fs);
        want.check = stirred(name, std::bit_cast<uint64_t>(want.db));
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
            load_wav_parts(brir_dir, p.wav_file, ana_fs, direct_ir, tail_ir, delay, src_channels, ic_valid, ic_1khz);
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
        norm_db = make_wet(direct_ir, tail_ir, ana_fs, ana_fs, cache_dir, active_ir);
        if (p.mix < 1.0 && delay < ir_len) {
            active_ir[0][delay] += (1.0 - p.mix);
            active_ir[3][delay] += (1.0 - p.mix);
        }
        mat.init(active_ir, partition(host_ana_block), threads);
        enabled = true;
    }

    // What of the sound of two loudspeakers is heard of the room. Returns the gain in dB for that: the one given, or one that
    // makes it as loud as the sound without the room.
    double make_wet(const IR& direct, const IR& tail, int rate, int meter_rate, const std::string& cache_dir, IR& out,
                    std::optional<double> given = {}) const {
        const size_t n = direct[0].size();
        IR wet;
        for (size_t c = 0; c < 4; ++c) {
            wet[c].resize(n);
            for (size_t i = 0; i < n; ++i) wet[c][i] = direct[c][i] + params.ambience * tail[c][i];
        }
        const size_t nfft = std::bit_ceil(std::max<size_t>(2 * n, static_cast<size_t>(4 * rate)));
        const double gain_db = given ? *given : -room_gk_db(cache_dir, rate, wet, nfft, meter_rate);
        if (!std::isfinite(gain_db) || std::abs(gain_db) > 30.0) {
            throw std::runtime_error("BRIR normalization out of safe [-30, +30] dB bounds");
        }
        const double s = std::pow(10.0, gain_db / 20.0);
        for (size_t c = 0; c < 4; ++c) {
            out[c].resize(n);
            for (size_t i = 0; i < n; ++i) out[c][i] = params.mix * s * wet[c][i];
        }
        return gain_db;
    }

    // The host already delivers audio in blocks of this size, so a partition up to one block adds no
    // latency; larger partitions cut the spectral MAC work roughly in proportion.
    static size_t partition(size_t host_block) noexcept {
        constexpr size_t kMaxPart = 65536;
        return std::max<size_t>(64, std::bit_floor(std::min(host_block, kMaxPart)));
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
    load_wav_parts(brir_dir, p.wav_file, fs, direct_ir, tail_ir, delay, ch, ic_ok, ic_val);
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
        load_wav_parts(brir_dir, p.wav_file, fs, direct_ir, tail_ir, delay, ch, ic_ok, ic_val);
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
