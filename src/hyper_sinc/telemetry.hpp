#pragma once

#include "upsampler_wta.hpp"
#include <atomic>
#include <condition_variable>
#include <fcntl.h>
#include <mutex>
#include <sstream>
#include <thread>
#include <unistd.h>

inline bool write_wav_header(FILE* out, int sample_rate, int bits) {
    // Unknown-length streaming RIFF/WAVE marker (0xFFFFFFFF) required by Squeezelite pcm.c
    // so continuous streams > 2 GiB (e.g. > 5m49s at 768kHz/32-bit) never terminate early.
    // The JUNK chunk pads the header to 72 bytes, a whole number of 24- and 32-bit frames: Squeezelite 2.0 drops
    // the rest of the track when a frame straddles the end of its stream buffer after the server has disconnected.
    uint32_t data_bytes = 0xFFFFFFFFu;
    uint32_t riff_size = 0xFFFFFFFFu;
    uint16_t audio_fmt = 1;
    uint16_t channels = 2;
    uint16_t block_align = static_cast<uint16_t>(channels * (bits / 8));
    uint32_t byte_rate = static_cast<uint32_t>(sample_rate) * block_align;
    uint16_t bps = static_cast<uint16_t>(bits);
    uint32_t fmt_size = 16;
    uint32_t sr = static_cast<uint32_t>(sample_rate);

    bool ok = true;
    ok = ok && (std::fwrite("RIFF", 1, 4, out) == 4);
    ok = ok && (std::fwrite(&riff_size, 4, 1, out) == 1);
    ok = ok && (std::fwrite("WAVEfmt ", 1, 8, out) == 8);
    ok = ok && (std::fwrite(&fmt_size, 4, 1, out) == 1);
    ok = ok && (std::fwrite(&audio_fmt, 2, 1, out) == 1);
    ok = ok && (std::fwrite(&channels, 2, 1, out) == 1);
    ok = ok && (std::fwrite(&sr, 4, 1, out) == 1);
    ok = ok && (std::fwrite(&byte_rate, 4, 1, out) == 1);
    ok = ok && (std::fwrite(&block_align, 2, 1, out) == 1);
    ok = ok && (std::fwrite(&bps, 2, 1, out) == 1);
    constexpr uint32_t pad_size = 20;
    constexpr char pad[pad_size] = {};
    ok = ok && (std::fwrite("JUNK", 1, 4, out) == 4);
    ok = ok && (std::fwrite(&pad_size, 4, 1, out) == 1);
    ok = ok && (std::fwrite(pad, 1, pad_size, out) == pad_size);
    ok = ok && (std::fwrite("data", 1, 4, out) == 4);
    ok = ok && (std::fwrite(&data_bytes, 4, 1, out) == 1);
    return ok;
}

