#pragma once

#include "pcm_input.hpp"
#include "loudness_eval.hpp"
#include "rate_plan.hpp"
#include "style_response.hpp"
#include "telemetry.hpp"

// The stages from the tape up to the room.
struct Coloration {
    brand_dsp::AnalogTape tape;
    brand_dsp::ShellacStage shellac;
    brand_dsp::TurntableStage turntable;
    brand_dsp::tt_ext::TurntableAddon tt_addon;
    brand_dsp::Neve1073 neve_1073;
    brand_dsp::PultecEQP1A pultec;
    brand_dsp::Tube300B tube_300b;
    brand_dsp::PassH2 pass_h2;
};

struct HeadphoneStages {
    brand_dsp::ExtendedCrossfeed xfeed;
    brand_dsp::OtlHd820 otl_hd820;
};

struct DspPipeline : Coloration, HeadphoneStages {
    UpsamplerConfig cfg;
    UpsamplerConfig cfg1;

    int L = 1;
    int out_rate = 44100;
    int r1 = 1;
    int r2 = 1;
    int F_ana = 44100;
    bool split = false;
    bool dac_req = false;
    bool brir_req = false;
    bool loud_req = false;
    bool special_win = false;
    bool any_analog = false;
    bool any_new_coloration = false;
    bool limiter_on = false;
    bool use_min_peq = false;
    bool cache_hit = false;
    size_t B = 4096;

    double design_ms = 0.0;
    double min_peq_peak_db = 0.0;
    double coloration_peak_db = 0.0;
    double front_boost_db = 0.0;    // of the stages at the input rate
    double passband_boost_db = 0.0; // of all stages
    double eff_headroom_db = -4.5;
    double headroom_lin = 1.0;
    double post_gain_lin = 1.0;
    double rail = 1.0;
    loudness::AutoGainResult auto_gain{};
    StyleLevels style{};

    std::string analog_route_reason = "inactive";
    std::string active_shaper = "none";

    brand_dsp::LinkwitzTransform linkwitz;
    brand_dsp::RmeLoudness rme_loudness;
    tonal::QuartetSubsonicHPF quartet_lf;
    std::vector<BiquadFilter> peq_chain;
    StereoInputConvolver channel_peq; // in front of stages that mix the channels; otherwise it is a part of input_conv
    field::Stage field_fir;
    StereoInputConvolver input_conv;
    std::optional<tonal::Redbook> deemph_l;
    std::optional<tonal::Redbook> deemph_r;
    brir::Surround surround; // in front of everything else
    std::vector<double> front_buf[2]; // one planar channel of a block each
    PolyphaseUltraSincWTA up;
    brand_dsp::Stage2Upsampler stage2;
    r2r::R2RDacStage dac;
    alignas(128) voice::Bank<4> mojo2_eqL;
    alignas(128) voice::Bank<4> mojo2_eqR;
    alignas(128) voice::Bank<4> iir_vL;
    alignas(128) voice::Bank<4> iir_vR;
    brir::Stage brir;
    // Shortly before a join: those stages once more without their noise, what that adds to a block, and
    // what the room remembers of it.
    std::unique_ptr<Coloration> without_hiss;
    std::unique_ptr<HeadphoneStages> quiet_phones;
    std::vector<double> hiss_alone;
    brir::Matrix::Past hiss_past;
    brand_dsp::StereoPeakLimiter limiter;
    loudness::OutputProof proof;
    std::vector<double> limiter_gain; // previous proof.W frames followed by this block
    std::vector<double> chan_buf[2]; // one planar channel each while two threads run the analog stages

    uint64_t total_delay_in = 0;
    uint64_t d_tape_ana = 0;
    uint64_t d_neve_ana = 0;
    uint64_t d_pultec_ana = 0;
    uint64_t d_tube_ana = 0;
    uint64_t d_pass_ana = 0;
    uint64_t d_brir_ana = 0;
    uint64_t downstream_after_tt_ana = 0;
    uint64_t d_echo_ana = 0;
    uint64_t d_wow_ana = 0;
    uint64_t d_wet_ana = 0;
    uint64_t tt_total_delay_ana = 0;
    uint64_t d_dac_ana = 0;
    uint64_t d_analog_total_ana = 0;
    uint64_t r2_u = 1;
    uint64_t d_stage2_out = 0;
    uint64_t limiter_delay_out = 0;
    uint64_t proof_delay_out = 0;
    uint64_t coloration_os_delay_out = 0;
    uint64_t d_post_out = 0;
    uint64_t total_delay_out = 0;
    uint64_t brir_tail_out = 0;
    uint64_t brir_fade_len = 0;
    uint64_t priming_end_out = 0; // blocks ending at or before this output frame only fill the upsampler history
    uint64_t priming_refill_out = 0; // output frames after them that fill the later stages; 0 = no such shortcut
    bool quiet_prefix = true;
    int64_t dac_matters_from = 0; // nothing before it can be heard of the R-2R model
    bool joined_start = false, joined_end = false; // the neighbouring track's audio surrounds this one
    pcm_in::EdgeLevel edge_level;
    uint64_t edge_in = 0, edge_out = 0; // output frames of the neighbouring tracks that are put out as well

