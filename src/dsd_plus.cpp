// dsd-plus: converts DSD to PCM in 64 bits with linear-phase filters that keep the noise above the audio band out (277 dB or more).
//   - Stage 1: Kaiser filter (beta 38) from byte tables of 256 entries, DSD64 to DSD512 of either clock to 352.8 / 384 kHz
//   - Stage 2: symmetric Kaiser filter (beta 38) in one of two shapes:
//              * dsd-30k: flat to 30 kHz, stopband from 50 kHz to half the DSD rate
//              * dsd-50k: flat to 50 kHz, stopband from 85 kHz to half the DSD rate
//   - Reads DSF (1 to 6 channels) and uncompressed DSDIFF. SACD 0 dB becomes -6 dBFS. Starts and ends are exact to the sample.
//
// Built by packaging/build.sh, or with
//   g++ -std=c++20 -O3 -march=native -fopenmp src/dsd_plus.cpp -o dsd-plus
// SPDX-License-Identifier: AGPL-3.0-only

#include <algorithm>
#include <array>
#include <bit>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <limits>
#include <numbers>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace dp {
using namespace std;

using I = int64_t;
using U = uint64_t;
using B = uint8_t;
using L = long double;
using V = vector<double>;
using Bytes = vector<B>;
using Pair = array<B, 2>;
using Frame = array<double, 2>;

void check(bool ok, const char* why) {
    if (!ok) throw runtime_error(why);
}

constexpr array<B, 256> kReversed = [] {
    array<B, 256> r{};
    for (int v = 0; v < 256; ++v)
        for (int k = 0; k < 8; ++k) r[static_cast<size_t>(v)] |= B(((v >> k) & 1) << (7 - k));
    return r;
}();

struct Source {
    ifstream in;
    I size, base = 0, bits = 0, block = 0;
    unsigned rate = 0, nch = 0, left = 0, right = 1;
    bool lsb = false;

    void get(I pos, void* p, I n) {
        check(pos >= 0 && pos <= size &&
              n >= 0 && n <= size - pos, "file bounds");
        in.seekg(pos);
        check(bool(in.read(static_cast<char*>(p), n)), "short read");
    }

    string tag(I pos) {
        char s[4];
        get(pos, s, 4);
        return {s, 4};
    }

    U num(I pos, int n, bool le = false) {
        B b[8];
        get(pos, b, n);
        U x = 0;
        for (int i = 0; i < n; ++i)
            x = (x << 8) | b[le ? n - 1 - i : i];
        return x;
    }

    I chunk(I p, I end, bool le = false) {
        check(p <= end - 12, "chunk header");
        U n = num(p + 4, 8, le);
        if (le) {
            check(n >= 12, "DSF size");
            n -= 12;
        }
        check(n <= U(end - p - 12), "chunk size");
        return I(n);
    }

    void dsf() {
        U decl_size = num(12, 8, true);
        check(chunk(0, size, true) == 16 && decl_size >= 80 && decl_size <= U(size), "DSF header");
        const I bound = I(decl_size);

        I p = 28, n = chunk(p, bound, true);
        check(tag(p) == "fmt " && n >= 40 &&
              num(p + 12, 4, true) == 1 &&
              num(p + 16, 4, true) == 0, "DSF fmt");

        nch = static_cast<unsigned>(num(p + 24, 4, true));
        rate = static_cast<unsigned>(num(p + 28, 4, true));

        U order = num(p + 32, 4, true);
        U count = num(p + 36, 8, true);
        block = static_cast<I>(num(p + 44, 4, true));

        check(nch >= 1 && nch <= 6 &&
              (order == 1 || order == 8) &&
              count <= U(INT64_MAX / 2) &&
              block > 0, "DSF fields");

        bits = I(count);
        lsb = (order == 1);
        left = 0;
        right = (nch == 1) ? 0 : 1;

        p += 12 + n;
        n = chunk(p, bound, true);
        base = p + 12;

        check(tag(p) == "data" &&
              (bits + 8 * block - 1) / (8 * block) <= n / block / I(nch),
              "DSF data or block padding");
    }