struct ColorationTelemetry {
    std::optional<double> tape_hiss_dbfs_a;
    bool tube_300b_active = false;
    int tube_300b_os = 1;
    uint64_t tube_300b_recoveries = 0;
    uint64_t tube_300b_iter_exhausted = 0;
    bool pass_h2_active = false;
    int pass_h2_os = 1;
    bool pultec_active = false;
    double pultec_peak_db = 0.0;
    bool neve_1073_active = false;
    int neve_1073_os = 1;
    double neve_1073_peak_db = 0.0;
    bool otl_hd820_active = false;
    double otl_hd820_peak_db = 0.0;
    double otl_hd820_h2_pct_fs = 0.0;
    int otl_hd820_os = 1;
    uint64_t otl_hd820_delay_frames = 0;
    bool r2r_active = false;
    std::string r2r_model = "off";
    std::string r2r_mode = "off";
    int r2r_bits = 0;
    int r2r_os = 1;
    int r2r_internal_rate = 0;
    double r2r_mix = 0.0;
    double r2r_tolerance = 0.0;
    double r2r_output_stage = 0.0;
    double r2r_inl_max_lsb = 0.0;
    double r2r_dnl_max_lsb = 0.0;
    uint64_t r2r_delay_frames = 0;
    uint64_t r2r_overloads = 0;
    uint64_t r2r_recoveries = 0;
    bool shellac_active = false;
    std::string shellac_model = "off";
    uint64_t shellac_delay_frames = 0, shellac_recoveries = 0;
    double shellac_peak_db = 0.0, shellac_makeup_db = 0.0;
    bool turntable_active = false;
    std::string turntable_model = "off";
    double turntable_mix = 0.0;
    double turntable_groove = 0.0;
    double turntable_crosstalk = 0.0;
    int turntable_subsonic = 0;
    double turntable_radius_mm = 0.0;
    double turntable_tracking_error_deg = 0.0;
    double turntable_velocity_mps = 0.0;
    int turntable_os = 1;
    int turntable_internal_rate = 0;
    uint64_t turntable_delay_frames = 0;
    double turntable_wet_norm = 1.0;
    double turntable_mix_norm = 1.0;
    double turntable_peak_db = 0.0;
    std::string turntable_peak_method = "identity";
    double turntable_max_pole_radius = 0.0;
    double turntable_defects = 0.0;
    double turntable_wow = 0.0;
    std::string turntable_entropy_source = "none";
    bool turntable_seed_fixed = false;
    uint64_t turntable_wow_delay_frames = 0;
    uint64_t turntable_wet_delay_frames = 0;
    int turntable_defects_internal_rate = 0;
    uint64_t turntable_defects_decimator_delay_frames = 0;
    double turntable_wow_target_wrms_pct = 0.0;
    double turntable_wow_max_excursion_frames = 0.0;
    bool turntable_surface_target_valid = false;
    double turntable_surface_target_dbfs_a = 0.0;
    uint64_t turntable_crackle_count = 0;
    uint64_t turntable_tick_count = 0;
    uint64_t turntable_pop_count = 0;
    uint64_t turntable_spot_count = 0;
    uint64_t turntable_defects_recoveries = 0;
    uint64_t turntable_wow_recoveries = 0;
    uint64_t turntable_recoveries = 0;
    double coloration_peak_db = 0.0;
    uint64_t coloration_delay_frames = 0;
    double limiter_peak_reduction_db = 0.0;
    uint64_t limiter_active_frames = 0;
    uint64_t nonfinite_recoveries = 0;
    // Strictly additive telemetry fields
    bool analog_two_stage = false;
    int analog_rate = 0;
    std::string analog_route_reason = "inactive";
    int stage1_ratio = 1;
    int stage2_ratio = 1;
    uint64_t requested_taps = 0;
    uint64_t stage1_actual_taps = 0;
    uint64_t stage1_taps_per_phase = 0;
    uint64_t stage1_delay_input_frames = 0;
    uint64_t input_conv_delay_input_frames = 0;
    uint64_t stage2_taps = 0;
    uint64_t stage2_delay_frames = 0;
    int stage2_passband_hz = 0;
    int stage2_stopband_hz = 0;
    int stage2_stopband_target_db = 0;
    uint64_t analog_delay_frames = 0;
    uint64_t limiter_delay_frames = 0;
    uint64_t total_delay_frames = 0;
    double tube_300b_full_scale_w = 0.0;
    bool tube_300b_opt_active = false;
    double tube_300b_opt_peak_db = 0.0;
    bool pultec_tube_active = false;
    int pultec_tube_os = 1;
    uint64_t pultec_tube_delay_frames = 0;
    uint64_t pultec_tube_recoveries = 0;
    bool turntable_preecho_active = false;
    bool turntable_postecho_active = false;
    uint64_t turntable_preecho_delay_frames = 0;
    uint64_t turntable_bleed_filter_delay_frames = 0;
    uint64_t turntable_echo_analog_frames = 0;
    uint64_t turntable_echo_buffer_bytes = 0;
    bool turntable_tracing_active = false;
    double turntable_tip_radius_um = 0.0;
    bool turntable_warp_vtf_active = false;
    double turntable_arm_hz = 0.0;
    double turntable_vtf_peak_abs_db = 0.0;
    uint64_t turntable_tracing_recoveries = 0;
    uint64_t turntable_echo_recoveries = 0;
    uint64_t turntable_vtf_recoveries = 0;
    int limiter_true_peak_os = 1;
    uint64_t pcm_clipped_samples = 0;
    uint64_t emitted_output_frames = 0;
    int fft_threads = 1;
    bool first_output_valid = false;
    double first_output_ms = 0.0;
    bool steady_rt_valid = false;
    double steady_realtime_factor = 0.0;
    double dsp_realtime_factor = 0.0; // 0 until two blocks have been written
    // BRIR & Auto Loudness Matching & Live Route Telemetry
    bool brir_active = false;
    std::string brir_room;
    std::string brir_head;
    std::string brir_wav;
    int brir_channels = 0;
    uint64_t brir_taps = 0;
    double brir_mix = 0.0;
    double brir_ambience = 0.0;
    bool brir_angle_valid = false;
    double brir_angle_deg = 0.0;
    uint64_t brir_delay_frames = 0;
    uint64_t brir_tail_frames = 0;
    uint64_t brir_partition = 0;
    double brir_norm_db = 0.0;
    bool brir_ic_valid = false;
    double brir_ic_1khz = 0.0;
    uint64_t brir_recoveries = 0;
    bool field_active = false;
    double field_peak_db = 0.0;
    uint64_t field_delay_input_frames = 0;
    uint64_t field_recoveries = 0;
    bool loudness_match_active = false;
    bool loudness_dsp_auto_gain = false;
    std::string loudness_track_mode = "off";
    bool loudness_target_valid = false;
    double loudness_target_lufs = -18.0;
    bool loudness_basis_lufs_valid = false;
    double loudness_basis_lufs = 0.0;
    bool loudness_basis_tp_valid = false;
    double loudness_basis_tp_dbtp = 0.0;
    double loudness_track_gain_db = 0.0;
    double loudness_dsp_gain_db = 0.0;
    double loudness_total_gain_db = 0.0;
    bool loudness_clip_capped = false;
    bool loudness_dsp_limited = false;
    double loudness_residual_db = 0.0;
    uint64_t proof_active_frames = 0;
    uint64_t proof_delay_frames = 0;
    double proof_peak_reduction_db = 0.0;
    uint64_t tel_seq = 0;
    int64_t tel_mono_ms = 0;
    std::string tel_state = "running";
};

inline bool write_atomic_exclusive_file(const std::string& path, const std::string& payload) noexcept {
    if (path.empty()) return false;
    try {
        static std::atomic<uint64_t> seq{0};
        std::string tmp;
        int fd = -1;
        for (int attempt = 0; attempt < 16 && fd < 0; ++attempt) {
            tmp = path + ".tmp." + std::to_string(::getpid()) + "." + std::to_string(++seq);
            fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
        }
        if (fd < 0) return false;
        size_t written = 0;
        bool ok = true;
        while (written < payload.size()) {
            const ssize_t n = ::write(fd, payload.data() + written, payload.size() - written);
            if (n < 0) {
                if (errno == EINTR) continue;
                ok = false;
                break;
            }
            if (n == 0) {
                ok = false;
                break;
            }
            written += static_cast<size_t>(n);
        }
        const bool close_ok = (::close(fd) == 0);
        if (!ok || !close_ok || ::rename(tmp.c_str(), path.c_str()) != 0) {
            ::unlink(tmp.c_str());
            return false;
        }
        return true;
    } catch (...) {
        return false;
    }
}

class AsyncTelemetryWriter {
    std::string path_;
    std::mutex mu_;
    std::condition_variable cv_;
    std::string pending_;
    bool has_pending_ = false;
    bool stopping_ = false;
    std::thread worker_;

    void loop() noexcept {
        for (;;) {
            std::string payload;
            {
                std::unique_lock<std::mutex> lk(mu_);
                cv_.wait(lk, [&]() { return stopping_ || has_pending_; });
                if (!has_pending_) {
                    if (stopping_) break;
                    continue;
                }
                payload.swap(pending_);
                has_pending_ = false;
            }
            write_atomic_exclusive_file(path_, payload);
        }
    }

public:
    explicit AsyncTelemetryWriter(std::string path) : path_(std::move(path)) {
        if (!path_.empty()) {
            worker_ = std::thread([this]() { loop(); });
        }
    }
    AsyncTelemetryWriter(const AsyncTelemetryWriter&) = delete;
    AsyncTelemetryWriter& operator=(const AsyncTelemetryWriter&) = delete;
    ~AsyncTelemetryWriter() { stop(); }

