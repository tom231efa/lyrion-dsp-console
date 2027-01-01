#pragma once

#include "brand_base.hpp"

namespace brand_dsp {

// ============================================================
// Linkwitz Transform (Siegfried Linkwitz Exact Sealed-Box Biquad)
// ============================================================
struct LinkwitzTransform {
    bool enabled = false;
    BQ ch[2]{};
    double sine_peak_db = 0.0;
    double l1_reserve_db = 0.0;

    static double peak_lt_linear(double r, double q0, double qp) noexcept {
        using F = long double;
        const F t = static_cast<F>(r) * static_cast<F>(r);
        const F A = t * (1.0L / (static_cast<F>(q0) * static_cast<F>(q0)) - 2.0L);
        const F B = t * t;
        const F C = 1.0L / (static_cast<F>(qp) * static_cast<F>(qp)) - 2.0L;
        const F a = C - A;
        const F b = 2.0L * (1.0L - B);
        const F c = A - B * C;
        F best = std::max<F>(1.0L, t);
        auto check = [&](F x) noexcept {
            if (x > 0.0L && std::isfinite(x)) {
                const F y = std::sqrt(x);
                const F num = std::hypot(x - t, static_cast<F>(r) * y / static_cast<F>(q0));
                const F den = std::hypot(x - 1.0L, y / static_cast<F>(qp));
                if (den > 0.0L) best = std::max(best, num / den);
            }
        };
        if (a == 0.0L) {
            if (b != 0.0L) check(-c / b);
        } else {
            const F disc = std::fma(-4.0L * a, c, b * b);
            if (disc >= 0.0L) {
                const F w = -0.5L * (b + std::copysign(std::sqrt(disc), b));
                check(w / a);
                if (w != 0.0L) check(c / w);
            }
        }
        return static_cast<double>(best);
    }

    void configure(double fs, double f0, double q0, double fp, double qp) {
        auto valid = [&](double f, double q) noexcept {
            return std::isfinite(f) && std::isfinite(q) &&
                   f >= 10.0 && f <= 500.0 && f < 0.45 * fs &&
                   q >= 0.2 && q <= 5.0;
        };
        if (!(std::isfinite(fs) && fs >= 8000.0 && fs <= 768000.0 && valid(f0, q0) && valid(fp, qp))) {
            throw std::invalid_argument("Invalid Linkwitz Transform parameters (f0,fp in [10,500] & <0.45*fs; Q0,Qp in [0.2,5.0])");
        }
        constexpr long double pi_ld = std::numbers::pi_v<long double>;
        const long double t0 = std::tan(pi_ld * static_cast<long double>(f0) / static_cast<long double>(fs));
        const long double tp = std::tan(pi_ld * static_cast<long double>(fp) / static_cast<long double>(fs));
        BQ bq = ratio2(t0, static_cast<long double>(q0), tp, static_cast<long double>(qp));
        ch[0] = bq;
        ch[1] = bq;
        const double pk = peak_lt_linear(static_cast<double>(t0 / tp), q0, qp);
        sine_peak_db = 20.0 * std::log10(std::max(1.0, pk));
        const double l1 = biquad_impulse_l1(bq);
        if (!std::isfinite(l1)) {
            throw std::invalid_argument("Linkwitz Transform poles too close to unit circle for bounded L1");
        }
        l1_reserve_db = 20.0 * std::log10(std::max(1.0, l1));
        enabled = true;
    }

    inline void process(double& l, double& r) noexcept {
        if (!enabled) return;
        l = ch[0].tick(l);
        r = ch[1].tick(r);
    }
};

// ============================================================
// RME ADI-2 Dynamic Loudness (70 Hz / 3500 Hz / Q=0.7, 17-Bank Convex Smoother)
// Verified against RME ADI-2 DAC FS Manual v3.4 p.61 (<0.06 dB RMS) & LMS 9.2 volume maps
// The second style gives back what the ear loses at a lower level after the contours of ISO 226:2023, within 0.3 dB from
// 25 Hz to 10 kHz, relative to 1 kHz and for sample rates from 44.1 kHz on.
// ============================================================
inline double lms_volume_db(int v, bool squeezeplay) noexcept {
    if (v <= 0) return -std::numeric_limits<double>::infinity();
    v = std::min(v, 100);
    if (!squeezeplay) {
        return 50.0 * static_cast<double>(v - 100) / 101.0;
    }
    return (v <= 25)
        ? (-74.0 + 37.0 * static_cast<double>(v) / 25.0)
        : (37.0 * static_cast<double>(v - 100) / 75.0);
}

struct RmeLoudness {
    static constexpr int SLOTS = 17; // w_j = j/16 for j = 0..16
    bool enabled = false;
    struct Shelf { double hz, q, db; };
    Shelf low{70.0, 0.7, 7.0}, high{3500.0, 0.7, 7.0}; // at full boost
    double ref_db = -30.0;
    double w = 0.0; // exclusively owned by audio thread once watcher starts
    double lambda = 0.001;
    double l1_reserve_db = 0.0;
    double peak_boost_db = 0.0;

