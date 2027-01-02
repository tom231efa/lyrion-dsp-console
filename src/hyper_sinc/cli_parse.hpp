#pragma once

#include "cli_usage.hpp"
#include "dsd_output.hpp"
#include "rate_plan.hpp"
#include "spatial_eq.hpp"
#include "turntable_addon.hpp"
#include "telemetry.hpp"
#include <functional>

inline DeemphMode parse_deemph(const std::string& mode, const std::string& opt) {
    if (mode == "off") return DeemphMode::Off;
    if (mode == "linear") return DeemphMode::Linear;
    if (mode == "minimum" || mode == "min") return DeemphMode::Minimum;
    throw std::invalid_argument("Invalid " + opt + " (must be off, linear, or minimum)");
}

// Options of the sound-field stage. Returns false when `opt` is not one of them.
inline bool parse_field_option(const std::string& opt, const std::function<std::string()>& next, field::Params& f) {
    const auto split = [](const std::string& s, char at_each) {
        std::vector<std::string> out;
        size_t from = 0;
        for (size_t at; (at = s.find(at_each, from)) != std::string::npos; from = at + 1) out.push_back(s.substr(from, at - from));
        out.push_back(s.substr(from));
        return out;
    };
    const auto fields = [&](size_t count) {
        const std::string s = next();
        auto out = split(s, ',');
        if (count != 0 && out.size() != count) throw std::invalid_argument("Invalid " + opt + " (expected " + std::to_string(count) + " fields): " + s);
        return out;
    };
    const auto number = [&](const std::string& s, double lo, double hi) {
        double v = 0.0;
        if (!loudness::parse_decimal_range(s, lo, hi, v)) throw std::invalid_argument("Out-of-range value in " + opt + ": " + s);
        return v;
    };
    if (opt == "--xtc") {
        const auto t = fields(3);
        f.xtc_mode = t[0] == "regularized" ? 1 : t[0] == "race" ? 2 : 0;
        if (f.xtc_mode == 0) throw std::invalid_argument("Invalid --xtc mode: " + t[0]);
        f.xtc_span_deg = number(t[1], 10.0, 70.0);
        f.xtc_strength = number(t[2], 0.0, 1.0);
    } else if (opt == "--stereo-field") {
        const auto t = fields(2);
        f.bass_width_db = number(t[0], 0.0, 8.0);
        f.centre_tone = number(t[1], 0.0, 1.0);
    } else if (opt == "--xo-phase") {
        f.crossovers.clear();
        for (const auto& item : fields(0)) {
            const size_t colon = item.find(':');
            if (colon == std::string::npos) throw std::invalid_argument("Invalid --xo-phase item (expected hz:order): " + item);
            const double order = number(item.substr(colon + 1), 2.0, 8.0);
            if (order != 2.0 && order != 4.0 && order != 8.0) throw std::invalid_argument("Invalid --xo-phase order (2, 4 or 8): " + item);
            f.crossovers.push_back({number(item.substr(0, colon), 40.0, 12000.0), static_cast<int>(order)});
        }
        if (f.crossovers.size() > 3) throw std::invalid_argument("Invalid --xo-phase (at most 3 crossovers)");
    } else if (opt == "--box-phase") {
        const auto t = fields(3);
        f.box = t[0] == "sealed" ? 1 : t[0] == "vented" ? 2 : 0;
        if (f.box == 0) throw std::invalid_argument("Invalid --box-phase type: " + t[0]);
        f.box_hz = number(t[1], 20.0, 200.0);
        f.box_q = number(t[2], 0.3, 2.0);
    } else if (opt == "--headphone") {
        const auto t = fields(0);
        if (t.size() < 2 || t.size() > 34) throw std::invalid_argument("Invalid --headphone (expected strength, bass and up to 32 sections)");
        f.headphone_strength = number(t[0], 0.0, 1.0);
        f.headphone_bass_db = number(t[1], 0.0, 6.0);
        f.headphone.clear();
        for (size_t i = 2; i < t.size(); ++i) {
            const auto b = split(t[i], ':');
            if (b.size() != 4 || (b[0] != "L" && b[0] != "P" && b[0] != "H"))
                throw std::invalid_argument("Invalid --headphone section (expected L|P|H:hz:db:q): " + t[i]);
            f.headphone.push_back({b[0][0], number(b[1], 10.0, 22050.0), number(b[2], -24.0, 24.0), number(b[3], 0.01, 10.0)});
        }
    } else {
        return false;
    }
    return true;
}

