#pragma once

#include "dsd_output.hpp"
#include "other_track.hpp"
#include "pcm_input.hpp"
#include "pipeline_analog.hpp"

// Output frames after the last input frame until all filters are through, for --no-trim-delay.
inline uint64_t untrimmed_tail_out(const DspPipeline& p) {
    const uint64_t room = p.surround.enabled ? p.surround.ir_len - 1 : 0;
    const uint64_t in = p.up.delay_in_samples + p.up.tail_in_samples + p.linear_delay_in() * 2ULL + room;
    const uint64_t symmetrical = 2ULL * (p.d_post_out - p.d_brir_ana * p.r2_u);
    const uint64_t brir_extra = (p.brir.enabled && p.brir.ir_len > 0) ? ((p.brir.ir_len - 1) * p.r2_u) : 0ULL;
    return in * static_cast<uint64_t>(p.L) + symmetrical + static_cast<uint64_t>(p.dac.tail - p.dac.delay) * p.r2_u + brir_extra + p.limiter_delay_out;
}

// What makes the bytes of the output. To be called once p.edge_in is known.
inline std::unique_ptr<OutputStage> output_stage_of(DspPipeline& p) {
    if (p.cfg.dsd_rate > 0) return std::make_unique<DsdOutput>(p.cfg, p.out_rate, p.edge_in);
    return std::make_unique<PcmOutput>(p.active_shaper, p.cfg.out_bits, p.shellac.enabled && !p.brir.enabled && !p.tube_300b.enabled,
                                       p.cfg.wav_header ? p.out_rate : 0);
}

