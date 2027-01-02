#pragma once

#include "pipeline_setup.hpp"
#include <ctime>

inline int64_t steady_mono_ms() noexcept {
    struct timespec ts{};
    if (::clock_gettime(CLOCK_MONOTONIC, &ts) == 0) {
        return static_cast<int64_t>(ts.tv_sec) * 1000LL + static_cast<int64_t>(ts.tv_nsec / 1000000L);
    }
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
}

// Stages that treat each channel alone: hand every channel a planar copy, on two threads when the block is worth it.
// The team keeps its full size (surplus members just pass through), because OpenMP would otherwise end and recreate
// its worker threads on every change of team size. Further steps start when both channels are through the one before.
template <class First, class... Then>
void DspPipeline::for_each_channel(double* frames, size_t count, First&& first, Then&&... then) {
    const int team = up.omp_team_size;
    for (auto& c : chan_buf) if (c.size() < count) c.resize(count);
    const auto both = [&](auto&& step) {
        if (count >= 2048 && team >= 2) {
            #pragma omp parallel for schedule(static) num_threads(team)
            for (int ch = 0; ch < 2; ++ch) step(ch);
        } else {
            step(0);
            step(1);
        }
    };
    both([&](int ch) {
        double* x = chan_buf[ch].data();
        for (size_t i = 0; i < count; ++i) x[i] = frames[2 * i + static_cast<size_t>(ch)];
        first(ch, x);
    });
    (both([&](int ch) { then(ch, chan_buf[ch].data()); }), ...);
    const double *l = chan_buf[0].data(), *r = chan_buf[1].data();
    for (size_t i = 0; i < count; ++i) {
        frames[2 * i] = l[i];
        frames[2 * i + 1] = r[i];
    }
}