    void publish(std::string payload) noexcept {
        if (path_.empty() || payload.empty()) return;
        {
            std::lock_guard<std::mutex> lk(mu_);
            if (stopping_) return;
            pending_ = std::move(payload);
            has_pending_ = true;
        }
        cv_.notify_one();
    }

    void stop() noexcept {
        if (!worker_.joinable()) return;
        {
            std::lock_guard<std::mutex> lk(mu_);
            stopping_ = true;
            has_pending_ = false;
            pending_.clear();
        }
        cv_.notify_one();
        worker_.join();
    }
};

inline std::string format_telemetry_json(const UpsamplerConfig& cfg, double eff_headroom_db,
                                         const PolyphaseUltraSincWTA& up,
                                         const std::string& active_shaper, double peak_lin,
                                         uint64_t clips, uint64_t ns_overloads, uint64_t in_frames,
                                         double elapsed_sec, double design_ms, bool cache_hit,
                                         size_t peq_count, bool room_conv, size_t room_taps,
                                         bool rme_active, bool tape_active,
                                         uint64_t tape_recoveries = 0,
                                         const ColorationTelemetry& ct = {}) {
    if (cfg.telemetry_file.empty()) return {};
    double peak_db = (peak_lin > 1e-15) ? (20.0 * std::log10(peak_lin)) : -144.0;
    double audio_sec = static_cast<double>(in_frames) / std::max(1, cfg.in_rate);
    double rt_factor = (elapsed_sec > 1e-6) ? (audio_sec / elapsed_sec) : 0.0;
    double est_att_db = (up.resolved_window == "kaiser") ? (cfg.beta * 8.6858896 + 7.95) : 300.0;
    if (up.resolved_window == "q20" && up.N <= 1048576ULL && up.L >= 16) est_att_db = 196.3;
    else if (up.resolved_window == "apodizing" || up.resolved_window == "fluency")
        est_att_db = -20.0 * std::log10(std::max(up.input_nyquist_mag(), 1e-15));
    else if (up.resolved_window == "gauss150") est_att_db = 149.6;
    else if (up.resolved_window == "gauss180") est_att_db = 189.3;
    else if (up.resolved_window == "nos") est_att_db = 13.0;
    else if (up.is_style(up.resolved_window)) est_att_db = up.style_stopband_db;

    std::ostringstream o;
    o << std::setprecision(12);
    o << "{\n"
          << "  \"in_rate\": " << cfg.in_rate << ",\n"
          << "  \"out_rate\": " << (cfg.in_rate * cfg.ratio) << ",\n"
          << "  \"ratio\": " << cfg.ratio << ",\n"
          << "  \"actual_taps\": " << up.N << ",\n"
          << "  \"window\": \"" << up.resolved_window << "\",\n";
    if (!cfg.style_error.empty()) o << "  \"style_error\": " << std::quoted(cfg.style_error) << ",\n";
    o     << "  \"voicing\": \"" << voicing_name(cfg.voicing) << "\",\n"
          << "  \"p0_bit_exact\": " << (up.p0_identity ? "true" : "false") << ",\n"
          << "  \"end_to_end_bit_exact\": false,\n"
          << "  \"shaper\": \"" << active_shaper << "\",\n"
          << "  \"peq_mode\": \"" << cfg.peq_mode << "\",\n"
          << "  \"crossfeed\": \"" << cfg.crossfeed << "\",\n"
          << "  \"linkwitz_active\": " << (cfg.linkwitz_on ? "true" : "false") << ",\n"
          << "  \"rme_loudness_active\": " << (rme_active ? "true" : "false") << ",\n"
          << "  \"tape_active\": " << (tape_active ? "true" : "false") << ",\n"
          << "  \"tape_recoveries\": " << tape_recoveries << ",\n"
          << "  \"tape_hiss_dbfs_a\": " << (ct.tape_hiss_dbfs_a ? std::to_string(*ct.tape_hiss_dbfs_a) : "null") << ",\n"
          << "  \"tube_300b_active\": " << (ct.tube_300b_active ? "true" : "false") << ",\n"
          << "  \"tube_300b_os\": " << ct.tube_300b_os << ",\n"
          << "  \"tube_300b_recoveries\": " << ct.tube_300b_recoveries << ",\n"
          << "  \"tube_300b_iter_exhausted\": " << ct.tube_300b_iter_exhausted << ",\n"
          << "  \"pass_h2_active\": " << (ct.pass_h2_active ? "true" : "false") << ",\n"
          << "  \"pass_h2_os\": " << ct.pass_h2_os << ",\n"
          << "  \"pultec_active\": " << (ct.pultec_active ? "true" : "false") << ",\n"
          << "  \"pultec_peak_db\": " << ct.pultec_peak_db << ",\n"
          << "  \"neve_1073_active\": " << (ct.neve_1073_active ? "true" : "false") << ",\n"
          << "  \"neve_1073_os\": " << ct.neve_1073_os << ",\n"
          << "  \"neve_1073_peak_db\": " << ct.neve_1073_peak_db << ",\n"
          << "  \"otl_hd820_active\": " << (ct.otl_hd820_active ? "true" : "false") << ",\n"
          << "  \"otl_hd820_peak_db\": " << ct.otl_hd820_peak_db << ",\n"
          << "  \"otl_hd820_h2_pct_fs\": " << ct.otl_hd820_h2_pct_fs << ",\n"
          << "  \"otl_hd820_os\": " << ct.otl_hd820_os << ",\n"
          << "  \"otl_hd820_delay_frames\": " << ct.otl_hd820_delay_frames << ",\n"
          << "  \"r2r_active\": " << (ct.r2r_active ? "true" : "false") << ",\n"
          << "  \"r2r_model\": \"" << ct.r2r_model << "\",\n"
          << "  \"r2r_mode\": \"" << ct.r2r_mode << "\",\n"
          << "  \"r2r_bits\": " << ct.r2r_bits << ",\n"
          << "  \"r2r_os\": " << ct.r2r_os << ",\n"
          << "  \"r2r_internal_rate\": " << ct.r2r_internal_rate << ",\n"
          << std::setprecision(std::numeric_limits<double>::max_digits10)
          << "  \"r2r_mix\": " << ct.r2r_mix << ",\n"
          << "  \"r2r_tolerance\": " << ct.r2r_tolerance << ",\n"
          << "  \"r2r_output_stage\": " << ct.r2r_output_stage << ",\n"
          << "  \"r2r_inl_max_lsb\": " << ct.r2r_inl_max_lsb << ",\n"
          << "  \"r2r_dnl_max_lsb\": " << ct.r2r_dnl_max_lsb << ",\n"
          << "  \"r2r_delay_frames\": " << ct.r2r_delay_frames << ",\n"
          << "  \"r2r_overloads\": " << ct.r2r_overloads << ",\n"
          << "  \"r2r_recoveries\": " << ct.r2r_recoveries << ",\n"
          << std::setprecision(12)
          << "  \"shellac_active\": " << (ct.shellac_active ? "true" : "false") << ",\n"
          << "  \"shellac_model\": \"" << ct.shellac_model << "\",\n"
          << "  \"shellac_delay_frames\": " << ct.shellac_delay_frames << ",\n"
          << "  \"shellac_peak_db\": " << ct.shellac_peak_db << ",\n"
          << "  \"shellac_makeup_db\": " << ct.shellac_makeup_db << ",\n"
          << "  \"shellac_recoveries\": " << ct.shellac_recoveries << ",\n"
          << "  \"turntable_active\": " << (ct.turntable_active ? "true" : "false") << ",\n"
          << "  \"turntable_model\": \"" << ct.turntable_model << "\",\n"
          << std::setprecision(std::numeric_limits<double>::max_digits10)
          << "  \"turntable_mix\": " << ct.turntable_mix << ",\n"
          << "  \"turntable_groove\": " << ct.turntable_groove << ",\n"
          << "  \"turntable_crosstalk\": " << ct.turntable_crosstalk << ",\n"
          << "  \"turntable_subsonic\": " << ct.turntable_subsonic << ",\n"
          << "  \"turntable_radius_mm\": " << ct.turntable_radius_mm << ",\n"
          << "  \"turntable_tracking_error_deg\": " << ct.turntable_tracking_error_deg << ",\n"
          << "  \"turntable_velocity_mps\": " << ct.turntable_velocity_mps << ",\n"
          << "  \"turntable_os\": " << ct.turntable_os << ",\n"
          << "  \"turntable_internal_rate\": " << ct.turntable_internal_rate << ",\n"
          << "  \"turntable_delay_frames\": " << ct.turntable_delay_frames << ",\n"
          << "  \"turntable_wet_norm\": " << ct.turntable_wet_norm << ",\n"
          << "  \"turntable_mix_norm\": " << ct.turntable_mix_norm << ",\n"
          << "  \"turntable_peak_db\": " << ct.turntable_peak_db << ",\n"
          << "  \"turntable_peak_method\": \"" << ct.turntable_peak_method << "\",\n"
          << "  \"turntable_max_pole_radius\": " << ct.turntable_max_pole_radius << ",\n"
          << "  \"turntable_defects\": " << ct.turntable_defects << ",\n"
          << "  \"turntable_wow\": " << ct.turntable_wow << ",\n"
          << "  \"turntable_entropy_source\": \"" << ct.turntable_entropy_source << "\",\n"
          << "  \"turntable_seed_fixed\": " << (ct.turntable_seed_fixed ? "true" : "false") << ",\n"
          << "  \"turntable_wow_delay_frames\": " << ct.turntable_wow_delay_frames << ",\n"
          << "  \"turntable_wet_delay_frames\": " << ct.turntable_wet_delay_frames << ",\n"
          << "  \"turntable_defects_internal_rate\": " << ct.turntable_defects_internal_rate << ",\n"
          << "  \"turntable_defects_decimator_delay_frames\": " << ct.turntable_defects_decimator_delay_frames << ",\n"
          << "  \"turntable_wow_target_wrms_pct\": " << ct.turntable_wow_target_wrms_pct << ",\n"
          << "  \"turntable_wow_max_excursion_frames\": " << ct.turntable_wow_max_excursion_frames << ",\n"
          << "  \"turntable_surface_target_dbfs_a\": ";
        if (ct.turntable_surface_target_valid) o << ct.turntable_surface_target_dbfs_a;
        else o << "null";
        o << ",\n"
          << "  \"turntable_crackle_count\": " << ct.turntable_crackle_count << ",\n"
          << "  \"turntable_tick_count\": " << ct.turntable_tick_count << ",\n"
          << "  \"turntable_pop_count\": " << ct.turntable_pop_count << ",\n"
          << "  \"turntable_spot_count\": " << ct.turntable_spot_count << ",\n"
          << "  \"turntable_defects_recoveries\": " << ct.turntable_defects_recoveries << ",\n"
          << "  \"turntable_wow_recoveries\": " << ct.turntable_wow_recoveries << ",\n"
          << "  \"turntable_recoveries\": " << ct.turntable_recoveries << ",\n"
          << std::setprecision(12)
          << "  \"shaper_overloads\": " << ns_overloads << ",\n"
          << "  \"coloration_peak_db\": " << ct.coloration_peak_db << ",\n"
          << "  \"coloration_delay_frames\": " << ct.coloration_delay_frames << ",\n"
          << "  \"limiter_peak_reduction_db\": " << ct.limiter_peak_reduction_db << ",\n"
          << "  \"limiter_active_frames\": " << ct.limiter_active_frames << ",\n"
          << "  \"nonfinite_recoveries\": " << ct.nonfinite_recoveries << ",\n"
          << "  \"analog_two_stage\": " << (ct.analog_two_stage ? "true" : "false") << ",\n"
          << "  \"analog_rate\": " << ct.analog_rate << ",\n"
          << "  \"analog_route_reason\": \"" << ct.analog_route_reason << "\",\n"
          << "  \"stage1_ratio\": " << ct.stage1_ratio << ",\n"
          << "  \"stage2_ratio\": " << ct.stage2_ratio << ",\n"
          << "  \"requested_taps\": " << ct.requested_taps << ",\n"
          << "  \"stage1_actual_taps\": " << ct.stage1_actual_taps << ",\n"
          << "  \"stage1_taps_per_phase\": " << ct.stage1_taps_per_phase << ",\n"
          << "  \"stage1_delay_input_frames\": " << ct.stage1_delay_input_frames << ",\n"
          << "  \"input_conv_delay_input_frames\": " << ct.input_conv_delay_input_frames << ",\n"
          << "  \"stage2_taps\": " << ct.stage2_taps << ",\n"
          << "  \"stage2_delay_frames\": " << ct.stage2_delay_frames << ",\n"
          << "  \"stage2_passband_hz\": " << ct.stage2_passband_hz << ",\n"
          << "  \"stage2_stopband_hz\": " << ct.stage2_stopband_hz << ",\n"
          << "  \"stage2_stopband_target_db\": " << ct.stage2_stopband_target_db << ",\n"
          << "  \"analog_delay_frames\": " << ct.analog_delay_frames << ",\n"
          << "  \"limiter_delay_frames\": " << ct.limiter_delay_frames << ",\n"
          << "  \"total_delay_frames\": " << ct.total_delay_frames << ",\n"
          << "  \"tube_300b_full_scale_w\": " << ct.tube_300b_full_scale_w << ",\n"
          << "  \"tube_300b_opt_active\": " << (ct.tube_300b_opt_active ? "true" : "false") << ",\n"
          << "  \"tube_300b_opt_peak_db\": " << ct.tube_300b_opt_peak_db << ",\n"
          << "  \"pultec_tube_active\": " << (ct.pultec_tube_active ? "true" : "false") << ",\n"
          << "  \"pultec_tube_os\": " << ct.pultec_tube_os << ",\n"
          << "  \"pultec_tube_delay_frames\": " << ct.pultec_tube_delay_frames << ",\n"
          << "  \"pultec_tube_recoveries\": " << ct.pultec_tube_recoveries << ",\n"
          << "  \"turntable_preecho_active\": " << (ct.turntable_preecho_active ? "true" : "false") << ",\n"
          << "  \"turntable_postecho_active\": " << (ct.turntable_postecho_active ? "true" : "false") << ",\n"
          << "  \"turntable_preecho_delay_frames\": " << ct.turntable_preecho_delay_frames << ",\n"
          << "  \"turntable_bleed_filter_delay_frames\": " << ct.turntable_bleed_filter_delay_frames << ",\n"
          << "  \"turntable_echo_analog_frames\": " << ct.turntable_echo_analog_frames << ",\n"
          << "  \"turntable_echo_buffer_bytes\": " << ct.turntable_echo_buffer_bytes << ",\n"
          << "  \"turntable_tracing_active\": " << (ct.turntable_tracing_active ? "true" : "false") << ",\n"
          << "  \"turntable_tip_radius_um\": " << ct.turntable_tip_radius_um << ",\n"
          << "  \"turntable_warp_vtf_active\": " << (ct.turntable_warp_vtf_active ? "true" : "false") << ",\n"
          << "  \"turntable_arm_hz\": " << ct.turntable_arm_hz << ",\n"
          << "  \"turntable_vtf_peak_abs_db\": " << ct.turntable_vtf_peak_abs_db << ",\n"
          << "  \"turntable_tracing_recoveries\": " << ct.turntable_tracing_recoveries << ",\n"
          << "  \"turntable_echo_recoveries\": " << ct.turntable_echo_recoveries << ",\n"
          << "  \"turntable_vtf_recoveries\": " << ct.turntable_vtf_recoveries << ",\n"
          << "  \"limiter_true_peak_os\": " << ct.limiter_true_peak_os << ",\n"
          << "  \"pcm_clipped_samples\": " << clips << ",\n"
          << "  \"emitted_output_frames\": " << ct.emitted_output_frames << ",\n"
          << "  \"fft_threads\": " << ct.fft_threads << ",\n"
          << "  \"first_output_ms\": ";
        if (ct.first_output_valid) o << ct.first_output_ms;
        else o << "null";
        o << ",\n"
          << "  \"steady_realtime_factor\": ";
        if (ct.steady_rt_valid) o << ct.steady_realtime_factor;
        else o << "null";
        auto emit_opt_num = [&](bool valid, double v) {
            if (valid && std::isfinite(v)) o << v;
            else o << "null";
        };
        auto emit_opt_str = [&](const std::string& s) {
            if (!s.empty()) o << "\"" << s << "\"";
            else o << "null";
        };
        o << ",\n"
          << "  \"brir_active\": " << (ct.brir_active ? "true" : "false") << ",\n"
          << "  \"brir_room\": "; emit_opt_str(ct.brir_room); o << ",\n"
          << "  \"brir_head\": "; emit_opt_str(ct.brir_head); o << ",\n"
          << "  \"brir_wav\": "; emit_opt_str(ct.brir_wav); o << ",\n"
          << "  \"brir_channels\": " << ct.brir_channels << ",\n"
          << "  \"brir_taps\": " << ct.brir_taps << ",\n"
          << "  \"brir_mix\": " << ct.brir_mix << ",\n"
          << "  \"brir_ambience\": " << ct.brir_ambience << ",\n"
          << "  \"brir_angle_deg\": "; emit_opt_num(ct.brir_angle_valid, ct.brir_angle_deg); o << ",\n"
          << "  \"brir_delay_frames\": " << ct.brir_delay_frames << ",\n"
          << "  \"brir_tail_frames\": " << ct.brir_tail_frames << ",\n"
          << "  \"brir_partition\": " << ct.brir_partition << ",\n"
          << "  \"brir_norm_db\": " << ct.brir_norm_db << ",\n"
          << "  \"brir_ic_1khz\": "; emit_opt_num(ct.brir_ic_valid, ct.brir_ic_1khz); o << ",\n"
          << "  \"brir_recoveries\": " << ct.brir_recoveries << ",\n"
          << "  \"field_active\": " << (ct.field_active ? "true" : "false") << ",\n"
          << "  \"field_peak_db\": " << ct.field_peak_db << ",\n"
          << "  \"field_delay_input_frames\": " << ct.field_delay_input_frames << ",\n"
          << "  \"field_recoveries\": " << ct.field_recoveries << ",\n"
          << "  \"loudness_match_active\": " << (ct.loudness_match_active ? "true" : "false") << ",\n"
          << "  \"loudness_dsp_auto_gain\": " << (ct.loudness_dsp_auto_gain ? "true" : "false") << ",\n"
          << "  \"loudness_track_mode\": \"" << ct.loudness_track_mode << "\",\n"
          << "  \"loudness_target_lufs\": "; emit_opt_num(ct.loudness_target_valid, ct.loudness_target_lufs); o << ",\n"
          << "  \"loudness_basis_lufs\": "; emit_opt_num(ct.loudness_basis_lufs_valid, ct.loudness_basis_lufs); o << ",\n"
          << "  \"loudness_basis_tp_dbtp\": "; emit_opt_num(ct.loudness_basis_tp_valid, ct.loudness_basis_tp_dbtp); o << ",\n"
          << "  \"loudness_track_lufs\": "; emit_opt_num(ct.loudness_basis_lufs_valid && ct.loudness_track_mode == "track", ct.loudness_basis_lufs); o << ",\n"
          << "  \"loudness_track_tp_dbtp\": "; emit_opt_num(ct.loudness_basis_tp_valid && ct.loudness_track_mode == "track", ct.loudness_basis_tp_dbtp); o << ",\n"
          << "  \"loudness_track_gain_db\": " << ct.loudness_track_gain_db << ",\n"
          << "  \"loudness_dsp_gain_db\": " << ct.loudness_dsp_gain_db << ",\n"
          << "  \"loudness_total_gain_db\": " << ct.loudness_total_gain_db << ",\n"
          << "  \"loudness_clip_capped\": " << (ct.loudness_clip_capped ? "true" : "false") << ",\n"
          << "  \"loudness_dsp_limited\": " << (ct.loudness_dsp_limited ? "true" : "false") << ",\n"
          << "  \"loudness_residual_db\": " << ct.loudness_residual_db << ",\n"
          << "  \"proof_active_frames\": " << ct.proof_active_frames << ",\n"
          << "  \"proof_delay_frames\": " << ct.proof_delay_frames << ",\n"
          << "  \"proof_peak_reduction_db\": " << ct.proof_peak_reduction_db << ",\n"
          << "  \"route_id\": "; emit_opt_str(cfg.route_id); o << ",\n"
          << "  \"stream_id\": "; emit_opt_str(cfg.stream_id); o << ",\n"
          << "  \"preset_id\": "; emit_opt_str(cfg.preset_id); o << ",\n"
          << "  \"client_mac\": "; emit_opt_str(cfg.client_mac); o << ",\n"
          << "  \"tel_seq\": " << ct.tel_seq << ",\n"
          << "  \"tel_mono_ms\": " << ct.tel_mono_ms << ",\n"
          << "  \"tel_state\": \"" << ct.tel_state << "\",\n"
          << "  \"est_stopband_db\": " << est_att_db << ",\n"
          << "  \"base_headroom_db\": " << cfg.headroom_db << ",\n"
          << "  \"headroom_db\": " << eff_headroom_db << ",\n"
          << "  \"out_bits\": " << cfg.out_bits << ",\n"
          << "  \"peq_bands\": " << peq_count << ",\n"
          << "  \"room_conv_active\": " << (room_conv ? "true" : "false") << ",\n"
          << "  \"room_conv_taps\": " << room_taps << ",\n"
          << "  \"cache_hit\": " << (cache_hit ? "true" : "false") << ",\n"
          << "  \"filter_init_ms\": " << design_ms << ",\n"
          << "  \"peak_dbfs\": " << peak_db << ",\n"
          << "  \"clipped_samples\": " << (clips + ns_overloads) << ",\n"
          << "  \"processed_seconds\": " << audio_sec << ",\n"
          << "  \"realtime_factor\": " << rt_factor << ",\n"
          << "  \"dsp_realtime_factor\": ";
        emit_opt_num(ct.dsp_realtime_factor > 0.0, ct.dsp_realtime_factor);
        o << "\n"
          << "}\n";
    return o.str();
}