inline int run_benchmark(DspPipeline& p) {
    const auto stage = output_stage_of(p);

    const uint64_t bench_in_frames = static_cast<uint64_t>(p.cfg.in_rate) * 10ULL;
    const uint64_t bench_skip_fo = p.cfg.trim_delay ? p.total_delay_out : 0ULL;
    const uint64_t bench_extra_tail = (p.input_conv.has_room_ir && p.input_conv.room_ir_len > 0)
        ? (p.input_conv.room_ir_len - 1) : 0ULL;
    const uint64_t bench_target_fo = p.cfg.trim_delay
        ? ((bench_in_frames + bench_extra_tail) * static_cast<uint64_t>(p.L) + p.brir_tail_out)
        : ((bench_in_frames + bench_extra_tail) * static_cast<uint64_t>(p.L) + untrimmed_tail_out(p));
    const uint64_t bench_end_fo = bench_skip_fo + bench_target_fo;

    const size_t channels = p.cfg.surround.channels();
    std::vector<double> block(p.B * channels);
    std::vector<double> ana_f64(p.B * static_cast<size_t>(p.r1) * 2);
    std::vector<double> out_f64(p.split ? (p.B * static_cast<size_t>(p.L) * 2) : 0);
    std::vector<uint8_t> out_bytes;

    auto t0 = std::chrono::steady_clock::now();
    auto t_first = t0;
    auto t_last = t0;
    bool saw_first = false;
    uint64_t in_fed = 0;
    uint64_t ana_abs = 0;
    uint64_t fo_abs = 0;
    uint64_t bench_emitted = 0;
    const double inv_i32_b = 1.0 / 2147483648.0;

    while (bench_emitted < bench_target_fo) {
        const uint64_t rem_in = (in_fed < bench_in_frames) ? (bench_in_frames - in_fed) : 0ULL;
        const size_t got = static_cast<size_t>(std::min<uint64_t>(p.B, rem_in));
        for (size_t i = 0; i < got; ++i) {
            const uint64_t n_idx = in_fed + static_cast<uint64_t>(i);
            const double ph = 2.0 * PI * static_cast<double>((n_idx * 1000ULL) % static_cast<uint64_t>(p.cfg.in_rate))
                              / static_cast<double>(p.cfg.in_rate);
            const int32_t q_in = static_cast<int32_t>(std::clamp<int64_t>(std::llround(0.5 * std::sin(ph) * 2147483648.0), -2147483648LL, 2147483647LL));
            std::fill_n(block.begin() + static_cast<std::ptrdiff_t>(i * channels), channels, static_cast<double>(q_in) * inv_i32_b * p.headroom_lin);
        }
        std::fill(block.begin() + static_cast<std::ptrdiff_t>(got * channels), block.end(), 0.0);
        in_fed += got;

        const size_t n_ana = p.B * static_cast<size_t>(p.r1);
        if (!p.render_block(block.data(), ana_f64.data(), fo_abs)) {
            ana_abs += static_cast<uint64_t>(n_ana);
            fo_abs += static_cast<uint64_t>(p.B) * static_cast<uint64_t>(p.L);
            continue;
        }
        p.run_analog_block(ana_f64.data(), n_ana, ana_abs, bench_skip_fo, bench_end_fo);
        ana_abs += static_cast<uint64_t>(n_ana);

        double* fo_buf = ana_f64.data();
        const size_t n_fo = p.B * static_cast<size_t>(p.L);
        if (fo_abs + n_fo <= bench_skip_fo && p.prime_output(ana_f64.data(), out_f64.data(), n_ana)) {
            fo_abs += n_fo;
            continue;
        }
        if (p.split) {
            p.stage2.process(ana_f64.data(), out_f64.data(), n_ana, p.up.omp_team_size);
            fo_buf = out_f64.data();
        }

        const uint64_t blk_a = fo_abs;
        const uint64_t blk_b = fo_abs + static_cast<uint64_t>(n_fo);
        fo_abs = blk_b;
        const uint64_t eff_a = std::max(blk_a, bench_skip_fo);
        const uint64_t eff_b = std::min(blk_b, bench_end_fo);
        const size_t tel_s = (eff_a < eff_b) ? static_cast<size_t>(eff_a - blk_a) : n_fo;
        const size_t tel_e = (eff_a < eff_b) ? static_cast<size_t>(eff_b - blk_a) : n_fo;
        p.run_final_protect(fo_buf, n_fo, blk_a, bench_skip_fo, bench_end_fo, tel_s, tel_e);

        if (tel_s < tel_e) {
            const size_t cnt = tel_e - tel_s;
            out_bytes.clear();
            stage->process(fo_buf + 2 * tel_s, cnt, true, out_bytes);
            const auto now_b = std::chrono::steady_clock::now();
            if (!saw_first) {
                saw_first = true;
                t_first = now_b;
                p.first_output_valid_tel = true;
                p.first_output_ms_tel = std::chrono::duration<double, std::milli>(t_first - t0).count();
            }
            t_last = now_b;
            bench_emitted += static_cast<uint64_t>(cnt);
        }
    }
    auto t1 = std::chrono::steady_clock::now();
    double elapsed = std::chrono::duration<double>(t1 - t0).count();
    double audio_s = static_cast<double>(bench_in_frames) / static_cast<double>(p.cfg.in_rate);
    double rt = (elapsed > 1e-9) ? (audio_s / elapsed) : 0.0;
    const double steady_s = std::chrono::duration<double>(t_last - t_first).count();
    if (saw_first && steady_s > 1e-4) {
        p.steady_rt_valid_tel = true;
        p.steady_rt_tel = audio_s / steady_s;
    }
    p.emitted_out_frames_tel = bench_emitted;

    p.tel_state_str = "final";
    const auto ct_snap = p.snapshot_coloration_telemetry();
    write_telemetry(p.cfg, p.eff_headroom_db, p.up, p.active_shaper, *stage, bench_in_frames, elapsed, p.design_ms,
                    p.cache_hit, p.peq_chain.size(), p.input_conv.has_room_ir, p.input_conv.room_ir_len,
                    p.rme_loudness.enabled, p.tape.enabled, p.tape.total_recoveries(), ct_snap);

    std::cout << "{\n"
              << "  \"status\": \"ok\",\n"
              << "  \"in_rate\": " << p.cfg.in_rate << ",\n"
              << "  \"out_rate\": " << p.out_rate << ",\n"
              << "  \"ratio\": " << p.L << ",\n"
              << "  \"analog_two_stage\": " << (p.split ? "true" : "false") << ",\n"
              << "  \"analog_rate\": " << p.F_ana << ",\n"
              << "  \"analog_route_reason\": \"" << p.analog_route_reason << "\",\n"
              << "  \"stage1_ratio\": " << p.r1 << ",\n"
              << "  \"stage2_ratio\": " << p.r2 << ",\n"
              << "  \"actual_taps\": " << p.up.N << ",\n"
              << "  \"window\": \"" << p.up.resolved_window << "\",\n"
              << "  \"voicing\": \"" << voicing_name(p.cfg.voicing) << "\",\n"
              << "  \"p0_bit_exact\": " << (p.up.p0_identity ? "true" : "false") << ",\n"
              << "  \"shaper\": \"" << p.active_shaper << "\",\n"
              << "  \"threads\": " << p.up.omp_team_size << ",\n"
              << "  \"cache_hit\": " << (p.cache_hit ? "true" : "false") << ",\n"
              << "  \"filter_init_ms\": " << p.design_ms << ",\n"
              << "  \"first_output_ms\": " << p.first_output_ms_tel << ",\n"
              << "  \"audio_seconds\": " << audio_s << ",\n"
              << "  \"compute_seconds\": " << elapsed << ",\n"
              << "  \"realtime_factor\": " << rt << ",\n"
              << "  \"steady_realtime_factor\": " << (p.steady_rt_valid_tel ? p.steady_rt_tel : rt) << ",\n"
              << "  \"cpu_equiv_percent\": " << (rt > 1e-9 ? (100.0 / rt) : 0.0) << ",\n"
              << "  \"clips\": " << stage->clips << ",\n"
              << "  \"overloads\": " << stage->overloads << ",\n"
              << "  \"peak_dbfs\": " << (20.0 * std::log10(std::max(stage->peak, 1e-15))) << "\n"
              << "}\n" << std::flush; // before the filter is saved, which may take long
    return 0;
}

