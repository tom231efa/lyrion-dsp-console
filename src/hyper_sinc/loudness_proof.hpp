#pragma once

#include "brir_convolver.hpp"
#include "stage2_limiter.hpp"
#include <charconv>
#include <optional>
#include <string_view>

namespace loudness {

struct Params {
    bool enabled = false;
    bool dsp_auto_gain = false;
    double track_gain_db = 0.0;
    std::optional<double> basis_lufs;
    double target_lufs = -18.0;
    std::optional<double> basis_tp_dbtp;
    std::string mode_tag = "off"; // off|track|album|track-cap|album-cap|track-miss|album-miss

    bool active() const noexcept {
        return enabled && (dsp_auto_gain || mode_tag != "off");
    }
    bool clip_capped() const noexcept {
        return mode_tag == "track-cap" || mode_tag == "album-cap";
    }
    std::string track_mode() const {
        if (mode_tag == "track" || mode_tag == "track-cap" || mode_tag == "track-miss") return "track";
        if (mode_tag == "album" || mode_tag == "album-cap" || mode_tag == "album-miss") return "album";
        return "off";
    }
};

inline bool parse_decimal_range(std::string_view s, double lo, double hi, double& out) noexcept {
    if (s.empty() || s.size() > 32 || s.front() == '.' || s.back() == '.') return false;
    if (s.find_first_not_of("0123456789-.eE+") != std::string_view::npos) return false;
    double v = 0.0;
    auto [ptr, ec] = std::from_chars(s.data(), s.data() + s.size(), v, std::chars_format::general);
    if (ec != std::errc{} || ptr != s.data() + s.size() || !std::isfinite(v) || v < lo || v > hi) {
        return false;
    }
    out = v;
    return true;
}

inline bool is_hex32(std::string_view s) noexcept {
    if (s.size() != 32) return false;
    for (char c : s) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
}

inline bool is_safe_mac12(std::string_view s) noexcept {
    if (s.size() != 12) return false;
    for (char c : s) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
}

inline bool is_safe_id(std::string_view s) noexcept {
    if (s.empty() || s.size() > 64) return false;
    for (char c : s) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
                     || (c >= '0' && c <= '9') || c == '_' || c == '-';
        if (!ok) return false;
    }
    return true;
}

inline brir::Params parse_brir_cli(std::string_view arg) {
    std::array<std::string_view, 4> t;
    std::string_view rem = arg;
    for (int i = 0; i < 4; ++i) {
        const size_t p = rem.find(',');
        if ((i < 3) == (p == std::string_view::npos) || p == 0) {
            throw std::invalid_argument("Invalid --brir (expected room,mix,ambience,angle)");
        }
        t[static_cast<size_t>(i)] = (p == std::string_view::npos) ? rem : rem.substr(0, p);
        if (p != std::string_view::npos) rem.remove_prefix(p + 1);
    }
    brir::Params out;
    out.room = std::string(t[0]);
    if (out.room != "custom" && brir::parse_room_id(out.room) < 0) {
        throw std::invalid_argument("Invalid --brir room: " + out.room);
    }
    if (!parse_decimal_range(t[1], 0.0, 1.0, out.mix) ||
        !parse_decimal_range(t[2], 0.0, 1.0, out.ambience) ||
        !parse_decimal_range(t[3], 15.0, 45.0, out.angle)) {
        throw std::invalid_argument("Invalid --brir numeric parameter(s)");
    }
    out.angle = std::round(out.angle * 100.0) / 100.0;
    out.enabled = (out.mix > 0.0);
    return out;
}