    uint64_t emitted_out_frames_tel = 0;
    uint64_t input_nonfinite_recoveries = 0;
    bool first_output_valid_tel = false;
    double first_output_ms_tel = 0.0;
    bool steady_rt_valid_tel = false;
    double steady_rt_tel = 0.0;
    double recent_audio_s = 0.0; // emitted audio and the time it took, both fading out over about 20 s of audio
    double recent_busy_s = 0.0;
    uint64_t tel_seq_counter = 0;
    std::string tel_state_str = "running";

    int init(const UpsamplerConfig& in_cfg) {
        cfg = in_cfg;
        quiet_prefix = true;
        dac_req = cfg.dac_params.mix > 0.0;
        brir_req = cfg.brir.active();
        const bool any_room = brir_req || cfg.surround.active();
        loud_req = cfg.loudness.active();
        // An R-2R converter takes the samples as they are; what it has of a digital filter is its own.
        special_win = dac_req || PolyphaseUltraSincWTA::is_special_window(cfg.window);
        // Keep the order of FFT sums fixed in front of the 78. A change of partition can otherwise
        // become a different 32-bit sample after the narrow resonances. Split the player itself as requested.
        const bool record = !cfg.shellac.model.empty();
        if (record) shellac.block = std::bit_floor(cfg.block_size);
        const size_t req_block_cap = record ? 4096 : cfg.block_size;
        const auto pre_plan = compute_layout(cfg.taps, cfg.ratio, req_block_cap);
        if (!special_win && cfg.ratio > 1 && has_fir_voicing(cfg.voicing)) {
            const size_t min_taps_needed = static_cast<size_t>(1024) * static_cast<size_t>(cfg.ratio) + 1;
            if (pre_plan.N < min_taps_needed) {
                std::cerr << "Invalid --taps for FIR voicing at ratio " << cfg.ratio
                          << " (need actual taps >= " << min_taps_needed
                          << ", got " << pre_plan.N << ")\n";
                return 2;
            }
        }

        const RatePlan rates = plan_rates(cfg);
        L = rates.L;
        out_rate = rates.out_rate;
        r1 = rates.r1;
        r2 = rates.r2;
        F_ana = rates.F_ana;
        any_analog = rates.any_analog;
        analog_route_reason = rates.reason;
        split = (r2 != 1);

        cfg1 = cfg;
        if (dac_req) cfg1.window = "nos";
        if (split) {
            if (cfg1.window == "wta") {
                cfg1.window = (L >= 16 && pre_plan.N <= 1048576ULL) ? "q20" : "p20";
            }
            cfg1.ratio = r1;
            if (!special_win) {
                cfg1.taps = std::max<size_t>(26368ULL, pre_plan.N / static_cast<size_t>(r2));
            }
        }
        const auto plan1 = compute_layout(cfg1.taps, r1, req_block_cap);
        B = (special_win || r1 <= 1)
            ? std::bit_floor(std::clamp<size_t>(req_block_cap, 64, 16384))
            : plan1.B;
        // The converter's own filter needs no partition buffering. Start it sooner, leaving
        // the partition sizes of any other convolvers alone.
        if (dac_req && !cfg.dac_params.nos && !any_room && !cfg.field.active() && cfg.conv_wav.empty() &&
            cfg.peq_file.empty() && cfg.quartet_eq == tonal::Gains{} && cfg.quartet_hf == "off" && cfg.deemph != DeemphMode::Linear) {
            B = std::min<size_t>(B, r1 == 1 ? 8192 : 4096);
        }
        cfg.block_size = B;
        cfg1.block_size = B;

        if (cfg.threads > 0) omp_set_num_threads(cfg.threads);
        fftw_init_threads();

        if (cfg.linkwitz_on) {
            linkwitz.configure(static_cast<double>(cfg.in_rate), cfg.lt_f0, cfg.lt_q0, cfg.lt_fp, cfg.lt_qp);
        }
        if (cfg.rme_loudness_on) {
            rme_loudness.configure(
                static_cast<double>(cfg.in_rate), cfg.rme_iso226,
                cfg.rme_bass_db, cfg.rme_treble_db, cfg.rme_ref_db, cfg.rme_vol_db,
                cfg.volume_file, cfg.volume_squeezeplay
            );
        }

        const bool several = cfg.pair != UpsamplerConfig::Pair::Only;
        std::array<std::vector<double>, 2> fir;
        StereoInputConvolver::OtherPairs others{{}, cfg.pair == UpsamplerConfig::Pair::Other};
        bool stereo_fir = false;
        if (std::error_code unknown; !cfg.peq_file.empty() && fs::exists(cfg.peq_file, unknown)) {
            const auto specs = load_peq_file(cfg.peq_file, static_cast<double>(cfg.in_rate));
            for (const auto& s : specs) {
                BiquadFilter bf;
                bf.configure(s, static_cast<double>(cfg.in_rate));
                peq_chain.push_back(bf);
            }
            if (!peq_chain.empty()) {
                const bool stereo = std::any_of(peq_chain.begin(), peq_chain.end(), [](const auto& bf) { return (bf.channels & 3) != 3; });
                const auto chain_of = [&](int channel) {
                    auto chain = peq_chain;
                    std::erase_if(chain, [channel](const auto& bf) { return !(bf.channels & channel); });
                    return chain;
                };
                bool peq_works = true;
                if (cfg.peq_mode == "linear") {
                    stereo_fir = stereo;
                    fir[0] = build_linear_phase_peq_fir(chain_of(1), static_cast<double>(cfg.in_rate));
                    fir[1] = stereo ? build_linear_phase_peq_fir(chain_of(2), static_cast<double>(cfg.in_rate)) : fir[0];
                    if (several) others.fir = build_linear_phase_peq_fir(chain_of(4), static_cast<double>(cfg.in_rate));
                } else {
                    use_min_peq = true;
                    std::vector<brand_dsp::BQLd> peq_secs;
                    peq_secs.reserve(peq_chain.size());
                    for (const auto& bf : peq_chain) {
                        peq_secs.push_back({bf.b0, bf.b1, bf.b2, bf.a1, bf.a2, 0.0L, 0.0L});
                    }
                    for (const auto& sec : peq_secs) {
                        const auto radius = brand_dsp::biquad_pole_radius_ld(sec);
                        if (!std::isfinite(sec.b0 + sec.b1 + sec.b2) || !(radius < 1.0L - 1e-9L)) peq_works = false;
                    }
                    for (const int channel : {1, 2, 4}) {
                        if (!peq_works || (channel == 2 && !stereo) || (channel == 4 && !several)) continue;
                        min_peq_peak_db = std::max(min_peq_peak_db,
                                                   compute_min_peq_peak_db(chain_of(channel), specs, static_cast<double>(cfg.in_rate)));
                    }
                }
                // Bands may ring for ever, or be fine one by one and add up to more gain than a number can hold.
                const auto adds_up = [](const std::vector<double>& taps) { return std::isfinite(std::accumulate(taps.begin(), taps.end(), 0.0)); };
                if (!peq_works || !std::isfinite(min_peq_peak_db) || !adds_up(fir[0]) || !adds_up(fir[1]) || !adds_up(others.fir)) {
                    std::cerr << "hyper-sinc: PEQ is not stable or its gains add up to infinity, ignoring the file\n";
                    peq_chain.clear();
                    fir = {};
                    others.fir = {};
                    stereo_fir = use_min_peq = false;
                    min_peq_peak_db = 0.0;
                }
            }
        }

        if (stereo_fir && (cfg.field.xtc_on() || cfg.field.stereo_on())) {
            channel_peq.init({}, std::exchange(fir, {}), cfg.in_rate, B);
            stereo_fir = false;
        }
        const auto add_fir = [&](const std::vector<double>& more) {
            fir[0] = StereoInputConvolver::linear_convolve_1d(fir[0], more);
            fir[1] = stereo_fir ? StereoInputConvolver::linear_convolve_1d(fir[1], more) : fir[0];
            if (several) others.fir = StereoInputConvolver::linear_convolve_1d(others.fir, more);
        };
        const auto quartet_fir = tonal::build_linear_phase_quartet_fir(
            static_cast<double>(cfg.in_rate),
            cfg.quartet_eq,
            cfg.deemph == DeemphMode::Linear,
            cfg.quartet_strict,
            cfg.quartet_hf
        );
        if (!quartet_fir.empty()) add_fir(quartet_fir);
        quartet_lf.configure(static_cast<double>(cfg.in_rate), cfg.quartet_lf);
        if (r1 <= 1 && has_fir_voicing(cfg.voicing)) {
            add_fir(PolyphaseUltraSincWTA::build_voicing_fir(static_cast<double>(cfg.in_rate), cfg.voicing, 1));
        }
        input_conv.init(cfg.conv_wav, fir, cfg.in_rate, B, several ? &others : nullptr);
        field_fir.configure(cfg.field, cfg.in_rate, B, std::max(1, omp_get_max_threads()));

        if (cfg.deemph == DeemphMode::Minimum) {
            deemph_l.emplace(static_cast<long double>(cfg.in_rate));
            deemph_r.emplace(static_cast<long double>(cfg.in_rate));
        }

        up.init(cfg1, design_ms, cache_hit);
        if (up.B != B) {
            throw std::runtime_error("Internal block-size mismatch between planner and Stage 1 engine");
        }
        style = style_levels(up, cfg1);
        up.style_stopband_db = style.stopband_db;

        stage2.configure(F_ana, r2);
        dac.configure(cfg.dac_params, cfg.in_rate, F_ana);

        mojo2_eqL = voice::mojo2_tone(
            static_cast<long double>(F_ana),
            cfg.mojo2_eq[0], cfg.mojo2_eq[1], cfg.mojo2_eq[2], cfg.mojo2_eq[3],
            cfg.mojo2_fit
        );
        mojo2_eqR = mojo2_eqL;
        iir_vL = voice::iir_profile(static_cast<long double>(F_ana), to_iir_mode(cfg.voicing));
        iir_vR = iir_vL;

        if (cfg.tape_on) {
            tape.configure(static_cast<double>(F_ana), cfg.tape_drive, cfg.tape_sat,
                           cfg.tape_width, cfg.tape_mix, cfg.tape_asym, cfg.tape_speed_ips, cfg.turntable_seed);
        }
        xfeed.configure(cfg.crossfeed, static_cast<double>(F_ana));
        if (cfg.pultec_on) {
            pultec.configure(static_cast<double>(F_ana),
                             cfg.pultec_lf_freq, cfg.pultec_lf_boost, cfg.pultec_lf_atten,
                             cfg.pultec_hf_freq, cfg.pultec_hf_boost, cfg.pultec_hf_bw,
                             cfg.pultec_hf_atten_freq, cfg.pultec_hf_atten);
        }
        if (cfg.otl_hd820_on) {
            otl_hd820.configure(static_cast<double>(F_ana), cfg.otl_r_out, cfg.otl_chamber_pct, cfg.otl_load);
        }
        if (cfg.neve_1073_on) {
            neve_1073.configure(static_cast<double>(F_ana), cfg.neve_1073_drive, cfg.neve_1073_mix, 1.0);
        }
        if (cfg.tube_300b_on) {
            tube_300b.configure(static_cast<double>(F_ana), cfg.tube_300b_drive, cfg.tube_300b_mix,
                                brand_dsp::tt_ext::acquire_entropy(true, cfg.turntable_seed).seed);
        }
        if (!cfg.shellac.model.empty()) shellac.configure(F_ana, cfg.shellac, cfg.turntable_seed);
        if (cfg.turntable_on) {
            turntable.configure(static_cast<double>(F_ana), cfg.turntable_model,
                                cfg.turntable_mix, cfg.turntable_groove, cfg.turntable_crosstalk,
                                cfg.turntable_subsonic, cfg.turntable_defects > 1e-9, cfg.turntable_wow > 1e-9);
        }

        compute_coloration_peak_and_headroom();

        if (tape.enabled) tape.set_drive_ref(headroom_lin);
        if (shellac.enabled) shellac.set_drive_ref(headroom_lin);
        if (neve_1073.enabled) {
            neve_1073.configure(static_cast<double>(F_ana), cfg.neve_1073_drive, cfg.neve_1073_mix, headroom_lin);
        }
        if (pultec.enabled) pultec.set_drive_ref(headroom_lin);
        if (tube_300b.enabled) tube_300b.set_drive_ref(headroom_lin);
        if (turntable.enabled) turntable.set_drive_ref(headroom_lin);
        if (cfg.pass_h2_on) {
            pass_h2.configure(static_cast<double>(F_ana), cfg.pass_h2_level, cfg.pass_h2_pos, headroom_lin);
        }
        if (brir_req) {
            brir.configure(cfg.brir, F_ana, B * static_cast<size_t>(r1),
                           std::max(1, up.omp_team_size), cfg.cache_dir, cfg.brir_dir);
        }
        double room_gain = 1.0; // of a room in front of the converter; that of stereo stands behind it
        if (cfg.surround.active()) {
            const auto responses = surround.configure(cfg.surround, cfg.in_rate, stereo_room_rate(cfg), B, std::max(1, up.omp_team_size), cfg.cache_dir, cfg.brir_dir);
            if (dac.enabled) room_gain = surround.loudest(responses);
        }
        if (dac.enabled) {
            // Full scale of the file is full scale of the converter: the reserve for what stands in front of it counts, equalisers
            // and the room of more than two channels, and what is kept for the stages behind it does not.
            dac.begin_track(brand_dsp::tt_ext::acquire_entropy(true, cfg.turntable_seed).seed,
                            headroom_lin * std::pow(10.0, front_boost_db / 20.0) * room_gain * cfg.in_peak);
        }
        for (auto& x : front_buf) x.assign(B, 0.0);

        // Compute ITU-R BS.1770-4 K-weighted DSP Auto-Gain & final post-gain before releasing BRIR time IR
        // Return the player's own reserve behind the amplifiers. It can exceed 12 dB on the
        // mica machine. Only the balance, including the room, belongs to the automatic control.
        shellac.makeup_db = shellac.peak_db;
        auto_gain = loudness::compute_pipeline_dsp_auto_gain(*this, passband_boost_db - shellac.makeup_db);
        brir.release_time_ir();
        surround.release_time_ir();
        const double total_post_db = shellac.makeup_db + (loud_req ? (auto_gain.dsp_gain_db + cfg.loudness.track_gain_db) : 0.0);
        post_gain_lin = std::pow(10.0, total_post_db / 20.0);
        if (!std::isfinite(post_gain_lin) || post_gain_lin <= 0.0) {
            throw std::invalid_argument("Computed loudness post-gain is invalid");
        }

        total_delay_in = up.delay_in_samples + linear_delay_in() + surround.delay;
        d_tape_ana   = tape.enabled      ? static_cast<uint64_t>(tape.delay)          : 0ULL;
        d_neve_ana   = neve_1073.enabled ? static_cast<uint64_t>(neve_1073.dry_delay) : 0ULL;
        d_pultec_ana = pultec.enabled    ? static_cast<uint64_t>(pultec.dry_delay)    : 0ULL;
        d_tube_ana   = tube_300b.enabled ? static_cast<uint64_t>(tube_300b.dry_delay) : 0ULL;
        d_pass_ana   = pass_h2.enabled   ? static_cast<uint64_t>(pass_h2.dry_delay)   : 0ULL;
        d_brir_ana   = brir.enabled      ? static_cast<uint64_t>(brir.delay)          : 0ULL;
        downstream_after_tt_ana = d_neve_ana + d_pultec_ana + d_tube_ana + d_pass_ana + d_brir_ana + otl_hd820.h2.delay;

        shellac.origin = static_cast<int64_t>(total_delay_in) * r1;
        tape.starts_after(static_cast<int64_t>(total_delay_in) * r1);
        const uint64_t upstream_before_echo_ana = total_delay_in * static_cast<uint64_t>(r1) + d_tape_ana;
        if (turntable.enabled && (cfg.turntable_defects > 1e-9 || cfg.turntable_wow > 1e-9)) {
            tt_addon.configure(turntable, F_ana, cfg.turntable_defects, cfg.turntable_wow,
                               cfg.turntable_seed, static_cast<int64_t>(upstream_before_echo_ana),
                               !cfg.lead_in_file.empty() || !cfg.lead_out_file.empty());
        }

        any_new_coloration =
            tube_300b.enabled || pass_h2.enabled || pultec.enabled ||
            neve_1073.enabled || otl_hd820.enabled || turntable.enabled || shellac.enabled || dac_req || brir.enabled;
        const bool style_over = style.over_db > 0.0 && style.over_db + cfg.headroom_db > 0.0;
        const bool need_proof = any_room || loud_req || cfg.force_proof || style_over;
        const bool qhf_on = (tonal::quartet_hf_cutoff_hz(cfg.quartet_hf, static_cast<double>(cfg.in_rate)) > 0.0);
        // The headroom of a Linkwitz transform is that of a sine. A transient can need more than the base headroom adds.
        const bool lt_over = linkwitz.enabled && linkwitz.l1_reserve_db - linkwitz.sine_peak_db + cfg.headroom_db > 0.0;
        const bool iso226_over = cfg.rme_iso226 && rme_loudness.enabled && rme_loudness.l1_reserve_db - rme_loudness.peak_boost_db + cfg.headroom_db > 0.0;
        limiter_on = any_analog || any_room || field_fir.enabled || otl_hd820.enabled || loud_req || cfg.force_proof || qhf_on || quartet_lf.enabled || lt_over || iso226_over ||
                     style_over;
        limiter.configure(limiter_on, static_cast<double>(out_rate), rail, any_analog || any_room || field_fir.enabled || loud_req || cfg.force_proof || otl_hd820.damp_on || style_over);
        proof.configure(need_proof, out_rate, rail, limiter, B * static_cast<size_t>(L), cfg.trim_delay && any_room);
        // The last stage can only turn the gain down abruptly, so the limiter leaves nothing for it to do.
        if (need_proof) limiter.ceil_lin = proof.cap;
        if (proof.enabled) limiter_gain.assign(static_cast<size_t>(proof.W) + B * static_cast<size_t>(L), 1.0);

        d_echo_ana = tt_addon.preecho_on ? static_cast<uint64_t>(tt_addon.echo_D) : 0ULL;
        d_wow_ana  = tt_addon.wow_on     ? static_cast<uint64_t>(tt_addon.D)      : 0ULL;
        d_wet_ana  = turntable.enabled   ? static_cast<uint64_t>(turntable.dry_delay) : 0ULL;
        tt_total_delay_ana = d_echo_ana + d_wow_ana + d_wet_ana;
        d_dac_ana  = dac.enabled ? static_cast<uint64_t>(dac.delay) : 0ULL;
        d_analog_total_ana = d_tape_ana + shellac.delay + tt_total_delay_ana + downstream_after_tt_ana + d_dac_ana;

        r2_u = static_cast<uint64_t>(r2);
        d_stage2_out = static_cast<uint64_t>(stage2.delay_out);
        proof_delay_out = proof.enabled ? static_cast<uint64_t>(proof.W) : 0ULL;
        limiter_delay_out = (limiter.enabled ? static_cast<uint64_t>(limiter.W) : 0ULL) + proof_delay_out;
        coloration_os_delay_out = (shellac.delay + tt_total_delay_ana + downstream_after_tt_ana + d_dac_ana) * r2_u;
        d_post_out = d_analog_total_ana * r2_u + d_stage2_out;
        total_delay_out = total_delay_in * static_cast<uint64_t>(L) + d_post_out + limiter_delay_out;
        brir_tail_out = (brir.enabled && brir.ir_len > brir.delay)
            ? (static_cast<uint64_t>(brir.ir_len - 1 - brir.delay) * r2_u)
            : static_cast<uint64_t>(surround.tail) * static_cast<uint64_t>(L);
        brir_fade_len = (cfg.trim_delay && brir_tail_out > 0)
            ? std::min<uint64_t>(brir_tail_out, static_cast<uint64_t>(std::max(1, out_rate / 100)))
            : 0ULL;
        priming_end_out = priming_refill_out = 0;
        if (const auto memory = downstream_memory_out(); memory && cfg.trim_delay && up.fast_mode == PolyphaseUltraSincWTA::FastMode::UPOLS) {
            // One spare block lets the limiter settle: only pre-ringing that already exceeded full scale more than a
            // block before the first audible sample could still show in its gain.
            const uint64_t block = static_cast<uint64_t>(B) * static_cast<uint64_t>(L);
            priming_refill_out = ((*memory + block - 1) / block + (limiter.enabled ? 1 : 0)) * block;
            priming_end_out = total_delay_out > priming_refill_out ? total_delay_out - priming_refill_out : 0;
        }

        if (cfg.dsd_rate > 0) {
            active_shaper = "none"; // the modulator takes the samples as they are
        } else if (cfg.out_bits == 24) {
            if (cfg.shaper == "auto") {
                if (out_rate >= 352800) active_shaper = "ns768";
                else if (out_rate >= 176400) active_shaper = "ns192";
                else active_shaper = "tpdf";
            } else {
                active_shaper = cfg.shaper;
            }
        } else {
            active_shaper = "pcm32";
        }
        return 0;
    }

