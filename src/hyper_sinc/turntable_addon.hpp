#pragma once

#include "turntable_defects.hpp"

namespace brand_dsp {
namespace tt_ext {

// v6.4 Drift-free O(1) rectangular moving average for symmetric linear-phase groove wall bleed FIR
struct RunningAvg {
    std::vector<double> line{};
    size_t pos = 0;
    double sum = 0.0;
    double fresh = 0.0;
    double inv = 1.0;

    void configure(int n) {
        const size_t sz = static_cast<size_t>(std::max(1, n));
        line.assign(sz, 0.0);
        pos = 0;
        sum = 0.0;
        fresh = 0.0;
        inv = 1.0 / static_cast<double>(sz);
    }

    void reset_state() noexcept {
        std::fill(line.begin(), line.end(), 0.0);
        pos = 0;
        sum = 0.0;
        fresh = 0.0;
    }

    inline double tick(double x) noexcept {
        sum += x - line[pos];
        line[pos] = x;
        fresh += x;
        if (++pos == line.size()) {
            pos = 0;
            sum = fresh;
            fresh = 0.0;
        }
        return sum * inv;
    }
};

// v6.4 Exact 33-1/3 RPM (+-1.8000 s) adjacent groove wall Pre-Echo & Post-Echo (double ring, symmetric FIR)
struct alignas(64) GrooveEcho {
    bool enabled = false;
    int T = 0;
    int A = 0;
    int B = 0;
    int K = 0;
    int D = 0;
    size_t pos = 0;
    size_t at = 0;
    double g_pre = 0.0;
    double g_post = 0.0;
    std::vector<double> ring{};
    std::vector<double> align{};
    RunningAvg a1{}, a2{}, b1{}, b2{};
    uint64_t recoveries = 0;

    void configure(int fs, double defects_in) {
        enabled = false;
        T = A = B = K = D = 0;
        pos = at = 0;
        g_pre = g_post = 0.0;
        ring.clear();
        align.clear();
        recoveries = 0;
        if (defects_in <= 1e-9 || fs < 8000) return;

        T = static_cast<int>((9ULL * static_cast<uint64_t>(fs) + 2ULL) / 5ULL);
        A = std::max(2, static_cast<int>(std::lround(0.31892 * static_cast<double>(fs) / 4500.0)));
        B = std::max(2, static_cast<int>(std::lround(0.572 * static_cast<double>(fs) / 250.0)));
        K = A + B - 2;
        D = T + K;
        if (D >= 2 * T || T <= 0) {
            throw std::invalid_argument("GrooveEcho delay geometry out of range for sample rate");
        }
        auto mu = [&](int n) -> double {
            const double u = PI_D * 1000.0 / static_cast<double>(fs);
            const double sn = std::sin(u);
            if (std::abs(sn) < 1e-15) return 1.0;
            const double v = std::sin(static_cast<double>(n) * u) / (static_cast<double>(n) * sn);
            return v * v;
        };
        const double h1k = mu(A) * (1.0 - mu(B));
        if (!(std::isfinite(h1k) && h1k > 1e-9)) {
            throw std::invalid_argument("GrooveEcho 1 kHz normalization degenerate");
        }
        g_pre = (defects_in * 1e-3 / 0.55) / h1k;
        g_post = g_pre * db2lin(-3.5);
        ring.assign(static_cast<size_t>(2 * T), 0.0);
        align.assign(static_cast<size_t>(std::max(1, B - 1)), 0.0);
        a1.configure(A); a2.configure(A);
        b1.configure(B); b2.configure(B);
        enabled = true;
    }

    size_t buffer_bytes() const noexcept {
        if (!enabled) return 0;
        return (ring.size() + align.size() + a1.line.size() + a2.line.size() + b1.line.size() + b2.line.size()) * sizeof(double);
    }

    void reset_state() noexcept {
        std::fill(ring.begin(), ring.end(), 0.0);
        std::fill(align.begin(), align.end(), 0.0);
        a1.reset_state(); a2.reset_state(); b1.reset_state(); b2.reset_state();
        pos = at = 0;
    }