inline void write_telemetry(const UpsamplerConfig& cfg, double eff_headroom_db,
                            const PolyphaseUltraSincWTA& up,
                            const std::string& active_shaper, double peak_lin,
                            uint64_t clips, uint64_t ns_overloads, uint64_t in_frames,
                            double elapsed_sec, double design_ms, bool cache_hit,
                            size_t peq_count, bool room_conv, size_t room_taps,
                            bool rme_active, bool tape_active,
                            uint64_t tape_recoveries = 0,
                            const ColorationTelemetry& ct = {}) {
    if (cfg.telemetry_file.empty()) return;
    const std::string payload = format_telemetry_json(
        cfg, eff_headroom_db, up, active_shaper, peak_lin, clips, ns_overloads, in_frames,
        elapsed_sec, design_ms, cache_hit, peq_count, room_conv, room_taps,
        rme_active, tape_active, tape_recoveries, ct);
    if (!payload.empty()) {
        write_atomic_exclusive_file(cfg.telemetry_file, payload);
    }
}

inline void print_usage() {
    std::cerr << "hyper-sinc v6.4 — Multi-Brand Reference 64/80-bit DSP Engine (Two-Stage Pre-SRC + Dynamic Tube/OPT + Coupled Vinyl)\n"
              << "Usage: hyper-sinc [options] < raw_s32le_stereo > raw_out_stereo\n"
              << "  --in-rate <Hz>           Input sample rate (default 44100)\n"
              << "  --ratio <1|2|4|8|16>     Integer upsampling ratio (default 4)\n"
              << "  --taps <N>               Prototype taps (256 .. 33554432; product tiers 26368 .. 16777216)\n"
              << "  --window <wta|p20|q20|kaiser|fluency|apodizing|gauss150|gauss180|nos|style:<id>>\n"
              << "      fluency: short overshoot, about -1 dB at 15 kHz and -2.2 dB at 20 kHz (44.1 kHz input, bypass at 1x)\n"
              << "      apodizing: no pre-ringing, about -0.2 dB at 20 kHz (44.1/48 kHz), -1 dB at 38 kHz (88.2/96 kHz), active at 1x\n"
              << "      For both, est_stopband_db is stage 1 attenuation at input Nyquist, including FIR voicing.\n"
              << "      style:<id>: a filter that is a text file, given with --style-file. If the file cannot be used, it plays as with wta\n"
              << "  --style-file <file>      That file (required with --window style:<id>)\n"
              << "  --style-response         Print its level from 0 Hz up in dB as JSON, for --in-rate and --ratio, then exit\n"
              << "  --voicing <wta-ref|wta-hf|wta-warm|wta-warm-hf|hugo2-hf|hugo2-warm-hf|...>\n"
              << "  --shaper <auto|ns192|ns768|tpdf|none>  24-bit Zero-NFM high-order noise shaper\n"
              << "  --peq <file>             REW / EqualizerAPO PEQ file\n"
              << "  --peq-mode <linear|minimum>  Quartet-style linear-phase FIR or extended-precision (long double) biquad\n"
              << "  --quartet-eq <g0..g9>    Quartet 10-band EQ (20/40/80/160/320/640/2k/4k/8k/16k Hz, -18..18 dB, 0.5 dB step)\n"
              << "  --quartet-strict         Use strict zero-overshoot Blackman autocorrelation window for Quartet EQ\n"
              << "  --quartet-hf <off|18k|40k>  Quartet HF low-pass filter (18 kHz when >36 kHz; 40 kHz when >80 kHz)\n"
              << "  --quartet-lf <off|15|10|3>  Quartet LF subsonic high-pass filter (Hz)\n"
              << "  --conv <file.wav>        Room correction FIR WAV impulse response\n"
              << "  --crossfeed <off|low|mid|high|meier-gentle|meier|meier-strong|bs2b-default|bs2b-cmoy|bs2b-jmeier|bs2b-*-flat>\n"
              << "  --linkwitz <f0,Q0,fp,Qp> Siegfried Linkwitz sealed-box bass transform\n"
              << "  --rme-loudness <bass,treble,ref_db,vol_db|iso226,ref_db,vol_db>  RME ADI-2 Dynamic Loudness, or that of ISO 226\n"
              << "  --volume-file <path>     Live tmpfs player volume file for RME Dynamic Loudness\n"
              << "  --volume-curve <squeezeplay|squeezebox2>  LMS volume curve mapping\n"
              << "  --tape <drive,sat,width,mix[,asym[,speed]]>  Open-reel tape machine, speed 0|15|30 ips (omitted asym,speed default to 0,0)\n"
              << "  --tube-300b <drive,mix>  Single-ended Western Electric 300B amplifier (0 dBFS = 0.06 to 9 W)\n"
              << "  --pass-h2 <level_pct,pos|neg>  Nelson Pass First Watt H2 harmonic generator (0..5%)\n"
              << "  --pultec <lf_f,lf_b,lf_a,hf_f,hf_b,hf_bw,hf_af,hf_a>  Pultec EQP-1A passive tube EQ\n"
              << "  --neve-1073 <drive,mix>  Neve 1073 / Marinair LO1166 iron transformer model\n"
              << "  --otl-hd820 <r_out,chamber_pct[,load]>  OTL damping and H2 (0..120 Ohm, 0 dBFS = 0.5 Vrms on HD 820) + HD 820 chamber EQ (0..100%)\n"
              << "       load: hd820 (default)|hd800s|hd650|hd600|hd660s|t1|dt880_250|dt990_250|dt990_600|adx5000\n"
              << "       or custom:ohms:peak_ohms:peak_hz (16..1000, 16..2000, 20..300, resistive if peak_ohms <= ohms)\n"
              << "  --r2r-dac <model,nos|os,mix,tolerance,output_stage>  Discrete multi-bit R-2R DAC (tda1541a|pcm63k|holo_may|msb_select)\n"
              << "  --turntable <model,mix,groove,crosstalk,subsonic[,defects[,wow]]>  Turntable/Cartridge/Phono (lp12_mc|sl1200_mm|garrard_spu|emt_927)\n"
              << "  --shellac <model,needle,level_db,noise,crackle,wow>  Mono 78 rpm record and player, exclusive with --turntable, --tape and --r2r-dac\n"
              << "       acoustic_1910|orthophonic_1926|radiogram_1938, soft|medium|loud, -6..6 dB, three amounts 0..2 (1 = typical)\n"
              << "  --turntable-seed <uint64>  Optional deterministic seed for turntable or shellac defects/wow, tape flutter/noise, 300B hum/noise and R-2R noise (default: CPU RDSEED/RDRAND + getrandom)\n"
              << "  --brir <room,mix,ambience,angle_deg>  2x2 UPOLS BRIR (studio_nearfield|reference_room|jazz_salon|concert_hall|custom; mix 0..1, 0=zero-op; ambience 0..1; angle 15..45; mutex with crossfeed/conv/linkwitz)\n"
              << "  --brir-wav <file.wav>    Custom BRIR WAV basename inside --brir-dir (2/4/7/14-ch, 44.1..384 kHz, <=2.5s; required when --brir room=custom and mix>0)\n"
              << "  --brir-dir <dir>         Custom BRIR WAV directory (default /opt/hifi-dsp/filters/brir)\n"
              << "  --brir-head <id>         Measured dummy head for the synthetic rooms (ku100|fabian; default ku100)\n"
              << "  --tail                   Print the output frames a room rings after the last input frame, then exit\n"
              << "  --check-room <file>      (alone) Exit with 0 if --conv takes the file, else with 1 and the reason\n"
              << "  --xtc <mode,span_deg,strength>        Crosstalk cancellation for loudspeakers (regularized|race; total angle 10..70; 0..1)\n"
              << "  --stereo-field <width_db,centre>      Bass shuffler 0..8 dB and phantom-centre tone 0..1\n"
              << "  --xo-phase <hz:order[,..]>            Linearise up to 3 Linkwitz-Riley crossovers (order 2|4|8)\n"
              << "  --box-phase <sealed|vented,hz,q>      Linearise the low-frequency phase of the enclosure\n"
              << "  --headphone-eq <preset|none,strength,bass_db>  hd820_harman|hd820_diffuse|hd800s_harman|hd800s_diffuse|ie900_harman|ie900_diffuse; 0..1; 0..6 dB\n"
              << "  --brir-preview           Emit JSON BRIR preview spectrum to stdout (flag; requires --brir and --in-rate 44100..768000, plus --brir-wav for custom)\n"
              << "  --loudness-match <dsp_auto,track_gain_db,basis_lufs|na,target_lufs,basis_tp|na,off|track|album|track-cap|album-cap|track-miss|album-miss>  ITU-R BS.1770-4 loudness matching + 8x true-peak proof (<= -0.5 dBTP)\n"
              << "  --route-id <hex32>       Live route correlation ID (32 lowercase hex)\n"
              << "  --stream-id <hex32>      Live stream correlation ID (32 lowercase hex)\n"
              << "  --preset-id <id>         Active preset identifier ([A-Za-z0-9_-], 1..64 chars)\n"
              << "  --client-mac <mac>       Player MAC identifier (12 lowercase hex chars, e.g. 001122334455)\n"
              << "  --headroom <dB>          Pre-DSP headroom attenuation (default -4.5)\n"
              << "  --out-bits <24|32>       Output bit depth (default 24)\n"
              << "  --beta <val>             Kaiser beta (when --window kaiser, default 22)\n"
              << "  --cutoff <frac>          Cutoff fraction of Nyquist (default 1.0 for WTA)\n"
              << "  --cache-dir <dir>        FFT cache dir (default /var/cache/hyper-sinc)\n"
              << "  --lead-in <file>         End of the previous track (raw PCM like stdin): heard by the filters. The output begins with its last\n"
              << "                           20 ms, which its own conversion has left out\n"
              << "  --lead-out <file>        Start of the next track, likewise; the output then ends 20 ms early, without a room tail.\n"
              << "                           Read when the input has ended; if it is empty, nothing follows and the room decays as usual\n"
              << "  --lead-in-short          The previous track was no longer than the 20 ms that a track leaves to the next one\n"
              << "  --lead-in-as <options>   Options of its own conversion, separated by the character 0x1F, if that was another one\n"
              << "  --lead-in-gain <dB>, --lead-out-gain <dB>  Level of that track relative to this one (default 0)\n"
              << "  --soft-start             The input begins in the middle of a sound: raise its first 2 ms from silence\n"
              << "  --edge-frames <n>        Also put out n output frames of the track before and after (default 0). The number of frames is\n"
              << "                           then the same whatever the two files hold\n"
              << "  --telemetry <file>       JSON telemetry path\n"
              << "  --wav-header             Prepend streaming WAV header\n"
              << "  --in-f32                 Read stereo little-endian 32-bit float PCM stdin (with finite guard)\n"
              << "  --force-proof            Force 8x/4x OutputProof true-peak protection (<= -0.5 dBTP) independently\n"
              << "  --trim-delay             Trim causal linear group delay (default)\n"
              << "  --no-trim-delay          Keep causal filter group delay & FIR tail\n"
              << "  --benchmark              Run 10s speed & filter telemetry benchmark\n";
}