    void compute_coloration_peak_and_headroom() {
        const bool tt_has_linear = turntable.enabled && (turntable.wet_on || turntable.sub_on);
        if (pultec.enabled || neve_1073.enabled || tube_300b.enabled || otl_hd820.enabled || tt_has_linear || shellac.enabled) {
            std::vector<brand_dsp::LD> N_comb{1.0L}, D_comb{1.0L};
            brand_dsp::LD G_comb = 1.0L;
            const bool apart = pultec.enabled && pultec.network_ratio > 1;
            if (pultec.enabled && !apart) {
                N_comb = brand_dsp::poly_mul_ld(N_comb, pultec.N_poly);
                D_comb = brand_dsp::poly_mul_ld(D_comb, pultec.D_poly);
            }
            if (neve_1073.enabled) {
                N_comb = brand_dsp::poly_mul_ld(N_comb, neve_1073.N_poly);
                D_comb = brand_dsp::poly_mul_ld(D_comb, neve_1073.D_poly);
            }
            if (tube_300b.enabled) {
                N_comb = brand_dsp::poly_mul_ld(N_comb, tube_300b.Nm_poly);
                D_comb = brand_dsp::poly_mul_ld(D_comb, tube_300b.D_poly);
                G_comb *= tube_300b.K_mix;
            }
            if (otl_hd820.enabled) {
                N_comb = brand_dsp::poly_mul_ld(N_comb, otl_hd820.N_poly);
                D_comb = brand_dsp::poly_mul_ld(D_comb, otl_hd820.D_poly);
                G_comb *= otl_hd820.total_gain;
            }
            if (!tt_has_linear && !shellac.enabled) {
                const bool otl_only = otl_hd820.enabled && !pultec.enabled && !neve_1073.enabled && !tube_300b.enabled;
                coloration_peak_db = otl_only ? otl_hd820.peak_db
                                     : apart  ? pultec.peak_db_with(N_comb, D_comb, G_comb)
                                              : brand_dsp::rational_u_peak_db_ld(N_comb, D_comb, G_comb);
            } else {
                const auto convert = [](const auto& p) { return std::vector<double>(p.begin(), p.end()); };
                const auto n = convert(N_comb), d = convert(D_comb);
                const auto pn = convert(pultec.N_poly), pd = convert(pultec.D_poly);
                const double g2 = static_cast<double>(G_comb * G_comb);
                const auto other_power = [&](double u) {
                    double power = g2 * brand_dsp::poly_power_u(n, u * u) / brand_dsp::poly_power_u(d, u * u);
                    if (apart) {
                        const double x = brand_dsp::rate_u_squared(u, pultec.network_ratio);
                        power *= brand_dsp::poly_power_u(pn, x) / brand_dsp::poly_power_u(pd, x);
                    }
                    return power;
                };
                coloration_peak_db = shellac.enabled ? shellac.joint_peak_db(other_power)
                                                    : turntable.joint_peak_db(other_power, pultec.enabled);
                if (apart) coloration_peak_db += pultec.GRID_MARGIN_DB;
            }
        }

        const double mojo2_peak_db = brand_dsp::sos_bank_peak_db(mojo2_eqL, static_cast<double>(F_ana));
        const double iir_v_peak_db = brand_dsp::sos_bank_peak_db(iir_vL, static_cast<double>(F_ana));
        const double linkwitz_peak_db = linkwitz.enabled ? linkwitz.sine_peak_db : 0.0;
        const double rme_peak_db = rme_loudness.enabled ? rme_loudness.peak_boost_db : 0.0;

        front_boost_db =
            channel_peq.fir_peak_db + field_fir.peak_db + input_conv.fir_peak_db + min_peq_peak_db + linkwitz_peak_db +
            rme_peak_db;
        passband_boost_db = front_boost_db + mojo2_peak_db + iir_v_peak_db + coloration_peak_db + style.peak_db;

        rail = (cfg.out_bits == 24) ? (1.0 - 8.0 / 8388608.0) : (1.0 - 4.0 / 2147483648.0);
        eff_headroom_db = cfg.headroom_db - passband_boost_db;
        if (!std::isfinite(passband_boost_db) || !std::isfinite(eff_headroom_db)) {
            throw std::invalid_argument("Filter cascade has unbounded passband gain");
        }
        headroom_lin = rail * std::pow(10.0, eff_headroom_db / 20.0);
        if (!std::isfinite(headroom_lin) || headroom_lin <= 0.0) {
            throw std::invalid_argument("Computed headroom gain is invalid");
        }
    }