    inline double tick(double x) noexcept {
        if (!enabled) return x;
        if (!std::isfinite(x)) {
            ++recoveries;
            x = 0.0;
        }
        const size_t sz = ring.size();
        const double dry = ring[(pos + sz - static_cast<size_t>(D)) % sz];
        const double prev = ring[pos];
        ring[pos] = x;
        if (++pos == sz) pos = 0;
        const double u = a2.tick(a1.tick(g_pre * x + g_post * prev));
        const double mid = align[at];
        align[at] = u;
        if (++at == align.size()) at = 0;
        const double bleed = mid - b2.tick(b1.tick(u));
        const double out = dry + bleed;
        if (!std::isfinite(out)) {
            reset_state();
            ++recoveries;
            return std::isfinite(dry) ? dry : 0.0;
        }
        return out;
    }
};

// How far a warped record lifts the tonearm, -1 to 1. Every record is bent in its own way.
struct Warp {
    Osc o1{5.0 / 9.0, 48000.0, 0.0};
    Osc o2{10.0 / 9.0, 48000.0, 0.0};
    Osc o3{15.0 / 9.0, 48000.0, 0.0};
    Osc bump{9.0, 48000.0, 0.0};
    SectionD arm{};
    uint64_t idx = 0;

    Warp() = default;
    Warp(double fd, double arm_hz, double q_arm, U root) : Warp(fd, arm_hz, q_arm, Rng(root, 13)) {}
    Warp(double fd, double arm_hz, double q_arm, Rng r)
        : o1(5.0 / 9.0, fd, 2.0 * PI_D * r.u()), o2(10.0 / 9.0, fd, 2.0 * PI_D * r.u()), o3(15.0 / 9.0, fd, 2.0 * PI_D * r.u()),
          bump(std::max(5.0 / 9.0, std::round(1.8 * arm_hz) / 1.8), fd, 2.0 * PI_D * r.u()),
          arm(FilterBuilder{fd}.lp2(arm_hz, q_arm)) {}

    inline double tick() noexcept {
        if ((idx++ & 65535ULL) == 0ULL) {
            o1.norm(); o2.norm(); o3.norm(); bump.norm();
        }
        const double w = 0.66 * o1.tick() + 0.21 * o2.tick() + 0.09 * o3.tick() + 0.04 * bump.tick();
        return std::clamp(arm.tick(w), -1.0, 1.0);
    }
};

// v6.4 Warp-Modulated Tracking Force (VTF) & 8-12 Hz Tonearm Resonance Breathing (Section 5.3)
struct alignas(64) WarpVtf {
    bool enabled = false;
    bool joined = false; // the record already turns under the end of the previous track
    Warp warp{};
    double arm_hz = 0.0, arm_q = 1.0;
    double depth_db = 0.0;
    double strength = 0.0;
    double beta_env = 0.0;
    double norm_g = 1.0;
    double inv_norm_g = 1.0;
    double env = 0.0;
    double peak_abs_db = 0.0;
    double side = 1.0; // the stylus moves up and down: the channels get opposite signs
    int64_t left = 0;
    uint64_t recoveries = 0;

    void configure(int fs, int model_id, int channel, double defects_in, double wow_in, int64_t start_frames, double g_ref, U root) {
        static constexpr std::array<double, 4> DEPTHS = {0.14, 0.10, 0.25, 0.16};
        enabled = joined = false;
        strength = std::max(defects_in, wow_in);
        arm_hz = 0.0;
        depth_db = 0.0;
        env = 0.0;
        peak_abs_db = 0.0;
        side = channel == 0 ? 1.0 : -1.0;
        left = std::max<int64_t>(0, start_frames);
        recoveries = 0;
        norm_g = std::max(1e-6, g_ref);
        inv_norm_g = 1.0 / norm_g;
        if (strength <= 1e-9 || model_id < 0 || model_id >= 4) return;

        const auto& md = TurntableStage::MODELS[static_cast<size_t>(model_id)];
        arm_hz = static_cast<double>(md.arm);
        const double fd = static_cast<double>(fs);
        arm_q = static_cast<double>(md.Q);
        warp = Warp(fd, arm_hz, arm_q, root);
        depth_db = DEPTHS[static_cast<size_t>(model_id)];
        beta_env = -std::expm1(-1.0 / (0.050 * fd));
        enabled = true;
    }