inline Params parse_loudness_cli(std::string_view arg, double base_headroom_db) {
    std::array<std::string_view, 6> t;
    std::string_view rem = arg;
    for (int i = 0; i < 6; ++i) {
        const size_t p = rem.find(',');
        if ((i < 5) == (p == std::string_view::npos) || p == 0) {
            throw std::invalid_argument("Invalid --loudness-match (expected 6 comma-separated fields)");
        }
        t[static_cast<size_t>(i)] = (p == std::string_view::npos) ? rem : rem.substr(0, p);
        if (p != std::string_view::npos) rem.remove_prefix(p + 1);
    }
    Params out;
    if (t[0] != "0" && t[0] != "1") {
        throw std::invalid_argument("Invalid --loudness-match dsp_auto_gain flag");
    }
    out.dsp_auto_gain = (t[0] == "1");
    if (!parse_decimal_range(t[1], -18.0, 12.0, out.track_gain_db) ||
        !parse_decimal_range(t[3], -23.0, -14.0, out.target_lufs)) {
        throw std::invalid_argument("Invalid --loudness-match gain/target range");
    }
    out.mode_tag = std::string(t[5]);
    const std::string_view m = t[5];
    if (m == "off" || m == "track-miss" || m == "album-miss") {
        if (t[2] != "na" || t[4] != "na" || out.track_gain_db != 0.0) {
            throw std::invalid_argument("Invalid --loudness-match miss/off fields");
        }
        if (m == "off" && !out.dsp_auto_gain) {
            throw std::invalid_argument("Invalid --loudness-match no-op combination (0,..,off)");
        }
        out.enabled = true;
        return out;
    }
    if (m != "track" && m != "album" && m != "track-cap" && m != "album-cap") {
        throw std::invalid_argument("Invalid --loudness-match mode tag: " + out.mode_tag);
    }
    double lu = 0.0, tp = 0.0;
    if (!parse_decimal_range(t[2], -70.0, 12.0, lu) || !(lu > -70.0) ||
        !parse_decimal_range(t[4], -160.0, 12.0, tp)) {
        throw std::invalid_argument("Invalid --loudness-match measured LUFS/TP");
    }
    const double raw = std::clamp(out.target_lufs - lu, -18.0, 12.0);
    const double cap = -0.5 - tp - base_headroom_db;
    if (m == "track-cap" || m == "album-cap") {
        if (!(cap < raw) || std::abs(out.track_gain_db - cap) > 1e-7) {
            throw std::invalid_argument("Invalid --loudness-match capped gain consistency");
        }
    } else if (std::abs(out.track_gain_db - raw) > 1e-7) {
        throw std::invalid_argument("Invalid --loudness-match uncapped gain consistency");
    }
    out.basis_lufs = lu;
    out.basis_tp_dbtp = tp;
    out.enabled = true;
    return out;
}

// 2nd-Stage Bounded-Slope 8x + 4x (12-tap) True-Peak Proof Envelope
// Default mode guarantees <= -0.5 dBTP (96-tap Kaiser-10 + 4x 12-tap).
// Strict trimmed-BRIR mode guarantees <= -0.6 dBTP under both 769-tap and 96-tap Kaiser-10 8x kernels.
struct OutputProof {
    static constexpr int N = 96;
    static constexpr int MAX_PHASES = 17;
    bool enabled = false;
    int Q = 0;
    int W = 0; // total delay = Q + 48
    int n_phases = 10;
    double p0_scale = 1.0;
    double cap = 1.0;
    double slack = 0.0;
    double invQ = 0.0;
    double release = 0.0;
    double g = 1.0;
    double min_gain = 1.0, combined_min_gain = 1.0;
    double l1 = 1.0;
    double h[MAX_PHASES][N]{};

    struct Node { int64_t pos; double v; };
    std::vector<Node> dq;
    int64_t head = 0;
    int64_t tail = 0;
    int64_t n = 0;
    std::vector<double> data;
    std::vector<double> peaks;
    uint64_t active_frames = 0, combined_active_frames = 0;

    // Peak bound: |x| maxima of 16-frame cells and, per phase, sum|h| over each group of 16 taps
    static constexpr size_t kCell = 16;
    static constexpr size_t kGroups = static_cast<size_t>(N) / kCell;
    double tap_group_l1[MAX_PHASES][kGroups]{};
    std::vector<double> cell_max;

