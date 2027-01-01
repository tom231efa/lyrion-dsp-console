#pragma once

#include "analog_math.hpp"
#include "simd_kernels.hpp"

namespace brand_dsp {

// ============================================================
// Stage 2 Linear-Phase Polyphase Kaiser FIR (F_ana 176.4/192k -> Fo 352.8..768k)
// 0..80 kHz passband < 1e-10 dB, 96 kHz..Nyquist stopband > 220 dB
// ============================================================
struct Stage2Upsampler {
    static constexpr int M_PHASE = 193;
    static constexpr int ROW = 200; // the coefficients of a phase start on a cache line: loads across two lines take twice as long
    int f_ana = 192000;
    int ratio = 1;
    int delay_out = 0; // Fo frames: 96 * ratio (0 when ratio == 1)
    int num_taps = 0;  // 2 * delay_out + 1 (0 when ratio == 1)
    alignas(64) std::array<double, 4 * ROW> coef{};
    std::array<std::vector<double>, 2> hist{}; // time-reversed: [0..n) = newest..oldest of block, then 192 history

    void configure(int f_in, int r2) {
        f_ana = f_in;
        ratio = r2;
        coef.fill(0.0);
        if (r2 <= 1) {
            delay_out = 0;
            num_taps = 0;
            hist[0].clear();
            hist[1].clear();
            return;
        }
        if (r2 != 2 && r2 != 4) {
            throw std::invalid_argument("Stage2Upsampler supports only ratio 1, 2, or 4");
        }
        delay_out = 96 * r2;
        num_taps = 2 * delay_out + 1;
        const int fo = f_in * r2;
        const double beta = 23.5;
        const double fc = 176000.0 / static_cast<double>(fo);
        const double inv_i0 = 1.0 / bessel_i0(beta);
        std::vector<double> h(static_cast<size_t>(num_taps), 0.0);
        double sum = 0.0;
        for (int j = 0; j <= delay_out; ++j) {
            const double x = static_cast<double>(j) / static_cast<double>(delay_out);
            const double w = bessel_i0(beta * std::sqrt(std::max(0.0, 1.0 - x * x))) * inv_i0;
            const double v = fc * sinc_norm(fc * static_cast<double>(j)) * w;
            h[static_cast<size_t>(delay_out + j)] = v;
            h[static_cast<size_t>(delay_out - j)] = v;
            sum += (j == 0 ? 1.0 : 2.0) * v;
        }
        const double scale = static_cast<double>(r2) / sum;
        for (int j = 0; j < num_taps; ++j) {
            const double hj = h[static_cast<size_t>(j)] * scale;
            const int p = j % r2;
            const int k = j / r2;
            coef[static_cast<size_t>(p * ROW + k)] = hj;
        }
        for (auto& h_ch : hist) h_ch.assign(static_cast<size_t>(M_PHASE - 1), 0.0);
    }

    // One input frame -> R output phases. x[j] is the input delayed by j frames.
    template<int R>
    inline void run_frame(const double* __restrict__ x, double* __restrict__ dst) const noexcept {
        const double* __restrict__ cf = coef.data();
        simd::V4 a[R], b[R];
        for (int ph = 0; ph < R; ++ph) a[ph] = b[ph] = simd::V4::zero();
        for (int j = 0; j < 192; j += 8) {
            const simd::V4 x0 = simd::V4::load(x + j), x1 = simd::V4::load(x + j + 4);
            for (int ph = 0; ph < R; ++ph) {
                const double* c = cf + ph * ROW + j;
                a[ph] = simd::fma(x0, simd::V4::load(c), a[ph]);
                b[ph] = simd::fma(x1, simd::V4::load(c + 4), b[ph]);
            }
        }
        for (int ph = 0; ph < R; ++ph) {
            double acc[8];
            a[ph].store(acc);
            b[ph].store(acc + 4);
            double s = x[192] * cf[ph * ROW + 192];
            for (double v : acc) s += v;
            dst[2 * ph] = s;
        }
    }