inline int parse_strict_int(const std::string& s, const std::string& opt) {
    if (s.empty() || std::isspace(static_cast<unsigned char>(s[0]))) {
        throw std::invalid_argument("Invalid integer for " + opt + ": " + s);
    }
    errno = 0;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (errno == ERANGE || end != s.c_str() + s.size() ||
        v < std::numeric_limits<int>::min() || v > std::numeric_limits<int>::max()) {
        throw std::invalid_argument("Invalid integer for " + opt + ": " + s);
    }
    return static_cast<int>(v);
}

inline uint64_t parse_strict_u64(const std::string& s, const std::string& opt) {
    if (s.empty() || std::isspace(static_cast<unsigned char>(s[0])) || s[0] == '-') {
        throw std::invalid_argument("Invalid unsigned integer for " + opt + ": " + s);
    }
    errno = 0;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 10);
    if (errno == ERANGE || end != s.c_str() + s.size()) {
        throw std::invalid_argument("Invalid unsigned integer for " + opt + ": " + s);
    }
    return static_cast<uint64_t>(v);
}

inline double parse_strict_double(const std::string& s, const std::string& opt) {
    if (s.empty() || std::isspace(static_cast<unsigned char>(s[0]))) {
        throw std::invalid_argument("Invalid float for " + opt + ": " + s);
    }
    errno = 0;
    char* end = nullptr;
    double v = std::strtod(s.c_str(), &end);
    if (errno == ERANGE || end != s.c_str() + s.size() || !std::isfinite(v)) {
        throw std::invalid_argument("Invalid float for " + opt + ": " + s);
    }
    return v;
}