    // Latency of the linear-phase filters ahead of the upsampler, in input samples.
    uint64_t linear_delay_in() const noexcept { return channel_peq.linear_delay_samples + field_fir.delay + input_conv.linear_delay_samples; }

    // Latency from the input up to the room, in frames of the analogue stages.
    uint64_t delay_before_room_ana() const noexcept {
        return total_delay_in * static_cast<uint64_t>(r1) + d_analog_total_ana - d_brir_ana - otl_hd820.h2.delay;
    }

    // From this many analogue frames before a join on, both conversions have to sound the same: what the room remembers,
    // the headphone decay and at least half a second for the rest. A multiple of the frames per input frame.
    int64_t join_lead() const noexcept {
        const int64_t need = room_memory() + std::max<int64_t>(F_ana / 2, otl_hd820.decay);
        return (need + r1 - 1) / r1 * r1;
    }
    int64_t room_memory() const noexcept { return brir.enabled ? static_cast<int64_t>(brir.ir_len) : 0; }
    size_t filter_memory_in() const noexcept {
        return std::max({static_cast<size_t>(cfg.in_rate), field_fir.length, static_cast<size_t>((otl_hd820.decay + r1 - 1) / r1)});
    }
    // Input frames of the previous track that can still be heard after it: what the upsampler and the room remember, and
    // the headphone decay and at least a second for the rest. Bass filters may ring longer, and tape stays magnetised, so
    // equalisers, imported corrections, tape and worn records get all there is.
    size_t run_up(uint64_t extra_out) const noexcept {
        if (use_min_peq || channel_peq.enabled || input_conv.enabled || linkwitz.enabled || tape.enabled || shellac.enabled || tt_addon.enabled) return SIZE_MAX;
        return static_cast<size_t>(filter_memory_in() + (extra_out + L - 1) / L + up.delay_in_samples + static_cast<uint64_t>(room_memory()) / static_cast<uint64_t>(r1) + surround.ir_len + 1);
    }
    // A long room correction still plays what was heard long ago. The stages behind it only need the last of that: what the
    // filters remember, and two seconds or, if that is more, the `least` frames that are put out again. So many of the
    // `frames` of the previous track, in whole blocks, come before that and are for run_front() alone.
    size_t only_corrected(size_t frames, size_t least) const noexcept {
        const size_t last = filter_memory_in() + std::max(2 * static_cast<size_t>(cfg.in_rate), least);
        return input_conv.has_room_ir && frames > last ? (frames - last) / B * B : 0;
    }
    // For how many frames up to a join the stages run without hiss as well: while it fades out, what the room remembers, and
    // a tenth of a second for the stages in front of that.
    int64_t hush_lead() const noexcept { return room_memory() + F_ana / 8; }
    // How far ahead of the end these stages have to know of it.
    int64_t join_notice() const noexcept {
        return std::max({tt_addon.enabled ? tt_addon.join_notice(room_memory()) : 0,
                         shellac.enabled ? shellac.join_notice(room_memory()) + static_cast<int64_t>(edge_out / r2_u) : 0,
                         tape.enabled ? tape.join_notice(room_memory()) + static_cast<int64_t>(edge_out / r2_u) : 0,
                         dac.enabled ? join_lead() + static_cast<int64_t>(dac.hum.fade) * r1 : 0,
                         tube_300b.enabled ? hush_lead() + static_cast<int64_t>(edge_out / r2_u) : 0});
    }