inline void DspPipeline::run_analog_block(double* buf_ana, size_t n_ana_frames, uint64_t ana_block_abs,
                                          uint64_t fo_skip_abs, std::optional<uint64_t> fo_end_abs) {
    const bool any_ana_stage =
        mojo2_eqL.active || iir_vL.active || tape.enabled || any_new_coloration || xfeed.enabled || brir.enabled;
    if (!any_ana_stage) return;

    const auto tone = [&] {
        if (!mojo2_eqL.active && !iir_vL.active) return;
        for_each_channel(buf_ana, n_ana_frames, [&](int ch, double* x) noexcept {
            auto& eq = ch ? mojo2_eqR : mojo2_eqL;
            auto& iv = ch ? iir_vR : iir_vL;
            for (size_t i = 0; i < n_ana_frames; ++i) {
                long double v = static_cast<long double>(x[i]);
                if (eq.active) v = eq.tick(v);
                if (iv.active) v = iv.tick(v);
                x[i] = static_cast<double>(v);
            }
        });
    };
    if (!dac.enabled) tone();

    edge_level.in_front(buf_ana, n_ana_frames, ana_block_abs, total_delay_in * static_cast<uint64_t>(r1), r1);
    if (dac.enabled) {
        if (static_cast<int64_t>(ana_block_abs + n_ana_frames) + dac.memory <= dac_matters_from) {
            dac.skip(n_ana_frames);
        } else {
            for_each_channel(buf_ana, n_ana_frames, [&](int ch, double* x) noexcept { dac.run_channel(ch, x, n_ana_frames); });
            dac.run_crosstalk(buf_ana, n_ana_frames);
        }
        tone(); // it works at the output rate, but the converter needs the samples of the input
    }

    // The next conversion knows nothing of the hiss of this one, but the room and the filters behind a noisy stage go on with it.
    // So ahead of a join the stages run without it as well, and what it makes of their output fades out behind the room.
    const int64_t block_from = static_cast<int64_t>(ana_block_abs);
    const bool short_fade = shellac.hisses() && !edge_out;
    const int64_t silent_from = fo_end_abs ? noise_until(*fo_end_abs, short_fade ? 0 : otl_hd820.h2.delay) : 0;
    if (!without_hiss && fo_end_abs && hiss_meets_join() && block_from + static_cast<int64_t>(n_ana_frames) > silent_from - hush_lead()) {
        without_hiss = std::make_unique<Coloration>(*this);
        without_hiss->shellac.noisy = without_hiss->tape.noisy = without_hiss->tube_300b.noisy = false;
        if (brir.enabled) hiss_past = brir.mat.silent_past();
    }
    // Full minus quiet is the noise. Full minus that noise is the quiet path again.
    const auto difference = [&] {
        for (size_t i = 0; i < 2 * n_ana_frames; ++i) hiss_alone[i] = buf_ana[i] - hiss_alone[i];
    };
    if (without_hiss) hiss_alone.assign(buf_ana, buf_ana + 2 * n_ana_frames);
    run_coloration(buf_ana, n_ana_frames, ana_block_abs, fo_skip_abs, fo_end_abs);
    if (without_hiss) {
        std::swap<Coloration>(*this, *without_hiss);
        run_coloration(hiss_alone.data(), n_ana_frames, ana_block_abs, fo_skip_abs, fo_end_abs);
        std::swap<Coloration>(*this, *without_hiss);
        difference();
    }

    // True 2x2 Matrix BRIR (mutually exclusive with crossfeed, physically before headphone OTL stage)
    if (brir.enabled) {
        brir.mat.process(buf_ana, n_ana_frames);
    }
    const auto headphones = [&](HeadphoneStages& stages, double* samples) {
        if (stages.xfeed.enabled) {
            for (size_t i = 0; i < n_ana_frames; ++i) stages.xfeed.process_stereo(samples[2 * i], samples[2 * i + 1]);
        }
        if (stages.otl_hd820.enabled) {
            const auto at_amp = [&](uint64_t out) {
                return (static_cast<int64_t>(out) - static_cast<int64_t>(d_stage2_out + limiter_delay_out)) / r2;
            };
            constexpr int64_t far = int64_t{1} << 60;
            const brand_dsp::OtlH2::Span span{static_cast<int64_t>(ana_block_abs), joined_start ? -far : at_amp(fo_skip_abs),
                                               !joined_end && fo_end_abs ? at_amp(*fo_end_abs) : far};
            for_each_channel(samples, n_ana_frames, [&](int ch, double* x) noexcept {
                stages.otl_hd820.process_channel(x, n_ana_frames, ch);
                if (stages.otl_hd820.damp_on) stages.otl_hd820.h2.process(x, n_ana_frames, ch, post_gain_lin, span);
            });
        }
    };
    if (without_hiss) {
        const double ramp = F_ana * (short_fade ? brand_dsp::ShellacStage::JOIN_FADE : brand_dsp::TapeTransport::HISS_FADE);
        const int64_t left = silent_from - block_from - static_cast<int64_t>(n_ana_frames);
        const bool fading = static_cast<double>(left) < ramp;
        // A millisecond is too short for the headphone impedance filters to settle. Fade the
        // difference at their output, giving the clean path 100 ms to forget the old noise.
        if (short_fade && (xfeed.enabled || otl_hd820.enabled) && !quiet_phones && left < F_ana / 10)
            quiet_phones = std::make_unique<HeadphoneStages>(*this);
        if (brir.enabled) brir.mat.process(hiss_alone.data(), n_ana_frames, hiss_past, fading || quiet_phones);
        if (quiet_phones) {
            difference();
            headphones(*quiet_phones, hiss_alone.data());
            headphones(*this, buf_ana);
            difference();
        }
        for (size_t i = 0; fading && i < n_ana_frames; ++i) {
            const double gone = 1.0 - brand_dsp::TapeTransport::fade(static_cast<double>(silent_from - block_from - static_cast<int64_t>(i)) / ramp);
            buf_ana[2 * i] -= gone * hiss_alone[2 * i];
            buf_ana[2 * i + 1] -= gone * hiss_alone[2 * i + 1];
        }
    }
    if (!quiet_phones) headphones(*this, buf_ana);
}