    void configure(bool on, int fs_out, double rail, const brand_dsp::StereoPeakLimiter& pre,
                   size_t max_frames, bool strict_minus06_brir = false) {
        enabled = on;
        Q = 0;
        W = 0;
        n_phases = 10;
        p0_scale = 1.0;
        cap = 1.0;
        slack = 0.0;
        invQ = 0.0;
        release = 0.0;
        g = 1.0;
        min_gain = combined_min_gain = 1.0;
        l1 = 1.0;
        head = tail = n = 0;
        active_frames = combined_active_frames = 0;
        dq.clear();
        data.clear();
        peaks.clear();
        cell_max.clear();
        if (!on) return;

        Q = std::max(384, (fs_out + 999) / 1000);
        W = Q + 48;
        invQ = 1.0 / static_cast<double>(Q);
        release = std::exp(-10.0 / static_cast<double>(fs_out));
        dq.resize(static_cast<size_t>(Q + 4));
        data.assign(2 * (max_frames + static_cast<size_t>(W) + 1), 0.0);
        peaks.assign(max_frames + 1, 0.0);

        for (int p = 0; p < MAX_PHASES; ++p) {
            for (int j = 0; j < N; ++j) h[p][j] = 0.0;
        }
        const double inv_i0 = 1.0 / bessel_i0(10.0);
        for (int p = 1; p <= 7; ++p) {
            double s = 0.0;
            for (int j = 0; j < N; ++j) {
                const double x = static_cast<double>(j) - 47.0 - 0.125 * static_cast<double>(p);
                const double u = (2.0 * static_cast<double>(j) - 95.0) / 95.0;
                h[p - 1][j] = sinc_norm(x) * bessel_i0(10.0 * std::sqrt(std::max(0.0, 1.0 - u * u))) * inv_i0;
                s += h[p - 1][j];
            }
            for (int j = 0; j < N; ++j) h[p - 1][j] /= s;
        }
        for (int p = 0; p < 3; ++p) {
            for (int j = 0; j < 12; ++j) {
                h[7 + p][42 + j] = pre.det_h[static_cast<size_t>(p)][static_cast<size_t>(j)];
            }
        }
        if (strict_minus06_brir) {
            double wA[769]{};
            double wA_sum = 0.0;
            for (int m = 0; m < 769; ++m) {
                const double d = static_cast<double>(m - 384);
                const double u = d / 384.0;
                const double win = bessel_i0(10.0 * std::sqrt(std::max(0.0, 1.0 - u * u))) * inv_i0;
                const double v = 0.125 * sinc_norm(0.125 * d) * win;
                wA[m] = v;
                wA_sum += v;
            }
            const double wA_scale = 8.0 / wA_sum;
            for (int m = 0; m < 769; ++m) wA[m] *= wA_scale;
            p0_scale = std::max(1.0, std::abs(wA[384]));
            for (int p = 1; p <= 7; ++p) {
                for (int j = 0; j < N; ++j) {
                    h[9 + p][j] = wA[760 + p - 8 * j];
                }
            }
            n_phases = 17;
        }
        l1 = p0_scale;
        slack = 0.0;
        for (int p = 0; p < n_phases; ++p) {
            double m1 = 0.0, d0 = 0.0;
            for (int j = 0; j < N; ++j) {
                const double av = std::abs(h[p][j]);
                m1 += av * std::abs(static_cast<double>(j - 47));
                d0 += av;
            }
            slack = std::max(slack, m1 * rail * invQ);
            l1 = std::max(l1, d0);
        }
        for (int p = 0; p < MAX_PHASES; ++p) {
            for (size_t k = 0; k < kGroups; ++k) {
                double a1 = 0.0;
                for (size_t j = 0; j < kCell; ++j) a1 += std::abs(h[p][k * kCell + j]);
                tap_group_l1[p][k] = a1;
            }
        }
        const double target_lin = strict_minus06_brir
            ? std::pow(10.0, -0.6 / 20.0)
            : std::pow(10.0, -0.5 / 20.0);
        const double quant_margin = strict_minus06_brir ? 2.5e-5 : 4.0e-6;
        cap = target_lin - slack - quant_margin;
    }

    static constexpr bool is_full96(int p) noexcept { return p < 7 || p >= 10; }

    // max(|y|) of one 8x/4x phase for the two frames starting at x: lanes L(i) R(i) L(i+1) R(i+1)
    inline simd::V4 phase_abs(const double* x, int p) const noexcept {
        simd::V4 a[4] = {simd::V4::zero(), simd::V4::zero(), simd::V4::zero(), simd::V4::zero()};
        const int b = is_full96(p) ? 0 : 42;
        const int e = is_full96(p) ? 96 : 54;
        for (int j = b; j < e; j += 4) {
            for (int t = 0; t < 4; ++t) {
                a[t] = simd::fma(simd::V4::set1(h[p][j + t]), simd::V4::load(x + 2 * (j + t)), a[t]);
            }
        }
        return simd::abs(simd::add(simd::add(a[0], a[1]), simd::add(a[2], a[3])));
    }

    // Peak estimates for frames [i0, i1) of one cell. Only values above `cap` influence the gain, so a
    // phase whose bound stays at or below `cap` can be left out without changing the output.
    void detect_cell(const double* x, size_t i0, size_t i1) noexcept {
        const double* m = cell_max.data() + i0 / kCell;
        double span[kGroups];
        for (size_t k = 0; k < kGroups; ++k) span[k] = std::max(m[k], m[k + 1]);
        int todo[MAX_PHASES];
        int n_todo = 0;
        for (int p = 0; p < n_phases; ++p) {
            double bound = 0.0;
            for (size_t k = 0; k < kGroups; ++k) bound += tap_group_l1[p][k] * span[k];
            if (!(bound * (1.0 + 1e-12) <= cap)) todo[n_todo++] = p;
        }
        for (size_t i = i0; i < i1; i += 2) {
            simd::V4 pk = simd::mul(simd::abs(simd::V4::load(x + 2 * i + 94)), simd::V4::set1(p0_scale));
            for (int k = 0; k < n_todo; ++k) pk = simd::max(pk, phase_abs(x + 2 * i, todo[k]));
            double v[4];
            pk.store(v);
            peaks[i] = std::max(v[0], v[1]);
            peaks[i + 1] = std::max(v[2], v[3]); // buffers carry one spare frame for odd counts
        }
    }