inline double compute_min_peq_peak_db(const std::vector<BiquadFilter>& chain,
                                      const std::vector<BiquadSpec>& specs,
                                      double fs) {
    auto eval_mag = [&](double f_hz) noexcept {
        const double w = 2.0 * PI * std::clamp(f_hz, 0.0, 0.5 * fs) / fs;
        double mag = 1.0;
        for (const auto& bf : chain) mag *= bf.magnitude_at(w);
        return mag;
    };

    double best_mag = 1.0;
    double best_f = 0.0;
    auto probe = [&](double f_hz) noexcept {
        if (f_hz < 0.0 || f_hz > 0.5 * fs) return;
        const double m = eval_mag(f_hz);
        if (m > best_mag) { best_mag = m; best_f = f_hz; }
    };

    // 1. Dense logarithmic grid (1 Hz .. Nyquist): catches ultra-narrow low-frequency Q peaks (e.g. 30 Hz Q=10)
    const double f_nyq = 0.5 * fs;
    const double f_lo = 1.0;
    const double log_span = std::log(f_nyq / f_lo);
    probe(0.0);
    for (int k = 0; k <= 4096; ++k) {
        probe(f_lo * std::exp(log_span * (static_cast<double>(k) / 4096.0)));
    }
    // 2. Uniform linear grid
    for (int k = 0; k <= 2048; ++k) {
        probe(f_nyq * (static_cast<double>(k) / 2048.0));
    }
    // 3. Exact center frequencies + local dense brackets around every filter
    for (const auto& s : specs) {
        if (!s.enabled || s.freq <= 0.0 || s.freq >= f_nyq) continue;
        probe(s.freq);
        const double bw = std::max(0.5, s.freq / std::max(0.25, s.q));
        for (int j = -20; j <= 20; ++j) {
            probe(s.freq + (static_cast<double>(j) / 10.0) * bw);
        }
    }
    // 4. Local golden-section refinement around peak frequency
    double lo = std::max(0.0, best_f - std::max(2.0, best_f * 0.02));
    double hi = std::min(f_nyq, best_f + std::max(2.0, best_f * 0.02));
    constexpr double phi = 0.6180339887498949;
    for (int it = 0; it < 24; ++it) {
        double m1 = hi - phi * (hi - lo);
        double m2 = lo + phi * (hi - lo);
        double v1 = eval_mag(m1);
        double v2 = eval_mag(m2);
        if (v1 > best_mag) { best_mag = v1; best_f = m1; }
        if (v2 > best_mag) { best_mag = v2; best_f = m2; }
        if (v1 < v2) lo = m1; else hi = m2;
    }
    return 20.0 * std::log10(std::max(best_mag, 1.0));
}
