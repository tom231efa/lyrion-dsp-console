#pragma once

#include "input_convolver.hpp"
#include <complex>

// ============================================================
// Extended-Precision (long double) Biquad Parametric EQ + Quartet-style Linear-Phase PEQ Builder
// ============================================================
struct BiquadSpec {
    std::string type;
    double freq = 1000.0;
    double gain_db = 0.0;
    double q = 1.0;
    bool enabled = true;
    int channels = 7; // 1 = left, 2 = right, 4 = those of other pairs of loudspeakers
};

// 80-bit extended-precision DF-II Transposed Biquad (prevents high-rate low-pole rounding drift)
struct BiquadFilter {
    long double b0 = 1.0L, b1 = 0.0L, b2 = 0.0L;
    long double a1 = 0.0L, a2 = 0.0L;
    int channels = 7;
    long double z1[2] = {0.0L, 0.0L};
    long double z2[2] = {0.0L, 0.0L};

    void configure(const BiquadSpec& spec, double fs) {
        channels = spec.channels;
        if (!spec.enabled || spec.freq <= 0.0 || spec.freq >= 0.499 * fs) {
            b0 = 1.0L; b1 = b2 = a1 = a2 = 0.0L;
            return;
        }
        using R = long double;
        constexpr R pi_ld = std::numbers::pi_v<R>;
        const R A = std::pow(10.0L, static_cast<R>(spec.gain_db) / 40.0L);
        const R w0 = 2.0L * pi_ld * static_cast<R>(spec.freq) / static_cast<R>(fs);
        const R cw = std::cos(w0);
        const R sw = std::sin(w0);
        const R q = std::max<R>(0.05L, static_cast<R>(spec.q));
        const R alpha = sw / (2.0L * q);

        R tb0 = 1.0L, tb1 = 0.0L, tb2 = 0.0L, ta0 = 1.0L, ta1 = 0.0L, ta2 = 0.0L;
        if (spec.type == "PK" || spec.type == "PEQ") {
            tb0 = 1.0L + alpha * A; tb1 = -2.0L * cw; tb2 = 1.0L - alpha * A;
            ta0 = 1.0L + alpha / A; ta1 = -2.0L * cw; ta2 = 1.0L - alpha / A;
        } else if (spec.type == "LS" || spec.type == "LSC") {
            const R beta = std::sqrt(A) / q;
            tb0 = A * ((A + 1.0L) - (A - 1.0L) * cw + beta * sw);
            tb1 = 2.0L * A * ((A - 1.0L) - (A + 1.0L) * cw);
            tb2 = A * ((A + 1.0L) - (A - 1.0L) * cw - beta * sw);
            ta0 = (A + 1.0L) + (A - 1.0L) * cw + beta * sw;
            ta1 = -2.0L * ((A - 1.0L) + (A + 1.0L) * cw);
            ta2 = (A + 1.0L) + (A - 1.0L) * cw - beta * sw;
        } else if (spec.type == "HS" || spec.type == "HSC") {
            const R beta = std::sqrt(A) / q;
            tb0 = A * ((A + 1.0L) + (A - 1.0L) * cw + beta * sw);
            tb1 = -2.0L * A * ((A - 1.0L) + (A + 1.0L) * cw);
            tb2 = A * ((A + 1.0L) + (A - 1.0L) * cw - beta * sw);
            ta0 = (A + 1.0L) - (A - 1.0L) * cw + beta * sw;
            ta1 = 2.0L * ((A - 1.0L) - (A + 1.0L) * cw);
            ta2 = (A + 1.0L) - (A - 1.0L) * cw - beta * sw;
        } else if (spec.type == "LP") {
            tb0 = (1.0L - cw) * 0.5L; tb1 = 1.0L - cw; tb2 = (1.0L - cw) * 0.5L;
            ta0 = 1.0L + alpha; ta1 = -2.0L * cw; ta2 = 1.0L - alpha;
        } else if (spec.type == "HP") {
            tb0 = (1.0L + cw) * 0.5L; tb1 = -(1.0L + cw); tb2 = (1.0L + cw) * 0.5L;
            ta0 = 1.0L + alpha; ta1 = -2.0L * cw; ta2 = 1.0L - alpha;
        } else if (spec.type == "NOTCH") {
            tb0 = 1.0L; tb1 = -2.0L * cw; tb2 = 1.0L;
            ta0 = 1.0L + alpha; ta1 = -2.0L * cw; ta2 = 1.0L - alpha;
        }
        b0 = tb0 / ta0; b1 = tb1 / ta0; b2 = tb2 / ta0;
        a1 = ta1 / ta0; a2 = ta2 / ta0;
    }