    void props(I p, I end) {
        check(end - p >= 4 && tag(p) == "SND ", "DFF PROP");

        for (p += 4; p < end;) {
            I n = chunk(p, end), q = p + 12;
            string id = tag(p);

            if (id == "FS  ") {
                check(n == 4, "DFF FS");
                rate = static_cast<unsigned>(num(q, 4));
            }

            if (id == "CMPR") {
                check(n >= 4 && tag(q) == "DSD ", "compressed DFF");
            }

            if (id == "CHNL") {
                check(n >= 2, "DFF CHNL");
                nch = static_cast<unsigned>(num(q, 2));
                check(nch && nch <= 64 && n >= 2 + 4 * I(nch), "DFF channels");

                left = right = (nch == 1) ? 0 : nch;
                for (unsigned j = 0; j < nch; ++j) {
                    string ch = tag(q + 2 + 4 * I(j));
                    if (ch == "SLFT" || ch == "MLFT") left = j;
                    if (ch == "SRGT" || ch == "MRGT") right = j;
                }
                if (left >= nch || right >= nch) {
                    left = 0;
                    right = (nch == 1) ? 0 : 1;
                }
            }

            p = q + n + (n & 1);
            check(p <= end, "DFF property pad");
        }
    }

    void dff() {
        I end = 12 + chunk(0, size);
        check(end >= 16 && tag(12) == "DSD ", "DFF form");

        I data = -1;
        for (I p = 16; p < end;) {
            I n = chunk(p, end), q = p + 12;
            string id = tag(p);

            if (id == "PROP") props(q, q + n);
            if (id == "DSD ") {
                check(data < 0, "duplicate audio");
                base = q;
                data = n;
            }
            check(id != "DST ", "DST unsupported");

            p = q + n + (n & 1);
            check(p <= end, "DFF pad");
        }

        check(data >= 0 && nch && data % I(nch) == 0 && data / I(nch) <= INT64_MAX / 16, "DFF audio");
        bits = (data / I(nch)) * 8;
    }

    explicit Source(const char* name) : in(name, ios::binary | ios::ate) {
        size = in.tellg();
        check(size >= 28 && size < INT64_MAX / 2, "open or size");

        if (tag(0) == "DSD ") {
            dsf();
        } else {
            check(tag(0) == "FRM8", "expected DSF/DFF");
            dff();
        }
    }

    // Sliding read cache & double-buffered scratch (zero allocation per batch after warmup!)
    I cache_lo = 0, cache_hi = 0;
    vector<Pair> cache_data;
    vector<Pair> cache_next;
    Bytes read_tmp;

    // Bytes of the neighbouring tracks right before and after this one. They keep a continuous recording continuous
    // where it was cut; without them the cut itself is audible as a faint tick.
    static constexpr I kEdgeBytes = 4096; // more than any filter reaches
    vector<Pair> before, after;

    I byte_count() const { return (bits + 7) / 8; }

    void adopt(const char* name, bool is_next) try {
        Source other(name);
        check(other.rate == rate, "other rate");
        check((is_next ? bits : other.bits) % 8 == 0, "cut inside a byte");
        const I whole = other.bits / 8, n = min(whole, kEdgeBytes);
        vector<Pair> edge(static_cast<size_t>(n));
        other.read_range_into(is_next ? 0 : whole - n, is_next ? n : whole, edge.data());
        if (other.lsb != lsb) {
            for (auto& frame : edge)
                for (B& v : frame) v = kReversed[v];
        }
        (is_next ? after : before) = std::move(edge);
    } catch (const std::exception& e) {
        std::fprintf(stderr, "dsd-plus: neighbouring track ignored: %s\n", e.what());
    }