inline brand_dsp::OtlLoad parse_otl_load(std::string_view name) {
    for (const auto& load : brand_dsp::OTL_LOADS) if (load.name == name) return load;
    if (!name.starts_with("custom:"))
        throw std::invalid_argument("Unknown --otl-hd820 load: " + std::string(name));
    name.remove_prefix(7);
    const auto i = name.find(':'), j = name.rfind(':');
    double ohms, peak, hz;
    if (i == j || !loudness::parse_decimal_range(name.substr(0, i), 16, 1000, ohms) ||
        !loudness::parse_decimal_range(name.substr(i + 1, j - i - 1), 16, 2000, peak) ||
        !loudness::parse_decimal_range(name.substr(j + 1), 20, 300, hz))
        throw std::invalid_argument("Invalid --otl-hd820 load (expected custom:ohms:peak_ohms:peak_hz in 16..1000, 16..2000, 20..300)");
    return brand_dsp::OtlLoad::custom(ohms, peak, hz);
}

inline int parse_and_validate_cli(int argc, char** argv, UpsamplerConfig& cfg, bool& help_requested) {
    help_requested = false;
    bool cutoff_explicit = false;
    bool brir_dir_arg = false;
    bool route_id_arg = false;
    bool stream_id_arg = false;
    bool preset_id_arg = false;
    bool client_mac_arg = false;
    bool quartet_hf_arg = false;
    bool quartet_lf_arg = false;
    std::string brir_raw;
    std::string brir_wav_raw;
    std::string brir_head_raw;
    std::string layout_raw;
    std::string loudness_raw;
    std::string style_path;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&]() -> std::string {
            if (i + 1 >= argc) { throw std::invalid_argument("Missing arg for " + a); }
            return argv[++i];
        };
        if (a == "--in-rate") cfg.in_rate = parse_strict_int(next(), a);
        else if (a == "--ratio") cfg.ratio = parse_strict_int(next(), a);
        else if (a == "--taps") cfg.taps = parse_strict_u64(next(), a);
        else if (a == "--window") cfg.window = next();
        else if (a == "--style-file") style_path = next();
        else if (a == "--style-response") cfg.style_response = true;
        else if (a == "--voicing") cfg.voicing = parse_voicing(next());
        else if (a == "--shaper") cfg.shaper = next();
        else if (a == "--peq") cfg.peq_file = next();
        else if (a == "--peq-mode") cfg.peq_mode = next();
        else if (a == "--conv") cfg.conv_wav = next();
        else if (a == "--crossfeed") cfg.crossfeed = next();
        else if (parse_field_option(a, next, cfg.field)) {}
        else if (a == "--mojo2-eq") {
            std::string s = next();
            if (s.empty() || s.back() == ',') {
                throw std::invalid_argument("Invalid --mojo2-eq (expected 4 comma-separated integers -9..9): " + s);
            }
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() != 4) {
                throw std::invalid_argument("Invalid --mojo2-eq (expected 4 comma-separated integers -9..9): " + s);
            }
            for (int k = 0; k < 4; ++k) {
                int v = parse_strict_int(toks[k], a);
                if (v < -9 || v > 9) {
                    throw std::invalid_argument("Out-of-range --mojo2-eq value (must be -9..9): " + toks[k]);
                }
                cfg.mojo2_eq[k] = v;
            }
        }
        else if (a == "--mojo2-fit") {
            int v = parse_strict_int(next(), a);
            if (v < 0 || v > 2) throw std::invalid_argument("Invalid --mojo2-fit (must be 0..2)");
            cfg.mojo2_fit = v;
        }
        else if (a == "--quartet-eq") {
            std::string s = next();
            if (s.empty() || s.back() == ',') {
                throw std::invalid_argument("Invalid --quartet-eq (expected 10 comma-separated numbers -18..18): " + s);
            }
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() != 10) {
                throw std::invalid_argument("Invalid --quartet-eq (expected 10 comma-separated numbers -18..18): " + s);
            }
            for (int k = 0; k < 10; ++k) {
                double v = parse_strict_double(toks[k], a);
                if (v < -18.0 || v > 18.0) {
                    throw std::invalid_argument("Out-of-range --quartet-eq value (must be -18..18): " + toks[k]);
                }
                cfg.quartet_eq[k] = std::round(v * 2.0) * 0.5;
            }
        }
        else if (a == "--quartet-strict") cfg.quartet_strict = true;
        else if (a == "--quartet-hf") {
            if (quartet_hf_arg) throw std::invalid_argument("Duplicate --quartet-hf option");
            quartet_hf_arg = true;
            std::string s = next();
            if (s != "off" && s != "18k" && s != "40k") {
                throw std::invalid_argument("Invalid --quartet-hf (must be off, 18k, or 40k): " + s);
            }
            cfg.quartet_hf = std::move(s);
        }
        else if (a == "--quartet-lf") {
            if (quartet_lf_arg) throw std::invalid_argument("Duplicate --quartet-lf option");
            quartet_lf_arg = true;
            std::string s = next();
            if (s != "off" && s != "15" && s != "10" && s != "3") {
                throw std::invalid_argument("Invalid --quartet-lf (must be off, 15, 10, or 3): " + s);
            }
            cfg.quartet_lf = std::move(s);
        }
        else if (a == "--deemph") cfg.deemph = parse_deemph(next(), a);
        else if (a == "--lead-in-as") {
            std::istringstream line(next());
            std::vector<std::string> options{argv[0]};
            for (std::string item; std::getline(line, item, '\x1f');) options.push_back(item);
            std::vector<char*> args;
            for (auto& item : options) args.push_back(item.data());
            auto its = std::make_shared<UpsamplerConfig>();
            if (parse_and_validate_cli(static_cast<int>(args.size()), args.data(), *its, help_requested) != 0 || help_requested) {
                throw std::invalid_argument("Invalid --lead-in-as (expected options, separated by 0x1F)");
            }
            cfg.lead_in_as = std::move(its);
        }
        else if (a == "--phase-invert") cfg.phase_invert = true;
        else if (a == "--linkwitz") {
            std::string s = next();
            if (s.empty() || s.back() == ',') throw std::invalid_argument("Invalid --linkwitz (expected f0,Q0,fp,Qp): " + s);
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() != 4) throw std::invalid_argument("Invalid --linkwitz (expected 4 comma-separated floats): " + s);
            cfg.lt_f0 = parse_strict_double(toks[0], a);
            cfg.lt_q0 = parse_strict_double(toks[1], a);
            cfg.lt_fp = parse_strict_double(toks[2], a);
            cfg.lt_qp = parse_strict_double(toks[3], a);
            cfg.linkwitz_on = true;
        }
        else if (a == "--rme-loudness") {
            std::string s = next();
            if (s.empty() || s.back() == ',') throw std::invalid_argument("Invalid --rme-loudness (expected bass,treble,ref_db,vol_db): " + s);
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            cfg.rme_iso226 = toks.size() == 3 && toks[0] == "iso226";
            if (toks.size() != 4 && !cfg.rme_iso226) throw std::invalid_argument("Invalid --rme-loudness (expected 4 comma-separated floats, or iso226,ref_db,vol_db): " + s);
            if (!cfg.rme_iso226) {
                cfg.rme_bass_db   = parse_strict_double(toks[0], a);
                cfg.rme_treble_db = parse_strict_double(toks[1], a);
            }
            cfg.rme_ref_db    = parse_strict_double(toks[toks.size() - 2], a);
            cfg.rme_vol_db    = parse_strict_double(toks.back(), a);
            cfg.rme_loudness_on = true;
        }
        else if (a == "--volume-file") cfg.volume_file = next();
        else if (a == "--volume-curve") {
            std::string c = next();
            if (c == "squeezeplay") cfg.volume_squeezeplay = true;
            else if (c == "squeezebox2") cfg.volume_squeezeplay = false;
            else throw std::invalid_argument("Invalid --volume-curve (must be squeezeplay or squeezebox2): " + c);
        }
        else if (a == "--tape") {
            std::string s = next();
            if (s.empty() || s.back() == ',') throw std::invalid_argument("Invalid --tape (expected drive,sat,width,mix[,asym[,speed]]): " + s);
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() < 4 || toks.size() > 6) throw std::invalid_argument("Invalid --tape (expected 4..6 comma-separated values): " + s);
            cfg.tape_drive = parse_strict_double(toks[0], a);
            cfg.tape_sat   = parse_strict_double(toks[1], a);
            cfg.tape_width = parse_strict_double(toks[2], a);
            cfg.tape_mix   = parse_strict_double(toks[3], a);
            cfg.tape_asym  = (toks.size() >= 5) ? parse_strict_double(toks[4], a) : 0.0;
            cfg.tape_speed_ips = (toks.size() >= 6) ? parse_strict_int(toks[5], a) : 0;
            cfg.tape_on = true;
        }
        else if (a == "--tube-300b") {
            std::string s = next();
            if (s.empty() || s.back() == ',') throw std::invalid_argument("Invalid --tube-300b (expected drive,mix): " + s);
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() != 2) throw std::invalid_argument("Invalid --tube-300b (expected 2 comma-separated values): " + s);
            cfg.tube_300b_drive = parse_strict_double(toks[0], a);
            cfg.tube_300b_mix   = parse_strict_double(toks[1], a);
            cfg.tube_300b_on = true;
        }
        else if (a == "--pass-h2") {
            std::string s = next();
            if (s.empty() || s.back() == ',') throw std::invalid_argument("Invalid --pass-h2 (expected level_pct,pos|neg): " + s);
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() != 2) throw std::invalid_argument("Invalid --pass-h2 (expected 2 comma-separated values): " + s);
            cfg.pass_h2_level = parse_strict_double(toks[0], a);
            if (toks[1] == "pos") cfg.pass_h2_pos = true;
            else if (toks[1] == "neg") cfg.pass_h2_pos = false;
            else throw std::invalid_argument("Invalid --pass-h2 polarity (must be pos or neg): " + toks[1]);
            cfg.pass_h2_on = true;
        }
        else if (a == "--pultec") {
            std::string s = next();
            if (s.empty() || s.back() == ',') throw std::invalid_argument("Invalid --pultec (expected 8 comma-separated values): " + s);
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() != 8) throw std::invalid_argument("Invalid --pultec (expected 8 comma-separated values): " + s);
            cfg.pultec_lf_freq       = parse_strict_int(toks[0], a);
            cfg.pultec_lf_boost      = parse_strict_double(toks[1], a);
            cfg.pultec_lf_atten      = parse_strict_double(toks[2], a);
            cfg.pultec_hf_freq       = parse_strict_int(toks[3], a);
            cfg.pultec_hf_boost      = parse_strict_double(toks[4], a);
            cfg.pultec_hf_bw         = parse_strict_double(toks[5], a);
            cfg.pultec_hf_atten_freq = parse_strict_int(toks[6], a);
            cfg.pultec_hf_atten      = parse_strict_double(toks[7], a);
            cfg.pultec_on = true;
        }
        else if (a == "--neve-1073") {
            std::string s = next();
            if (s.empty() || s.back() == ',') throw std::invalid_argument("Invalid --neve-1073 (expected drive,mix): " + s);
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() != 2) throw std::invalid_argument("Invalid --neve-1073 (expected 2 comma-separated values): " + s);
            cfg.neve_1073_drive = parse_strict_double(toks[0], a);
            cfg.neve_1073_mix   = parse_strict_double(toks[1], a);
            cfg.neve_1073_on = true;
        }
        else if (a == "--otl-hd820") {
            std::string s = next();
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if ((toks.size() != 2 && toks.size() != 3) || s.back() == ',')
                throw std::invalid_argument("Invalid --otl-hd820 (expected r_out,chamber_pct[,load]): " + s);
            cfg.otl_r_out       = parse_strict_double(toks[0], a);
            cfg.otl_chamber_pct = parse_strict_double(toks[1], a);
            if (cfg.otl_r_out < 0 || cfg.otl_r_out > 120 || cfg.otl_chamber_pct < 0 || cfg.otl_chamber_pct > 100)
                throw std::invalid_argument("Invalid --otl-hd820 (r_out in 0..120, chamber_pct in 0..100)");
            cfg.otl_load = parse_otl_load(toks.size() == 3 ? toks[2] : "hd820");
            cfg.otl_hd820_on = true;
        }
        else if (a == "--r2r-dac") {
            if (cfg.dac_arg) throw std::invalid_argument("Duplicate --r2r-dac option");
            cfg.dac_arg = true;
            cfg.dac_params = r2r::Params::parse(next());
        }
        else if (a == "--turntable") {
            if (cfg.turntable_on) throw std::invalid_argument("Duplicate --turntable option");
            std::string s = next();
            if (s.empty() || s.back() == ',') {
                throw std::invalid_argument("Invalid --turntable (expected model,mix,groove,crosstalk,subsonic[,defects[,wow]]): " + s);
            }
            std::vector<std::string> toks;
            std::stringstream ss(s);
            std::string item;
            while (std::getline(ss, item, ',')) toks.push_back(item);
            if (toks.size() < 5 || toks.size() > 7) {
                throw std::invalid_argument("Invalid --turntable (expected 5, 6, or 7 comma-separated values): " + s);
            }
            if (brand_dsp::TurntableStage::parse_model_id(toks[0]) < 0) {
                throw std::invalid_argument("Invalid --turntable model (expected lp12_mc|sl1200_mm|garrard_spu|emt_927): " + toks[0]);
            }
            cfg.turntable_model     = toks[0];
            cfg.turntable_mix       = parse_strict_double(toks[1], a);
            cfg.turntable_groove    = parse_strict_double(toks[2], a);
            cfg.turntable_crosstalk = parse_strict_double(toks[3], a);
            if (toks[4] == "0") cfg.turntable_subsonic = 0;
            else if (toks[4] == "1") cfg.turntable_subsonic = 1;
            else throw std::invalid_argument("Invalid --turntable subsonic (must be literal 0 or 1): " + toks[4]);
            cfg.turntable_defects   = (toks.size() >= 6) ? parse_strict_double(toks[5], a) : 0.0;
            cfg.turntable_wow       = (toks.size() >= 7) ? parse_strict_double(toks[6], a) : 0.0;
            if (cfg.turntable_defects < 0.0 || cfg.turntable_defects > 1.0 ||
                cfg.turntable_wow < 0.0 || cfg.turntable_wow > 1.0) {
                throw std::invalid_argument("Invalid --turntable defects/wow (must be in [0, 1]): " + s);
            }
            cfg.turntable_on = true;
        }
        else if (a == "--shellac") {
            auto& p = cfg.shellac;
            if (!p.model.empty()) throw std::invalid_argument("Duplicate --shellac option");
            const std::string s = next();
            std::stringstream in(s);
            std::array<std::string, 6> fields;
            for (auto& t : fields) {
                if (!std::getline(in, t, ',') || t.empty())
                    throw std::invalid_argument("Invalid --shellac (expected model,needle,level_db,noise,crackle,wow)");
            }
            if (!in.eof()) throw std::invalid_argument("Extra --shellac field");
            p.model = fields[0];
            p.needle = fields[1];
            if (p.model != "acoustic_1910" && p.model != "orthophonic_1926" && p.model != "radiogram_1938")
                throw std::invalid_argument("Invalid --shellac model: " + p.model);
            if (p.needle != "soft" && p.needle != "medium" && p.needle != "loud")
                throw std::invalid_argument("Invalid --shellac needle: " + p.needle);
            p.level_db = parse_strict_double(fields[2], a);
            p.noise = parse_strict_double(fields[3], a);
            p.crackle = parse_strict_double(fields[4], a);
            p.wow = parse_strict_double(fields[5], a);
            if (std::abs(p.level_db) > 6 || p.noise < 0 || p.noise > 2 || p.crackle < 0 ||
                p.crackle > 2 || p.wow < 0 || p.wow > 2)
                throw std::invalid_argument("Invalid --shellac range (level -6..6, noise/crackle/wow 0..2)");
        }
        else if (a == "--turntable-seed") {
            if (cfg.turntable_seed.has_value()) throw std::invalid_argument("Duplicate --turntable-seed option");
            cfg.turntable_seed = brand_dsp::tt_ext::parse_strict_seed(next());
        }
        else if (a == "--brir") {
            if (cfg.brir_arg) throw std::invalid_argument("Duplicate --brir option");
            cfg.brir_arg = true;
            brir_raw = next();
        }
        else if (a == "--brir-wav") {
            if (cfg.brir_wav_arg) throw std::invalid_argument("Duplicate --brir-wav option");
            cfg.brir_wav_arg = true;
            brir_wav_raw = next();
        }
        else if (a == "--brir-dir") {
            if (brir_dir_arg) throw std::invalid_argument("Duplicate --brir-dir option");
            brir_dir_arg = true;
            cfg.brir_dir = next();
        }
        else if (a == "--brir-head") {
            if (!brir_head_raw.empty()) throw std::invalid_argument("Duplicate --brir-head option");
            brir_head_raw = next();
            if (brir::hrtf::parse_head_id(brir_head_raw) < 0) throw std::invalid_argument("Invalid --brir-head: " + brir_head_raw);
        }
        else if (a == "--tail") cfg.tail_query = true;
        else if (a == "--brir-preview") {
            if (cfg.brir_preview) throw std::invalid_argument("Duplicate --brir-preview option");
            cfg.brir_preview = true;
        }
        else if (a == "--loudness-match") {
            if (cfg.loudness_arg) throw std::invalid_argument("Duplicate --loudness-match option");
            cfg.loudness_arg = true;
            loudness_raw = next();
        }
        else if (a == "--route-id") {
            if (route_id_arg) throw std::invalid_argument("Duplicate --route-id option");
            route_id_arg = true;
            std::string s = next();
            if (!loudness::is_hex32(s)) throw std::invalid_argument("Invalid --route-id (expected 32 lowercase hex chars)");
            cfg.route_id = std::move(s);
        }
        else if (a == "--stream-id") {
            if (stream_id_arg) throw std::invalid_argument("Duplicate --stream-id option");
            stream_id_arg = true;
            std::string s = next();
            if (!loudness::is_hex32(s)) throw std::invalid_argument("Invalid --stream-id (expected 32 lowercase hex chars)");
            cfg.stream_id = std::move(s);
        }
        else if (a == "--preset-id") {
            if (preset_id_arg) throw std::invalid_argument("Duplicate --preset-id option");
            preset_id_arg = true;
            std::string s = next();
            if (!loudness::is_safe_id(s)) throw std::invalid_argument("Invalid --preset-id");
            cfg.preset_id = std::move(s);
        }
        else if (a == "--client-mac") {
            if (client_mac_arg) throw std::invalid_argument("Duplicate --client-mac option");
            client_mac_arg = true;
            std::string s = next();
            if (!loudness::is_safe_mac12(s)) throw std::invalid_argument("Invalid --client-mac (expected 12 lowercase hex chars)");
            cfg.client_mac = std::move(s);
        }
        else if (a == "--beta") cfg.beta = parse_strict_double(next(), a);
        else if (a == "--cutoff") { cfg.cutoff_frac = parse_strict_double(next(), a); cutoff_explicit = true; }
        else if (a == "--block") cfg.block_size = parse_strict_u64(next(), a);
        else if (a == "--headroom") cfg.headroom_db = parse_strict_double(next(), a);
        else if (a == "--out-bits") cfg.out_bits = parse_strict_int(next(), a);
        else if (a == "--no-dither") cfg.shaper = "none";
        else if (a == "--cache-dir") cfg.cache_dir = next();
        else if (a == "--lead-in") cfg.lead_in_file = next();
        else if (a == "--lead-out") cfg.lead_out_file = next();
        else if (a == "--lead-in-gain") cfg.lead_in_gain_db = parse_strict_double(next(), a);
        else if (a == "--lead-out-gain") cfg.lead_out_gain_db = parse_strict_double(next(), a);
        else if (a == "--lead-in-short") cfg.lead_in_short = true;
        else if (a == "--soft-start") cfg.soft_start = true;
        else if (a == "--edge-frames") cfg.edge_frames = parse_strict_int(next(), a);
        else if (a == "--telemetry") cfg.telemetry_file = next();
        else if (a == "--threads") cfg.threads = parse_strict_int(next(), a);
        else if (a == "--wav-header") cfg.wav_header = true;
        else if (a == "--dsd") {
            cfg.dsd_rate = parse_strict_int(next(), a);
            if (dsd_multiple(cfg.dsd_rate) == 0) throw std::invalid_argument("Invalid --dsd (must be 64, 128, 256 or 512 times 44100 or 48000)");
        }
        else if (a == "--modulator-file") cfg.modulator_file = next();
        else if (a == "--in-layout") {
            if (!layout_raw.empty()) throw std::invalid_argument("Duplicate --in-layout option");
            layout_raw = next();
            cfg.surround.layout = brir::SurroundParams::parse_layout(layout_raw);
            cfg.in_f32 = true;
        }
        else if (a == "--in-f32") cfg.in_f32 = true;
        else if (a == "--in-peak") cfg.in_peak = parse_strict_double(next(), a);
        else if (a == "--force-proof") cfg.force_proof = true;
        else if (a == "--pair") {
            const std::string which = next();
            if (which != "front" && which != "other") throw std::invalid_argument("Invalid --pair (must be front or other)");
            cfg.pair = which == "front" ? UpsamplerConfig::Pair::Front : UpsamplerConfig::Pair::Other;
        }
        else if (a == "--trim-delay") cfg.trim_delay = true;
        else if (a == "--no-trim-delay") cfg.trim_delay = false;
        else if (a == "--benchmark") cfg.benchmark = true;
        else if (a == "-h" || a == "--help") { print_usage(); help_requested = true; return 0; }
        else { std::cerr << "Unknown option: " << a << "\n"; return 2; }
    }

    if (!cutoff_explicit) {
        cfg.cutoff_frac = (cfg.window == "kaiser") ? 0.995 : 1.0;
    }

    if (cfg.in_rate < 8000 || cfg.in_rate > 768000) {
        std::cerr << "Invalid --in-rate (must be 8000..768000)\n"; return 2;
    }
    if (cfg.ratio != 1 && cfg.ratio != 2 && cfg.ratio != 4 && cfg.ratio != 8 && cfg.ratio != 16) {
        std::cerr << "Invalid --ratio (must be 1, 2, 4, 8, or 16)\n"; return 2;
    }
    const int64_t check_out_rate = static_cast<int64_t>(cfg.in_rate) * static_cast<int64_t>(cfg.ratio);
    if (check_out_rate > 768000) {
        std::cerr << "Invalid output sample rate (" << check_out_rate << " Hz exceeds 768000 Hz ceiling)\n";
        return 2;
    }
    if (cfg.dsd_rate != 0) {
        const int64_t ratio = cfg.dsd_rate / check_out_rate;
        if (cfg.dsd_rate % check_out_rate != 0 || ratio < 4 || ratio > 192) {
            std::cerr << "Invalid --dsd (must be 4 to 192 times the output rate)\n"; return 2;
        }
        if (cfg.wav_header || cfg.edge_frames * ratio % 8 != 0) {
            std::cerr << "Invalid --dsd with --wav-header, or with --edge-frames that do not make whole bytes\n"; return 2;
        }
    }
    if (cfg.out_bits != 24 && cfg.out_bits != 32) {
        std::cerr << "Invalid --out-bits (must be 24 or 32)\n"; return 2;
    }
    if (cfg.block_size < 64 || cfg.block_size > 65536) {
        std::cerr << "Invalid --block (must be 64..65536)\n"; return 2;
    }
    if (cfg.taps < 256 || cfg.taps > 33554432ULL) {
        std::cerr << "Invalid --taps (must be 256..33554432)\n"; return 2;
    }
    if (!std::isfinite(cfg.headroom_db) || cfg.headroom_db < -60.0 || cfg.headroom_db > 0.0) {
        std::cerr << "Invalid --headroom (must be -60..0 dB)\n"; return 2;
    }
    if (!std::isfinite(cfg.beta) || cfg.beta < 0.0 || cfg.beta > 40.0) {
        std::cerr << "Invalid --beta (must be 0..40)\n"; return 2;
    }
    if (!std::isfinite(cfg.cutoff_frac) || cfg.cutoff_frac <= 0.1 || cfg.cutoff_frac > 1.0) {
        std::cerr << "Invalid --cutoff (must be (0.1, 1.0])\n"; return 2;
    }
    if (cfg.threads < 0 || cfg.threads > 256) {
        std::cerr << "Invalid --threads (must be 0..256)\n"; return 2;
    }
    if (cfg.window != "wta" && cfg.window != "p20" && cfg.window != "q20" && cfg.window != "kaiser" &&
        !PolyphaseUltraSincWTA::is_special_window(cfg.window)) {
        std::cerr << "Invalid --window (must be wta, p20, q20, kaiser, fluency, apodizing, gauss150, gauss180, nos, or style:<id>)\n"; return 2;
    }
    const bool style = PolyphaseUltraSincWTA::is_style(cfg.window);
    if (style && !is_style_id(std::string_view(cfg.window).substr(6))) {
        std::cerr << "Invalid --window style (its id is 1..32 of a-z, 0-9 and -, not beginning with -)\n"; return 2;
    }
    if (style == style_path.empty() || (cfg.style_response && !style)) {
        std::cerr << "Invalid --window, --style-file or --style-response (a style needs its file, and they need a style)\n"; return 2;
    }
    if (cfg.shaper != "auto" && cfg.shaper != "ns192" && cfg.shaper != "ns768" &&
        cfg.shaper != "tpdf" && cfg.shaper != "none") {
        std::cerr << "Invalid --shaper (must be auto, ns192, ns768, tpdf, or none)\n"; return 2;
    }
    if (cfg.peq_mode != "linear" && cfg.peq_mode != "minimum") {
        std::cerr << "Invalid --peq-mode (must be linear or minimum)\n"; return 2;
    }
    if (!brand_dsp::ExtendedCrossfeed::is_valid_mode(cfg.crossfeed)) {
        std::cerr << "Invalid --crossfeed mode: " << cfg.crossfeed << "\n"; return 2;
    }
    if (!cfg.shellac.model.empty() && (cfg.turntable_on || cfg.dac_arg || cfg.tape_on)) {
        std::cerr << "Invalid --shellac conflict with --turntable, --tape or --r2r-dac\n"; return 2;
    }
    if (cfg.turntable_seed.has_value() && cfg.shellac.model.empty() && !cfg.turntable_on && !cfg.dac_arg && !cfg.tube_300b_on && !cfg.tape_on && cfg.dsd_rate == 0) {
        std::cerr << "Invalid --turntable-seed without --turntable, --shellac, --r2r-dac, --tube-300b, --tape or --dsd\n"; return 2;
    }
    if (!cfg.trim_delay && !(cfg.lead_in_file.empty() && cfg.lead_out_file.empty())) {
        std::cerr << "Invalid --lead-in or --lead-out with --no-trim-delay\n"; return 2;
    }
    if (cfg.edge_frames < 0 || cfg.edge_frames > 65536) {
        std::cerr << "Invalid --edge-frames (must be 0..65536)\n"; return 2;
    }
    if (!(std::abs(cfg.lead_in_gain_db) <= 60.0 && std::abs(cfg.lead_out_gain_db) <= 60.0)) {
        std::cerr << "Invalid --lead-in-gain or --lead-out-gain (must be -60..60)\n"; return 2;
    }
    if (!(cfg.in_peak >= 0.01 && cfg.in_peak <= 100.0)) {
        std::cerr << "Invalid --in-peak (must be 0.01..100)\n"; return 2;
    }
    if (cfg.brir_arg) {
        cfg.brir = loudness::parse_brir_cli(brir_raw);
        if (!brir_head_raw.empty()) cfg.brir.head = brir_head_raw;
    } else if (!brir_head_raw.empty()) {
        std::cerr << "Invalid --brir-head without --brir\n"; return 2;
    }
    if (cfg.brir_wav_arg) {
        if (!brir::basename_ok(brir_wav_raw)) {
            std::cerr << "Invalid --brir-wav basename: " << brir_wav_raw << "\n"; return 2;
        }
        if (!cfg.brir_arg || cfg.brir.room != "custom") {
            std::cerr << "Invalid --brir-wav (only allowed with --brir custom,...)\n"; return 2;
        }
        cfg.brir.wav_file = brir_wav_raw;
    }
    if (cfg.brir_arg && cfg.brir.room == "custom" && cfg.brir.active() && cfg.brir.wav_file.empty()) {
        std::cerr << "Invalid --brir custom without --brir-wav\n"; return 2;
    }
    if (cfg.loudness_arg) {
        cfg.loudness = loudness::parse_loudness_cli(loudness_raw, cfg.headroom_db);
    }
    if (cfg.field.xtc_on() && cfg.field.stereo_on()) {
        std::cerr << "Invalid --xtc conflict with --stereo-field\n"; return 2;
    }
    if ((cfg.field.xtc_on() || cfg.field.stereo_on() || cfg.field.phase_on()) && (cfg.brir.active() || cfg.crossfeed != "off")) {
        std::cerr << "Invalid loudspeaker field option conflict with --brir or --crossfeed\n"; return 2;
    }
    if (cfg.brir.active()) {
        if (cfg.crossfeed != "off") {
            std::cerr << "Invalid --brir conflict with active --crossfeed\n"; return 2;
        }
        if (!cfg.conv_wav.empty() || cfg.linkwitz_on) {
            std::cerr << "Invalid --brir conflict with speaker --conv or --linkwitz\n"; return 2;
        }
    }
    if (!layout_raw.empty()) {
        if (!cfg.brir.active() || cfg.brir_preview) {
            std::cerr << "Invalid --in-layout without a room (needs --brir with a mix above 0, and no --brir-preview)\n"; return 2;
        }
        if (cfg.in_rate < 44100) {
            std::cerr << "Invalid --in-layout (its room needs an --in-rate of 44100 or more)\n"; return 2;
        }
        // The room moves to the input. Nothing else of the chain has to know of it.
        static_cast<brir::Params&>(cfg.surround) = std::exchange(cfg.brir, {});
    }
    if (cfg.brir_preview) {
        if (!cfg.brir_arg) {
            std::cerr << "Invalid --brir-preview without --brir\n"; return 2;
        }
        if (cfg.brir.room == "custom" && cfg.brir.wav_file.empty()) {
            std::cerr << "Invalid --brir-preview custom without --brir-wav\n"; return 2;
        }
        return 0;
    }
    if (style && !cfg.tail_query) { // which does not depend on it
        try {
            cfg.style = StyleFilter::load(style_path, cfg.in_rate, plan_rates(cfg).r1);
        } catch (const std::exception& e) { // no reason to stop the music
            std::cerr << e.what() << "\n";
            cfg.style_error = e.what();
            cfg.window = "wta";
        }
    }
    return 0;
}