    // Near a join only a `share` of its own warp counts, and `room` is played besides.
    inline double tick(double x, double share, double room) noexcept {
        if (!enabled) return x;
        const bool waiting = left > 0;
        if (waiting) {
            --left;
            if (!joined) return x;
        }
        if (!std::isfinite(x)) { ++recoveries; x = 0.0; }
        const double u = waiting ? room : warp.tick() * share + room;
        const double g_db = depth_db * strength * u;
        const double adb = std::abs(g_db);
        if (adb > peak_abs_db) peak_abs_db = adb;
        const double v = x * inv_norm_g;
        env += beta_env * (std::min(1.0, std::abs(v)) - env);
        const double motion = side * 0.0007 * strength * u * env;
        const double out = norm_g * (v * db2lin(g_db) + motion);
        if (!std::isfinite(out)) {
            warp.arm.reset();
            env = 0.0;
            ++recoveries;
            return x;
        }
        return out;
    }
};

// Two conversions meet at a join, and there both have to play the same or the waveform jumps. Each draws its own random
// numbers all the same: what moves slowly passes through zero there, on either side, and otherwise keeps moving as it
// would. Hiss and crackle may change from one track to the other at any moment.
inline double ease(double x) noexcept {
    const double u = std::clamp(x, 0.0, 1.0);
    return u * u * (3.0 - 2.0 * u);
}

// Leads the shift in time of a wobble through zero, with no change of speed, at frame `at`.
struct WowPin {
    int64_t at = 0;
    double value = 0.0, slope = 0.0; // of the wobble there, in seconds and seconds per frame
    double reach = 1.0, turn = 1.0;  // frames within which each of them is taken away

    // `zero` is the frame at which the clock of the wobble starts.
    WowPin(WowMod mod, int64_t join, int64_t zero, double reach_) : at(join), reach(reach_), turn(std::min(reach_, mod.F / 5.0)) {
        const double t = static_cast<double>(join - zero) / mod.F, h = 0.001;
        value = mod.at(t);
        slope = (mod.at(t + h) - mod.at(t - h)) / (2.0 * h * mod.F);
    }
    // The most that a wobble can shift when it is pinned.
    static double bound(const WowMod& mod) noexcept { return 2.0 * mod.bound + 0.06 * mod.vbound; }

    double operator()(int64_t frame, double shift) const noexcept {
        const double t = static_cast<double>(frame - at), d = std::abs(t);
        if (d >= reach) return shift;
        return shift - value * (1.0 - ease(d / reach)) - slope * t * (1.0 - ease(d / turn));
    }
};

// A room still sounds of what came before the join, so as far back as it does, both conversions have to have played the
// same: one fixed stretch of wobble and warp, which ends in the same way. This track goes over to it from its own.
struct RoomStretch {
    static constexpr U SEED = 0x6A6F696E67726F76ULL;
    int64_t from = 0, until = 0, warp_from = 0;
    std::optional<WowMod> mod;
    std::optional<WowPin> pin;
    Warp warp{};
};

struct Join {
    int64_t at = 0; // in frames as they leave the wow stage
    bool still = false; // the track before it is so short that the room remembers all of it: it goes without wobble
    std::optional<WowPin> pin;
    std::optional<RoomStretch> room;
};

struct TurntableAddon {
    bool enabled = false;
    bool defects_on = false;
    bool wow_on = false;
    bool preecho_on = false;
    bool vtf_on = false;
    double defects_level = 0.0;
    double wow_level = 0.0;
    std::string entropy_source = "none";
    bool seed_fixed = false;

    int F = 44100;
    int D = 0;           // wow delay frames at F
    int echo_T = 0;      // 1.8000 s revolution frames at F
    int echo_K = 0;      // symmetric bleed filter half-length at F
    int echo_D = 0;      // echo_T + echo_K at F
    int64_t decimator_delay = 0;
    int64_t first = 0;
    int64_t frame = 0;
    static constexpr size_t chunk_cap = 4096;
    bool joining = false; // whether this chunk is near a join
    double shift_limit = 0.0; // seconds that fit into the wow delay
    double max_excursion_frames = 0.0;
    uint64_t shared_wow_recoveries = 0;
    int64_t wow_delay = 0; // from the input to where the frames leave the wow stage
    int64_t zero = 0;      // the frame there with which this track starts
    std::optional<Join> joins[2]; // with the previous track and the next one
    std::optional<int64_t> stops; // where the noise is cut off, in frames like `first`, when nothing follows