    std::string volume_file;
    bool squeezeplay_curve = true;
    ino_t last_ino = 0;
    time_t last_mtime = 0;
    long last_mtime_nsec = 0;
    off_t last_size = -1;

    // Single race-free atomic target weight published by watcher thread and read by audio thread
    std::atomic<double> atomic_target_w{0.0};
    std::mutex watch_mtx;
    std::condition_variable watch_cv;
    bool watch_stop = false;
    std::thread watch_thr;

    struct Pair { BQ low; BQ high; };
    std::array<Pair, SLOTS> bank[2]{};
    std::vector<int> slot_of;                // per sample: lower of the two banks in use
    std::vector<double> blend, below[2], above[2];

    RmeLoudness() = default;
    RmeLoudness(const RmeLoudness&) = delete;
    RmeLoudness& operator=(const RmeLoudness&) = delete;
    ~RmeLoudness() { stop_watcher(); }

    void stop_watcher() noexcept {
        {
            std::lock_guard<std::mutex> lk(watch_mtx);
            watch_stop = true;
        }
        watch_cv.notify_all();
        if (watch_thr.joinable()) {
            watch_thr.join();
        }
    }

    static double calc_w(double ref, double vol_db) noexcept {
        if (!std::isfinite(vol_db)) return (vol_db < 0.0) ? 1.0 : 0.0;
        return std::clamp((ref + 20.0 - vol_db) / 20.0, 0.0, 1.0);
    }

    // Strict single-line parser: accepts ONLY "<0..100>[ <squeezeplay|squeezebox2>][\r][\n]"
    static bool parse_volume_line(const char* buf, size_t len, int& out_vol, bool& out_sp, bool default_sp) noexcept {
        if (len == 0 || len >= 63) return false;
        // Strip at most one trailing \n and optional preceding \r
        if (len > 0 && buf[len - 1] == '\n') --len;
        if (len > 0 && buf[len - 1] == '\r') --len;
        if (len == 0) return false;
        // Reject embedded NUL or multi-line content
        for (size_t i = 0; i < len; ++i) {
            if (buf[i] == '\0' || buf[i] == '\n' || buf[i] == '\r') return false;
        }
        // Leading unsigned integer 0..100 with no leading whitespace, sign, or decimal
        size_t pos = 0;
        if (buf[pos] < '0' || buf[pos] > '9') return false;
        int v = 0;
        while (pos < len && buf[pos] >= '0' && buf[pos] <= '9') {
            v = v * 10 + (buf[pos] - '0');
            if (v > 100) return false;
            ++pos;
        }
        bool sp = default_sp;
        if (pos < len) {
            if (buf[pos] != ' ' && buf[pos] != '\t') return false;
            while (pos < len && (buf[pos] == ' ' || buf[pos] == '\t')) ++pos;
            if (pos < len) {
                size_t tok_start = pos;
                while (pos < len && buf[pos] != ' ' && buf[pos] != '\t') ++pos;
                size_t tok_len = pos - tok_start;
                if (tok_len == 11 && std::memcmp(buf + tok_start, "squeezeplay", 11) == 0) {
                    sp = true;
                } else if (tok_len == 11 && std::memcmp(buf + tok_start, "squeezebox2", 11) == 0) {
                    sp = false;
                } else {
                    return false;
                }
                while (pos < len && (buf[pos] == ' ' || buf[pos] == '\t')) ++pos;
                if (pos != len) return false;
            }
        }
        out_vol = v;
        out_sp = sp;
        return true;
    }