    void process_block(double* x, size_t n, int ch) noexcept {
        long double s1 = z1[ch], s2 = z2[ch];
        for (size_t i = 0; i < n; ++i) {
            const long double xl = static_cast<long double>(x[i]);
            const long double y = b0 * xl + s1;
            s1 = (b1 * xl - a1 * y) + s2;
            s2 = b2 * xl - a2 * y;
            x[i] = static_cast<double>(y);
        }
        z1[ch] = s1;
        z2[ch] = s2;
    }

    // cos/sin of w and 2w, shared by every band evaluated at the same frequency
    struct Angle {
        long double cw, sw, c2w, s2w;
        explicit Angle(double w) noexcept
            : cw(std::cos(static_cast<long double>(w))), sw(std::sin(static_cast<long double>(w))),
              c2w(std::cos(2.0L * static_cast<long double>(w))), s2w(std::sin(2.0L * static_cast<long double>(w))) {}
    };

    // Exact magnitude |H(e^{jw})| for Quartet-style linear-phase FIR conversion
    double magnitude_at(double w) const noexcept { return magnitude_at(Angle(w)); }
    double magnitude_at(const Angle& at) const noexcept {
        const auto [cw, sw, c2w, s2w] = at;
        const long double nr = b0 + b1 * cw + b2 * c2w;
        const long double ni = -b1 * sw - b2 * s2w;
        const long double dr = 1.0L + a1 * cw + a2 * c2w;
        const long double di = -a1 * sw - a2 * s2w;
        return static_cast<double>(std::sqrt((nr * nr + ni * ni) / std::max<long double>(dr * dr + di * di, 1e-36L)));
    }
};

