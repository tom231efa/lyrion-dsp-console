#pragma once

#include "r2r_transitions.hpp"

namespace r2r {

struct Params {
    int id = 0;
    bool nos = true;
    double mix = 0.0, tol = 0.5, out = 0.5;
    static Params parse(const std::string& arg) {
        std::array<std::string, 5> t;
        size_t p = 0;
        for (int j = 0; j < 5; ++j) {
            size_t e = arg.find(',', p);
            if ((j == 4) != (e == arg.npos) || e == p || p == arg.size()) {
                throw std::invalid_argument("Invalid --r2r-dac (expected model,nos|os,mix,tolerance,output_stage): " + arg);
            }
            t[static_cast<size_t>(j)] = arg.substr(p, (e == arg.npos) ? (arg.size() - p) : (e - p));
            p = e + 1;
        }
        int i = 0;
        while (i < 4 && t[0] != models[i].id) ++i;
        if (i == 4 || (t[1] != "nos" && t[1] != "os")) {
            throw std::invalid_argument("Invalid --r2r-dac model/mode: " + arg);
        }
        auto number = [&](const std::string& s) {
            double v = 0.0;
            auto r = std::from_chars(s.data(), s.data() + s.size(), v, std::chars_format::general);
            if (r.ec != std::errc{} || r.ptr != s.data() + s.size() || !(v >= 0.0 && v <= 1.0)) {
                throw std::invalid_argument("Invalid --r2r-dac parameter value (must be finite in [0, 1]): " + s);
            }
            return v;
        };
        return {i, t[1] == "nos", number(t[2]), number(t[3]), number(t[4])};
    }
};

inline uint64_t word(uint64_t x) noexcept {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

inline double uniform(uint64_t s) noexcept {
    return static_cast<double>(word(s) >> 11) * 0x1p-53;
}

// The random numbers of one input frame begin at 64 times the value next() gives. A track counts on from its own random
// start; around a join the count is the same in both conversions, so that the noise goes on through it.
struct Sequence {
    struct Turn { uint64_t frame = UINT64_MAX, value = 0; };
    uint64_t frame = 0, value = 0;
    std::array<Turn, 3> turns{}; // the first join begins, is over, the second join begins

    uint64_t next() noexcept {
        for (const auto& t : turns) {
            if (frame == t.frame) value = t.value;
        }
        ++frame;
        return 64ULL * value++;
    }

    // Called just after next(). The clock and noise keep their original counters.
    double line(const ThetaHum& hum, uint64_t count) const noexcept {
        const uint64_t now = frame - 1;
        double y = hum.at(count);
        const auto blend = [&](uint64_t distance, uint64_t other) {
            const double x = 1.0 - static_cast<double>(distance) / hum.fade;
            y += x * x * (3 - 2 * x) * (hum.at(other) - y);
        };
        // Enter a shared counter before the turn, leave it after the turn.
        const auto& [start, back, end] = turns;
        if (start.frame - now < hum.fade) blend(start.frame - now, start.value + now - start.frame);
        if (now >= back.frame && now - back.frame < hum.fade) blend(now - back.frame, start.value + now - start.frame);
        if (end.frame - now < hum.fade) blend(end.frame - now, end.value + now - end.frame);
        return y;
    }
};

// Nearest code for a sample of the file. One that lies between two codes is dithered; a file of that word length is not.
inline double to_code(double v, uint64_t random) noexcept {
    const double q = std::nearbyint(v);
    return std::abs(v - q) < 1e-6 ? q : std::nearbyint(v + uniform(random) - uniform(random + 1));
}

struct alignas(64) Ladder {
    double lut[2][3][256]{};    // error of a code, from its three bytes; the second one is for negative codes
    double full = 1.0, a2 = 0.0, a3 = 0.0, scale = 1.0, offset = 0.0, idle = 0.0, range = 2.0, gain = 1.0;
    bool halves = false, filtered = false, truncates = false;
    double inl_max = 0.0, dnl_max = 0.0;
    uint64_t overloads = 0;
    Transition transition;

    void init(const Params& p, int channel, bool behind_filter, int fd) {
        const auto& m = models[p.id];
        filtered = behind_filter;
        halves = m.halves;
        full = static_cast<double>(1 << (m.bits - 1));
        a2 = 2.0 * p.out * m.a2;
        a3 = 2.0 * p.out * m.a3;
        truncates = p.id == 0 && filtered;
        scale = truncates ? full * saa7220_gain : full;
        offset = truncates ? saa7220_offset : 0.0;
        gain = truncates ? 1.0 / saa7220_gain : 1.0;
        range = m.saturates || !filtered ? 1.0 : 2.0;
        for (int h = 0; h <= static_cast<int>(halves); ++h) {
            double low = 0.0, high = 0.0, below = 0.0;
            for (int bit = 0; bit < m.bits - static_cast<int>(halves); ++bit) {
                const double e = 2.0 * p.tol * bit_error(p.id, channel, h, bit);
                for (int j = 0; j < 256; ++j) {
                    if (j & (1 << (bit & 7))) lut[h][bit >> 3][j] += e;
                }
                dnl_max = std::max(dnl_max, std::abs(e - below));
                below += e;
                (e < 0.0 ? low : high) += e;
            }
            inl_max = std::max({inl_max, -low, high});
        }
        const double e = error(static_cast<int>(offset));
        idle = level(std::floor(offset), e);
        transition.init(p.id, fd, p.out, p.tol, gain / full, static_cast<int>(offset), e);
    }

    double error(int code) const noexcept {
        const auto& t = lut[halves && code < 0];
        const int u = halves ? std::abs(code) : code + static_cast<int>(full);
        const double e = t[0][u & 255] + t[1][(u >> 8) & 255] + t[2][(u >> 16) & 255];
        return halves && code < 0 ? -e : e;
    }
    // What the ladder and the output stage make of a code. Beyond full scale, where a filter with room to spare may go, the
    // error stays that of full scale.
    double level(double code, double e) const noexcept {
        const double u = (code + e) / full;
        return u + u * u * (a2 + a3 * u);
    }
    template<int Id>
    double convert(double x, uint64_t random, double clock) noexcept {
        const double v = x * scale + offset;
        const double raw = truncates ? std::floor(v + 1e-9) : filtered ? std::nearbyint(v) : to_code(v, random);
        const double code = std::clamp(raw, range > 1.0 ? -range * full : (halves ? 1.0 - full : -full), range * full - 1.0);
        overloads += code != raw;
        const double top = full - 1.0;
        const int index = static_cast<int>(std::clamp(code, halves ? -top : -full, top));
        const double e = error(index);
        return transition.apply<Id>(gain * (level(code, e) - idle), index, e, clock);
    }
};

// A filter between two rates of which one is a multiple of the other: `up` results per value, or every so many values one.
struct Kernel {
    int up = 1, reach = 0; // values it looks ahead
    std::vector<std::vector<double>> phase;

    // Response `fun(f)` up to `cut`, with taps at `rate`.
    template <class Fun>
    void build(double rate, int results, int radius, double cut, Fun fun) {
        up = results;
        reach = radius / up;
        const int n = static_cast<int>(std::bit_ceil(static_cast<unsigned>(8 * radius)));
        std::vector<C> a(static_cast<size_t>(n / 2 + 1));
        std::vector<double> b(static_cast<size_t>(n));
        for (int i = 0; i <= n / 2; ++i) {
            const double f = static_cast<double>(i) * rate / static_cast<double>(n);
            if (f < cut) a[static_cast<size_t>(i)] = fun(f);
        }
        fftw_plan plan = fftw_plan_dft_c2r_1d(n, reinterpret_cast<fftw_complex*>(a.data()), b.data(), FFTW_ESTIMATE);
        if (!plan) throw std::runtime_error("R2R FFTW plan creation failed");
        fftw_execute(plan);
        fftw_destroy_plan(plan);
        phase.assign(static_cast<size_t>(up), {});
        for (int j = -radius; j <= radius; ++j) {
            const double tap = b[static_cast<size_t>((n + j) % n)] * kaiser(static_cast<double>(j) / radius, 14.0);
            phase[static_cast<size_t>((j + radius) % up)].push_back(tap * static_cast<double>(up) / static_cast<double>(n));
        }
    }
    void build(const DigitalFilter& f, int ticks) {
        up = ticks;
        reach = static_cast<int>(std::lround(f.delay / ticks));
        phase.assign(static_cast<size_t>(up), {});
        for (size_t i = 0; i < f.taps.size(); ++i) phase[i % static_cast<size_t>(up)].push_back(f.taps[i]);
    }
};

struct Ring {
    size_t n = 0, pos = 0;
    std::vector<double> x;
    void init(size_t len) {
        n = len;
        pos = 0;
        x.assign(2 * n, 0.0);
    }
    void push(double v) noexcept {
        if (!pos) pos = n;
        --pos;
        x[pos] = v;
        x[pos + n] = v;
    }
    // `wait`: how many of the latest values to leave out
    template<bool split = false>
    double dot(const Kernel& k, int phase, int wait = 0) const noexcept {
        const auto& taps = k.phase[static_cast<size_t>(phase)];
        const double* a = taps.data();
        const double* b = x.data() + pos + static_cast<size_t>(wait);
        const size_t len = taps.size();
        double sum = 0.0;
        if constexpr (split) {
            // The long reconstruction filters run four independent sums. Keep the original
            // rounding ahead of quantisation and throughout the unchanged May path.
            const size_t q = len / 4;
            double s1 = 0.0, s2 = 0.0, s3 = 0.0;
            #pragma omp simd reduction(+:sum,s1,s2,s3)
            for (size_t i = 0; i < q; ++i) {
                sum += a[i] * b[i];
                s1 += a[i + q] * b[i + q];
                s2 += a[i + 2 * q] * b[i + 2 * q];
                s3 += a[i + 3 * q] * b[i + 3 * q];
            }
            sum = (sum + s1) + (s2 + s3);
            for (size_t i = 4 * q; i < len; ++i) sum += a[i] * b[i];
            return sum;
        }
        #pragma omp simd reduction(+:sum)
        for (size_t i = 0; i < len; ++i) {
            const double part = a[i] * b[i]; // not fused with the sum: each step waits for the last, and that would take longer
            sum += part;
        }
        return sum;
    }
};

struct alignas(64) Channel {
    Ladder ladder;
    Ring input, uncut, wet, dry; // `uncut`: the input before it is cut to 16 bits, for the dry sound
    Sequence sequence;
    ThetaClock clock;
    int active = 0;
    std::array<double, 5> pink{};
    double last = 0.0, bleed = 0.0;
    uint64_t recoveries = 0;
};

// Input samples -> the machine's digital filter -> the ladder at its own rate -> held steps through the output stage, taken
// at the rate of the analogue stages. NOS has no digital filter. The input comes repeated `held` times per sample.
struct R2RDacStage {
    Params p{};
    bool enabled = false, paired = false; // the output stage belongs to the digital filter, so the dry sound has both
    int fi = 0, fa = 0, fd = 0, held = 1, ticks = 1;
    int delay = 0, memory = 0; // analogue frames; the last ones it remembers
    int tail = 0;              // what is still to come that long after the end of the input
    double drive = 1.0;
    Kernel own, wet, dry;
    ThetaHum hum;
    Channel ch[2]{};

    void configure(const Params& params, int input, int analogue) {
        p = params;
        enabled = p.mix > 0.0;
        delay = tail = memory = 0;
        if (!enabled) return;
        if (input < 8000 || analogue > 768000 || analogue < input || (analogue % input) != 0) {
            throw std::invalid_argument("Invalid --r2r-dac sample rate geometry");
        }
        const auto& m = models[p.id];
        fi = input;
        fa = analogue;
        held = fa / fi;
        ticks = p.nos ? 1 : m.oversampling;
        while (ticks > 1 && fi * ticks > m.top_rate) ticks /= 2;
        fd = fi * ticks;
        const int up = std::max(1, held / ticks), down = std::max(1, ticks / held);
        double part = 0.0; // of a tick, by which the digital filter is late
        paired = false;
        if (ticks > 1) {
            const auto filter = design_filter(p.id, fi, ticks);
            own.build(filter, ticks);
            part = filter.delay - static_cast<double>(own.reach * ticks);
            paired = filter.compensates;
        }
        const auto early = [&](double f, double seconds) { return std::polar(1.0, 2.0 * pi * f * seconds); };
        // Everything up to 0.465 of the output rate passes and nothing from 0.49 on.
        constexpr double edge = 0.4775;
        constexpr int radius = 192;
        const double rate = static_cast<double>(fd) * up;
        const auto stage = [&](double f, double out) {
            return output_stage(m, f, out) * sinc_norm(f / fd) * early(f, output_stage_delay(m, out) + part / fd);
        };
        wet.build(rate, up, (radius * down + up - 1) / up * up, edge * fa, [&](double f) { return stage(f, p.out); });
        if (p.mix < 1.0) {
            dry.build(rate, up, radius * std::max(up, down), edge * std::min(fd, fa),
                      [&](double f) { return paired ? stage(f, 0.5) : early(f, part / fd); });
        }
        const int reach = std::max(wet.reach, dry.reach);
        delay = own.reach * held + reach * held / ticks;
        size_t own_taps = 1;
        if (ticks > 1) own_taps = std::accumulate(own.phase.begin(), own.phase.end(), size_t{0}, [](size_t sum, const auto& taps) { return sum + taps.size(); });
        const auto ends = [&](const Kernel& k, int wait) { // frames from an input sample to the last trace of it
            int last = 0;
            for (int a = 0; a < static_cast<int>(k.phase.size()); ++a) {
                const int tick = static_cast<int>(own_taps + k.phase[static_cast<size_t>(a)].size()) - 2 + wait;
                last = std::max(last, tick / down * up + a);
            }
            return last;
        };
        // Count the last transition back to the idle code as well as the tail of the filter.
        const int extra = p.id == 2 ? 0 : p.id == 1 ? 1 : 2; // extra wet ticks from transitions
        tail = std::max(delay, std::max(ends(wet, reach - wet.reach + extra), ends(dry, 0)) + 1 - held - delay);
        if (p.id == 1) hum.init(fi, delay / held);
        for (int c = 0; c < 2; ++c) {
            ch[c] = {};
            ch[c].ladder.init(p, c, ticks > 1, fd);
            if (p.id == 1) ch[c].clock.init(fi, ticks);
            if (ticks > 1) ch[c].input.init(own.phase[0].size());
            if (reads_cd() && p.mix < 1.0) ch[c].uncut.init(own.phase[0].size());
            ch[c].wet.init(wet.phase[0].size() + static_cast<size_t>(reach));
            if (p.mix < 1.0) ch[c].dry.init(dry.phase[0].size());
        }
        const size_t inputs = ch[0].input.n + ch[0].wet.n / static_cast<size_t>(ticks) + 2;
        memory = static_cast<int>(inputs) * held;
        const auto rms = [](double db) { return db > none ? std::sqrt(0.5) * std::pow(10.0, db / 20.0) : 0.0; };
        // Every value is the difference of two uniform numbers, with a variance of 1/6.
        const double own_gain = ch[0].ladder.gain * p.mix * std::sqrt(6.0);
        noise = own_gain * rms(m.white) * std::sqrt(fa / 40000.0);
        // First-order filters a factor of 5 apart add up to 3 dB per octave: pi / ln 5 over the root of the frequency, less
        // 1.1 dB because there are only five.
        const double third = std::pow(2.0, 1.0 / 6.0) - std::pow(2.0, -1.0 / 6.0);
        for (size_t i = 0; i < pink_pole.size(); ++i) {
            const double f = 8.0 * std::pow(5.0, static_cast<double>(i));
            pink_pole[i] = std::exp(-2.0 * pi * f / fa);
            pink_gain[i] = (1.0 - pink_pole[i]) * own_gain * rms(m.pink) * std::sqrt(0.5 * fa / (third * f)) * 1.135 * std::log(5.0) / pi;
        }
        cross = m.cross > none ? p.mix * std::pow(10.0, m.cross / 20.0) : 0.0;
        // Below 40 kHz, match the low-frequency slope instead of normalising at Nyquist.
        const double normal = fa < 40000 ? 2.0 * pi * 20000 / fa : 2.0 * std::sin(pi * 20000 / fa);
        cross_slope = m.cross20 > none ? p.mix * std::pow(10.0, m.cross20 / 20.0) / normal : 0.0;
    }

    void begin_track(uint64_t seed, double drive_ref) noexcept {
        drive = drive_ref;
        for (auto& c : ch) c.sequence.value = word(seed);
    }

    // From this analogue frame on the random numbers at the start (0) or end (1) of the track are the same in every
    // conversion, so two tracks that join there hear the same converter. Before `earliest` they are left as they are. From
    // `until` on a track that began at a join has its own again.
    void begin_anew(int side, int64_t frame, int64_t earliest, int64_t until = INT64_MAX) noexcept {
        const auto down = [&](int64_t at) { return at >= 0 ? at / held : -((held - 1 - at) / held); };
        const int64_t begin = down(frame), from = std::max(begin, down(earliest + held - 1));
        for (auto& c : ch) {
            auto& t = c.sequence.turns;
            t[side ? 2 : 0] = {static_cast<uint64_t>(from), (1ULL << 48) + static_cast<uint64_t>(from - begin)};
            const uint64_t back = static_cast<uint64_t>(down(until));
            if (side == 0) t[1] = {back, c.sequence.value + back};
            else if (t[1].frame >= t[2].frame) t[1] = {};
        }
    }

    // Leaves a block out that is forgotten before the sound begins.
    void skip(size_t n) noexcept {
        for (auto& c : ch) {
            c.sequence.frame += n / static_cast<size_t>(held);
            c.sequence.value += n / static_cast<size_t>(held);
        }
    }

    // One channel of a planar block; the two channels may run on two threads.
    void run_channel(int channel, double* io, size_t n) noexcept {
        switch (p.id) {
            case 0: return render<0>(channel, io, n);
            case 1: return render<1>(channel, io, n);
            case 2: return render<2>(channel, io, n);
            default: return render<3>(channel, io, n);
        }
    }

    template<int Id>
    void render(int channel, double* io, size_t n) noexcept {
        auto& s = ch[channel];
        const bool mixes = p.mix < 1.0, cuts = reads_cd();
        const double in = 1.0 / drive, wet_gain = p.mix * drive, dry_gain = (1.0 - p.mix) * drive;
        const int wait = std::max(wet.reach, dry.reach) - wet.reach, down = std::max(1, ticks / held);
        const uint64_t own_random = 2ULL * static_cast<uint64_t>(channel);
        for (size_t i = 0; i < n; i += static_cast<size_t>(held)) {
            const uint64_t random = s.sequence.next();
            double x = io[i] * in;
            if (!std::isfinite(x)) {
                ++s.recoveries;
                x = 0.0;
            }
            if (cuts) {
                const double code = to_code(x * 32768.0, random + own_random) / 32768.0;
                if (mixes) s.uncut.push(std::abs(code - x) < 1e-10 ? code : x);
                x = code;
            }
            if (ticks > 1) s.input.push(x);
            // Slots 0–3 are for rounding and 4–35 for output noise. Clock edges are common to both channels.
            double clock = 0.0, step = 0.0, line = 0.0;
            if constexpr (Id == 1) {
                const double data = ticks > 1 ? s.input.x[s.input.pos + static_cast<size_t>(own.reach)] : x;
                clock = s.clock.last;
                s.clock.last = fd * s.clock.offset(data, uniform(random + 36) - 0.5);
                step = (s.clock.last - clock) / ticks;
                line = p.mix * hum.value(s.sequence.line(hum, random >> 6), data, s.active);
            }
            double* out = io + i;
            for (int j = 0; j < ticks; ++j) {
                const double v = ticks > 1 ? s.input.dot(own, j) : x;
                if constexpr (Id == 0) {
                    // Hi-Fi News CD960: 160 ps total. Bounded span inferred, no clock spectrum published.
                    clock = fd * 160e-12 * (uniform(random + 36 + static_cast<uint64_t>(j)) - 0.5);
                }
                clock += step;
                s.wet.push(s.ladder.convert<Id>(v, random + own_random, clock));
                if (mixes) s.dry.push(cuts ? s.uncut.dot(own, j) : v);
                if (j % down) continue;
                for (int a = 0; a < wet.up; ++a) {
                    double y = wet_gain * s.wet.dot<Id != 2>(wet, a, wait);
                    if (mixes) y += dry_gain * s.dry.dot<Id != 2>(dry, a);
                    *out++ = y;
                }
            }
            for (int a = 0; a < held; ++a) {
                const uint64_t r = word(random + 4ULL + 2ULL * static_cast<uint64_t>(a) + static_cast<uint64_t>(channel));
                const double r1 = static_cast<double>(r >> 32) * 0x1p-32, r2 = static_cast<double>(r & 0xffffffffULL) * 0x1p-32;
                double y = noise * (r1 - r2);
                if constexpr (Id == 1) { // the sum has nothing in common with the difference
                    for (size_t k = 0; k < pink_pole.size(); ++k) y += s.pink[k] = pink_pole[k] * s.pink[k] + pink_gain[k] * (r1 + r2 - 1.0);
                }
                io[i + static_cast<size_t>(a)] += drive * (y + line);
            }
        }
    }

    // What gets from each channel into the other.
    void run_crosstalk(double* frames, size_t n) noexcept {
        if (cross <= 0.0 && cross_slope <= 0.0) return;
        if (fa < 40000 && cross_slope > 0.0) {
            // |H|² = cross² + cross_slope² * w². Approximate w by a first difference
            // with a pole at -0.18 (within 0.5 dB through 0.45 Fs). The centred sum
            // and difference are in quadrature, so the constant leak adds in power.
            constexpr double pole = 0.18;
            const double dc = 0.5 * (1.0 + pole) * cross;
            const double slope = std::hypot((1.0 + pole) * cross_slope, 0.5 * (1.0 - pole) * cross);
            const auto bleed = [&](Channel& c, double v) {
                c.bleed = dc * (v + c.last) + slope * (v - c.last) - pole * c.bleed;
                c.last = v;
                return c.bleed;
            };
            for (size_t i = 0; i < n; ++i) {
                const double l = frames[2 * i], r = frames[2 * i + 1];
                frames[2 * i] += bleed(ch[1], r);
                frames[2 * i + 1] += bleed(ch[0], l);
            }
            return;
        }
        for (size_t i = 0; i < n; ++i) {
            const double l = frames[2 * i], r = frames[2 * i + 1];
            frames[2 * i] += cross * r + cross_slope * (r - ch[1].last);
            frames[2 * i + 1] += cross * l + cross_slope * (l - ch[0].last);
            ch[0].last = l;
            ch[1].last = r;
        }
    }

    bool reads_cd() const noexcept { return p.id == 0 && ticks > 1; } // 16 bits are all the SAA7220 can read

    double magnitude(double f) const noexcept {
        double filter = 1.0;
        if (ticks > 1) {
            C sum = 0.0;
            for (int j = 0; j < ticks; ++j) {
                C branch = 0.0;
                const C step = std::polar(1.0, -2.0 * pi * f / fi);
                const auto& h = own.phase[static_cast<size_t>(j)];
                for (size_t i = h.size(); i-- > 0;) branch = branch * step + h[i];
                sum += branch * std::polar(1.0, -2.0 * pi * f * j / fd);
            }
            filter = std::abs(sum) / ticks;
        }
        const auto stage = [&](double out) { return std::abs(output_stage(models[p.id], f, out)) * sinc_norm(f / fd); };
        return filter * ((1.0 - p.mix) * (paired ? stage(0.5) : 1.0) + p.mix * stage(p.out));
    }

private:
    std::array<double, 5> pink_pole{}, pink_gain{};
    double noise = 0.0, cross = 0.0, cross_slope = 0.0;
};

} // namespace r2r