    bool poll_volume_file_now(bool force) noexcept {
        if (volume_file.empty()) return false;
        struct stat st{};
        if (::stat(volume_file.c_str(), &st) != 0) return false;
        if (!force && st.st_ino == last_ino && st.st_size == last_size &&
            st.st_mtim.tv_sec == last_mtime && st.st_mtim.tv_nsec == last_mtime_nsec) {
            return false;
        }
        int fd = ::open(volume_file.c_str(), O_RDONLY);
        if (fd < 0) return false;
        char buf[64]{};
        ssize_t n = ::read(fd, buf, sizeof(buf) - 1);
        ::close(fd);
        if (n <= 0 || n >= static_cast<ssize_t>(sizeof(buf) - 1)) return false;

        int vol = 0;
        bool sp = squeezeplay_curve;
        if (!parse_volume_line(buf, static_cast<size_t>(n), vol, sp, squeezeplay_curve)) {
            return false;
        }

        last_ino = st.st_ino;
        last_size = st.st_size;
        last_mtime = st.st_mtim.tv_sec;
        last_mtime_nsec = st.st_mtim.tv_nsec;
        const double nw = calc_w(ref_db, lms_volume_db(vol, sp));
        atomic_target_w.store(nw, std::memory_order_relaxed);
        return true;
    }

    void configure(double fs, bool iso226, double bass_db, double treble_db, double low_ref_db,
                   double manual_vol_db, const std::string& vol_file, bool sp_curve) {
        stop_watcher();
        if (!(std::isfinite(bass_db) && bass_db >= 0.0 && bass_db <= 10.0 &&
              std::isfinite(treble_db) && treble_db >= 0.0 && treble_db <= 10.0 &&
              std::isfinite(low_ref_db) && low_ref_db >= -90.0 && low_ref_db <= -20.0 &&
              std::isfinite(manual_vol_db) && manual_vol_db >= -120.0 && manual_vol_db <= 0.0)) {
            throw std::invalid_argument("Invalid RME Dynamic Loudness parameters");
        }
        low = iso226 ? Shelf{130.0, 0.35, 11.5} : Shelf{70.0, 0.7, bass_db};
        high = iso226 ? Shelf{10000.0, 0.85, fs > 20000.0 ? 4.0 : 0.0} : Shelf{3500.0, 0.7, treble_db};
        ref_db = low_ref_db;
        volume_file = vol_file;
        squeezeplay_curve = sp_curve;
        last_ino = 0; last_mtime = 0; last_mtime_nsec = 0; last_size = -1;
        lambda = -std::expm1(std::log(0.001) / (0.1 * std::max(8000.0, fs)));

        const double init_w = calc_w(ref_db, manual_vol_db);
        atomic_target_w.store(init_w, std::memory_order_relaxed);
        poll_volume_file_now(true);
        const double cur_w = atomic_target_w.load(std::memory_order_relaxed);
        w = cur_w;

        // If manual (no live volume file) and fixed weight w == 0, bypass completely with 0 dB reserve!
        if ((low.db <= 1e-9 && high.db <= 1e-9) ||
            (volume_file.empty() && cur_w <= 1e-12)) {
            enabled = false;
            l1_reserve_db = 0.0;
            peak_boost_db = 0.0;
            return;
        }

        double worst_l1 = 1.0;
        const double w_peak = volume_file.empty() ? std::clamp(cur_w, 0.0, 1.0) : 1.0;
        const double pos = w_peak * 16.0;
        for (int j = 0; j < SLOTS; ++j) {
            const double wj = static_cast<double>(j) / 16.0;
            const BQ lo = shelf_bq(fs, low.hz, wj * low.db, false, low.q);
            const BQ hi = shelf_bq(fs, high.hz, wj * high.db, true, high.q);
            bank[0][static_cast<size_t>(j)] = {lo, hi};
            bank[1][static_cast<size_t>(j)] = {lo, hi};
            if (static_cast<double>(j) < pos + 1.0) worst_l1 = std::max(worst_l1, cascade_2bq_impulse_l1(lo, hi)); // those in use
        }
        if (!std::isfinite(worst_l1)) {
            throw std::invalid_argument("RME Dynamic Loudness poles too close to unit circle for bounded L1");
        }
        l1_reserve_db = 20.0 * std::log10(std::max(1.0, worst_l1));
        const BQ lo_pk = shelf_bq(fs, low.hz, w_peak * low.db, false, low.q);
        const BQ hi_pk = shelf_bq(fs, high.hz, w_peak * high.db, true, high.q);
        peak_boost_db = cascade_biquads_peak_db({BQLd::from_bq(lo_pk), BQLd::from_bq(hi_pk)}, fs);
        if (iso226) { // the peak is at 0 Hz, where the blend of two banks reaches a little more than a filter for that very volume
            const double below = std::floor(pos), step = low.db / 16.0, share = pos - below;
            peak_boost_db = std::max(peak_boost_db, below * step + 20.0 * std::log10(1.0 - share + share * std::pow(10.0, step / 20.0)));
        }
        enabled = true;

        if (!volume_file.empty()) {
            watch_stop = false;
            watch_thr = std::thread([this]() {
                std::unique_lock<std::mutex> lk(watch_mtx);
                while (!watch_stop) {
                    watch_cv.wait_for(lk, std::chrono::milliseconds(50), [this]() { return watch_stop; });
                    if (watch_stop) break;
                    lk.unlock();
                    (void)poll_volume_file_now(false);
                    lk.lock();
                }
            });
        }
    }