    void read_range_into(I lo, I hi, Pair* dst) {
        for (; lo < min<I>(hi, 0); ++lo) *dst++ = before[static_cast<size_t>(I(before.size()) + lo)];
        for (I p = max(lo, byte_count()); p < hi; ++p)
            dst[static_cast<size_t>(p - lo)] = after[static_cast<size_t>(p - byte_count())];
        hi = min(hi, byte_count());
        for (I p = lo; p < hi;) {
            I len = block ? min(hi - p, block - p % block) : (hi - p);
            if (block) {
                read_tmp.resize(static_cast<size_t>(len));
                for (int c = 0; c < 2; ++c) {
                    get(base + (p / block * I(nch) + I(c ? right : left)) * block + p % block,
                        read_tmp.data(), len);
                    for (I i = 0; i < len; ++i)
                        dst[static_cast<size_t>(p - lo + i)][c] = read_tmp[static_cast<size_t>(i)];
                }
            } else {
                read_tmp.resize(static_cast<size_t>(len * I(nch)));
                get(base + p * I(nch), read_tmp.data(), len * I(nch));
                for (I i = 0; i < len; ++i) {
                    dst[static_cast<size_t>(p - lo + i)] = {
                        read_tmp[static_cast<size_t>(i * I(nch) + I(left))],
                        read_tmp[static_cast<size_t>(i * I(nch) + I(right))]
                    };
                }
            }
            p += len;
        }
    }

    const vector<Pair>& read(I lo, I hi) {
        const size_t need = static_cast<size_t>(hi - lo);
        cache_next.resize(need);
        if (cache_hi > cache_lo && lo >= cache_lo && lo < cache_hi) {
            const I ov_hi = min(hi, cache_hi);
            const size_t ov_len = static_cast<size_t>(ov_hi - lo);
            std::copy_n(cache_data.data() + static_cast<size_t>(lo - cache_lo), ov_len, cache_next.data());
            if (ov_hi < hi) {
                read_range_into(ov_hi, hi, cache_next.data() + ov_len);
            }
        } else {
            read_range_into(lo, hi, cache_next.data());
        }
        cache_lo = lo;
        cache_hi = hi;
        cache_data.swap(cache_next);
        return cache_data;
    }
};

L i0(L x) {
    L s = 1, t = 1;
    for (int k = 1; k <= 128; ++k) {
        t *= x * x / (4 * L(k) * L(k));
        s += t;
        if (t < s * 1e-22L) break;
    }
    return s;
}

V fir(int m, int fc, int fs) {
    vector<L> a(static_cast<size_t>(m + 1), 0.0L);
    const L pi = numbers::pi_v<L>;
    const L b = i0(38.0L);
    L sum = a[0] = 2.0L * fc / fs;

    for (int j = 1; j <= m; ++j) {
        I z = 2 * I(fc) * j;
        L u = L(j) / m;
        if (z % fs) {
            a[static_cast<size_t>(j)] =
                sin(pi * L(z) / fs) / (pi * L(j)) * i0(38.0L * sqrt(1.0L - u * u)) / b;
        }
        sum += 2.0L * a[static_cast<size_t>(j)];
    }

    V h(static_cast<size_t>(2 * m + 1));
    for (int j = 0; j <= m; ++j) {
        h[static_cast<size_t>(m - j)] = h[static_cast<size_t>(m + j)] = double(a[static_cast<size_t>(j)] / sum);
    }
    return h;
}

struct Filter {
    int d, m, step;
    V h;
    vector<array<double, 256>> lut;
    mutable vector<Frame> y_buf;

    Filter(int D, int fi, bool wide, bool lsb)
        : d(D),
          m(wide ? 144 : 256),
          step(D / 8),
          h(fir(m, wide ? 67500 : 40000, fi)),
          lut(static_cast<size_t>(7 * D)) {
        V a = fir(28 * d, fi / 2, fi * d);
        for (int i = 0; i < 7 * d; ++i) {
            for (int v = 0; v < 256; ++v) {
                L s = 0;
                for (int k = 0; k < 8; ++k) {
                    int bit = (v >> (lsb ? k : 7 - k)) & 1;
                    s += (bit ? 1.0L : -1.0L) * L(a[static_cast<size_t>(i * 8 + k)]);
                }
                lut[static_cast<size_t>(i)][static_cast<size_t>(v)] = double(s);
            }
        }
    }