    std::optional<SurfaceNoise> noise[2];
    std::vector<double> added[2]{};
    size_t count_from = 0, count_to = 0; // the part of the chunk that is counted in the statistics
    std::optional<WowMod> mod;
    std::optional<WowSinc> sinc;
    std::optional<WowHistory> hist[2];
    GrooveEcho echo[2]{};
    WarpVtf vtf[2]{};
    std::vector<WowRead> where{};
    std::vector<double> own_warp{}, room_warp{}; // how much of its own warp counts, and what is played besides
    std::vector<double> rumble{};

    void configure(const TurntableStage& music, int fs, double defects_in, double wow_in,
                   std::optional<U> seed_opt, int64_t upstream_before_echo, bool with_neighbours) {
        enabled = defects_on = wow_on = preecho_on = vtf_on = false;
        defects_level = wow_level = 0.0;
        entropy_source = "none";
        seed_fixed = false;
        F = fs; D = 0; echo_T = echo_K = echo_D = 0;
        decimator_delay = 0; first = 0; frame = 0;
        max_excursion_frames = 0.0;
        shared_wow_recoveries = 0;
        joining = false;
        joins[0].reset(); joins[1].reset();
        stops.reset();
        noise[0].reset(); noise[1].reset();
        mod.reset(); sinc.reset(); hist[0].reset(); hist[1].reset();
        echo[0] = GrooveEcho{}; echo[1] = GrooveEcho{};
        vtf[0] = WarpVtf{}; vtf[1] = WarpVtf{};
        where.clear();

        if (!music.enabled || (defects_in <= 1e-9 && wow_in <= 1e-9)) {
            return;
        }

        defects_on = (defects_in > 1e-9);
        wow_on = (wow_in > 1e-9);
        defects_level = defects_on ? defects_in : 0.0;
        wow_level = wow_on ? wow_in : 0.0;

        const auto root = acquire_entropy(true, seed_opt);
        entropy_source = root.source;
        seed_fixed = (root.source == "fixed_seed");

        // 1. Adjacent-groove +-1.8000 s Pre/Post-Echo (ONLY when defects > 1e-9; clean mode T=K=0!)
        if (defects_on) {
            for (int ch = 0; ch < 2; ++ch) echo[ch].configure(fs, defects_level);
            preecho_on = echo[0].enabled;
            echo_T = echo[0].T;
            echo_K = echo[0].K;
            echo_D = echo[0].D;
        }
        const int64_t upstream_wow = upstream_before_echo + static_cast<int64_t>(echo_D);

        // 2. Wow/Flutter Kaiser-20 fractional delay
        if (wow_on) {
            mod.emplace(fs, music.model_id, wow_level, music.radius_mm, root.seed);
            shift_limit = with_neighbours ? WowPin::bound(*mod) : mod->bound;
            sinc.emplace(fs, shift_limit);
            D = sinc->D;
            for (int ch = 0; ch < 2; ++ch) hist[ch].emplace(D);
        }
        zero = wow_delay = upstream_wow + static_cast<int64_t>(D);
        if (wow_on) mod->reset(-wow_delay);

        // 3. Warp-modulated VTF & 8-12 Hz tonearm breathing
        for (int ch = 0; ch < 2; ++ch) {
            vtf[ch].configure(fs, music.model_id, ch, defects_level, wow_level, wow_delay, music.norm_g, root.seed);
        }
        vtf_on = vtf[0].enabled;

        // 4. Surface noise, which joins the music at the internal rate and only passes the decimators with it
        if (defects_on) {
            decimator_delay = music.down_delay;
            first = wow_delay + static_cast<int64_t>(music.dry_delay) - decimator_delay;
            for (int ch = 0; ch < 2; ++ch) {
                noise[ch].emplace(music, ch, defects_level, root.seed);
                added[ch].assign(chunk_cap * static_cast<size_t>(music.os_factor), 0.0);
            }
            rumble.assign(chunk_cap, 1.0);
        }
        where.resize(chunk_cap);
        own_warp.assign(chunk_cap, 1.0);
        room_warp.assign(chunk_cap, 0.0);
        enabled = true;
    }