    // With a live volume every bank runs all the time, so sliding from one pair of banks to the next never clicks. A
    // fixed volume only ever uses one pair.
    void process_block(double* left, double* right, size_t n, int team) {
        if (!enabled || n == 0) return;
        if (blend.size() < n) {
            slot_of.resize(n);
            for (auto* v : {&blend, &below[0], &below[1], &above[0], &above[1]}) v->resize(n);
        }
        for (size_t i = 0; i < n; ++i) {
            const double tgt = atomic_target_w.load(std::memory_order_relaxed);
            w = std::fma(lambda, tgt - w, w);
            const double pos = std::clamp(w, 0.0, 1.0) * 16.0;
            slot_of[i] = std::min(SLOTS - 2, static_cast<int>(pos));
            blend[i] = pos - static_cast<double>(slot_of[i]);
        }
        const bool live = !volume_file.empty();
        const int first = live ? 0 : slot_of[0];
        const int count = live ? SLOTS : 2;
        double* io[2] = {left, right};
        #pragma omp parallel for schedule(static) num_threads(team) if (team > 1 && n >= 1024)
        for (int task = 0; task < 2 * count; ++task) {
            const size_t ch = static_cast<size_t>(task & 1);
            const int j = first + task / 2;
            Pair eq = bank[ch][static_cast<size_t>(j)];
            for (size_t i = 0; i < n; ++i) {
                const double y = eq.high.tick(eq.low.tick(io[ch][i]));
                if (slot_of[i] == j) below[ch][i] = y;
                else if (slot_of[i] + 1 == j) above[ch][i] = y;
            }
            bank[ch][static_cast<size_t>(j)] = eq;
        }
        for (size_t ch = 0; ch < 2; ++ch) {
            for (size_t i = 0; i < n; ++i) io[ch][i] = std::fma(blend[i], above[ch][i] - below[ch][i], below[ch][i]);
        }
    }
};

// ============================================================
// Extended Crossfeed Engine:
//   - Chord X-PHD (low/mid/high = red/green/blue of Hugo 2)
//   - Jan Meier Corda Natural Crossfeed (meier-gentle/meier/meier-strong, 646.47 Hz, exact 0 dB mono)
//   - Bauer BS2B (bs2b-default/bs2b-cmoy/bs2b-jmeier + flat-mono variants, valid up to 768 kHz)
// ============================================================
struct ExtendedCrossfeed {
    enum class Kind { Off, Chord, Meier, BS2B };
    Kind kind = Kind::Off;
    bool enabled = false;
    bool bs2b_flat_mono = false;
    double l1_reserve_db = 0.0;

    // Jan Meier state
    double m_b = 0.0, m_p = 0.0, m_prev = 0.0, m_y = 0.0;

    // Bauer BS2B and Chord X-PHD state
    double b_p = 0.0, b_q = 0.0, b_G = 0.0, b_D = 0.0, b_g = 1.0;
    double c_lp = 0.0, c_hp = 0.0;
    double b_lp[2] = {0.0, 0.0};
    double b_hp[2] = {0.0, 0.0};
    double b_old[2] = {0.0, 0.0};

    static bool is_valid_mode(const std::string& m) noexcept {
        return m == "off" || m == "low" || m == "mid" || m == "high" ||
               m == "meier-gentle" || m == "meier" || m == "meier-strong" ||
               m == "bs2b-default" || m == "bs2b-cmoy" || m == "bs2b-jmeier" ||
               m == "bs2b-default-flat" || m == "bs2b-cmoy-flat" || m == "bs2b-jmeier-flat";
    }