    // Most files are cut out of a longer recording. With nothing beside the cut, all that the modulator still owed there
    // would be heard as a tick. So the file goes on as its own image, turned about the point where it begins or ends:
    // that follows the signal, and both debts cancel out. The point is read off a line through two averages. Where strong
    // treble bends the sound too much for a line, the image would do more harm than the tick, and is left out. The limits were
    // chosen on music, bass and treble cut at random places, for no kind to come out worse than without an image.
    void add_image(const vector<Pair>& raw, I lo, const Source& src, I p0, I n, bool end, Frame* y) const {
        const I bytes = src.byte_count(), size = I(lut.size()), half = min<I>(src.rate / 200000, (m + 28) * step / 11);  // 40 microseconds
        array<Frame, 10> mean{};
        double sum = 0;
        for (I k = 0; k < 2 * half; ++k) {
            const double w = pow(sin(numbers::pi * (double(k) + 0.5) / double(2 * half)), 4);
            for (size_t a = 0; a < mean.size(); ++a) {
                const I at = I(a) * half + k;
                const Pair v = raw[static_cast<size_t>((end ? bytes - 1 - at : at) - lo)];
                for (size_t c = 0; c < 2; ++c) mean[a][c] += w * (popcount(v[c]) - 4) / 4.0;
            }
            sum += w;
        }
        Frame level{}, share{};
        for (size_t c = 0; c < 2; ++c) {
            double bend = 0, power = 0;
            for (size_t a = 2; a < mean.size(); ++a) bend += pow((mean[a - 2][c] - 2 * mean[a - 1][c] + mean[a][c]) / sum, 2);
            for (const Frame& v : mean) power += pow(v[c] / sum, 2);
            bend = sqrt(bend / double(mean.size() - 2));
            power = sqrt(power / double(mean.size()));
            // Of soft sounds the share that bends counts, down to the noise that is left in averages this short.
            const double limit = min(0.08 / sqrt(double(half)), max(0.24 / double(half), 0.3 * power));
            level[c] = (2 * mean[0][c] - mean[1][c]) / sum;
            share[c] = clamp(2 - bend / limit, 0.0, 1.0);
        }
        for (I i = 0; i < n; ++i) {
            const I p = p0 + i * step, stop = end ? size : min<I>(size, -p);
            for (I j = end ? max<I>(0, bytes - p) : 0; j < stop; ++j) {
                const auto& t = lut[static_cast<size_t>(j)];
                const auto& v = raw[static_cast<size_t>((end ? 2 * bytes : 0) - 1 - (p + j) - lo)];
                for (size_t c = 0; c < 2; ++c) y[i][c] += share[c] * (2 * level[c] * t[255] - t[kReversed[v[c]]]);
            }
        }
    }