inline void DspPipeline::run_coloration(double* buf_ana, size_t n_ana_frames, uint64_t ana_block_abs,
                                        uint64_t fo_skip_abs, std::optional<uint64_t> fo_end_abs) {
    if (tape.enabled) {
        const uint64_t behind = tt_total_delay_ana + downstream_after_tt_ana;
        std::optional<int64_t> until;
        if (fo_end_abs && !hiss_meets_join()) until = noise_until(*fo_end_abs, behind);
        tape.prepare(ana_block_abs, n_ana_frames, noise_from(fo_skip_abs, behind), until);
        for_each_channel(buf_ana, n_ana_frames, [&](int ch, double* x) noexcept { tape.process_channel(x, n_ana_frames, ch); });
        tape.crosstalk(buf_ana, n_ana_frames);
    }

    if (shellac.enabled) shellac.process(buf_ana, n_ana_frames, static_cast<int64_t>(ana_block_abs));

    const bool tt_chan_on = turntable.enabled && (turntable.wet_on || turntable.sub_on || tt_addon.enabled);
    if (tt_chan_on) {
        if (!tt_addon.enabled) {
            for_each_channel(buf_ana, n_ana_frames, [&](int ch, double* x) noexcept { turntable.read_signal(x, n_ana_frames, ch); },
                             [&](int ch, double*) noexcept { turntable.cut_groove(n_ana_frames, ch); },
                             [&](int ch, double* x) noexcept { turntable.play_groove(x, n_ana_frames, ch); });
        } else {
            const uint64_t post_tt_fo_shift = downstream_after_tt_ana * r2_u + d_stage2_out + limiter_delay_out;
            if (fo_end_abs && !joined_end && edge_out == 0) tt_addon.stops = noise_until(*fo_end_abs, downstream_after_tt_ana) - tt_addon.decimator_delay;
            for (size_t off = 0; off < n_ana_frames; off += tt_addon.chunk_cap) {
                const size_t len = std::min(tt_addon.chunk_cap, n_ana_frames - off);
                const uint64_t chunk_abs = ana_block_abs + static_cast<uint64_t>(off);
                size_t local_ts = 0;
                if (fo_skip_abs > post_tt_fo_shift) {
                    const uint64_t need_f = (fo_skip_abs - post_tt_fo_shift + r2_u - 1ULL) / r2_u;
                    if (need_f >= chunk_abs + static_cast<uint64_t>(len)) local_ts = len;
                    else if (need_f > chunk_abs) local_ts = static_cast<size_t>(need_f - chunk_abs);
                }
                size_t local_te = len;
                if (fo_end_abs.has_value()) {
                    const uint64_t end_v = *fo_end_abs;
                    if (end_v <= post_tt_fo_shift) {
                        local_te = 0;
                    } else {
                        const uint64_t end_f = (end_v - post_tt_fo_shift + r2_u - 1ULL) / r2_u;
                        if (end_f <= chunk_abs) local_te = 0;
                        else if (end_f < chunk_abs + static_cast<uint64_t>(len)) local_te = static_cast<size_t>(end_f - chunk_abs);
                    }
                }
                if (local_te < local_ts) local_te = local_ts;
                tt_addon.prepare_chunk(len, local_ts, local_te);
                // Surface noise depends on the transport, not on either
                // groove. Generate it while the two walls are being read.
                const double* surface[2]{};
                double* frames = buf_ana + 2 * off;
                for (auto& x : chan_buf) if (x.size() < len) x.resize(len);
                const int team = up.omp_team_size;
                #pragma omp parallel num_threads(team) if (team > 1 && len >= 2048)
                {
                    #pragma omp for schedule(static, 1)
                    for (int job = 0; job < 4; ++job) {
                        const int ch = job & 1;
                        if (job >= 2) {
                            surface[ch] = tt_addon.surface(ch, len, static_cast<size_t>(turntable.os_factor));
                        } else {
                            double* x = chan_buf[ch].data();
                            for (size_t i = 0; i < len; ++i) x[i] = tt_addon.before_music(ch, i, frames[2 * i + ch]);
                            turntable.read_signal(x, len, ch);
                        }
                    }
                    #pragma omp for schedule(static)
                    for (int ch = 0; ch < 2; ++ch) turntable.cut_groove(len, ch);
                    #pragma omp for schedule(static)
                    for (int ch = 0; ch < 2; ++ch) turntable.play_groove(chan_buf[ch].data(), len, ch, surface[ch]);
                    #pragma omp for schedule(static)
                    for (size_t i = 0; i < len; ++i) {
                        frames[2 * i] = chan_buf[0][i];
                        frames[2 * i + 1] = chan_buf[1][i];
                    }
                }
            }
        }
    }

    if (neve_1073.enabled || pultec.enabled) {
        for_each_channel(buf_ana, n_ana_frames, [&](int ch, double* x) noexcept {
            if (neve_1073.enabled) {
                for (size_t i = 0; i < n_ana_frames; ++i) x[i] = neve_1073.process_chan(x[i], ch);
            }
            if (pultec.enabled) pultec.process_channel(x, n_ana_frames, ch);
        });
    }

    if (tube_300b.enabled) {
        const uint64_t behind = d_pass_ana + d_brir_ana + otl_hd820.h2.delay;
        brand_dsp::Tube300B::Span span{static_cast<int64_t>(ana_block_abs), noise_from(fo_skip_abs, behind)};
        if (fo_end_abs && !hiss_meets_join()) span.until = noise_until(*fo_end_abs, behind);
        tube_300b.process_block(buf_ana, n_ana_frames, up.omp_team_size, span);
    }
    if (pass_h2.enabled) {
        for_each_channel(buf_ana, n_ana_frames, [&](int ch, double* x) noexcept {
            pass_h2.process_channel(x, n_ana_frames, ch);
        });
    }

    edge_level.behind(buf_ana, n_ana_frames, ana_block_abs, delay_before_room_ana(), r1);
}

