#pragma once

#include "pipeline_analog.hpp"

// Stereo frames at another rate; their number has to be a whole one at that rate too. All that both rates can hold is kept.
inline std::vector<double> resample_whole(const std::vector<double>& frames, uint64_t from_rate, uint64_t to_rate) {
    const size_t had = frames.size() / 2, has = had * to_rate / from_rate, both = std::min(had, has) / 2;
    std::vector<double> out(2 * has);
    std::vector<double> x(std::max(had, has));
    std::vector<std::complex<double>> bins(x.size() / 2 + 1);
    auto* spectrum = reinterpret_cast<fftw_complex*>(bins.data());
    const fftw_plan there = fftw_plan_dft_r2c_1d(static_cast<int>(had), x.data(), spectrum, FFTW_ESTIMATE);
    const fftw_plan back = fftw_plan_dft_c2r_1d(static_cast<int>(has), spectrum, x.data(), FFTW_ESTIMATE);
    for (size_t ch = 0; ch < 2; ++ch) {
        for (size_t i = 0; i < had; ++i) x[i] = frames[2 * i + ch];
        fftw_execute(there);
        for (size_t k = 0; k < bins.size(); ++k) bins[k] = k < both ? bins[k] / static_cast<double>(had) : 0.0;
        fftw_execute(back);
        for (size_t i = 0; i < has; ++i) out[2 * i + ch] = x[i];
    }
    fftw_destroy_plan(there);
    fftw_destroy_plan(back);
    return out;
}

// The end of the previous track when that had another conversion, `its`: the queue has changed after it had been played up
// to its last moments, and this track has, say, another rate. This is what its own conversion would have gone on to play,
// from `early` output frames before its end until it has decayed. The pipeline of this track could not imitate that: many
// stages depend on the rate. If its output had another rate as well, that is resampled, in pieces that overlap. It is
// made as it is needed, because the player may be waiting for the first of it. `gain_db` is its level relative to this
// track.
class EndOfOther {
    std::unique_ptr<DspPipeline> pipeline;
    pcm_in::WaitingAudio track;
    std::vector<double> ch0, ch1, ana, fo;
    std::vector<double> made;  // at its own rate, not resampled yet
    std::vector<double> ready; // at the rate of this track
    uint64_t from = 1, to = 1; // both rates
    uint64_t begin = 0, end = 0, block = 0; // in frames of its output, and how many blocks it has got
    // Of a piece, in frames of its output: what it adds, how long it fades into the next one, and the silence around it.
    uint64_t hop = 0, fade = 0, pad = 0;
    int64_t ready_from = 0, final_until = 0, next = 0; // where the pieces are, in frames of this track

    bool rendered() const { return block * pipeline->B * static_cast<uint64_t>(pipeline->L) >= end; }

    void render_block() {
        DspPipeline& p = *pipeline;
        const size_t n_ana = p.B * static_cast<size_t>(p.r1), n_out = p.B * static_cast<size_t>(p.L);
        const uint64_t at = block++, pos = at * n_out;
        const size_t n = track.take(p.B, ch0.data(), ch1.data());
        std::fill(ch0.begin() + static_cast<std::ptrdiff_t>(n), ch0.end(), 0.0);
        std::fill(ch1.begin() + static_cast<std::ptrdiff_t>(n), ch1.end(), 0.0);
        if (!p.render_block(ch0.data(), ch1.data(), ana.data(), pos)) return;
        p.run_analog_block(ana.data(), n_ana, at * n_ana, begin, end);
        if (p.split) p.stage2.process(ana.data(), fo.data(), n_ana, p.up.omp_team_size);
        double* buf = p.split ? fo.data() : ana.data();
        p.run_final_protect(buf, n_out, pos, begin, end, 0, 0);
        const uint64_t a = std::max(pos, begin), b = std::min(pos + n_out, end);
        if (a < b) made.insert(made.end(), buf + 2 * (a - pos), buf + 2 * (b - pos));
    }

    void make_more() {
        const uint64_t piece = hop + fade;
        do render_block(); while (!rendered() && made.size() / 2 < piece);
        if (from == to) {
            ready.insert(ready.end(), made.begin(), made.end());
            made.clear();
            final_until = ready_from + static_cast<int64_t>(ready.size() / 2);
        }
        while (from != to && (made.size() / 2 >= piece || (rendered() && !made.empty()))) {
            const uint64_t has = made.size() / 2, n = std::min(has, piece);
            // The silence makes the last piece, or the only one, a length that is quick to transform.
            const uint64_t whole = has > n || hop < end ? hop + fade + 2 * pad : (n + 2 * pad + from - 1) / from * from, front = whole - n - pad;
            std::vector<double> x(2 * whole);
            for (uint64_t i = 0; i < n; ++i) {
                double w = 1.0;
                if (i < fade) w = 0.5 - 0.5 * std::cos(PI * static_cast<double>(i) / static_cast<double>(fade));
                if (i >= hop) w = 0.5 + 0.5 * std::cos(PI * static_cast<double>(i - hop) / static_cast<double>(fade));
                x[2 * (front + i)] = w * made[2 * i];
                x[2 * (front + i) + 1] = w * made[2 * i + 1];
            }
            x = resample_whole(x, from, to);
            const int64_t at = next - static_cast<int64_t>(front * to / from), drop = std::max<int64_t>(ready_from - at, 0);
            const size_t add = static_cast<size_t>(at + drop - ready_from), count = x.size() - 2 * static_cast<size_t>(drop);
            ready.resize(std::max(ready.size(), 2 * add + count));
            for (size_t i = 0; i < count; ++i) ready[2 * add + i] += x[2 * static_cast<size_t>(drop) + i];
            made.erase(made.begin(), made.begin() + static_cast<std::ptrdiff_t>(2 * std::min(n, hop)));
            next += static_cast<int64_t>(hop * to / from);
            final_until = next - static_cast<int64_t>(pad * to / from);
        }
        if (rendered()) stop();
    }