    // The frames lie `early` bytes ahead of their places.
    template<class Word>
    void render(Source& src, I first, int frames, int d2, I early, vector<Word>& output, U& clips) const {
        const I n = I(frames - 1) * d2 + 2 * m + 1;
        const I p0 = (first * d2 - m - 28) * step - early;
        const I bytes = src.byte_count();

        const I lo = max<I>(-I(src.before.size()), p0);
        // Where the file goes on as its image, the first frames look as far into it as they reach out of it.
        const I reach = max<I>(p0 + (n - 1) * step + I(lut.size()), src.before.empty() ? -p0 : 0);
        const I hi = min<I>(bytes + I(src.after.size()), reach);
        const auto& raw = src.read(lo, hi);

        const int tail = static_cast<int>(src.bits % 8);
        const B mask = src.lsb ? B((1 << tail) - 1) : B(255 << (8 - tail));

        if (y_buf.size() < static_cast<size_t>(n)) y_buf.resize(static_cast<size_t>(n));
        Frame* __restrict__ y = y_buf.data();
        const I lut_sz = static_cast<I>(lut.size());

        // Stage 1: Exact 64-bit Byte-LUT decimation (OpenMP parallel across output samples)
        constexpr int group = 128;
        #pragma omp parallel for schedule(static)
        for (I base = 0; base < n; base += group) {
            const I first_byte = p0 + base * step;
            const I end_byte = first_byte + (group - 1) * step + lut_sz;
            if (base + group <= n && first_byte >= lo && end_byte <= hi && (!tail || end_byte < bytes)) {
                Frame sums[group][4]{};
                const Pair* x = raw.data() + (first_byte - lo);
                // Four LUT rows and all partial sums occupy 8 KiB each in L1.
                // Each of the four sums still visits the same rows in ascending order.
                for (int j = 0; j < lut_sz; j += 4) {
                    for (int f = 0; f < group; ++f) {
                        for (int k = 0; k < 4; ++k) {
                            const auto& row = lut[static_cast<size_t>(j + k)];
                            const auto v = x[f * step + j + k];
                            sums[f][k][0] += row[v[0]];
                            sums[f][k][1] += row[v[1]];
                        }
                    }
                }
                for (int f = 0; f < group; ++f) {
                    const auto& s = sums[f];
                    for (int c = 0; c < 2; ++c)
                        y[base + f][c] = (s[0][c] + s[1][c]) + (s[2][c] + s[3][c]);
                }
                continue;
            }
            // Edges can have a short window or a partially filled last byte.
            for (I i = base; i < min<I>(n, base + group); ++i) {
                const I p = p0 + i * step;
                int a = static_cast<int>(max<I>(0, lo - p));
                int b = static_cast<int>(min<I>(lut_sz, hi - p));
                if (b <= a) {
                    y[static_cast<size_t>(i)] = {0.0, 0.0};
                    continue;
                }
                const bool partial = tail && (p + b == bytes);
                if (partial) --b;

                Frame s[4]{};
                for (int j = a; j < b; ++j) {
                    const auto v = raw[static_cast<size_t>(p + j - lo)];
                    auto& z = s[j & 3];
                    const auto& t = lut[static_cast<size_t>(j)];
                    z[0] += t[v[0]];
                    z[1] += t[v[1]];
                }

                for (int c = 0; c < 2; ++c) {
                    double v = (s[0][c] + s[1][c]) + (s[2][c] + s[3][c]);
                    if (partial) {
                        const B w = raw.back()[c];
                        const auto& t = lut[static_cast<size_t>(b)];
                        v += 0.5 * (t[B(w & mask)] + t[B(w | B(~mask))]);
                    }
                    y[static_cast<size_t>(i)][c] = v;
                }
            }
        }

        if (bytes >= 2 * I(m + 28) * step) {
            if (src.before.empty() && p0 < 0) add_image(raw, lo, src, p0, n, false, y);
            if (src.after.empty() && !tail && p0 + (n - 1) * step + lut_sz > bytes) add_image(raw, lo, src, p0, n, true, y);
        }

        // Exact SACD 0 dB -> -6.000000 dBFS gain (2 * 10^(-6/20))
        constexpr L gain = 2.0L * 0.50118723362727228500155418688494577L;
        const double scale = double(gain * 2147483648.0L);

        // Stage 2: Symmetric 64-bit linear-phase shaping filter (>=277 dB stopband)
        U local_clips = 0;
        #pragma omp parallel for schedule(static) reduction(+:local_clips)
        for (int i = 0; i < frames; i += 2) {
            const Frame* start = y + static_cast<size_t>(i) * d2;
            // Both half-lengths are multiples of four. Preserve the tap order in each sum.
            // For an odd frame count, repeat the last window but emit it only once.
            const int stride = i + 1 < frames ? d2 : 0;
            Frame sums[2][4]{};
            for (int j = 0; j < m; j += 4) {
                for (int f = 0; f < 2; ++f) {
                    const Frame* x = start + f * stride;
                    for (int k = 0; k < 4; ++k) {
                        const double hj = h[static_cast<size_t>(j + k)];
                        for (int c = 0; c < 2; ++c)
                            sums[f][k][c] += hj * (x[j + k][c] + x[2 * m - j - k][c]);
                    }
                }
            }
            for (int f = 0; f < 2 && i + f < frames; ++f) {
                const Frame* x = start + f * d2;
                const auto& s = sums[f];
                for (int c = 0; c < 2; ++c) {
                    const double v = (s[0][c] + s[1][c]) + (s[2][c] + s[3][c]) + h[static_cast<size_t>(m)] * x[m][c];
                    const I q = llround(v * scale);
                    const I r = clamp<I>(q, numeric_limits<Word>::min(), numeric_limits<Word>::max());
                    if (q != r) ++local_clips;
                    output[static_cast<size_t>(2 * (i + f) + c)] = static_cast<Word>(r);
                }
            }
        }
        clips += local_clips;
    }
};