inline int run_streaming(DspPipeline& p) {
    const uint64_t edge = static_cast<uint64_t>(p.cfg.edge_frames), L = static_cast<uint64_t>(p.L);
    const uint64_t edge_in = p.edge_in = p.cfg.lead_in_file.empty() ? 0ULL : edge;
    const uint64_t edge_out = p.edge_out = p.cfg.lead_out_file.empty() ? 0ULL : edge;
    const auto stage = output_stage_of(p);
    std::vector<uint8_t> out_bytes;
    const auto write_out = [&] { return out_bytes.empty() || std::fwrite(out_bytes.data(), 1, out_bytes.size(), stdout) == out_bytes.size(); };
    stage->begin(out_bytes);
    // The head of a DSD file goes out at once: whoever reads it need not wait for the first bits.
    bool io_error = !write_out() || (p.cfg.dsd_rate > 0 && std::fflush(stdout) != 0);

    const size_t channels = p.cfg.surround.channels();
    pcm_in::InputReader reader;
    reader.configure(p.B, p.cfg.in_f32, channels);
    std::vector<double> block(p.B * channels), read(p.B * channels);
    std::vector<double> ana_f64(p.B * static_cast<size_t>(p.r1) * 2);
    std::vector<double> out_f64(p.split ? (p.B * static_cast<size_t>(p.L) * 2) : 0);

    pcm_in::WaitingAudio before(channels), own(channels), after(channels); // end of the previous track, this one, start of the next one
    // The last moments of a track that runs into the next one are left to the conversion of that one. Filters hear a
    // little ahead, so they already carry its beginning, and another track may take its place until it starts. A track
    // that is no longer than that keeps them: the next conversion knows only the track right before its own.
    const uint64_t last_moments = static_cast<uint64_t>(p.out_rate) / 50;
    const uint64_t other_early = edge_in + 2 * last_moments; // once more of them, for the limiter to look back on
    EndOfOther other; // the previous track, if it has to be converted by itself
    const bool has_other = p.cfg.lead_in_as && other.start(*p.cfg.lead_in_as, p.cfg.lead_in_file, p.out_rate, other_early, p.cfg.lead_in_gain_db);
    if (p.cfg.lead_in_as) {
        p.cfg.lead_in_gain_db = 0.0;
    } else {
        before.load(p.cfg.lead_in_file, p.cfg.in_f32, p.cfg.in_rate, p.headroom_lin, p.filter_memory_in());
        before.keep_last(p.run_up(edge_in));
    }
    p.joined_start = before.frame_count() > 0 || has_other;
    const uint64_t taken_over = (p.joined_start || edge_in > 0) && !p.cfg.lead_in_short ? last_moments : 0ULL;
    // Silence in front makes up for what is read ahead for the tube stages: the first output does not have to wait for more input.
    const size_t least = std::max(static_cast<size_t>((edge_in + taken_over + L - 1) / L), p.tube_notice());
    before.pad_front(least);
    // All stages count from the first frame that they all hear, `lead` frames before this track. What is older comes first.
    const size_t older = p.only_corrected(before.frame_count(), least);
    const uint64_t lead = before.frame_count() - older;
    const uint64_t skip_out_abs = (p.cfg.trim_delay ? p.total_delay_out : 0ULL) + lead * L - edge_in - taken_over;
    p.edge_level.split = p.level_dependent();
    p.edge_level.delay_to = static_cast<double>(p.input_conv.main_delay);
    p.edge_level.fade = p.cfg.in_rate / 50.0;
    const int64_t last_moments_ana = static_cast<int64_t>(p.cfg.in_rate) * p.r1 / 50;
    const int64_t dac_delay = static_cast<int64_t>(p.total_delay_in) * p.r1;
    int64_t joined_until = 0;
    const int64_t begins = static_cast<int64_t>(lead) * p.r1 - (taken_over ? last_moments_ana : 0);
    if (p.shellac.enabled) p.shellac.start(begins, edge_in / p.r2_u, p.joined_start || edge_in > 0);
    if (p.tape.enabled) p.tape.join(0, begins, p.room_memory(), edge_in / p.r2_u);
    if (p.joined_start) {
        if (p.tt_addon.enabled) p.tt_addon.join_starts(begins, static_cast<int64_t>(lead) * p.r1, p.room_memory());
        p.dac.begin_anew(0, p.dac_matters_from = begins - p.join_lead() + dac_delay, 0, begins + p.F_ana / 10 + dac_delay + static_cast<int64_t>(edge) / p.r2);
        joined_until = begins + p.F_ana / 100 + dac_delay; // a DSD converter goes over from one to the other within that time
        p.edge_level.first = static_cast<double>(lead);
        p.edge_level.before = pcm_in::EdgeLevel::nepers(p.cfg.lead_in_gain_db);
    }
    // Some stages have to get ready for the next track before this one ends, and tape and the tube stages for any end, so they need to
    // know it in advance.
    size_t look_ahead = std::max(p.tube_notice(), p.tape.enabled ? static_cast<size_t>(p.tape.join_notice(0) / p.r1) + 1 : 0);
    if (p.shellac.hisses()) {
        const double fade = p.cfg.in_rate * brand_dsp::TapeTransport::HISS_FADE;
        const size_t need = static_cast<size_t>(std::ceil(fade * (p.brir_tail_out ? 1 : 2))) + 1;
        if (need > p.total_delay_in) look_ahead = std::max(look_ahead, need - p.total_delay_in);
    }
    if (!p.cfg.lead_out_file.empty()) {
        look_ahead = std::max(p.edge_level.look_ahead(),
                              static_cast<size_t>((last_moments + L - 1) / L) + static_cast<size_t>(p.join_notice() / p.r1) + 1);
    }
    own.frames.reserve(2 * channels * (look_ahead + p.B)); // growing step by step would hold up the first output
    if (has_other) p.quiet_prefix = false; // it joins in front of the last stages, which have to hear all of it
    // Where it begins, as those stages count.
    const uint64_t other_at = lead * L + p.total_delay_out - p.limiter_delay_out;
    const double other_gain = (p.cfg.phase_invert ? -1.0 : 1.0) / p.post_gain_lin; // it has been through the last stages already
    if (p.joined_start && p.priming_refill_out > 0) {
        // The previous track may have driven the limiter, whose gain recovers within half a second.
        const uint64_t need = p.priming_refill_out + (p.limiter.enabled ? static_cast<uint64_t>(p.out_rate) / 2 : 0ULL);
        p.priming_end_out = skip_out_abs > need ? skip_out_abs - need : 0;
    }

    uint64_t total_in_frames = 0, read_frames = 0;
    std::optional<uint64_t> total_out_target;
    uint64_t emitted_out_frames = 0;
    uint64_t ana_abs_frame = 0;
    uint64_t fo_abs_frame = 0;

    auto t_start = std::chrono::steady_clock::now();
    auto t_first_emit = t_start;
    auto t_last_emit = t_start;
    bool saw_first_emit = false;

    // Runs one block of input through the whole chain and writes what lies past the trimmed delay.
    auto run_block = [&] {
        double* buf_ana = ana_f64.data();
        const size_t n_ana_frames = p.B * static_cast<size_t>(p.r1);
        if (!p.render_block(block.data(), buf_ana, fo_abs_frame)) {
            ana_abs_frame += static_cast<uint64_t>(n_ana_frames);
            fo_abs_frame += static_cast<uint64_t>(p.B) * static_cast<uint64_t>(p.L);
            return;
        }
        std::optional<uint64_t> fo_end_abs;
        if (total_out_target.has_value()) {
            fo_end_abs = skip_out_abs + *total_out_target;
        }
        p.run_analog_block(buf_ana, n_ana_frames, ana_abs_frame, skip_out_abs, fo_end_abs);
        ana_abs_frame += static_cast<uint64_t>(n_ana_frames);

        double* buf = buf_ana;
        const size_t n_out_frames = n_ana_frames * static_cast<size_t>(p.r2);
        if (fo_abs_frame + n_out_frames <= skip_out_abs && p.prime_output(buf_ana, out_f64.data(), n_ana_frames)) {
            fo_abs_frame += n_out_frames;
            return;
        }
        if (p.split) {
            p.stage2.process(buf_ana, out_f64.data(), n_ana_frames, p.up.omp_team_size);
            buf = out_f64.data();
        }

        const uint64_t blk_a = fo_abs_frame;
        const uint64_t blk_b = fo_abs_frame + static_cast<uint64_t>(n_out_frames);
        fo_abs_frame = blk_b;

        const uint64_t eff_a = std::max(blk_a, skip_out_abs);
        const uint64_t eff_b = fo_end_abs.has_value() ? std::min(blk_b, *fo_end_abs) : blk_b;
        const size_t start_frame = (eff_a < eff_b) ? static_cast<size_t>(eff_a - blk_a) : n_out_frames;
        const size_t end_frame   = (eff_a < eff_b) ? static_cast<size_t>(eff_b - blk_a) : n_out_frames;

        if (has_other) other.add_to(buf, n_out_frames, static_cast<int64_t>(blk_a + other_early) - static_cast<int64_t>(other_at), other_gain);

        // What the player gets, which is what the panel shows; the rest is for the DSD converter.
        const auto within = [&](uint64_t at) { return static_cast<size_t>(std::clamp<uint64_t>(at, blk_a + start_frame, blk_a + end_frame) - blk_a); };
        const size_t own_a = within(skip_out_abs + edge_in), own_b = fo_end_abs ? within(*fo_end_abs - edge_out) : end_frame;
        p.run_final_protect(buf, n_out_frames, blk_a, skip_out_abs, fo_end_abs, own_a, std::max(own_a, own_b));
        const size_t count = end_frame - start_frame;
        if (count == 0) return;

        // In pieces, so that the first sound need not wait for the whole block. Waiting for the player and the quick filling of the
        // filter history before the first sample say nothing about speed.
        const bool before_first = !saw_first_emit;
        double waited = 0.0;
        const auto put = [&](size_t a, size_t b, bool counted) {
            constexpr size_t kPiece = 4096;
            for (size_t n; a < b && !io_error; a += n) {
                n = std::min(kPiece, b - a);
                out_bytes.clear();
                stage->process(buf + 2 * a, n, counted, out_bytes);
                if (out_bytes.empty()) continue;
                const auto t_write = std::chrono::steady_clock::now();
                // A short first piece would wait in the buffer of the library for the next one, and for `save` below.
                io_error = !write_out() || (!saw_first_emit && std::fflush(stdout) != 0);
                const auto t_written = std::chrono::steady_clock::now();
                waited += std::chrono::duration<double>(t_written - t_write).count();
                if (!saw_first_emit && !io_error) {
                    saw_first_emit = true;
                    t_first_emit = t_written;
                    p.first_output_valid_tel = true;
                    p.first_output_ms_tel = std::chrono::duration<double, std::milli>(t_first_emit - t_start).count();
                }
            }
        };
        put(start_frame, own_a, false);
        put(own_a, own_b, true);
        put(std::max(own_a, own_b), end_frame, false);
        if (io_error) return;
        const auto now_s = std::chrono::steady_clock::now();
        if (!before_first) {
            const double audio_s = static_cast<double>(count) / static_cast<double>(p.out_rate);
            const double keep = std::exp(-audio_s / 20.0);
            p.recent_audio_s = p.recent_audio_s * keep + audio_s;
            p.recent_busy_s = p.recent_busy_s * keep + std::chrono::duration<double>(now_s - t_last_emit).count() - waited;
        } else if (saw_first_emit) {
            if (const auto save = std::exchange(p.auto_gain.save, nullptr)) save();
        }
        t_last_emit = now_s;
        emitted_out_frames += count;
        p.emitted_out_frames_tel = emitted_out_frames;
    };

    const auto finish_input = [&] {
        uint64_t in = read_frames, tail = 0, left_over = 0;
        // After broken input there is no point in waiting for the next track, whose decoder may wait for this one.
        if (!reader.error) after.load(p.cfg.lead_out_file, p.cfg.in_f32, p.cfg.in_rate, p.headroom_lin);
        p.joined_end = after.frame_count() > 0;
        if (!p.joined_end && edge_out == 0) { // nothing follows directly: let the rooms decay
            if (p.input_conv.has_room_ir && p.input_conv.room_ir_len > 0) in += p.input_conv.room_ir_len - 1;
            tail = p.cfg.trim_delay ? p.brir_tail_out : untrimmed_tail_out(p);
        } else {
            p.brir_fade_len = 0; // it belongs to the decay
            left_over = in * L > last_moments ? last_moments : 0ULL;
        }
        // A room at the input goes on sounding, and with it everything behind it.
        const uint64_t end = lead + read_frames + (p.joined_end || edge_out > 0 ? 0 : p.surround.tail);
        const int64_t at = static_cast<int64_t>(end) * p.r1 - (left_over ? last_moments_ana : 0);
        if (p.shellac.enabled) {
            if (p.joined_end || edge_out > 0) p.shellac.finish(at, p.room_memory(), edge_out / p.r2_u);
            else p.shellac.end_surface(at, p.brir.enabled && p.brir_tail_out > 0);
        }
        if (p.tape.enabled) p.tape.join(1, at, p.joined_end ? p.room_memory() : 0, edge_out / p.r2_u);
        if (p.joined_end) {
            if (p.tt_addon.enabled) p.tt_addon.join_ends(at, p.room_memory());
            p.dac.begin_anew(1, at - p.join_lead() + dac_delay, std::max(joined_until, static_cast<int64_t>(ana_abs_frame)));
            p.edge_level.last = static_cast<double>(end);
            p.edge_level.after = pcm_in::EdgeLevel::nepers(p.cfg.lead_out_gain_db);
        }
        total_out_target = edge_in + taken_over + in * L + tail - left_over + edge_out;
    };
    // A sound that is cut open in the middle of a wave begins with a tick. Raised over 2 ms, that is 48 dB lower at 4 kHz.
    const uint64_t rise = p.cfg.soft_start && !p.joined_start ? static_cast<uint64_t>(p.cfg.in_rate) / 500 : 0ULL;
    const auto read_ahead = [&](size_t want) {
        while (own.left() < want && !total_out_target.has_value()) {
            const size_t ask = std::min(p.B, want - own.left());
            const size_t got = reader.read_block(stdin, ask, p.headroom_lin, read.data());
            p.input_nonfinite_recoveries = reader.nonfinite_recoveries;
            for (size_t i = 0; i < got && read_frames + i < rise; ++i) {
                const double g = 0.5 - 0.5 * std::cos(PI * (static_cast<double>(read_frames + i) + 0.5) / static_cast<double>(rise));
                for (size_t c = 0; c < channels; ++c) read[i * channels + c] *= g;
            }
            own.add(read.data(), got);
            read_frames += got;
            if (got < ask) finish_input();
        }
    };
    // A louder previous track gives way when what is left of it hardly drives the level-dependent stages any more, even
    // raised by that much: below -30 dBFS, or 12 dB below what this track has reached by the moment it has its natural
    // level. Until then it is this track that enters them at a level that is not its own. If the previous one is that quiet
    // in its last moments already, this one has its natural level from its first frame on.
    bool level_pending = p.edge_level.split && p.edge_level.before > 0.0;
    const auto settle_level = [&] {
        level_pending = false;
        const auto fade = static_cast<size_t>(p.edge_level.fade);
        const size_t earlier = taken_over ? fade : 0, later = earlier + p.input_conv.main_delay;
        // Without long filters nothing of the previous track is left later than that, so no more of this one is asked for.
        const size_t horizon = p.input_conv.enabled || p.channel_peq.enabled || p.surround.enabled ? static_cast<size_t>(p.cfg.in_rate) / 10 : earlier;
        read_ahead(horizon);
        std::vector<double> reached(std::min(own.left(), horizon) + 1);
        for (size_t i = 1; i < reached.size(); ++i) reached[i] = std::max(reached[i - 1], own.peak(i - 1));
        const double raised = std::exp(p.edge_level.before);
        const auto quiet = [&](size_t n) { // n frames after the start of the last moments
            const size_t own_by_then = std::min(n + fade - std::min(n + fade, later), reached.size() - 1);
            return std::max(0.03 * p.headroom_lin, 0.25 * reached[own_by_then]) / raised;
        };
        const auto& heard = p.surround.enabled ? p.surround.alone(before.frames) : before.frames;
        p.edge_level.hold = static_cast<double>(p.input_conv.rings_on(heard, quiet, earlier + p.surround.tail, p.channel_peq)) -
                            static_cast<double>(earlier);
    };
    // Next block of one continuous signal: previous track, this track, next track, silence. Returns the frames before
    // the silence.
    const auto fill_block = [&]() -> size_t {
        // Not sooner than needed, so that the decoder of this track can work while the previous one is converted.
        if (level_pending && before.left() < p.B + static_cast<size_t>(p.edge_level.fade) + 1) settle_level();
        size_t n = before.take(p.B, block.data());
        read_ahead(p.B - n + look_ahead);
        const size_t taken = own.take(p.B - n, block.data() + n * channels);
        total_in_frames += taken;
        n += taken;
        if (own.left() == 0) n += after.take(p.B - n, block.data() + n * channels);
        p.edge_level.at_input(block.data(), channels, n, static_cast<int64_t>(fo_abs_frame / L));
        std::fill(block.begin() + static_cast<std::ptrdiff_t>(n * channels), block.end(), 0.0);
        return n;
    };

    AsyncTelemetryWriter tel_writer(p.cfg.telemetry_file);
    auto t_last_tel = t_start;
    bool wrote_first_tel = false;
    const auto anything = [&] { return read_frames > 0 || edge > 0 || taken_over > 0; };
    for (size_t done = 0; done < older; done += p.B) {
        before.take(p.B, block.data());
        p.edge_level.at_input(block.data(), channels, p.B, static_cast<int64_t>(done) - static_cast<int64_t>(older));
        p.run_front(block.data(), true);
    }
    while (!io_error) {
        if (fill_block() == 0 || (total_out_target.has_value() && !anything())) break;
        run_block();
        if (io_error || total_out_target.has_value()) break;
        const auto now_tel = std::chrono::steady_clock::now();
        const bool due_first = saw_first_emit && !wrote_first_tel;
        const bool due_period = std::chrono::duration<double>(now_tel - t_last_tel).count() >= 1.0;
        if (due_first || due_period) {
            wrote_first_tel = wrote_first_tel || due_first;
            t_last_tel = now_tel;
            double el = std::chrono::duration<double>(now_tel - t_start).count();
            p.tel_state_str = "running";
            tel_writer.publish(format_telemetry_json(
                p.cfg, p.eff_headroom_db, p.up, p.active_shaper, *stage, total_in_frames, el,
                p.design_ms, p.cache_hit, p.peq_chain.size(), p.input_conv.has_room_ir, p.input_conv.room_ir_len,
                p.rme_loudness.enabled, p.tape.enabled, p.tape.total_recoveries(),
                p.snapshot_coloration_telemetry()));
        }
    }

    if (anything()) {
        while (!io_error && emitted_out_frames < *total_out_target) {
            fill_block();
            run_block();
        }
    }

    if (!io_error) {
        out_bytes.clear();
        stage->finish(out_bytes);
        io_error = !write_out() || std::fflush(stdout) != 0;
    }
    // Only now a length is known. A file gets it here; from a pipe the head is long gone, and whoever reads it has to put it right.
    if (!io_error) {
        out_bytes = stage->true_head();
        if (!out_bytes.empty() && std::fseek(stdout, 0, SEEK_SET) == 0) io_error = !write_out();
    }
    if (std::fflush(stdout) != 0 || std::ferror(stdout)) {
        io_error = true;
    }
    double elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - t_start).count();
    const double steady_stream_s = std::chrono::duration<double>(t_last_emit - t_first_emit).count();
    if (saw_first_emit && steady_stream_s > 1e-4 && read_frames > 0) {
        p.steady_rt_valid_tel = true;
        p.steady_rt_tel = (static_cast<double>(read_frames) / static_cast<double>(p.cfg.in_rate)) / steady_stream_s;
    }
    tel_writer.stop();
    p.tel_state_str = (io_error || reader.error) ? "error" : "final";
    write_telemetry(p.cfg, p.eff_headroom_db, p.up, p.active_shaper, *stage, read_frames, elapsed,
                    p.design_ms, p.cache_hit, p.peq_chain.size(), p.input_conv.has_room_ir, p.input_conv.room_ir_len,
                    p.rme_loudness.enabled, p.tape.enabled, p.tape.total_recoveries(),
                    p.snapshot_coloration_telemetry());
    if (io_error) std::cerr << "hyper-sinc: write error on stdout\n";
    if (reader.error) std::cerr << "hyper-sinc: " << reader.error << "\n";
    return (io_error || reader.error) ? 1 : 0;
}
