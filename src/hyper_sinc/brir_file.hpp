#pragma once

#include "brir_synth.hpp"
#include <fcntl.h>
#include <memory>
#include <numeric>
#include <sndfile.h>
#include <sys/stat.h>
#include <unistd.h>

// ============================================================
// Rooms of the listener's own: WAV files with the responses from two or more loudspeakers to both ears
// ============================================================
namespace brir {

constexpr const char* kDefaultBrirDir = "/opt/hifi-dsp/filters/brir";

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

// The channels of a file from two loudspeakers: from the left one to the left and to the right ear, then from the right one.
using WavPair = std::array<int, 4>;

// The pair that begins with channel `first` in the order of HeSuVi: FL-L FL-R SL-L SL-R BL-L BL-R FC-L FR-R FR-L SR-R SR-L
// BR-R BR-L FC-R, as PipeWire has it in sink-virtual-surround-7.1-hesuvi.conf (MIT). A file with 7 channels ends after FC-L.
// Its right side mirrors the left one.
constexpr WavPair hesuvi_pair(int first, int channels) noexcept {
    return channels == 14 ? WavPair{first, first + 1, first + 8, first + 7} : WavPair{first, first + 1, first + 1, first};
}

struct WavFile {
    int rate = 0, channels = 0;
    std::vector<IR> pairs; // all of them from the same moment on
    std::vector<std::array<double, 4>> peak;
    std::vector<std::array<size_t, 2>> first; // where the sound of either loudspeaker sets in, for the front pair that of both
};

// Reads the pairs that `pick` names for the number of channels, the front one first. They begin 5 ms ahead of its sound, or
// earlier if another one is heard before it.
template <class Pick>
WavFile read_wav(const std::string& dir_path, const std::string& basename, int out_fs, Pick&& pick) {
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

    WavFile file;
    file.rate = sfinfo.samplerate;
    file.channels = sfinfo.channels;
    const std::vector<WavPair> picked = pick(file.channels);
    file.pairs.resize(picked.size());
    for (auto& pair : file.pairs) {
        for (auto& v : pair) v.resize(static_cast<size_t>(sfinfo.frames));
    }
    file.peak.resize(picked.size());
    Vec chunk(static_cast<size_t>(4096) * static_cast<size_t>(sfinfo.channels));
    for (sf_count_t pos = 0; pos < sfinfo.frames; pos += 4096) {
        const sf_count_t n = std::min<sf_count_t>(4096, sfinfo.frames - pos);
        if (sf_readf_double(sf.get(), chunk.data(), n) != n) {
            throw std::runtime_error("BRIR WAV truncated read");
        }
        for (size_t i = 0; i < picked.size(); ++i) {
            for (sf_count_t j = 0; j < n; ++j) {
                for (size_t c = 0; c < 4; ++c) {
                    const double x = chunk[static_cast<size_t>(j) * static_cast<size_t>(sfinfo.channels) + static_cast<size_t>(picked[i][c])];
                    if (!std::isfinite(x) || std::abs(x) > 16.0) {
                        throw std::runtime_error("BRIR WAV contains non-finite or out-of-range sample");
                    }
                    file.peak[i][c] = std::max(file.peak[i][c], std::abs(x));
                    file.pairs[i][c][static_cast<size_t>(pos + j)] = x;
                }
            }
        }
    }
    const auto onset = [&](size_t i, size_t from, size_t to) {
        const double level = 1e-4 * *std::max_element(file.peak[i].begin() + from, file.peak[i].begin() + to);
        size_t at = 0;
        while (std::none_of(file.pairs[i].begin() + from, file.pairs[i].begin() + to, [&](const Vec& v) { return std::abs(v[at]) >= level; })) ++at;
        return at;
    };
    if (!(*std::max_element(file.peak[0].begin(), file.peak[0].end()) > 1e-10)) {
        throw std::runtime_error("BRIR WAV is silent");
    }
    const size_t front = onset(0, 0, 4);
    file.first.push_back({front, front});
    size_t earliest = front;
    for (size_t i = 1; i < picked.size(); ++i) {
        file.first.push_back({onset(i, 0, 2), onset(i, 2, 4)});
        earliest = std::min({earliest, file.first[i][0], file.first[i][1]});
    }
    // In steps that leave the samples at the new rate where they are, whatever another pair needs.
    const auto pre_keep = static_cast<int64_t>(static_cast<double>(file.rate) * 0.005);
    const int64_t step = file.rate / std::gcd(file.rate, out_fs);
    int64_t trim = std::max<int64_t>(static_cast<int64_t>(front) - pre_keep, 0);
    while (trim > std::max<int64_t>(static_cast<int64_t>(earliest) - pre_keep, 0)) trim -= step;
    for (size_t i = 0; i < picked.size(); ++i) {
        for (auto& v : file.pairs[i]) {
            v.erase(v.begin(), v.begin() + std::max<int64_t>(trim, 0));
            v.insert(v.begin(), static_cast<size_t>(std::max<int64_t>(-trim, 0)), 0.0);
        }
        for (size_t& at : file.first[i]) at = static_cast<size_t>(static_cast<int64_t>(at) - trim);
    }
    return file;
}

// The responses of a pair at `out_fs`, with the direct sound apart from what follows it. `first` is where the sound of either
// loudspeaker sets in.
inline detail::RoomParts split_wav(const IR& raw, const std::array<size_t, 2>& first, int rate, int out_fs) {
    size_t res_pad = 0;
    IR res = resample_kaiser_ir(raw, rate, out_fs, res_pad);
    const size_t n_len = res[0].size();
    const auto frames = [&](double sec) { return static_cast<size_t>(sec * static_cast<double>(out_fs)); };
    const auto strongest = [](const Vec& v, size_t from, size_t to) {
        return static_cast<size_t>(std::max_element(v.begin() + static_cast<std::ptrdiff_t>(from), v.begin() + static_cast<std::ptrdiff_t>(to),
                                                    [](double a, double b) { return std::abs(a) < std::abs(b); }) - v.begin());
    };
    // By when the direct sound has arrived that sets in there.
    const auto latest = [&](size_t sets_in) {
        size_t end = std::min(n_len, res_pad + static_cast<size_t>(static_cast<int64_t>(sets_in) * out_fs / rate) + frames(0.006) + 1);
        // Noise ahead of the sound, more than 20 dB below it: look for the direct sound after that.
        double top = 0.0, found = 0.0;
        for (const auto& v : res) {
            top = std::max(top, std::abs(v[strongest(v, 0, n_len)]));
            found = std::max(found, std::abs(v[strongest(v, 0, end)]));
        }
        if (found < 0.1 * top) {
            size_t start = end;
            while (std::none_of(res.begin(), res.end(), [&](const Vec& v) { return std::abs(v[start]) >= 0.1 * top; })) ++start;
            end = std::min(n_len, start + frames(0.006) + 1);
        }
        return end;
    };
    std::array<size_t, 4> direct_at{};
    for (const size_t near : {0, 3}) {
        // A reflection may be stronger than the direct sound, but it cannot arrive first.
        const auto& v = res[near];
        const size_t search_end = latest(first[near == 0 ? 0 : 1]);
        size_t at = strongest(v, 0, search_end), start = 0;
        while (std::abs(v[start]) < 0.35 * std::abs(v[at])) ++start;
        if (at - start > frames(0.0015)) at = strongest(v, 0, start + frames(0.0015) + 1);
        // Nor can the sound be more than 1.2 ms apart at the two ears.
        const size_t far = near == 0 ? 1 : 2, reach = frames(0.0012);
        direct_at[near] = at;
        direct_at[far] = strongest(res[far], at - std::min(at, reach), std::min(search_end, at + reach + 1));
    }

    detail::RoomParts out;
    for (auto* arr : {&out.direct, &out.tail}) {
        for (auto& v : *arr) v.assign(n_len, 0.0);
    }

    out.delay = n_len;
    for (int c = 0; c < 4; ++c) {
        const auto& v = res[static_cast<size_t>(c)];
        const size_t d_c = direct_at[static_cast<size_t>(c)];
        if (c == 0 || c == 3) {
            if (!(std::abs(v[d_c]) > 1e-10)) {
                throw std::runtime_error("BRIR WAV missing valid ipsilateral direct peak");
            }
            out.delay = std::min(out.delay, d_c);
        }
        for (size_t i = 0; i < n_len; ++i) {
            const double dt_s = std::abs(static_cast<double>(i) - static_cast<double>(d_c)) / static_cast<double>(out_fs);
            const double w = 0.5 + 0.5 * std::cos(kPi * std::clamp((dt_s - 0.002) / 0.0005, 0.0, 1.0));
            out.direct[static_cast<size_t>(c)][i] = v[i] * w;
            out.tail[static_cast<size_t>(c)][i] = v[i] * (1.0 - w);
        }
    }
    out.diffuse_from = std::min(n_len, out.delay + static_cast<size_t>(0.010 * static_cast<double>(out_fs)));
    return out;
}

// The two loudspeakers in front, which every file has.
inline void load_wav_parts(const std::string& dir_path, const std::string& basename, int out_fs,
                           IR& direct_out, IR& tail_out,
                           size_t& out_delay, int& out_channels,
                           bool& ic_valid, double& out_ic_1khz) {
    const WavFile file = read_wav(dir_path, basename, out_fs, [](int channels) {
        return std::vector<WavPair>{channels == 2 ? WavPair{0, 1, 1, 0} : channels == 4 ? WavPair{0, 1, 2, 3} : hesuvi_pair(0, channels)};
    });
    auto parts = split_wav(file.pairs[0], file.first[0], file.rate, out_fs);
    direct_out = std::move(parts.direct);
    tail_out = std::move(parts.tail);
    out_delay = parts.delay;
    out_channels = file.channels;
    ic_valid = estimate_tail_ic_1khz(tail_out, out_fs, parts.diffuse_from, out_ic_1khz);
}

} // namespace brir