I digits(string_view s) {
    I n = 0;
    auto [p, e] = from_chars(s.data(), s.data() + s.size(), n);
    check(e == errc{} && p == s.data() + s.size() && n >= 0 && !s.empty() && s.front() != '-', "number");
    return n;
}

// Supports plain seconds ("83.45") and LMS MM:SS.fff / HH:MM:SS.fff ("1:23.45");
// overflow-safe using checked saturation before any multiplication/addition (M1).
I parse_time_frames(string_view s, I rate, I limit) {
    vector<string_view> parts;
    while (true) {
        size_t col = s.find(':');
        if (col == s.npos) { parts.push_back(s); break; }
        parts.push_back(s.substr(0, col));
        s.remove_prefix(col + 1);
    }
    check(parts.size() >= 1 && parts.size() <= 3, "time format");

    const I max_sec = limit / rate + 1;
    I total_sec = 0;
    bool saturated = false;
    for (size_t i = 0; i + 1 < parts.size(); ++i) {
        const I v = digits(parts[i]);
        if (saturated || v > max_sec || total_sec > (max_sec - v) / 60) {
            saturated = true;
        } else {
            total_sec = total_sec * 60 + v;
        }
    }

    string_view last = parts.back();
    size_t k = last.find('.');
    const I sec_last = (k == 0) ? 0 : digits(last.substr(0, k));
    I frac = 0, den = 1;
    if (k != last.npos) {
        last.remove_prefix(k + 1);
        check(last.size() <= 12 && (k || !last.empty()), "seconds");
        if (!last.empty()) frac = digits(last);
        for (size_t i = 0; i < last.size(); ++i) den *= 10;
    }

    if (saturated || sec_last > max_sec) return limit;
    if (parts.size() > 1) {
        if (total_sec > (max_sec - sec_last) / 60) return limit;
        total_sec = total_sec * 60 + sec_last;
    } else {
        total_sec = sec_last;
    }
    if (total_sec >= limit / rate) {
        if (total_sec > limit / rate) return limit;
    }
    const I whole_frames = total_sec * rate;
    // Exact ceil(frac * rate / den) in pure ISO C++20 uint64_t (zero UB, zero __int128).
    // Since den <= 10^12 and rate <= 10^9, splitting frac by 10^6 keeps every intermediate < 2e18 < UINT64_MAX.
    const uint64_t u_rate = static_cast<uint64_t>(rate);
    const uint64_t u_den = static_cast<uint64_t>(den);
    const uint64_t hi = static_cast<uint64_t>(frac) / 1000000ULL;
    const uint64_t lo = static_cast<uint64_t>(frac) % 1000000ULL;
    const uint64_t p = hi * u_rate;
    const uint64_t q1 = (p / u_den) * 1000000ULL;
    const uint64_t rem = (p % u_den) * 1000000ULL + lo * u_rate + (u_den - 1ULL);
    const I frac_frames = static_cast<I>(q1 + rem / u_den);
    if (whole_frames > limit - frac_frames) return limit;
    return whole_frames + frac_frames;
}

} // namespace dp