inline void DspPipeline::run_final_protect(double* buf_fo, size_t n_fo_frames, uint64_t fo_block_abs,
                                           uint64_t fo_skip_abs, std::optional<uint64_t> fo_end_abs,
                                           size_t tel_start, size_t tel_end) {
    const bool apply_post = std::abs(post_gain_lin - 1.0) > 1e-12;
    const uint64_t w2 = proof.enabled ? static_cast<uint64_t>(proof.W) : 0ULL;
    const uint64_t in_keep_a = (fo_skip_abs > w2) ? (fo_skip_abs - w2) : 0ULL;
    const bool has_end = fo_end_abs.has_value();
    const uint64_t in_keep_b = (has_end && *fo_end_abs > w2) ? (*fo_end_abs - w2) : 0ULL;
    if (apply_post) for (size_t i = 0; i < 2 * n_fo_frames; ++i) buf_fo[i] *= post_gain_lin;
    if (cfg.phase_invert) for (size_t i = 0; i < 2 * n_fo_frames; ++i) buf_fo[i] = -buf_fo[i];
    if (limiter.enabled) {
        auto to_local = [&](uint64_t abs_f) noexcept -> size_t {
            return (abs_f <= fo_block_abs) ? 0
                : static_cast<size_t>(std::min<uint64_t>(abs_f - fo_block_abs, static_cast<uint64_t>(n_fo_frames)));
        };
        const size_t cnt_a = proof.enabled ? to_local(in_keep_a + edge_in) : tel_start;
        const size_t cnt_b = proof.enabled ? (has_end ? to_local(in_keep_b - std::min(in_keep_b, edge_out)) : n_fo_frames) : tel_end;
        limiter.process_block(buf_fo, n_fo_frames, cnt_a, cnt_b,
                              proof.enabled ? limiter_gain.data() + w2 : nullptr, up.omp_team_size);
    }
    const uint64_t blk_b = fo_block_abs + static_cast<uint64_t>(n_fo_frames);
    if (has_end && brir_fade_len > 0 && in_keep_b > in_keep_a) {
        const uint64_t f_len = std::min<uint64_t>(brir_fade_len, in_keep_b - in_keep_a);
        const uint64_t fade_a = in_keep_b - f_len;
        const uint64_t f_lo = std::max<uint64_t>(fo_block_abs, fade_a);
        const uint64_t f_hi = std::min<uint64_t>(blk_b, in_keep_b);
        for (uint64_t abs_i = f_lo; abs_i < f_hi; ++abs_i) {
            const uint64_t k = abs_i - fade_a;
            const double g = 0.5 * (1.0 + std::cos(PI * static_cast<double>(k + 1ULL) / static_cast<double>(f_len)));
            const size_t i = static_cast<size_t>(abs_i - fo_block_abs);
            buf_fo[2 * i]     *= g;
            buf_fo[2 * i + 1] *= g;
        }
    }
    if (proof.enabled) {
        // Project the exact final emitted span [fo_skip_abs, fo_end_abs) back by W2 = proof.W
        // onto the OutputProof input stream and zero ALL out-of-window samples BEFORE 8x/96-tap detection!
        // At a join the neighbouring track is what the listener hears there, so it stays.
        if (!joined_start && fo_block_abs < in_keep_a) {
            const size_t z_end = static_cast<size_t>(std::min<uint64_t>(in_keep_a, blk_b) - fo_block_abs);
            std::fill_n(buf_fo, 2 * z_end, 0.0);
        }
        if (has_end && !joined_end && blk_b > in_keep_b) {
            const size_t z_beg = (fo_block_abs < in_keep_b)
                ? static_cast<size_t>(in_keep_b - fo_block_abs)
                : 0;
            std::fill_n(buf_fo + 2 * z_beg, 2 * (n_fo_frames - z_beg), 0.0);
        }
        proof.process(buf_fo, n_fo_frames, up.omp_team_size, tel_start, tel_end, limiter_gain.data());
        std::memmove(limiter_gain.data(), limiter_gain.data() + n_fo_frames, w2 * sizeof(double));
    }
}