    // How far ahead of a join it has to be known.
    int64_t join_notice(int64_t memory) const noexcept { return memory + F; }

    // Both conversions meet at `pos`, in frames at F from the start of the input. This track begins at `start`.
    void join_starts(int64_t pos, int64_t start, int64_t memory) {
        zero = wow_delay + start;
        if (wow_on) mod->reset(frame - zero);
        for (auto& v : vtf) {
            v.left = zero;
            v.joined = true;
        }
        begin_join(0, pos + wow_delay, memory, F);
        joins[0]->still = remembers_all(pos, memory);
    }
    // Both conversions can tell, as one of them gets three seconds of the track.
    bool remembers_all(int64_t length, int64_t memory) const noexcept {
        return memory > 0 && length < std::min<int64_t>(memory + F / 5, 3 * F - F / 50);
    }
    void join_ends(int64_t pos, int64_t memory) {
        // The end of a short track is known before its start is played.
        const int64_t at = pos + wow_delay, apart = joins[0] ? at - joins[0]->at : F;
        const double reach = static_cast<double>(std::clamp<int64_t>(apart, 1, F));
        if (joins[0] && joins[0]->pin) joins[0]->pin.emplace(*mod, joins[0]->at, zero, reach);
        begin_join(1, at, memory, reach);
        if (auto& room = joins[1]->room) {
            room->from = std::max(at - memory - F, joins[0] ? joins[0]->at + F / 100 : frame);
            room->until = std::max(at - memory, room->from + 3 * F / 20);
        }
        joins[1]->still = remembers_all(at - zero, memory);
    }
    void begin_join(int side, int64_t at, int64_t memory, double reach) {
        auto& join = joins[side].emplace();
        join.at = at;
        if (wow_on) join.pin.emplace(*mod, at, zero, reach);
        if (memory <= 0) return;
        auto& room = join.room.emplace();
        if (wow_on) {
            room.mod.emplace(*mod);
            room.mod->draw(RoomStretch::SEED);
            room.pin.emplace(*room.mod, at, at, F);
            room.mod->reset(frame - at);
        }
        if (vtf_on) {
            room.warp = Warp(static_cast<double>(F), vtf[0].arm_hz, vtf[0].arm_q, RoomStretch::SEED);
            room.warp_from = at - join_notice(memory);
            for (int64_t f = room.warp_from; f < frame; ++f) (void)room.warp.tick();
        }
    }

    // From 0 at the join, where a DSD converter needs a few milliseconds that are the same, to 1.
    double away(int64_t f, int64_t still, int64_t rise) const noexcept {
        double v = 1.0;
        for (const auto& j : joins) {
            if (j) v *= ease(static_cast<double>(std::abs(f - j->at) - still) / static_cast<double>(rise));
        }
        return v;
    }

    // How much of the fixed stretch counts: all of it before this track starts, and again where the next one meets it.
    double in_room(int side, int64_t f) const noexcept {
        const auto& r = *joins[side]->room;
        if (side == 0) return f < joins[0]->at ? 1.0 : 0.0;
        return ease(static_cast<double>(f - r.from) / static_cast<double>(r.until - r.from));
    }

    bool still(int64_t f) const noexcept {
        if (joins[0] && f < joins[0]->at) return joins[0]->still;
        return joins[1] && joins[1]->still;
    }

    double shift_near_join(int64_t f, double shift) noexcept {
        for (const auto& j : joins) {
            if (j) shift = (*j->pin)(f, shift);
        }
        for (int side = 0; side < 2; ++side) {
            if (!joins[side] || !joins[side]->room) continue;
            auto& r = *joins[side]->room;
            shift += in_room(side, f) * ((*r.pin)(f, r.mod->tick()) - shift);
        }
        if (still(f)) return 0.0; // not earlier: the clocks above keep ticking
        return std::clamp(shift * away(f, F / 100, F / 50), -shift_limit, shift_limit);
    }