    // Input frames to read ahead for an end that nothing follows. Each fade must be known before its stage
    // processes the last block. Only the delay up to that stage and the room decay count, not the limiter.
    size_t tube_notice() const noexcept {
        const uint64_t left = delay_before_room_ana() + brir_tail_out / r2_u;
        const int64_t hum = tube_300b.enabled ? tube_300b.ramp() - static_cast<int64_t>(left - d_pass_ana) : 0;
        const int64_t h2 = otl_hd820.h2.ramp - static_cast<int64_t>(left + d_brir_ana + otl_hd820.h2.delay);
        return static_cast<size_t>(std::max<int64_t>({0, hum, h2}) + r1 - 1) / static_cast<size_t>(r1);
    }

    // Stages driven at the original track level. The OTL follows EdgeLevel::behind and sees the actual
    // playback level, including each neighbour's relative gain, so it needs no split here.
    bool level_dependent() const noexcept {
        return dac.enabled || tape.enabled || shellac.enabled || turntable.enabled || neve_1073.enabled || pultec.enabled || tube_300b.enabled || pass_h2.enabled;
    }

    // Output frames after which everything behind the upsampler has forgotten an input sample, or nullopt when one of
    // those stages is recursive or nonlinear. Every stage added to run_analog_block() belongs in this list.
    std::optional<uint64_t> downstream_memory_out() const noexcept {
        if (mojo2_eqL.active || iir_vL.active || dac_req || tape.enabled || shellac.enabled || turntable.enabled || neve_1073.enabled ||
            pultec.enabled || tube_300b.enabled || pass_h2.enabled || otl_hd820.enabled || xfeed.enabled) {
            return std::nullopt;
        }
        return limiter_delay_out + static_cast<uint64_t>(stage2.num_taps)
             + (brir.enabled ? static_cast<uint64_t>(brir.mat.memory_frames()) * r2_u : 0ULL);
    }