// The channels that the rules after "Channel: ..." are for, as in Equalizer APO. Of other pairs only "ALL" speaks.
inline int parse_peq_channels(std::string names) {
    std::transform(names.begin(), names.end(), names.begin(), [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
    std::istringstream in(names.substr(0, names.find('#')));
    int channels = 0;
    for (std::string name; in >> name;) {
        if (name == "ALL") channels = 7;
        else if (name == "L" || name == "1") channels |= 1;
        else if (name == "R" || name == "2") channels |= 2;
    }
    return channels;
}

// A line with points in place of decimal commas. In "1,000 Hz" the comma may stand for thousands, and so may the point in "1.000 Hz"
// where other numbers have a comma. Such a line stays as it is and is not understood.
inline std::string with_decimal_points(const std::string& line) {
    if (line.find(',') == std::string::npos) return line;
    static const std::regex thousands(R"((?:Fc|^\w{1,5})\s+[-+]?[0-9]+[.,][0-9]{3})", std::regex::icase), comma(R"((\s[-+]?[0-9]+),([0-9]+)(?![0-9.,]))");
    return std::regex_search(line, thousands) ? line : std::regex_replace(line, comma, "$1.$2");
}

inline std::vector<BiquadSpec> load_peq_file(const std::string& path, double fs) {
    std::vector<BiquadSpec> specs;
    std::ifstream in(path);
    if (!in) return specs;
    const std::regex rew_re(
        R"((?:Filter\s+\d+:\s+|^Filter\s*:\s*)(ON|OFF)\s+(PK|PEQ|LS|HS|LSC|HSC|LP|HP|NOTCH|NO)\s+Fc\s+([0-9.]+)\s*Hz\s*(?:Gain\s+([-+0-9.]+)\s*dB)?\s*(?:Q\s+([0-9.]+))?)",
        std::regex::icase);
    const std::regex octaves_re(R"(^\s*BW\s+Oct\s+([0-9.]+))", std::regex::icase);
    const std::regex channel_re(R"(^Channel\s*:(.*))", std::regex::icase);
    int channels = 7;
    std::string line;
    for (bool top = true; std::getline(in, line); top = false) {
        size_t first_non_ws = line.find_first_not_of(" \t\r\n");
        if (first_non_ws == std::string::npos) continue;
        std::string trimmed = line.substr(first_non_ws);
        if (trimmed[0] == '#') continue;
        // Editors on Windows put a mark at the start of the file.
        std::string rule = trimmed;
        if (top && rule.starts_with("\xEF\xBB\xBF")) rule.erase(0, rule.find_first_not_of(" \t\r\n", 3));
        std::smatch m;
        if (std::regex_search(rule, m, channel_re)) {
            channels = parse_peq_channels(m[1].str());
        } else if (rule = with_decimal_points(rule); std::regex_search(rule, m, rew_re)) {
            BiquadSpec s;
            std::string state = m[1].str();
            std::transform(state.begin(), state.end(), state.begin(),
                           [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
            if (state != "ON" || !channels) continue;
            // Keep the numeric prefix accepted by stod, without letting a bad field stop playback.
            auto number = [](const std::string& text, double& out) {
                char* end = nullptr;
                out = std::strtod(text.c_str(), &end);
                return end != text.c_str() && std::isfinite(out);
            };
            s.type = m[2].str();
            std::transform(s.type.begin(), s.type.end(), s.type.begin(), ::toupper);
            const bool apo_notch = s.type == "NO"; // that of Equalizer APO, which has a Q of 30 unless the file says more
            if (apo_notch) s.type = "NOTCH";
            s.q = apo_notch ? 30.0 : 0.7071;
            if (!number(m[3].str(), s.freq) || (m[4].matched && !number(m[4].str(), s.gain_db))
                || (m[5].matched && !number(m[5].str(), s.q))) {
                std::cerr << "hyper-sinc: invalid number in PEQ rule, ignoring line\n";
                continue;
            }
            s.channels = channels;
            std::string rest = m.suffix().str();
            if (std::smatch bw; !m[5].matched && (s.type == "PK" || s.type == "PEQ" || apo_notch) && std::regex_search(rest, bw, octaves_re)) {
                double octaves;
                const double w = 2.0 * PI * s.freq / fs;
                if (number(bw[1].str(), octaves) && octaves > 0.0 && s.freq > 0.0 && w < PI) {
                    s.q = 0.5 / std::sinh(0.5 * std::numbers::ln2 * octaves * w / std::sin(w));
                    rest = bw.suffix().str();
                }
            }
            specs.push_back(s);
            const size_t extra = rest.find_first_not_of(" \t\r\n");
            if (extra != std::string::npos && rest[extra] != '#') {
                std::cerr << "hyper-sinc: PEQ line only partly understood, ignored: " << rest.substr(extra, 80) << "\n";
            }
        } else {
            std::istringstream iss(with_decimal_points(trimmed));
            std::string t;
            double f = 0, g = 0, q = 0.7071;
            if (iss >> t >> f >> g >> q) {
                std::transform(t.begin(), t.end(), t.begin(), ::toupper);
                if (t == "NO") t = "NOTCH";
                if (t == "PK" || t == "PEQ" || t == "LS" || t == "LSC" ||
                    t == "HS" || t == "HSC" || t == "LP" || t == "HP" || t == "NOTCH") {
                    if (channels) specs.push_back({t, f, g, q, true, channels});
                    continue;
                }
            }
            // "Preamp:" needs no action (boosts are compensated automatically) and an OFF filter is meant to be skipped.
            std::string head = trimmed.substr(0, 7);
            std::transform(head.begin(), head.end(), head.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
            static const std::regex off_re(R"((?:Filter\s+\d+:\s+|^Filter\s*:\s*)OFF\b)", std::regex::icase);
            if (head != "preamp:" && !std::regex_search(trimmed, off_re)) {
                std::cerr << "hyper-sinc: PEQ line not understood and ignored: " << trimmed.substr(0, 120) << "\n";
            }
        }
    }
    return specs;
}

// Build Quartet-style exact symmetric linear-phase FIR from Biquad magnitudes: 65,537 taps up to 48 kHz and in proportion
// above, because a narrow bass filter needs the same length in seconds (about 1.4 s) at every rate.
inline std::vector<double> build_linear_phase_peq_fir(const std::vector<BiquadFilter>& chain, double fs) {
    size_t J = 65536;
    for (double top = 48000.0; top < fs && J < (size_t{1} << 20); top *= 2.0) J *= 2;
    const size_t Dq = J / 2; // exact integer group delay
    const size_t K = J / 2 + 1;
    std::vector<double> spec(K * 2, 0.0);
    std::vector<double> r(J, 0.0);

    #pragma omp parallel for schedule(static)
    for (size_t k = 0; k < K; ++k) {
        const BiquadFilter::Angle at(2.0 * PI * static_cast<double>(k) / static_cast<double>(J));
        double mag = 1.0;
        for (const auto& bf : chain) mag *= bf.magnitude_at(at);
        spec[2 * k] = mag / static_cast<double>(J);
        spec[2 * k + 1] = 0.0;
    }
    const double target_dc = spec[0] * static_cast<double>(J);

    fftw_plan plan = fftw_plan_dft_c2r_1d(static_cast<int>(J),
                                          reinterpret_cast<fftw_complex*>(spec.data()),
                                          r.data(), FFTW_ESTIMATE | FFTW_UNALIGNED);
    fftw_execute(plan);
    fftw_destroy_plan(plan);

    std::vector<double> q(J + 1, 0.0);
    q[Dq] = r[0];
    for (size_t m = 1; m < Dq; ++m) {
        q[Dq - m] = r[m];
        q[Dq + m] = r[m];
    }
    q[0] = 0.5 * r[Dq];
    q[2 * Dq] = 0.5 * r[Dq];

    double sum = 0.0;
    for (double v : q) sum += v;
    q[Dq] += (target_dc - sum);
    return q;
}

// ============================================================
// Quartet (2026) 10-Band Zero-Phase EQ + IEC 60908 50/15 us Redbook De-emphasis
// ============================================================
namespace tonal {

using Gains = std::array<double, 10>;
using L = long double;
using V = std::vector<double>;

// Chord Quartet Manual V1.2 p28: 20/40/80/160/320/640 Hz + 2/4/8/16 kHz (0.5 dB steps; +/-18 dB range is engineering limit)
static constexpr Gains centers{
    20.0, 40.0, 80.0, 160.0, 320.0,
    640.0, 2000.0, 4000.0, 8000.0, 16000.0
};

inline double quartet_hf_cutoff_hz(const std::string& hf, double fs) noexcept {
    if (hf == "18k" && 18000.0 < 0.5 * fs) return 18000.0;
    // Quartet Manual V1.2 p29: 40K keeps 20 kHz native band for 44.1/48 kHz and limits >48 kHz inputs to 40 kHz
    if (hf == "40k" && fs > 80000.0) return 40000.0;
    return 0.0;
}

inline double quartet_hf_mag(double f, double fs, const std::string& hf) noexcept {
    const double fc = quartet_hf_cutoff_hz(hf, fs);
    if (fc <= 0.0) return 1.0;
    const double r = std::abs(f) / fc;
    if (r >= 4.0) return 0.0;
    // 48th-order zero-phase Butterworth magnitude (engineering approximation; manual specifies steep LPF without order)
    return 1.0 / std::sqrt(1.0 + std::pow(r, 96.0));
}

inline double quartet_eq_mag(double f, const Gains& g) noexcept {
    double db = g[9];
    for (int i = 0; i < 9; ++i) {
        const double x = (f * f) / (centers[i] * centers[i + 1]);
        db += (g[i] - g[i + 1]) * (1.0 + (std::numbers::e / 2.0 - 1.0) * x) * std::exp(-x);
    }
    return std::pow(10.0, db / 20.0);
}

inline double deemph_mag(double f) noexcept {
    const double x = 2.0 * PI * 15e-6 * f;
    const double y = 2.0 * PI * 50e-6 * f;
    return std::sqrt((1.0 + x * x) / (1.0 + y * y));
}

inline double fir_headroom_db(const V& h) noexcept {
    L l1 = 0.0L;
    for (double v : h) l1 += std::abs(static_cast<L>(v));
    return 20.0 * std::log10(static_cast<double>(std::max<L>(1.0L, l1)));
}

inline double window(double u, bool strict) noexcept {
    if (u >= 1.0) return 0.0;
    if (u <= 0.0) return 1.0;
    if (strict) {
        const double a = 2.0 * PI * u;
        return ((1.0 - u) * (0.1764 + 0.125 * std::cos(a) + 0.0032 * std::cos(2.0 * a))
                + ((161.0 / 600.0) * std::sin(a) + (34.0 / 1875.0) * std::sin(2.0 * a)) / (2.0 * PI)) / 0.3046;
    }
    if (u <= 0.8) return 1.0;
    const double a = PI * (5.0 * u - 4.0);
    const double b = 0.42 + 0.5 * std::cos(a) + 0.08 * std::cos(2.0 * a);
    return b * b * b * b;
}

// `de`: 1 also de-emphasizes, -1 does the opposite.
inline V build_linear_phase_quartet_fir(double fs, const Gains& g, bool de = false, bool strict = false,
                                        const std::string& hf = "off") {
    constexpr int R_hf = 32768;
    constexpr int N_hf = 262144;
    constexpr int K_hf = N_hf / 2 + 1;

    Gains clamped{};
    for (int i = 0; i < 10; ++i) {
        clamped[i] = std::round(std::clamp(g[i], -18.0, 18.0) * 2.0) * 0.5;
    }

    const bool hf_on = (quartet_hf_cutoff_hz(hf, fs) > 0.0);
    const bool all_eq = std::all_of(clamped.begin(), clamped.end(), [&](double x) { return x == clamped[0]; });
    if (!de && all_eq && clamped[0] == 0.0 && !hf_on) {
        return {};
    }

    // 1. Construct independent HF low-pass FIR (fixed 65,537 taps; unaffected by EQ window fallback)
    V h_hf;
    if (hf_on) {
        std::vector<double> spec_hf(static_cast<size_t>(K_hf) * 2, 0.0);
        std::vector<double> time_hf(static_cast<size_t>(N_hf), 0.0);
        for (int i = 0; i < K_hf; ++i) {
            const double f = fs * static_cast<double>(i) / static_cast<double>(N_hf);
            spec_hf[static_cast<size_t>(2 * i)] = quartet_hf_mag(f, fs, hf) / static_cast<double>(N_hf);
            spec_hf[static_cast<size_t>(2 * i + 1)] = 0.0;
        }
        fftw_plan plan_hf = fftw_plan_dft_c2r_1d(N_hf, reinterpret_cast<fftw_complex*>(spec_hf.data()),
                                                 time_hf.data(), FFTW_ESTIMATE | FFTW_UNALIGNED);
        fftw_execute(plan_hf);
        fftw_destroy_plan(plan_hf);

        h_hf.assign(static_cast<size_t>(2 * R_hf + 1), 0.0);
        for (int i = 0; i <= R_hf; ++i) {
            h_hf[static_cast<size_t>(R_hf - i)] = h_hf[static_cast<size_t>(R_hf + i)] =
                time_hf[static_cast<size_t>(i)] * window(static_cast<double>(i) / R_hf, strict);
        }
    }

    // Fast path: flat EQ gain with no de-emphasis
    if (!de && all_eq) {
        if (clamped[0] == 0.0) return h_hf;
        const double flat_gain = std::pow(10.0, clamped[0] / 20.0);
        if (hf_on) {
            for (double& v : h_hf) v *= flat_gain;
            return h_hf;
        }
        V h(static_cast<size_t>(2 * R_hf + 1), 0.0);
        h[static_cast<size_t>(R_hf)] = flat_gain;
        return h;
    }

    // 2. Construct independent EQ + Linear De-emphasis FIR with rate-scaled low-frequency resolution
    //    Maintains ~0.34 s half-window across 96/192/384/768 kHz; bit-identical to legacy 65,537 taps for fs <= 96 kHz.
    int R_eq = 32768;
    int N_eq = 262144;
    if (fs > 384000.0) {
        R_eq = 262144;
        N_eq = 2097152;
    } else if (fs > 192000.0) {
        R_eq = 131072;
        N_eq = 1048576;
    } else if (fs > 96000.0) {
        R_eq = 65536;
        N_eq = 524288;
    }
    const int K_eq = N_eq / 2 + 1;

    std::vector<double> spec_eq(static_cast<size_t>(K_eq) * 2, 0.0);
    std::vector<double> time_eq(static_cast<size_t>(N_eq), 0.0);
    for (int i = 0; i < K_eq; ++i) {
        const double f = fs * static_cast<double>(i) / static_cast<double>(N_eq);
        spec_eq[static_cast<size_t>(2 * i)] =
            quartet_eq_mag(f, clamped) * (de ? deemph_mag(f) : 1.0) / static_cast<double>(N_eq);
        spec_eq[static_cast<size_t>(2 * i + 1)] = 0.0;
    }

    fftw_plan plan_eq = fftw_plan_dft_c2r_1d(N_eq, reinterpret_cast<fftw_complex*>(spec_eq.data()),
                                             time_eq.data(), FFTW_ESTIMATE | FFTW_UNALIGNED);
    fftw_execute(plan_eq);
    fftw_destroy_plan(plan_eq);

    V h_eq(static_cast<size_t>(2 * R_eq + 1), 0.0);
    auto fill_eq_taps = [&](bool safe) {
        for (int i = 0; i <= R_eq; ++i) {
            h_eq[static_cast<size_t>(R_eq - i)] = h_eq[static_cast<size_t>(R_eq + i)] =
                time_eq[static_cast<size_t>(i)] * window(static_cast<double>(i) / R_eq, safe);
        }
    };
    fill_eq_taps(strict);

    // EQ strict-window fallback depends solely on EQ + de-emphasis magnitude, completely independent of HF LPF
    if (!strict) {
        const double floor_mag =
            std::pow(10.0, *std::min_element(clamped.begin(), clamped.end()) / 20.0)
            * (de ? deemph_mag(fs / 2.0) : 1.0);
        L err = 0.0L, d2 = 0.0L;
        for (int i = 0; i < N_eq; ++i) {
            const int k = std::min(i, N_eq - i);
            const double v = (k <= R_eq) ? h_eq[static_cast<size_t>(R_eq + k)] : 0.0;
            err += std::abs(static_cast<L>(time_eq[static_cast<size_t>(i)]) - static_cast<L>(v));
            d2 += static_cast<L>(k) * static_cast<L>(k) * std::abs(static_cast<L>(v));
        }
        const L n_ld = static_cast<L>(N_eq);
        if (err + d2 * (static_cast<L>(PI) * static_cast<L>(PI) / (2.0L * n_ld * n_ld)) + 1e-10L >= floor_mag) {
            fill_eq_taps(true);
        }
    }

    if (!hf_on) return h_eq;

    V combined = StereoInputConvolver::linear_convolve_1d(h_eq, h_hf);
    for (size_t i = 0; i < combined.size() / 2; ++i) {
        const double sym = 0.5 * (combined[i] + combined[combined.size() - 1 - i]);
        combined[i] = combined[combined.size() - 1 - i] = sym;
    }
    return combined;
}

// High-precision IEC 60908 50/15 us minimum-phase 3rd-order IIR (<0.000755 dB across 44.1-768 kHz)
struct Redbook {
    struct Section {
        L b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0;
        L u = 0, v = 0;
        inline L tick(L x) noexcept {
            const L y = b0 * x + u;
            u = b1 * x - a1 * y + v;
            v = b2 * x - a2 * y;
            return y;
        }
    };

    Section first{}, second{};
    L headroom_db = 0.0L;

    static std::array<L, 3> roots(L fs, L tau) noexcept {
        L a = 2.0L * fs * tau;
        a *= a;
        auto poly = [=](L t) noexcept {
            L p = 1.0L + t * (-1.5396078389689987L + t * 0.55927067764058069L);
            L q = 1.0L + t * (-1.874366501021834L + t * (1.0142324174436173L - t * 0.13131917522269165L));
            return q + a * t * p;
        };
        auto find_root = [&](L lo, L hi) noexcept {
            const bool neg = poly(lo) < 0.0L;
            for (int i = 0; i < 90; ++i) {
                const L t = 0.5L * (lo + hi);
                if ((poly(t) < 0.0L) == neg) lo = t;
                else hi = t;
            }
            const L t = 0.5L * (lo + hi);
            return 1.0L / (1.0L - 2.0L * t - std::copysign(2.0L * std::sqrt(t * (t - 1.0L)), t));
        };
        return {find_root(-1.0L, 0.0L), find_root(1.0L, 1.25L), find_root(1.25L, 2.0L)};
    }

    explicit Redbook(L fs) noexcept {
        if (fs < 44100.0L) {
            // The cubic below has no such roots down here. One section fitted to (pi f / fs)^2 stays within 0.03 dB at the usual rates.
            auto shape = [fs](L tau) noexcept -> voice::Poly {
                const L k = voice::sq(2.0L * fs * tau);
                const L b = -1.359229085232346L + k * 0.976463672099102L;
                const L c = 0.384620616614961L - k * 0.916506460493775L;
                return {1.0L, 2.0L + b, 1.0L + b + c};
            };
            const auto z = voice::make(shape(15e-6L), shape(50e-6L));
            second = {z.b0, z.b1, z.b2, z.a1, z.a2, 0.0L, 0.0L};
            return;
        }
        fs = std::min<L>(fs, 768000.0L);
        const auto z = roots(fs, 15e-6L);
        const auto p = roots(fs, 50e-6L);
        for (int i = 0; i < 3; ++i) {
            const L norm = (1.0L - p[i]) / (1.0L - z[i]) * (1.0L + std::abs(p[i] - z[i]) / (1.0L - std::abs(p[i])));
            headroom_db += 20.0L * std::log10(std::max<L>(1.0L, norm));
        }
        L k = (1.0L - p[0]) / (1.0L - z[0]);
        first = {k, -k * z[0], 0.0L, -p[0], 0.0L, 0.0L, 0.0L};
        k = (1.0L - p[1]) * (1.0L - p[2]) / ((1.0L - z[1]) * (1.0L - z[2]));
        second = {k, -k * (z[1] + z[2]), k * z[1] * z[2], -p[1] - p[2], p[1] * p[2], 0.0L, 0.0L};
    }

    inline L tick(L x) noexcept { return second.tick(first.tick(x)); }
};

// Quartet Manual V1.2 p30 LF subsonic HPF (3/10/15 Hz): 80-bit long double 2nd-order Butterworth
// (engineering approximation; manual specifies rumble cut below fc without order/topology)
struct QuartetSubsonicHPF {
    bool enabled = false;
    double fc_hz = 0.0;
    L b0 = 1.0L, b1 = 0.0L, b2 = 0.0L, a1 = 0.0L, a2 = 0.0L;
    L s1[2] = {0.0L, 0.0L};
    L s2[2] = {0.0L, 0.0L};

    void configure(double fs, const std::string& lf) {
        enabled = false;
        fc_hz = 0.0;
        b0 = 1.0L; b1 = b2 = a1 = a2 = 0.0L;
        s1[0] = s1[1] = s2[0] = s2[1] = 0.0L;
        if (lf == "off") return;
        if (lf == "15") fc_hz = 15.0;
        else if (lf == "10") fc_hz = 10.0;
        else if (lf == "3") fc_hz = 3.0;
        else throw std::invalid_argument("Invalid --quartet-lf (must be off, 15, 10, or 3): " + lf);
        if (!(std::isfinite(fs) && fs >= 8000.0 && fs <= 768000.0)) {
            throw std::invalid_argument("Invalid sample rate for Quartet LF filter");
        }
        const L t = std::tan(std::numbers::pi_v<L> * static_cast<L>(fc_hz) / static_cast<L>(fs));
        const L rt2 = std::sqrt(2.0L);
        const L t2 = t * t;
        const L a0 = 1.0L + rt2 * t + t2;
        b0 = 1.0L / a0;
        b1 = -2.0L / a0;
        b2 = 1.0L / a0;
        a1 = 2.0L * (t2 - 1.0L) / a0;
        a2 = (1.0L - rt2 * t + t2) / a0;
        enabled = true;
    }

    inline void process(double& l, double& r) noexcept {
        if (!enabled) return;
        auto tick_ch = [&](double& x, int ch) noexcept {
            const L xl = std::isfinite(x) ? static_cast<L>(x) : 0.0L;
            const L y = b0 * xl + s1[ch];
            s1[ch] = b1 * xl - a1 * y + s2[ch];
            s2[ch] = b2 * xl - a2 * y;
            if (!std::isfinite(y)) { s1[ch] = s2[ch] = 0.0L; x = 0.0; return; }
            x = static_cast<double>(y);
        };
        tick_ch(l, 0);
        tick_ch(r, 1);
    }

    inline std::complex<double> eval_response(double f, double fs) const noexcept {
        if (!enabled) return {1.0, 0.0};
        if (f <= 0.0) return {0.0, 0.0};
        if (f >= 0.5 * fs) return {1.0, 0.0};
        const L u = std::tan(std::numbers::pi_v<L> * static_cast<L>(f) / static_cast<L>(fs))
                  / std::tan(std::numbers::pi_v<L> * static_cast<L>(fc_hz) / static_cast<L>(fs));
        const L u2 = u * u;
        const std::complex<L> h = std::complex<L>(-u2, 0.0L)
                                / std::complex<L>(1.0L - u2, std::sqrt(2.0L) * u);
        return {static_cast<double>(h.real()), static_cast<double>(h.imag())};
    }
};

enum class DeemphMode { Off, Linear, Minimum };

} // namespace tonal

using tonal::DeemphMode;