    void configure(const std::string& mode, double fs_out) {
        kind = Kind::Off;
        enabled = false;
        bs2b_flat_mono = false;
        l1_reserve_db = 0.0;
        m_prev = m_y = 0.0;
        b_lp[0] = b_lp[1] = b_hp[0] = b_hp[1] = b_old[0] = b_old[1] = 0.0;

        if (mode == "off") return;

        if (mode == "meier-gentle" || mode == "meier" || mode == "meier-strong") {
            const double strength = (mode == "meier-gentle") ? 0.50 : ((mode == "meier-strong") ? 1.25 : 1.00);
            constexpr double fc_meier = 646.4707553055711;
            const double eta = strength * (5.0 / 21.0);
            const double t = std::tan(PI * fc_meier / fs_out);
            m_b = eta * t / (1.0 + t);
            m_p = (1.0 - t) / (1.0 + t);
            const double g_inf = 1.0 + (2.0 * eta) / (1.0 + t);
            l1_reserve_db = 20.0 * std::log10(std::max(1.0, g_inf));
            kind = Kind::Meier;
            enabled = true;
            return;
        }

        // BS2B modes (Boris Mikhaylov exact equations, extended cleanly up to 768 kHz). X-PHD has the same three settings:
        // red (least) 650 Hz 9.5 dB, green 700 Hz 6 dB, blue 700 Hz 4.5 dB (R. Watts, 7 April 2017; the Hugo and Hugo TT
        // manuals give the same order). The bass lifts he names, 1, 1.5 and 1.8 to 1.9 dB, are those of these equations.
        double fc = 700.0, feed_db = 4.5;
        if (mode == "bs2b-default" || mode == "bs2b-default-flat" || mode == "high") { fc = 700.0; feed_db = 4.5; }
        else if (mode == "bs2b-cmoy" || mode == "bs2b-cmoy-flat" || mode == "mid") { fc = 700.0; feed_db = 6.0; }
        else if (mode == "bs2b-jmeier" || mode == "bs2b-jmeier-flat" || mode == "low") { fc = 650.0; feed_db = 9.5; }
        else return;

        bs2b_flat_mono = (mode.size() >= 5 && mode.substr(mode.size() - 5) == "-flat");
        const double u = -3.0 - 5.0 * feed_db / 6.0;
        b_G = std::pow(10.0, u / 20.0);
        b_D = -std::expm1(std::log(10.0) * (-3.0 + feed_db / 6.0) / 20.0);
        const double fh = fc * std::exp2((u - 20.0 * std::log10(b_D)) / 12.0);
        b_g = 1.0 / (1.0 - b_D + b_G);
        if (mode == "low" || mode == "mid" || mode == "high") {
            // The devices filter at 705.6 or 768 kHz. The bilinear transform keeps their delay between the ears at any rate.
            const double tl = std::tan(PI * fc / fs_out), th = std::tan(PI * fh / fs_out);
            b_p = (1.0 - tl) / (1.0 + tl);
            b_q = (1.0 - th) / (1.0 + th);
            c_lp = b_g * b_G * tl / (1.0 + tl);
            c_hp = b_g * b_D * th / (1.0 + th);
            kind = Kind::Chord;
            enabled = true;
            return;
        }
        b_p = std::exp(-2.0 * PI * fc / fs_out);
        b_q = std::exp(-2.0 * PI * fh / fs_out);
        const double g_peak = bs2b_flat_mono
            ? (1.0 + b_g * (b_D * b_q + b_G * b_p))
            : (1.0 + 2.0 * b_g * b_D * b_q);
        l1_reserve_db = 20.0 * std::log10(std::max(1.0, g_peak));
        kind = Kind::BS2B;
        enabled = true;
    }

    inline void process_stereo(double& L, double& R) noexcept {
        if (!enabled) return;
        double l = L, r = R;
        if (kind == Kind::Chord) {
            const double x[2] = {l, r};
            for (int i = 0; i < 2; ++i) {
                const double sum = x[i] + b_old[i];
                b_lp[i] = std::fma(b_p, b_lp[i], c_lp * sum);
                b_hp[i] = std::fma(b_q, b_hp[i], c_hp * sum);
                b_old[i] = x[i];
            }
            l = b_g * x[0] - b_hp[0] + b_lp[1];
            r = b_g * x[1] - b_hp[1] + b_lp[0];
        } else if (kind == Kind::Meier) {
            const double d = l - r;
            m_y = std::fma(m_p, m_y, m_b * (d + m_prev));
            m_prev = d;
            l -= m_y;
            r += m_y;
        } else if (kind == Kind::BS2B) {
            const double x[2] = {l, r};
            for (int i = 0; i < 2; ++i) {
                b_lp[i] = b_G * (1.0 - b_p) * x[i] + b_p * b_lp[i];
                b_hp[i] = (1.0 - b_D * (1.0 - b_q)) * x[i] + b_q * (b_hp[i] - b_old[i]);
                b_old[i] = x[i];
            }
            l = b_g * (b_hp[0] + b_lp[1]);
            r = b_g * (b_hp[1] + b_lp[0]);
            if (bs2b_flat_mono) {
                const double mid = 0.5 * (x[0] + x[1]);
                const double side = 0.5 * (l - r);
                l = mid + side;
                r = mid - side;
            }
        }
        L = l;
        R = r;
    }
};


} // namespace brand_dsp