int main(int argc, char** argv) try {
    using namespace dp;
    static_assert(endian::native == endian::little);

    check(argc >= 2,
          "dsd-plus FILE [--mode dsd-30k|dsd-50k] [--rate Hz] [--start time] [--end time] [--prev FILE] [--next FILE]");

    Source s(argv[1]);

    int fi = 0, d = 0;
    for (int f : {352800, 384000}) {
        for (int k : {8, 16, 32, 64}) {
            if (s.rate == unsigned(k * f)) {
                fi = f;
                d = k;
            }
        }
    }
    check(fi, "DSD rate");

    I rate = fi;
    string_view mode = "dsd-30k";
    string_view start = "0", end;

    for (int i = 2; i < argc; i += 2) {
        check(i + 1 < argc, "missing value");
        string_view key = argv[i];
        string_view v = argv[i + 1];
        check(!v.empty(), "empty option");

        if (key == "--start") start = v;
        else if (key == "--end") end = v;
        else if (key == "--mode") mode = v;
        else if (key == "--rate") rate = digits(v);
        else if (key == "--prev") s.adopt(argv[i + 1], false);
        else if (key == "--next") s.adopt(argv[i + 1], true);
        else check(false, "unknown option");
    }

    check(rate == fi || rate == fi / 2, "PCM rate/family");
    check(mode == "dsd-30k" || mode == "dsd-50k", "mode");

    const int d2 = static_cast<int>(fi / rate);
    const int D = d * d2;

    const I total = (s.bits + D - 1) / D;
    I a = parse_time_frames(start, rate, total);
    const I b = end.empty() ? total : parse_time_frames(end, rate, total);
    check(a <= b, "reversed range");

    Filter filter(d, fi, mode == "dsd-50k", s.lsb);

    // A cut may fall inside a frame, and the frames of the next track count from there. Those of the last 20 ms move over to
    // that grid, or the sound would skip by a few microseconds. A neighbour is only adopted at a whole byte.
    const I early = s.after.empty() ? 0 : (total * D - s.bits) / 8;
    const I moving = early ? total - min<I>(total, rate / 50) : total;

    constexpr int batch = 32768;
    vector<int32_t> pcm(2 * batch);
    vector<I> straight, moved;
    U clips = 0;

    while (a < b) {
        const int n = static_cast<int>(min<I>((a < moving ? min(b, moving) : b) - a, batch));
        if (a < moving) {
            filter.render(s, a, n, d2, 0, pcm, clips);
        } else {
            // Only the mix reaches the output. Either grid on its own may exceed the rail.
            straight.resize(2 * size_t(n));
            moved.resize(straight.size());
            filter.render(s, a, n, d2, 0, straight, clips);
            filter.render(s, a, n, d2, early, moved, clips);
            for (int i = 0; i < n; ++i) {
                const double u = double(a + i + 1 - moving) / double(total - moving), w = u * u * (3.0 - 2.0 * u);
                for (size_t k = 2 * size_t(i); k < 2 * size_t(i) + 2; ++k) {
                    const I q = llround((1.0 - w) * straight[k] + w * moved[k]);
                    const I r = clamp<I>(q, INT32_MIN, INT32_MAX);
                    if (q != r) ++clips;
                    pcm[k] = static_cast<int32_t>(r);
                }
            }
        }
        check(fwrite(pcm.data(), 8, static_cast<size_t>(n), stdout) == static_cast<size_t>(n), "write");
        a += n;
    }

    check(fflush(stdout) == 0, "flush");
    if (clips) fprintf(stderr, "Clipped samples: %llu\n", (unsigned long long)clips);
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "%s\n", e.what());
    return 1;
}