    void stop() {
        pipeline.reset();
        final_until = std::numeric_limits<int64_t>::max();
    }

    bool failed(const char* why) {
        std::cerr << "hyper-sinc: the end of the previous track is lost: " << why << "\n";
        stop();
        return false;
    }

public:
    bool start(const UpsamplerConfig& its, const std::string& file, int out_rate, uint64_t early, double gain_db) try {
        from = static_cast<uint64_t>(its.in_rate) * static_cast<uint64_t>(its.ratio);
        to = static_cast<uint64_t>(out_rate);
        uint64_t its_early = early, unit = 1;
        if (from != to) {
            unit = from / std::gcd(from, to); // the least time that is a whole number of frames at both rates
            const auto units = [&](double seconds) { return static_cast<uint64_t>(std::ceil(seconds * static_cast<double>(from / unit) - 1e-9)) * unit; };
            fade = units(0.02);
            pad = units(0.01);
            its_early = ((early * from + to - 1) / to + fade + unit - 1) / unit * unit;
            // At low rates something can be heard up to where a piece would show, but there is little to do.
            hop = std::min(from, to) >= 176400 ? units(0.2) : std::numeric_limits<uint32_t>::max() / unit * unit;
            ready_from = 0;
            next = -static_cast<int64_t>(its_early * to / from - early);
        }
        UpsamplerConfig cfg = its;
        cfg.telemetry_file.clear();
        // The automatic choice depends on the length too. This keeps the one that the track itself has played with.
        if (cfg.window == "wta" && cfg.taps > (size_t{1} << 20)) cfg.window = "p20";
        cfg.taps = std::min<size_t>(cfg.taps, size_t{1} << 20); // as good where anything can be heard, and ready much sooner
        pipeline = std::make_unique<DspPipeline>();
        DspPipeline& p = *pipeline;
        if (p.init(cfg) != 0) return failed("its settings do not work");
        p.post_gain_lin *= std::pow(10.0, gain_db / 20.0);

        track.load(file, cfg.in_f32, cfg.in_rate, p.headroom_lin, p.filter_memory_in());
        track.keep_last(p.run_up(its_early));
        if (track.frame_count() == 0) return failed("nothing of it could be read");
        const uint64_t L = static_cast<uint64_t>(p.L);
        const size_t least = static_cast<size_t>((its_early + L - 1) / L);
        track.pad_front(least);
        const size_t older = p.only_corrected(track.frame_count(), least);
        const uint64_t lead = track.frame_count() - older; // the stages count from there

        // It has been converted as a track that runs into the next one.
        const int64_t ends = static_cast<int64_t>(lead) * p.r1, at = ends - static_cast<int64_t>(cfg.in_rate) * p.r1 / 50;
        p.joined_start = true;
        if (p.tt_addon.enabled) p.tt_addon.join_ends(at, p.room_memory());
        p.tube_300b.noisy = p.tape.noisy = p.shellac.noisy = false;
        if (p.shellac.enabled) p.shellac.finish(at, p.room_memory(), 0);
        if (p.tape.enabled) p.tape.join(1, at, p.room_memory());
        p.dac.begin_anew(1, p.dac_matters_from = at - p.join_lead() + static_cast<int64_t>(p.total_delay_in) * p.r1, 0);

        begin = p.total_delay_out + lead * L - its_early;
        const uint64_t rings = p.filter_memory_in() + (p.input_conv.has_room_ir ? p.input_conv.room_ir_len : 0);
        end = begin + (its_early + rings * L + p.brir_tail_out + unit - 1) / unit * unit;
        p.brir_fade_len = from / 4;
        if (p.priming_refill_out > 0) {
            const uint64_t need = p.priming_refill_out + from / 2; // for the limiter to recover
            p.priming_end_out = begin > need ? begin - need : 0;
        }
        ch0.resize(p.B);
        ch1.resize(p.B);
        ana.resize(2 * p.B * static_cast<size_t>(p.r1));
        fo.resize(p.split ? 2 * p.B * static_cast<size_t>(p.L) : 0);
        for (size_t done = 0; done < older; done += p.B) {
            track.take(p.B, ch0.data(), ch1.data());
            p.run_front(ch0.data(), ch1.data(), true);
        }
        return true;
    } catch (const std::exception& e) {
        return failed(e.what());
    }

    // Adds `frames` of it to `buf`, beginning with the one at `at`. Each call has to begin where the last one ended, or later.
    void add_to(double* buf, size_t frames, int64_t at, double gain) {
        const int64_t until = at + static_cast<int64_t>(frames);
        try {
            while (final_until < until) make_more();
        } catch (const std::exception& e) {
            failed(e.what());
        }
        const int64_t a = std::max(at, ready_from), b = std::min(until, ready_from + static_cast<int64_t>(ready.size() / 2));
        for (int64_t i = 2 * a; i < 2 * b; ++i) buf[i - 2 * at] += gain * ready[static_cast<size_t>(i - 2 * ready_from)];
        if (const int64_t past = std::min<int64_t>(until - ready_from, static_cast<int64_t>(ready.size() / 2)); past > 0) {
            ready.erase(ready.begin(), ready.begin() + 2 * past);
            ready_from += past;
        }
    }
};
