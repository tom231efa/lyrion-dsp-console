#pragma once

#include "config_cache.hpp"
#include "style_file.hpp"

// The curve of the `tone` lines, in dB over Hz: a cubic through (0, 0) and the points that does not overshoot them
// (slopes after Fritsch and Butland). It stays level after the last one.
class StyleTone {
    std::vector<double> x{0.0}, y{0.0}, slope;

public:
    explicit StyleTone(const std::vector<std::pair<double, double>>& points) {
        for (const auto& [f, db] : points) {
            x.push_back(f);
            y.push_back(db);
        }
        slope.assign(x.size(), 0.0);
        for (size_t i = 1; i + 1 < x.size(); ++i) {
            const double h1 = x[i] - x[i - 1], h2 = x[i + 1] - x[i], d1 = (y[i] - y[i - 1]) / h1, d2 = (y[i + 1] - y[i]) / h2;
            if (d1 * d2 > 0.0) slope[i] = 3.0 * (h1 + h2) / ((2.0 * h2 + h1) / d1 + (h2 + 2.0 * h1) / d2);
        }
    }

    double operator()(double f) const {
        const size_t i = static_cast<size_t>(std::upper_bound(x.begin(), x.end(), f) - x.begin());
        if (i == x.size()) return y.back();
        const double h = x[i] - x[i - 1], t = (f - x[i - 1]) / h, u = 1.0 - t;
        return u * u * ((1.0 + 2.0 * t) * y[i - 1] + t * h * slope[i - 1]) + t * t * ((3.0 - 2.0 * t) * y[i] - u * h * slope[i]);
    }
};

// The filter of a style for one input rate and one ratio, which is that of the first stage of the pipeline.
struct StyleFilter {
    static constexpr int kMaxTaps = 1 << 20; // of a windowed sinc

    int ratio = 1;
    int delay = 0, tail = 0;  // input samples in front of the centre of the impulse response and behind it
    std::vector<double> taps; // `ratio` per input sample; empty if there is nothing to do without upsampling

    // For the name and the check sum of a cache entry.
    std::array<uint64_t, 2> digest() const {
        std::array<uint64_t, 2> d{};
        digest_samples({static_cast<uint64_t>(ratio), static_cast<uint64_t>(delay), static_cast<uint64_t>(tail)}, taps.data(), taps.size(), d[0], d[1]);
        return d;
    }

    static StyleFilter design(const std::string& file, std::string_view text, int rate, int ratio) {
        StyleReader in(file, text);
        const StyleFile all(in);
        const StyleSection& s = all.for_rate(rate);
        StyleFilter f;
        f.ratio = ratio;
        if (ratio == 1 && rate < all.at_1x) return f;
        const int line = s.check(in, 0);
        if (s.has("sinc")) {
            if (!f.from_sinc(s)) in.refuse(line, "the filter has more than " + std::to_string(kMaxTaps) + " taps");
        } else if (s.stages.empty()) f.from_levels(s, rate);
        else if (!f.from_taps(s)) in.refuse(line, "the filter is longer than " + std::to_string(s.kMaxSpan) + " input samples");

        const size_t L = static_cast<size_t>(ratio);
        for (size_t p = 0; p < L; ++p) {
            double l1 = 0.0;
            long double exact = 0.0L;
            for (size_t i = p; i < f.taps.size(); i += L) {
                exact += f.taps[i];
                l1 += std::abs(f.taps[i]);
            }
            const double sum = static_cast<double>(exact);
            if (!(sum >= 0.5 - 1e-9 && sum <= 2.0 + 1e-9)) in.refuse(line, "the level at 0 Hz is more than 6 dB away from 0 dB");
            if (!(l1 / sum <= std::pow(10.0, 1.5))) in.refuse(line, "the filter could raise peaks by more than 30 dB");
            for (size_t i = p; i < f.taps.size(); i += L) f.taps[i] /= sum;
        }
        return f;
    }