    // The stages in front of the upsampler, from a block of the input to `front_buf`. With `history_only` a room correction takes
    // note of the block, and that is all.
    void run_front(double* in, bool history_only = false) {
        if (surround.enabled) surround.play(in, B, surround.mat.own);
        double *left = front_buf[0].data(), *right = front_buf[1].data();
        for (size_t i = 0; i < B; ++i) {
            left[i] = in[2 * i];
            right[i] = in[2 * i + 1];
        }
        if (deemph_l || quartet_lf.enabled || linkwitz.enabled) {
            for (size_t i = 0; i < B; ++i) {
                double &s0 = left[i], &s1 = right[i];
                if (deemph_l) {
                    s0 = static_cast<double>(deemph_l->tick(static_cast<long double>(s0)));
                    s1 = static_cast<double>(deemph_r->tick(static_cast<long double>(s1)));
                }
                if (quartet_lf.enabled) quartet_lf.process(s0, s1);
                if (linkwitz.enabled) linkwitz.process(s0, s1);
            }
        }
        rme_loudness.process_block(left, right, B, up.omp_team_size);
        if (use_min_peq) {
            const bool other = cfg.pair == UpsamplerConfig::Pair::Other;
            for (auto& bf : peq_chain) {
                if (bf.channels & (other ? 4 : 1)) bf.process_block(left, B, 0);
                if (bf.channels & (other ? 4 : 2)) bf.process_block(right, B, 1);
            }
        }
        channel_peq.process_block(left, right, up.omp_team_size);
        if (field_fir.enabled) field_fir.process_block(left, right, B);
        if (input_conv.enabled) input_conv.process_block(left, right, up.omp_team_size, history_only);
    }