    void warp_near_join(size_t i, int64_t f) noexcept {
        double own = 1.0, room = 0.0;
        for (int side = 0; side < 2; ++side) {
            if (!joins[side] || !joins[side]->room) continue;
            auto& r = *joins[side]->room;
            const double share = in_room(side, f);
            own *= 1.0 - share;
            room *= 1.0 - share;
            if (f >= r.warp_from) room += share * r.warp.tick();
        }
        const double level = still(f) ? 0.0 : away(f, F / 100, F / 4);
        own_warp[i] = own * level;
        room_warp[i] = room * level;
    }

    void prepare_chunk(size_t len, size_t tel_start_local, size_t tel_end_local) noexcept {
        if (joins[0] && frame >= joins[0]->at + F) joins[0].reset();
        const bool joined = joins[0] || joins[1];
        if (!joined && joining) {
            std::fill(own_warp.begin(), own_warp.end(), 1.0);
            std::fill(room_warp.begin(), room_warp.end(), 0.0);
        }
        joining = joined;
        if (joined && vtf_on) {
            for (size_t i = 0; i < len; ++i) warp_near_join(i, frame + static_cast<int64_t>(i));
        }
        if (wow_on) {
            for (size_t i = 0; i < len; ++i) {
                double off = mod->tick();
                if (joined) off = shift_near_join(frame + static_cast<int64_t>(i), off);
                const double adv = static_cast<double>(F) * off;
                if (std::isfinite(adv)) {
                    const double aabs = std::abs(adv);
                    if (aabs > max_excursion_frames) max_excursion_frames = aabs;
                }
                where[i] = sinc->position(adv, shared_wow_recoveries);
            }
        }
        if (defects_on) {
            count_from = tel_start_local;
            count_to = tel_end_local;
            // Silent from 50 ms before the join, as filters go on for a while, to 10 ms after it. Rumble comes and goes
            // like this by itself, and the hiss, which is easier to hear, goes on. It has faded out as well where the noise is
            // cut off: it may be far from zero there, and that is a click.
            for (size_t i = 0; i < len; ++i) {
                const int64_t f = frame + static_cast<int64_t>(i);
                rumble[i] = joined ? away(f - (first - wow_delay) + F / 50, 3 * F / 100, F / 20) : 1.0;
                if (stops) rumble[i] *= ease(static_cast<double>(*stops - f) / (F / 20));
            }
        }
        frame += static_cast<int64_t>(len);
    }

    inline double before_music(int ch, size_t i, double v) noexcept {
        if (preecho_on) {
            v = echo[ch].tick(v);
        }
        if (wow_on) {
            v = hist[ch]->tick(v, *sinc, where[i]);
        }
        if (vtf_on) {
            v = vtf[ch].tick(v, own_warp[i], room_warp[i]);
        }
        return v;
    }

    // What the record adds to the chunk that prepare_chunk() has begun, at the internal rate, or nullptr.
    const double* surface(int ch, size_t len, size_t M) noexcept {
        if (!defects_on) return nullptr;
        double* y = added[ch].data();
        const int64_t start = frame - static_cast<int64_t>(len);
        const size_t quiet = static_cast<size_t>(std::clamp<int64_t>(first - start, 0, static_cast<int64_t>(len)));
        std::fill_n(y, quiet * M, 0.0);
        noise[ch]->render(y + quiet * M, (len - quiet) * M, rumble.data() + quiet, M,
                          (std::max(count_from, quiet) - quiet) * M, (std::max(count_to, quiet) - quiet) * M);
        return y;
    }

    inline size_t echo_buffer_bytes() const noexcept {
        return echo[0].buffer_bytes() + echo[1].buffer_bytes();
    }
    inline double vtf_peak_abs_db() const noexcept {
        return std::max(vtf[0].peak_abs_db, vtf[1].peak_abs_db);
    }
    inline double arm_hz() const noexcept { return vtf_on ? vtf[0].arm_hz : 0.0; }
    inline uint64_t echo_recoveries() const noexcept { return echo[0].recoveries + echo[1].recoveries; }
    inline uint64_t vtf_recoveries() const noexcept { return vtf[0].recoveries + vtf[1].recoveries; }
    inline uint64_t wow_recoveries() const noexcept {
        if (!wow_on) return 0;
        return shared_wow_recoveries + hist[0]->recoveries + hist[1]->recoveries;
    }
};
} // namespace tt_ext


} // namespace brand_dsp