    // A FIR has no recursive state, so both channels and time slices run in parallel.
    void process(const double* in_interleaved, double* out_interleaved, size_t n_in_frames, int omp_team = 1) {
        if (ratio <= 1) {
            if (out_interleaved != in_interleaved) {
                std::memcpy(out_interleaved, in_interleaved, n_in_frames * 2 * sizeof(double));
            }
            return;
        }
        constexpr size_t H = static_cast<size_t>(M_PHASE - 1);
        constexpr size_t kSlice = 1024;
        const size_t n = n_in_frames;
        const size_t slices = (n + kSlice - 1) / kSlice;
        for (auto& h_ch : hist) if (h_ch.size() < n + H) h_ch.resize(n + H, 0.0);
        #pragma omp parallel num_threads(omp_team) if (omp_team > 1 && n >= 1024)
        {
            #pragma omp for schedule(static)
            for (int ch = 0; ch < 2; ++ch) {
                double* h = hist[static_cast<size_t>(ch)].data();
                std::memmove(h + n, h, H * sizeof(double)); // newest H of the previous call become history
                for (size_t i = 0; i < n; ++i) h[n - 1 - i] = in_interleaved[2 * i + static_cast<size_t>(ch)];
            }
            #pragma omp for schedule(static)
            for (size_t t = 0; t < 2 * slices; ++t) {
                const size_t ch = t / slices, i0 = (t % slices) * kSlice, i1 = std::min(n, i0 + kSlice);
                const double* h = hist[ch].data();
                for (size_t i = i0; i < i1; ++i) {
                    double* dst = out_interleaved + i * static_cast<size_t>(ratio) * 2 + ch;
                    if (ratio == 4) run_frame<4>(h + n - 1 - i, dst);
                    else            run_frame<2>(h + n - 1 - i, dst);
                }
            }
        }
    }
};

// ============================================================
// Look-ahead stereo-linked peak limiter with a 4x inter-sample detector. Bit-transparent until a peak passes `ceil_lin`.
// The gain goes down over the whole look-ahead, stays there until the next half-wave of the bass (down to 30 Hz) has had time
// to come, and then recovers, all along a curve without corners. A sudden bend in the gain splashes over the whole spectrum
// and is heard as a tick where the music has no treble of its own; a gain that follows the waveform distorts the bass.
// ============================================================
struct StereoPeakLimiter {
    static constexpr double kLookSec = 0.005, kHoldSec = 0.012, kReleaseSec = 0.05;
    static constexpr double kUnit = 0x1p-36; // gain reductions are counted in these: the running sums stay exact

    // Mean of the last values. Three of them in a row have a bell-shaped response.
    struct Mean {
        std::vector<int64_t> past{};
        int64_t sum = 0;
        size_t at = 0;
        double inv = 1.0;
        void configure(size_t n) { past.assign(n, 0); sum = 0; at = 0; inv = 1.0 / static_cast<double>(n); }
        int64_t next(int64_t v) noexcept {
            sum += v - past[at];
            past[at] = v;
            if (++at == past.size()) at = 0;
            return static_cast<int64_t>(static_cast<double>(sum) * inv);
        }
    };

    bool enabled = false;
    bool true_peak_4x = false;
    int W = 0;        // total delay in Fo frames (det_delay + Wq)
    int Wq = 0;       // look-ahead
    int det_delay = 0; // 6 when true_peak_4x, 0 otherwise
    double ceil_lin = 1.0;

    // 4-phase Kaiser-8 12-tap inter-sample peak detector
    std::array<std::array<double, 12>, 3> det_h{};
    double det_l1 = 1.0;                // max over phases of sum|det_h|

    static constexpr size_t kDetHist = 11;
    size_t hist = 0;                    // input frames kept from the blocks before
    std::vector<double> lin{};          // those, then the current block
    std::vector<double> pk_buf{};

    struct Peak { int64_t at; int64_t cut; };
    std::vector<Peak> deq{};            // the reductions within `window` that no later one exceeds
    size_t deq_mask = 0, deq_head = 0, deq_tail = 0;
    int64_t window = 0;                 // look-ahead and hold
    int64_t now = 0;
    int64_t envelope = 0;               // their maximum, with the release
    double release_coeff = 0.9999;
    std::array<Mean, 3> smooth{};
    int64_t flushed = 0;                // frames since the envelope has come back to zero
    double min_gain = 1.0;
    uint64_t active_frames = 0;
    uint64_t nonfinite_recoveries = 0;