    // Input-rate stages and upsampling of one block starting at output frame `fo_block_abs`. Returns false for a block
    // inside the filter delay that is trimmed anyway: it only has to enter the filter history. `in` is overwritten.
    bool render_block(double* in, double* out_ana, uint64_t fo_block_abs) {
        run_front(in);
        const bool priming = fo_block_abs + static_cast<uint64_t>(B) * static_cast<uint64_t>(L) <= priming_end_out;
        up.process_block(front_buf[0].data(), front_buf[1].data(), out_ana, priming);
        return !priming;
    }

    // For discarded blocks we still run every stateful analogue stage. If the entire prefix is
    // below the limiter threshold even with both FIR gains, only the final histories are needed.
    bool prime_output(double* in, double* out, size_t n) {
        if (!quiet_prefix || !limiter.enabled || proof.enabled || post_gain_lin != 1.0) return false;
        constexpr size_t history = brand_dsp::Stage2Upsampler::M_PHASE - 1;
        const size_t keep = split ? history + static_cast<size_t>(limiter.W) + limiter.kDetHist : limiter.hist;
        if (n <= keep) return false;
        double l1 = 0.0;
        for (double v : stage2.coef) l1 += std::abs(v);
        const double bound = limiter.ceil_lin / (std::max(1.0, l1) * limiter.det_l1 * (1.0 + 1e-10));
        for (size_t i = 0; i < 2 * n; ++i) {
            if (!(std::abs(in[i]) <= bound)) {
                quiet_prefix = false;
                return false;
            }
        }
        // At one stage only the detector and delay history survive. At two stages
        // the first 192 results may differ, but cannot limit and are flushed here.
        double* tail = in + 2 * (n - keep);
        if (split) stage2.process(tail, out, keep, up.omp_team_size);
        else out = tail;
        const size_t count = keep * static_cast<size_t>(r2);
        if (cfg.phase_invert) for (size_t i = 0; i < 2 * count; ++i) out[i] = -out[i];
        limiter.process_block(out, count, 0, 0, nullptr, up.omp_team_size);
        return true;
    }

