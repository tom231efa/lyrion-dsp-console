#pragma once

#include "config_cache.hpp"
#include "peq_convolver.hpp"
#include <string>

// Sample-rate layout of the pipeline: which rate the colouration stages run at and how the ratio is split.
// Kept apart from DspPipeline so that queries such as --tail can answer without building the filters.
struct RatePlan {
    int L = 1;
    int out_rate = 0;
    int r1 = 1;
    int r2 = 1;
    int F_ana = 0;
    bool any_analog = false;
    std::string reason = "inactive";
};

inline RatePlan plan_rates(const UpsamplerConfig& cfg) {
    RatePlan p;
    p.L = std::max(1, cfg.ratio);
    p.out_rate = cfg.in_rate * p.L;
    p.r1 = p.L;
    p.F_ana = p.out_rate;

    const bool dac_req = cfg.dac_params.mix > 0.0;
    const bool own_nos = dac_req && cfg.dac_params.nos;
    const bool pultec_req = cfg.pultec_on && (
        cfg.pultec_lf_boost > 5e-6 || cfg.pultec_lf_atten > 5e-6 ||
        cfg.pultec_hf_boost > 5e-6 || cfg.pultec_hf_atten > 5e-6);
    const bool tt_req = cfg.turntable_on && (
        cfg.turntable_mix > 1e-9 || cfg.turntable_crosstalk > 1e-9 ||
        cfg.turntable_subsonic == 1 || cfg.turntable_defects > 1e-9 || cfg.turntable_wow > 1e-9);
    const bool tape_req = cfg.tape_on && cfg.tape_mix > 1e-9;
    p.any_analog = !cfg.shellac.model.empty() || tape_req || tt_req || pultec_req || dac_req || cfg.brir.active() ||
        (cfg.neve_1073_on && cfg.neve_1073_mix > 1e-9) ||
        (cfg.pass_h2_on && cfg.pass_h2_level > 1e-9) ||
        (cfg.tube_300b_on && cfg.tube_300b_mix > 1e-9);
    if (dac_req && (tt_req || tape_req || cfg.voicing != VoicingMode::WTA_REF ||
        (!own_nos && cfg.window == "nos") ||
        (own_nos && std::any_of(std::begin(cfg.mojo2_eq), std::end(cfg.mojo2_eq), [](int x) { return x != 0; })))) {
        throw std::invalid_argument("Invalid --r2r-dac conflict with turntable, tape, voicing, NOS window, or NOS+Mojo2");
    }
    if (!p.any_analog) return p;

    if (p.out_rate <= 192000) {
        p.reason = "at_or_below_192k";
    } else if (cfg.window == "nos" && !own_nos) {
        p.reason = "nos_single_stage";
    } else {
        p.reason = "incompatible_ratio";
        for (int cand_f : {192000, 176400}) {
            if (cand_f % cfg.in_rate != 0 || p.out_rate % cand_f != 0) continue;
            const int a = cand_f / cfg.in_rate;
            const int b = p.out_rate / cand_f;
            if ((a == 1 || a == 2 || a == 4 || a == 8 || a == 16) && (b == 2 || b == 4) && a * b == p.L) {
                p.F_ana = cand_f;
                p.r1 = a;
                p.r2 = b;
                p.reason = "split";
                break;
            }
        }
    }
    return p;
}

// Input frames a room correction keeps ringing after the last one.
inline size_t correction_tail_frames(const std::string& wav, int target_fs) {
    std::error_code unknown;
    if (wav.empty() || !std::filesystem::exists(wav, unknown)) return 0;
    SF_INFO info{};
    std::vector<double> raw;
    if (!StereoInputConvolver::read_room(wav, info, raw).empty()) return 0; // init() ignores the file
    const size_t frames = static_cast<size_t>(info.frames);
    if (info.samplerate == target_fs) return frames - 1;
    const auto r = StereoInputConvolver::resampled_length(frames, info.samplerate, target_fs);
    return r.len + r.pad - 1;
}

// The rate at which a stereo track would be in the room that more channels are in at the input.
inline int stereo_room_rate(const UpsamplerConfig& cfg) {
    UpsamplerConfig stereo = cfg;
    stereo.brir = cfg.surround;
    return plan_rates(stereo).F_ana;
}

// Output frames a room keeps ringing after the last input sample.
inline uint64_t tail_output_frames(const UpsamplerConfig& cfg) {
    const RatePlan plan = plan_rates(cfg);
    if (cfg.surround.active()) {
        return static_cast<uint64_t>(brir::Surround::tail_length(cfg.surround, cfg.in_rate, stereo_room_rate(cfg), cfg.brir_dir)) * static_cast<uint64_t>(plan.L);
    }
    if (!cfg.brir.active()) {
        return static_cast<uint64_t>(correction_tail_frames(cfg.conv_wav, cfg.in_rate)) * static_cast<uint64_t>(plan.L);
    }
    return static_cast<uint64_t>(brir::tail_length(cfg.brir, plan.F_ana, cfg.brir_dir)) * static_cast<uint64_t>(plan.r2);
}