    void configure(bool on, double fs_out, double rail, bool use_tp_4x = false) {
        enabled = on;
        true_peak_4x = on && use_tp_4x;
        det_delay = true_peak_4x ? 6 : 0;
        W = on ? std::max(det_delay + 1, static_cast<int>(std::ceil(fs_out * kLookSec))) : 0;
        Wq = W - det_delay;
        window = Wq + static_cast<int64_t>(fs_out * kHoldSec);
        ceil_lin = rail * (1.0 - 1e-9);
        release_coeff = std::exp(-1.0 / (kReleaseSec * fs_out));
        now = envelope = 0;
        min_gain = 1.0;
        active_frames = 0;
        nonfinite_recoveries = 0;
        det_l1 = 1.0;
        hist = static_cast<size_t>(Wq) + kDetHist;
        lin.assign(2 * hist, 0.0);
        pk_buf.clear();
        deq.clear();
        deq_head = deq_tail = 0;
        if (!on) return;
        if (true_peak_4x) {
            const double inv_i0 = 1.0 / bessel_i0(8.0);
            for (int p = 1; p <= 3; ++p) {
                double s = 0.0;
                for (int j = 0; j < 12; ++j) {
                    const double xi = static_cast<double>(j) - 5.0 - 0.25 * static_cast<double>(p);
                    const double u = xi / 6.0;
                    const double w = (std::abs(u) < 1.0) ? (bessel_i0(8.0 * std::sqrt(1.0 - u * u)) * inv_i0) : 0.0;
                    const double v = sinc_norm(xi) * w;
                    det_h[static_cast<size_t>(p - 1)][static_cast<size_t>(j)] = v;
                    s += v;
                }
                const double inv_s = 1.0 / s;
                double a1 = 0.0;
                for (double& c : det_h[static_cast<size_t>(p - 1)]) { c *= inv_s; a1 += std::abs(c); }
                det_l1 = std::max(det_l1, a1);
            }
        }
        deq.assign(std::bit_ceil(static_cast<size_t>(window + 3)), {});
        deq_mask = deq.size() - 1;
        // Together they reach over the look-ahead, so the whole reduction is there when the peak is.
        const size_t third = static_cast<size_t>(Wq + 3) / 3;
        for (size_t k = 0; k < 3; ++k) smooth[k].configure(k < 2 ? third : static_cast<size_t>(Wq + 3) - 2 * third);
        flushed = Wq + 3;
    }

    bool idle() const noexcept { return flushed > Wq + 2; }

    // Takes the peak of a frame and returns the gain for the one `Wq` frames before it.
    double advance(double pk) noexcept {
        ++now;
        if (pk > ceil_lin) {
            const int64_t cut = static_cast<int64_t>((1.0 - ceil_lin / pk) / kUnit) + 4; // rounded down here and in each mean
            while (deq_tail != deq_head && deq[(deq_tail - 1) & deq_mask].cut <= cut) deq_tail = (deq_tail - 1) & deq_mask;
            deq[deq_tail] = {now, cut};
            deq_tail = (deq_tail + 1) & deq_mask;
        }
        if (deq_head != deq_tail && deq[deq_head].at < now - window) deq_head = (deq_head + 1) & deq_mask;
        envelope = static_cast<int64_t>(static_cast<double>(envelope) * release_coeff);
        if (deq_head != deq_tail) envelope = std::max(envelope, deq[deq_head].cut);
        flushed = envelope > 0 ? 0 : flushed + 1;
        return 1.0 - kUnit * static_cast<double>(smooth[2].next(smooth[1].next(smooth[0].next(envelope))));
    }