    void process(double* io, size_t count, int nth, size_t tel_start, size_t tel_end,
                 const double* pre_gain) {
        if (!enabled || count == 0) return;
        // Both the detector and the delayed output read from this history.
        const size_t history = static_cast<size_t>(W);
        const size_t frames = count + static_cast<size_t>(N - 1);
        const size_t samples = 2 * (history + count);
        const size_t cells = (count + kCell - 1) / kCell;
        const size_t need_cells = cells + kGroups + 1;
        if (peaks.size() < count + 1 || data.size() < samples + 2 || cell_max.size() < need_cells) {
            data.resize(samples + 2, 0.0);
            peaks.resize(count + 1, 0.0);
            cell_max.resize(need_cells, 0.0);
        }
        std::copy_n(io, 2 * count, data.data() + 2 * history);
        data[samples] = data[samples + 1] = 0.0;
        const double* x = data.data() + 2 * (history - (N - 1));
        #pragma omp parallel num_threads(nth) if (nth > 1 && count >= 2048)
        {
            #pragma omp for schedule(static)
            for (size_t c = 0; c < need_cells; ++c) {
                double mx = 0.0;
                const size_t hi = std::min(2 * frames, 2 * kCell * (c + 1));
                for (size_t k = 2 * kCell * c; k < hi; ++k) mx = std::max(mx, std::abs(x[k]));
                cell_max[c] = mx;
            }
            #pragma omp for schedule(static)
            for (size_t c = 0; c < cells; ++c) detect_cell(x, c * kCell, std::min(count, (c + 1) * kCell));
        }
        const int64_t sz = static_cast<int64_t>(dq.size());
        if (head == tail && g == 1.0 &&
            std::none_of(peaks.data(), peaks.data() + count, [&](double v) { return v > cap; })) {
            std::copy_n(data.data(), 2 * count, io);
            for (size_t i = tel_start; i < tel_end; ++i) {
                if (pre_gain[i] < 1.0) {
                    ++combined_active_frames;
                    combined_min_gain = std::min(combined_min_gain, pre_gain[i]);
                }
            }
            n += static_cast<int64_t>(count);
            std::memmove(data.data(), data.data() + 2 * count, 2 * history * sizeof(double));
            return;
        }
        int64_t hs = head % sz, ts = tail % sz; // ring slots of head/tail, advanced without divisions
        for (size_t i = 0; i < count; ++i, ++n) {
            while (head < tail && dq[static_cast<size_t>(hs)].pos < n - Q) {
                ++head;
                if (++hs == sz) hs = 0;
            }
            // Unity entries never lower the target. Keep only peaks above the rail.
            if (peaks[i] > cap) {
                const double a = cap / peaks[i];
                while (head < tail) {
                    const int64_t ls = (ts == 0) ? sz - 1 : ts - 1;
                    const auto& last = dq[static_cast<size_t>(ls)];
                    if (a + static_cast<double>(n - last.pos) * invQ > last.v) break;
                    --tail;
                    ts = ls;
                }
                dq[static_cast<size_t>(ts)] = {n, a};
                ++tail;
                if (++ts == sz) ts = 0;
            }
            double target = 1.0;
            if (head < tail) {
                const auto& d = dq[static_cast<size_t>(hs)];
                target = std::min(1.0, d.v + static_cast<double>(d.pos - (n - Q)) * invQ);
            }
            g = std::min(target, 1.0 - (1.0 - g) * release);
            const bool proof_act = (g < 1.0 - 1e-12);
            if (i >= tel_start && i < tel_end) {
                if (proof_act) {
                    ++active_frames;
                    if (g < min_gain) min_gain = g;
                }
                if (proof_act || pre_gain[i] < 1.0) {
                    ++combined_active_frames;
                    combined_min_gain = std::min(combined_min_gain, pre_gain[i] * g);
                }
            }
            io[2 * i] = g * data[2 * i];
            io[2 * i + 1] = g * data[2 * i + 1];
        }
        std::memmove(data.data(), data.data() + 2 * count, 2 * history * sizeof(double));
    }

    double combined_peak_reduction_db() const noexcept {
        return combined_min_gain < 1.0 ? -20.0 * std::log10(std::max(combined_min_gain, 1e-15)) : 0.0;
    }

    double peak_reduction_db() const noexcept {
        return (min_gain < 1.0 - 1e-12) ? (-20.0 * std::log10(std::max(min_gain, 1e-15))) : 0.0;
    }
};

} // namespace loudness