    // Where the noise of a stage is heard, in frames of its output, which the stages behind it delay by `behind`: it fades out
    // ahead of a join and in behind it, clear of what a DSD converter gets from both tracks.
    int64_t noise_from(uint64_t fo_skip, uint64_t behind) const noexcept {
        return (static_cast<int64_t>(fo_skip + 2 * edge_in) - static_cast<int64_t>(behind * r2_u + d_stage2_out + limiter_delay_out)) / r2;
    }
    int64_t noise_until(uint64_t fo_end, uint64_t behind) const noexcept {
        return (static_cast<int64_t>(fo_end) - static_cast<int64_t>(behind * r2_u + d_stage2_out + limiter_delay_out)) / r2 - static_cast<int64_t>(2 * edge_out / r2_u);
    }
    bool hiss_meets_join() const noexcept { return (tape.hisses() || shellac.hisses() || (tube_300b.enabled && tube_300b.noisy)) && (joined_end || edge_out > 0); }
    template <class First, class... Then>
    void for_each_channel(double* frames, size_t count, First&& first, Then&&... then);
    void run_analog_block(double* buf_ana, size_t n_ana_frames, uint64_t ana_block_abs,
                          uint64_t fo_skip_abs, std::optional<uint64_t> fo_end_abs);
    void run_coloration(double* buf_ana, size_t n_ana_frames, uint64_t ana_block_abs,
                        uint64_t fo_skip_abs, std::optional<uint64_t> fo_end_abs);
    void run_final_protect(double* buf_fo, size_t n_fo_frames, uint64_t fo_block_abs,
                           uint64_t fo_skip_abs, std::optional<uint64_t> fo_end_abs,
                           size_t tel_start, size_t tel_end);
    ColorationTelemetry snapshot_coloration_telemetry();
};