    // Limits a whole block; with true_peak_4x the detector also sees the peaks between samples. Frames [cnt_a, cnt_b)
    // enter the telemetry counters; gain[i] (optional) goes to the meter after the proof stage.
    void process_block(double* io, size_t n, size_t cnt_a, size_t cnt_b, double* gain, int team) {
        if (!enabled || n == 0) return;
        if (pk_buf.size() < n) {
            pk_buf.resize(n, 0.0);
            lin.resize(2 * (n + hist), 0.0);
        }
        double* input = lin.data() + 2 * hist;
        uint64_t bad = 0;
        #pragma omp simd reduction(+:bad)
        for (size_t i = 0; i < n; ++i) {
            const double l = io[2 * i], r = io[2 * i + 1];
            const bool good_l = std::isfinite(l), good_r = std::isfinite(r);
            input[2 * i] = good_l ? l : 0.0;
            input[2 * i + 1] = good_r ? r : 0.0;
            bad += !(good_l && good_r);
        }
        nonfinite_recoveries += bad;
        const double* x = lin.data() + 2 * (hist - kDetHist);
        const size_t det_off = true_peak_4x ? 5 : kDetHist; // centre of the 12-tap window, or the sample itself
        constexpr size_t kChunk = 32;
        #pragma omp parallel for schedule(static) num_threads(team) if (team > 1 && n >= 16384)
        for (size_t i0 = 0; i0 < n; i0 += kChunk) {
            const size_t i1 = std::min(n, i0 + kChunk);
            if (!true_peak_4x) {
                for (size_t i = i0; i < i1; ++i) {
                    pk_buf[i] = std::max(std::abs(x[2 * (i + det_off)]), std::abs(x[2 * (i + det_off) + 1]));
                }
                continue;
            }
            double mx = 0.0;
            for (size_t k = 2 * i0; k < 2 * (i1 + kDetHist); ++k) mx = std::max(mx, std::abs(x[k]));
            if (mx * det_l1 * (1.0 + 1e-12) <= ceil_lin) { // no phase can exceed the ceiling in this chunk
                std::fill(pk_buf.begin() + static_cast<std::ptrdiff_t>(i0), pk_buf.begin() + static_cast<std::ptrdiff_t>(i1), mx);
                continue;
            }
            size_t i = i0;
            for (; i + 2 <= i1; i += 2) {
                const double* w = x + 2 * i; // lanes: L(i) R(i) L(i+1) R(i+1)
                simd::V4 y0 = simd::V4::zero(), y1 = y0, y2 = y0;
                for (size_t j = 0; j < 12; ++j) {
                    const simd::V4 v = simd::V4::load(w + 2 * j);
                    y0 = simd::fma(simd::V4::set1(det_h[0][j]), v, y0);
                    y1 = simd::fma(simd::V4::set1(det_h[1][j]), v, y1);
                    y2 = simd::fma(simd::V4::set1(det_h[2][j]), v, y2);
                }
                double m[4];
                simd::max(simd::max(simd::abs(y0), simd::abs(y1)),
                          simd::max(simd::abs(y2), simd::abs(simd::V4::load(w + 2 * det_off)))).store(m);
                pk_buf[i] = std::max(m[0], m[1]);
                pk_buf[i + 1] = std::max(m[2], m[3]);
            }
            for (; i < i1; ++i) {
                double pk = std::max(std::abs(x[2 * (i + det_off)]), std::abs(x[2 * (i + det_off) + 1]));
                for (const auto& hp : det_h) {
                    double yl = 0.0, yr = 0.0;
                    for (size_t j = 0; j < 12; ++j) {
                        yl = std::fma(hp[j], x[2 * (i + j)], yl);
                        yr = std::fma(hp[j], x[2 * (i + j) + 1], yr);
                    }
                    pk = std::max({pk, std::abs(yl), std::abs(yr)});
                }
                pk_buf[i] = pk;
            }
        }
        const double* late = x - 2 * static_cast<size_t>(Wq) + 2 * det_off;
        for (size_t i0 = 0; i0 < n; i0 += kChunk) {
            const size_t i1 = std::min(n, i0 + kChunk);
            if (idle() && *std::max_element(pk_buf.data() + i0, pk_buf.data() + i1) <= ceil_lin) {
                std::memcpy(io + 2 * i0, late + 2 * i0, 2 * (i1 - i0) * sizeof(double));
                if (gain) std::fill(gain + i0, gain + i1, 1.0);
                continue;
            }
            for (size_t i = i0; i < i1; ++i) {
                const double g = advance(pk_buf[i]);
                io[2 * i] = g * late[2 * i];
                io[2 * i + 1] = g * late[2 * i + 1];
                if (gain) gain[i] = g;
                if (g < 1.0 && i >= cnt_a && i < cnt_b) {
                    ++active_frames;
                    min_gain = std::min(min_gain, g);
                }
            }
        }
        std::memmove(lin.data(), lin.data() + 2 * n, 2 * hist * sizeof(double));
    }

    inline double peak_reduction_db() const noexcept {
        return (min_gain < 1.0 - 1e-12) ? (-20.0 * std::log10(std::max(min_gain, 1e-15))) : 0.0;
    }
};

} // namespace brand_dsp