    static std::shared_ptr<const StyleFilter> load(const std::string& path, int rate, int ratio) {
        const std::string file = StyleReader::plain(fs::path(path).filename().string(), 64);
        return std::make_shared<const StyleFilter>(design(file, small_file(path, file), rate, ratio));
    }

private:
    // Level at multiples of rate / 8192 up to half the output rate.
    static std::vector<double> levels(const StyleSection& s, int rate, int ratio) {
        std::vector<double> level(static_cast<size_t>(4096 * ratio) + 1, 0.0);
        if (s.has("edge")) {
            constexpr double kFull = 2.2752020712245065, kSilent = 4.264890793922845; // a Gaussian edge at -0.1 dB and -100 dB
            const double b = std::min(s.silent, 0.5 * rate), a = std::min(s.full, b - 2000.0), width = (b - a) / (kFull + kSilent);
            const StyleTone tone(s.curve);
            for (size_t k = 0; k < level.size(); ++k) {
                const double f = static_cast<double>(k) * rate / 8192.0;
                const double edge = 0.5 * std::erfc((f - a - kFull * width) / (std::numbers::sqrt2 * width));
                if (edge == 0.0) break; // from here on
                level[k] = edge * std::pow(10.0, tone(f) / 20.0);
            }
            return level;
        }
        const auto& c = s.curve;
        for (size_t k = 0; k < level.size(); ++k) {
            const double f = static_cast<double>(k) * (s.in_parts ? 1 : rate) / 8192.0;
            const auto next = std::upper_bound(c.begin(), c.end(), f, [](double x, const auto& point) { return x < point.first; });
            double db = next == c.begin() ? c.front().second : c.back().second;
            if (next != c.begin() && next != c.end()) {
                const auto& [x0, y0] = next[-1];
                db = y0 + (next->second - y0) * ((f - x0) / (next->first - x0));
            }
            level[k] = std::pow(10.0, db / 20.0);
        }
        return level;
    }

    void from_levels(const StyleSection& s, int rate) {
        const std::vector<double> level = levels(s, rate, ratio);
        const size_t half = level.size() - 1, n = 2 * half;
        std::vector<std::complex<double>> spectrum(level.begin(), level.end());
        std::vector<double> x(n);
        auto* bins = reinterpret_cast<fftw_complex*>(spectrum.data());
        fftw_init_threads(); // has to come before the first plan
        const fftw_plan back = fftw_plan_dft_c2r_1d(static_cast<int>(n), bins, x.data(), FFTW_ESTIMATE | FFTW_UNALIGNED);
        if (s.phase > 0.0) {
            // The real cepstrum, folded onto positive times, has the minimum phase in its imaginary part.
            for (size_t k = 0; k <= half; ++k) spectrum[k] = std::log(std::max(level[k], 1e-7)) / static_cast<double>(n);
            fftw_execute(back);
            for (size_t i = 1; i < half; ++i) {
                x[i] *= 2.0;
                x[n - i] = 0.0;
            }
            const fftw_plan there = fftw_plan_dft_r2c_1d(static_cast<int>(n), x.data(), bins, FFTW_ESTIMATE | FFTW_UNALIGNED);
            fftw_execute(there);
            fftw_destroy_plan(there);
            for (size_t k = 0; k <= half; ++k) spectrum[k] = std::polar(level[k], s.phase * spectrum[k].imag());
        }
        fftw_execute(back);
        fftw_destroy_plan(back);

        delay = tail = s.reach ? s.reach : std::min(1024, (rate + 249) / 250);
        const int side = delay * ratio;
        taps.resize(static_cast<size_t>(2 * side) + 1);
        for (int j = -side; j <= side; ++j) {
            const double fade = std::cos(0.5 * PI * std::max(4.0 * std::abs(j) / side - 3.0, 0.0));
            taps[static_cast<size_t>(j + side)] = x[j < 0 ? n - static_cast<size_t>(-j) : static_cast<size_t>(j)] * fade * fade * ratio / static_cast<double>(n);
        }
    }