inline ColorationTelemetry DspPipeline::snapshot_coloration_telemetry() {
    ColorationTelemetry ct;
    ct.tape_hiss_dbfs_a = tape.hiss_dbfs_a();
    ct.tube_300b_active = tube_300b.enabled;
    ct.tube_300b_os = tube_300b.os_factor;
    ct.tube_300b_recoveries = tube_300b.total_recoveries();
    ct.tube_300b_iter_exhausted = tube_300b.iter_exhausted;
    ct.pass_h2_active = pass_h2.enabled;
    ct.pass_h2_os = pass_h2.os_factor;
    ct.pultec_active = pultec.enabled;
    ct.pultec_peak_db = pultec.peak_db;
    ct.neve_1073_active = neve_1073.enabled;
    ct.neve_1073_os = neve_1073.os_factor;
    ct.neve_1073_peak_db = neve_1073.peak_db;
    ct.otl_hd820_active = otl_hd820.enabled;
    ct.otl_hd820_peak_db = otl_hd820.peak_db;
    ct.otl_hd820_h2_pct_fs = 50.0 * std::abs(otl_hd820.h2.c2);
    ct.otl_hd820_os = otl_hd820.h2.delay ? 2 : 1;
    ct.otl_hd820_delay_frames = otl_hd820.h2.delay * r2_u;
    if (dac.enabled) {
        ct.r2r_model = r2r::models[dac.p.id].id;
        ct.r2r_mode = dac.p.nos ? "nos" : "os";
        ct.r2r_bits = r2r::models[dac.p.id].bits;
        ct.r2r_os = dac.ticks;
        ct.r2r_mix = dac.p.mix;
        ct.r2r_tolerance = dac.p.tol;
        ct.r2r_output_stage = dac.p.out;
        for (const auto& c : dac.ch) {
            ct.r2r_dnl_max_lsb = std::max(ct.r2r_dnl_max_lsb, c.ladder.dnl_max);
            ct.r2r_inl_max_lsb = std::max(ct.r2r_inl_max_lsb, c.ladder.inl_max);
            ct.r2r_overloads += c.ladder.overloads;
            ct.r2r_recoveries += c.recoveries;
        }
    }
    ct.r2r_active = dac.enabled;
    ct.r2r_internal_rate = dac.enabled ? dac.fd : 0;
    ct.r2r_delay_frames = d_dac_ana * r2_u;
    ct.shellac_active = shellac.enabled;
    if (shellac.enabled) {
        ct.shellac_model = cfg.shellac.model;
        ct.shellac_delay_frames = shellac.delay * r2_u;
        ct.shellac_peak_db = shellac.peak_db;
        ct.shellac_makeup_db = shellac.makeup_db;
        ct.shellac_recoveries = shellac.recoveries;
    }
    ct.turntable_active = turntable.enabled;
    ct.turntable_model = turntable.enabled ? turntable.model_str : "off";
    ct.turntable_mix = turntable.enabled ? turntable.mix : 0.0;
    ct.turntable_groove = turntable.enabled ? turntable.groove : 0.0;
    ct.turntable_crosstalk = turntable.enabled ? turntable.crosstalk : 0.0;
    ct.turntable_subsonic = turntable.enabled ? turntable.subsonic : 0;
    ct.turntable_radius_mm = turntable.enabled ? turntable.radius_mm : 0.0;
    ct.turntable_tracking_error_deg = turntable.tracking_error_deg;
    ct.turntable_velocity_mps = turntable.enabled ? turntable.velocity_mps : 0.0;
    ct.turntable_os = turntable.enabled ? turntable.os_factor : 1;
    ct.turntable_internal_rate = turntable.enabled ? turntable.internal_rate : F_ana;
    ct.turntable_wet_delay_frames = d_wet_ana * r2_u;
    ct.turntable_wow_delay_frames = d_wow_ana * r2_u;
    ct.turntable_delay_frames = tt_total_delay_ana * r2_u;
    ct.turntable_wet_norm = turntable.enabled ? static_cast<double>(turntable.K_w) : 1.0;
    ct.turntable_mix_norm = turntable.enabled ? static_cast<double>(turntable.K_m) : 1.0;
    ct.turntable_peak_db = turntable.enabled ? turntable.peak_db : 0.0;
    ct.turntable_peak_method = turntable.enabled ? turntable.peak_method : "identity";
    ct.turntable_max_pole_radius = turntable.enabled ? turntable.max_pole_radius : 0.0;
    ct.turntable_defects = tt_addon.defects_level;
    ct.turntable_wow = tt_addon.wow_level;
    ct.turntable_entropy_source = tt_addon.entropy_source;
    ct.turntable_seed_fixed = tt_addon.seed_fixed;
    ct.turntable_defects_internal_rate = tt_addon.defects_on ? turntable.internal_rate : 0;
    ct.turntable_defects_decimator_delay_frames = tt_addon.defects_on ? (static_cast<uint64_t>(tt_addon.decimator_delay) * r2_u) : 0ULL;
    ct.turntable_wow_target_wrms_pct = tt_addon.wow_on ? tt_addon.mod->target_wrms_pct : 0.0;
    ct.turntable_wow_max_excursion_frames = tt_addon.wow_on ? (tt_addon.max_excursion_frames * static_cast<double>(r2)) : 0.0;
    ct.turntable_surface_target_valid = tt_addon.defects_on;
    ct.turntable_surface_target_dbfs_a = tt_addon.defects_on ? brand_dsp::tt_ext::pvc_target_dbfs_a(tt_addon.defects_level) : 0.0;
    if (tt_addon.defects_on) {
        ct.turntable_crackle_count = tt_addon.noise[0]->dust.counts[0];
        ct.turntable_tick_count    = tt_addon.noise[0]->dust.counts[1];
        ct.turntable_pop_count     = tt_addon.noise[0]->dust.counts[2];
        ct.turntable_spot_count    = tt_addon.noise[0]->dust.counts[3];
    }
    ct.turntable_wow_recoveries = tt_addon.wow_recoveries();
    ct.turntable_tracing_recoveries = turntable.enabled ? turntable.total_recoveries() : 0ULL;
    ct.turntable_echo_recoveries = tt_addon.echo_recoveries();
    ct.turntable_vtf_recoveries = tt_addon.vtf_recoveries();
    ct.turntable_recoveries =
        ct.turntable_tracing_recoveries +
        ct.turntable_wow_recoveries + ct.turntable_echo_recoveries + ct.turntable_vtf_recoveries;
    ct.field_active = field_fir.enabled;
    if (field_fir.enabled) {
        ct.field_peak_db = field_fir.peak_db;
        ct.field_delay_input_frames = field_fir.delay;
        ct.field_recoveries = field_fir.recoveries();
    }
    const brir::Stage& room = surround.enabled ? surround : brir;
    ct.brir_active = room.enabled;
    if (room.enabled) {
        ct.brir_room = room.params.room;
        ct.brir_head = (room.params.room == "custom") ? "" : room.params.head;
        ct.brir_wav = (room.params.room == "custom") ? room.params.wav_file : "";
        ct.brir_channels = room.src_channels;
        ct.brir_sources = room.mat.from.size();
        ct.brir_taps = static_cast<uint64_t>(room.ir_len);
        ct.brir_mix = room.params.mix;
        ct.brir_ambience = room.params.ambience;
        ct.brir_angle_valid = (room.params.room != "custom");
        ct.brir_angle_deg = room.params.angle;
        ct.brir_delay_frames = surround.enabled ? surround.delay * static_cast<uint64_t>(L) : d_brir_ana * r2_u;
        ct.brir_tail_frames = brir_tail_out;
        ct.brir_partition = static_cast<uint64_t>(room.mat.P);
        ct.brir_norm_db = room.norm_db;
        ct.brir_ic_valid = room.ic_valid && (room.params.ambience > 0.0);
        ct.brir_ic_1khz = ct.brir_ic_valid ? room.ic_1khz : 0.0;
        ct.brir_recoveries = room.mat.recoveries;
    }
    ct.loudness_match_active = loud_req;
    if (loud_req) {
        ct.loudness_dsp_auto_gain = cfg.loudness.dsp_auto_gain;
        ct.loudness_track_mode = cfg.loudness.track_mode();
        ct.loudness_target_valid = (ct.loudness_track_mode != "off");
        ct.loudness_target_lufs = cfg.loudness.target_lufs;
        ct.loudness_basis_lufs_valid = cfg.loudness.basis_lufs.has_value();
        ct.loudness_basis_lufs = cfg.loudness.basis_lufs.value_or(0.0);
        ct.loudness_basis_tp_valid = cfg.loudness.basis_tp_dbtp.has_value();
        ct.loudness_basis_tp_dbtp = cfg.loudness.basis_tp_dbtp.value_or(0.0);
        ct.loudness_track_gain_db = cfg.loudness.track_gain_db;
        ct.loudness_dsp_gain_db = auto_gain.dsp_gain_db;
        ct.loudness_total_gain_db = auto_gain.dsp_gain_db + cfg.loudness.track_gain_db;
        ct.loudness_clip_capped = cfg.loudness.clip_capped();
        ct.loudness_dsp_limited = auto_gain.limited;
        ct.loudness_residual_db = auto_gain.residual_db;
    }
    ct.proof_active_frames = proof.active_frames;
    ct.proof_delay_frames = proof_delay_out;
    ct.proof_peak_reduction_db = proof.peak_reduction_db();
    ct.coloration_peak_db = coloration_peak_db;
    ct.coloration_delay_frames = coloration_os_delay_out + limiter_delay_out;
    ct.limiter_peak_reduction_db = proof.enabled ? proof.combined_peak_reduction_db() : limiter.peak_reduction_db();
    ct.limiter_active_frames = proof.enabled ? proof.combined_active_frames : limiter.active_frames;
    ct.nonfinite_recoveries =
        tube_300b.total_recoveries() + pass_h2.total_recoveries() +
        pultec.total_recoveries() + neve_1073.total_recoveries() +
        otl_hd820.total_recoveries() + ct.shellac_recoveries + ct.turntable_recoveries +
        limiter.nonfinite_recoveries + ct.r2r_recoveries + ct.brir_recoveries + ct.field_recoveries +
        input_nonfinite_recoveries;
    ct.analog_two_stage = split;
    ct.analog_rate = F_ana;
    ct.analog_route_reason = analog_route_reason;
    ct.stage1_ratio = r1;
    ct.stage2_ratio = r2;
    ct.requested_taps = static_cast<uint64_t>(cfg.taps);
    ct.stage1_actual_taps = static_cast<uint64_t>(up.N);
    ct.stage1_taps_per_phase = static_cast<uint64_t>(up.M);
    ct.stage1_delay_input_frames = static_cast<uint64_t>(up.delay_in_samples);
    ct.input_conv_delay_input_frames = linear_delay_in();
    ct.stage2_taps = static_cast<uint64_t>(stage2.num_taps);
    ct.stage2_delay_frames = d_stage2_out;
    ct.stage2_passband_hz = split ? 80000 : 0;
    ct.stage2_stopband_hz = split ? 96000 : 0;
    ct.stage2_stopband_target_db = split ? 180 : 0;
    ct.analog_delay_frames = d_analog_total_ana * r2_u;
    ct.limiter_delay_frames = limiter_delay_out;
    ct.total_delay_frames = total_delay_out;
    ct.tube_300b_full_scale_w = tube_300b.enabled ? tube_300b.full_scale_watts() : 0.0;
    ct.tube_300b_opt_active = tube_300b.enabled;
    ct.tube_300b_opt_peak_db = tube_300b.enabled ? tube_300b.opt_peak_db : 0.0;
    ct.pultec_tube_active = pultec.enabled;
    ct.pultec_tube_os = pultec.network_ratio;
    ct.pultec_tube_delay_frames = d_pultec_ana * r2_u;
    ct.pultec_tube_recoveries = pultec.tube_recoveries();
    ct.turntable_preecho_active = tt_addon.preecho_on;
    ct.turntable_postecho_active = tt_addon.preecho_on;
    ct.turntable_preecho_delay_frames = static_cast<uint64_t>(tt_addon.echo_T) * r2_u;
    ct.turntable_bleed_filter_delay_frames = static_cast<uint64_t>(tt_addon.echo_K) * r2_u;
    ct.turntable_echo_analog_frames = d_echo_ana;
    ct.turntable_echo_buffer_bytes = static_cast<uint64_t>(tt_addon.echo_buffer_bytes());
    ct.turntable_tracing_active = turntable.enabled && turntable.mix > 0.0;
    ct.turntable_tip_radius_um = ct.turntable_tracing_active ? turntable.tip_radius_um : 0.0;
    ct.turntable_warp_vtf_active = tt_addon.vtf_on;
    ct.turntable_arm_hz = tt_addon.arm_hz();
    ct.turntable_vtf_peak_abs_db = tt_addon.vtf_peak_abs_db();
    ct.limiter_true_peak_os = proof.enabled ? 8 : (limiter.true_peak_4x ? 4 : 1);
    ct.emitted_output_frames = emitted_out_frames_tel;
    ct.fft_threads = up.omp_team_size;
    ct.first_output_valid = first_output_valid_tel;
    ct.first_output_ms = first_output_ms_tel;
    ct.steady_rt_valid = steady_rt_valid_tel;
    ct.steady_realtime_factor = steady_rt_tel;
    ct.dsp_realtime_factor = (recent_busy_s > 1e-9) ? recent_audio_s / recent_busy_s : 0.0;
    ct.tel_seq = ++tel_seq_counter;
    ct.tel_mono_ms = steady_mono_ms();
    ct.tel_state = tel_state_str;
    return ct;
}