    // The flat-top window HFT248D of Heinzel, Ruediger and Schilling (2002), equation 194, for x from -1 to 1.
    static double flat_top(double x) {
        constexpr double c[] = {1.0, 1.985844164102, 1.791176438506, 1.282075284005, 0.667777530266, 0.240160796576,
                                0.056656381764, 0.008134974479, 0.000624544650, 0.000019808998, 0.000000132974};
        static const double sum = std::accumulate(std::begin(c), std::end(c), 0.0);
        const double t = std::cos(PI * x);
        double b1 = 0.0, b2 = 0.0; // the sum of c[k] cos(k pi x) after Clenshaw
        for (size_t k = std::size(c) - 1; k > 0; --k) b2 = std::exchange(b1, c[k] + 2.0 * t * b1 - b2);
        return (c[0] + t * b1 - b2) / sum;
    }

    // An ideal low-pass under a window. False if it is too long.
    bool from_sinc(const StyleSection& s) {
        const double half = s.side * ratio;
        if (2.0 * half > kMaxTaps) return false;
        delay = tail = static_cast<int>(std::ceil(s.side));
        const int middle = delay * ratio, last = static_cast<int>(half);
        taps.assign(static_cast<size_t>(middle + last + 1), 0.0);
        for (int j = 0; j <= last; ++j) {
            const double x = j / half, w = s.flat_top ? flat_top(x) : std::exp(-32.0 * x * x);
            taps[static_cast<size_t>(middle - j)] = taps[static_cast<size_t>(middle + j)] = 2.0 * s.cutoff * sinc_norm(2.0 * s.cutoff * j / ratio) * w;
        }
        return true;
    }

    // False if it is too long.
    bool from_taps(const StyleSection& s) {
        std::vector<double> h{1.0};
        int K = 1; // of h, per input sample
        for (const auto& [factor, own] : s.stages) {
            const size_t step = static_cast<size_t>(factor), n = (h.size() - 1) * step + own.size();
            K *= factor;
            std::vector<double> both(n, 0.0);
            for (size_t i = 0; i < h.size(); ++i) {
                for (size_t k = 0; k < own.size(); ++k) both[i * step + k] += h[i] * own[k];
            }
            h = std::move(both);
        }

        // Times are counted in halves of a value of h, because the centre may lie between two of them.
        const int64_t last = 2 * (static_cast<int64_t>(h.size()) - 1), centre = s.delay < 0 ? last / 2 : 2 * s.delay * K;
        const int64_t c = std::min(K, ratio), L = ratio;
        const double more = K == ratio ? 0.0 : 16.0 / static_cast<double>(c);
        delay = static_cast<int>(std::ceil(static_cast<double>(centre) / (2 * K) + more));
        tail = static_cast<int>(std::ceil(static_cast<double>(last - centre) / (2 * K) + more));
        if (delay + tail > s.kMaxSpan) return false;
        if (K == ratio) {
            // A centre between two values stays between two output samples, half a one early.
            taps.assign(static_cast<size_t>((delay + tail) * K + 1 - centre % 2), 0.0);
            std::copy(h.begin(), h.end(), taps.begin() + delay * K - (centre + 1) / 2);
            return true;
        }

        // Another ratio: each value becomes a band-limited pulse. Its argument is a multiple of c / (2 grid).
        const int64_t grid = std::max(K, ratio), width = 32 * grid / c, step = 2 * grid / L;
        std::vector<double> pulse(static_cast<size_t>(width) + 1);
        for (int64_t g = 0; g <= width; ++g) {
            const double x = static_cast<double>(g * c) / static_cast<double>(2 * grid), u = x / 16.0;
            const double sinc = g > 0 && x == std::floor(x) ? 0.0 : sinc_norm(x);
            pulse[static_cast<size_t>(g)] = static_cast<double>(c) / K * sinc * bessel_i0(15.0 * std::sqrt(1.0 - u * u)) / bessel_i0(15.0);
        }
        taps.assign(static_cast<size_t>((delay + tail) * L + 1), 0.0);
        for (int64_t i = 0; i < static_cast<int64_t>(h.size()); ++i) {
            const int64_t at = (2 * i - centre) * (grid / K), first = at - width;
            for (int64_t j = first > 0 ? (first + step - 1) / step : first / step; j * step <= at + width; ++j) {
                taps[static_cast<size_t>(j + delay * L)] += h[static_cast<size_t>(i)] * pulse[static_cast<size_t>(std::abs(j * step - at))];
            }
        }
        return true;
    }
};
