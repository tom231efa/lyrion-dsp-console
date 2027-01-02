#pragma once

#include "loudness_proof.hpp"
#include "neve_otl.hpp"
#include "pultec.hpp"
#include "spatial_eq.hpp"
#include "shellac.hpp"
#include "tape.hpp"
#include "turntable_addon.hpp"
#include "upsampler_wta.hpp"
#include "analog_amps.hpp"
#include <array>
#include <bit>
#include <cmath>
#include <complex>
#include <cstring>
#include <functional>
#include <memory>

namespace loudness {

using Cplx = std::complex<double>;
using Mat2 = std::array<Cplx, 4>; // 0=LL, 1=LR, 2=RL, 3=RR

inline Mat2 mat_mul(const Mat2& a, const Mat2& b) noexcept {
    return {
        a[0] * b[0] + a[2] * b[1], // LL
        a[1] * b[0] + a[3] * b[1], // LR
        a[0] * b[2] + a[2] * b[3], // RL
        a[1] * b[2] + a[3] * b[3], // RR
    };
}

inline void mat_scale_diag(Mat2& m, Cplx g0, Cplx g1) noexcept {
    m[0] *= g0; m[2] *= g0;
    m[1] *= g1; m[3] *= g1;
}

inline Cplx eval_bq(const brand_dsp::BQ& q, double f, double fs) noexcept {
    const Cplx z1 = std::polar(1.0, -2.0 * brir::kPi * f / fs);
    const Cplx z2 = z1 * z1;
    const Cplx num = static_cast<double>(q.b0) + static_cast<double>(q.b1) * z1 + static_cast<double>(q.b2) * z2;
    const Cplx den = 1.0 + static_cast<double>(q.a1) * z1 + static_cast<double>(q.a2) * z2;
    return num / den;
}

inline Cplx eval_bq_ld(const brand_dsp::BQLd& q, double f, double fs) noexcept {
    const Cplx z1 = std::polar(1.0, -2.0 * brir::kPi * f / fs);
    const Cplx z2 = z1 * z1;
    const Cplx num = static_cast<double>(q.b0) + static_cast<double>(q.b1) * z1 + static_cast<double>(q.b2) * z2;
    const Cplx den = 1.0 + static_cast<double>(q.a1) * z1 + static_cast<double>(q.a2) * z2;
    return num / den;
}

inline Cplx eval_biquad(const BiquadFilter& q, double f, double fs) noexcept {
    const Cplx z1 = std::polar(1.0, -2.0 * brir::kPi * f / fs);
    const Cplx z2 = z1 * z1;
    const Cplx num = static_cast<double>(q.b0) + static_cast<double>(q.b1) * z1 + static_cast<double>(q.b2) * z2;
    const Cplx den = 1.0 + static_cast<double>(q.a1) * z1 + static_cast<double>(q.a2) * z2;
    return num / den;
}

template <size_t M>
inline Cplx eval_voice_bank(const voice::Bank<M>& bank, double f, double fs) noexcept {
    if (!bank.active) return {1.0, 0.0};
    const Cplx z1 = std::polar(1.0, -2.0 * brir::kPi * f / fs);
    const Cplx z2 = z1 * z1;
    Cplx h{1.0, 0.0};
    for (const auto& s : bank.s) {
        if (!s.on) continue;
        const Cplx num = static_cast<double>(s.b0) + static_cast<double>(s.b1) * z1 + static_cast<double>(s.b2) * z2;
        const Cplx den = 1.0 + static_cast<double>(s.a1) * z1 + static_cast<double>(s.a2) * z2;
        h *= num / den;
    }
    return h;
}

inline Cplx eval_poly_rat(const std::vector<brand_dsp::LD>& num_p,
                          const std::vector<brand_dsp::LD>& den_p,
                          brand_dsp::LD gain, double f, double fs) noexcept {
    const double u = std::tan(brir::kPi * f / fs);
    const Cplx ju{0.0, u};
    Cplx n{0.0, 0.0}, d{0.0, 0.0}, p{1.0, 0.0};
    for (auto c : num_p) { n += static_cast<double>(c) * p; p *= ju; }
    p = {1.0, 0.0};
    for (auto c : den_p) { d += static_cast<double>(c) * p; p *= ju; }
    return (std::abs(d) > 1e-30) ? (static_cast<double>(gain) * (n / d)) : Cplx{1.0, 0.0};
}

inline Cplx eval_redbook(const tonal::Redbook& rb, double f, double fs) noexcept {
    const Cplx z1 = std::polar(1.0, -2.0 * brir::kPi * f / fs);
    const Cplx z2 = z1 * z1;
    auto eval_sec = [&](const tonal::Redbook::Section& s) noexcept -> Cplx {
        const Cplx num = static_cast<double>(s.b0) + static_cast<double>(s.b1) * z1 + static_cast<double>(s.b2) * z2;
        const Cplx den = 1.0 + static_cast<double>(s.a1) * z1 + static_cast<double>(s.a2) * z2;
        return num / den;
    };
    return eval_sec(rb.first) * eval_sec(rb.second);
}

inline Mat2 eval_xfeed(const brand_dsp::ExtendedCrossfeed& xf, double f, double fs) noexcept {
    if (!xf.enabled) return {Cplx{1.0, 0.0}, Cplx{0.0, 0.0}, Cplx{0.0, 0.0}, Cplx{1.0, 0.0}};
    const Cplx z1 = std::polar(1.0, -2.0 * brir::kPi * f / fs);
    if (xf.kind == brand_dsp::ExtendedCrossfeed::Kind::Chord) {
        const Cplx contra = xf.c_lp * (1.0 + z1) / (1.0 - xf.b_p * z1);
        const Cplx ipsi = xf.b_g - xf.c_hp * (1.0 + z1) / (1.0 - xf.b_q * z1);
        return {ipsi, contra, contra, ipsi};
    }
    if (xf.kind == brand_dsp::ExtendedCrossfeed::Kind::Meier) {
        const Cplx h_lp = xf.m_b * (1.0 + z1) / (1.0 - xf.m_p * z1);
        return {1.0 - h_lp, h_lp, h_lp, 1.0 - h_lp};
    }
    if (xf.kind == brand_dsp::ExtendedCrossfeed::Kind::BS2B) {
        const Cplx lp = xf.b_G * (1.0 - xf.b_p) / (1.0 - xf.b_p * z1);
        const Cplx hp = (1.0 - xf.b_D * (1.0 - xf.b_q) - xf.b_q * z1) / (1.0 - xf.b_q * z1);
        Cplx ipsi = xf.b_g * hp;
        Cplx contra = xf.b_g * lp;
        if (xf.bs2b_flat_mono) {
            const Cplx diff = ipsi - contra;
            ipsi = 0.5 * (1.0 + diff);
            contra = 0.5 * (1.0 - diff);
        }
        return {ipsi, contra, contra, ipsi};
    }
    return {Cplx{1.0, 0.0}, Cplx{0.0, 0.0}, Cplx{0.0, 0.0}, Cplx{1.0, 0.0}};
}

inline double eval_stage1_src_mag(double f, double fi, int r1, const std::string& win,
                                  double cutoff_frac, bool own_nos, size_t taps_m,
                                  const std::vector<double>& vf_ir) noexcept {
    if (r1 <= 1) return 1.0;
    double mag = 1.0;
    if (win == "nos") {
        if (!own_nos) {
            const double x = brir::kPi * f / fi;
            if (x > 0.0) mag *= std::abs(std::sin(x) / (static_cast<double>(r1) * std::sin(x / static_cast<double>(r1))));
        }
        return mag;
    }
    if (win == "fluency") {
        mag = brand_dsp::fluency_mag(f / fi, r1);
    } else if (win == "gauss" || win == "gauss150" || win == "gauss180") {
        const double fn = f / fi;
        const double sigma = (win == "gauss180") ? (8.8 / (2.0 * brir::kPi * 256.0)) : 0.00625;
        mag *= 0.5 * (std::erf((0.45875 - fn) / (std::sqrt(2.0) * sigma))
                    + std::erf((0.45875 + fn) / (std::sqrt(2.0) * sigma)));
    } else if (cutoff_frac < 0.999) {
        // Explicit baseband lowpass cutoff (e.g. --window kaiser --cutoff 0.6)
        const double fc = 0.5 * cutoff_frac * fi;
        const double tw = std::max(2.0, fi / std::max<double>(16.0, static_cast<double>(taps_m)));
        const double z = (fc - f) / tw;
        mag *= 0.5 * (1.0 + std::erf(z));
    }
    if (!vf_ir.empty()) {
        const size_t half = (vf_ir.size() - 1) / 2;
        double re = vf_ir[half];
        const double w = 2.0 * brir::kPi * f / fi;
        for (size_t k = 1; k <= half; ++k) re += 2.0 * vf_ir[half - k] * std::cos(w * static_cast<double>(k));
        mag *= std::abs(re);
    }
    return mag;
}

// |H| of the stage-1 filter at the `nfft / 2 + 1` bins of its output rate. Sampling the spectrum of a longer prototype at
// these bins equals folding the prototype into `nfft` points first, so one moderate FFT is enough for any tap count.
inline std::vector<double> build_exact_stage1_src_mag_bins(const PolyphaseUltraSincWTA& up, size_t nfft) {
    const size_t L = static_cast<size_t>(std::max(1, up.L));
    std::vector<std::vector<double>> branch(L);
    #pragma omp parallel for schedule(static)
    for (size_t q = 0; q < L; ++q) {
        auto& taps = branch[q];
        taps.assign(up.M, 0.0);
        if (q == 0 && up.p0_identity) {
            if (up.delay_in_samples < up.M) taps[up.delay_in_samples] = 1.0;
            continue;
        }
        std::vector<double> fbuf(up.K * 2), tbuf(up.F);
        for (size_t part = 0; part < up.P; ++part) {
            up.spectra.get(up.H_poly_ptr, q - up.p0_identity, part, fbuf.data());
            fftw_execute_dft_c2r(up.plan_inv, reinterpret_cast<fftw_complex*>(fbuf.data()), tbuf.data());
            const size_t base = part * up.B;
            if (base < up.M) std::copy_n(tbuf.begin(), std::min(up.B, up.M - base), taps.begin() + static_cast<std::ptrdiff_t>(base));
        }
    }
    std::vector<double> folded(nfft, 0.0);
    for (size_t k = 0; k < up.M; ++k) {
        for (size_t q = 0; q < L; ++q) folded[(k * L + q) % nfft] += branch[q][k];
    }

    std::vector<double> spec((nfft / 2 + 1) * 2, 0.0);
    fftw_plan_with_nthreads(1);
    fftw_plan pf = fftw_plan_dft_r2c_1d(static_cast<int>(nfft), folded.data(), reinterpret_cast<fftw_complex*>(spec.data()),
                                        FFTW_ESTIMATE | FFTW_UNALIGNED);
    if (!pf) throw std::runtime_error("Loudness calibration FFTW plan failed");
    fftw_execute(pf);
    fftw_destroy_plan(pf);
    std::vector<double> out(nfft / 2 + 1);
    for (size_t b = 0; b < out.size(); ++b) out[b] = std::hypot(spec[2 * b], spec[2 * b + 1]) / static_cast<double>(L);
    return out;
}

// Keep just the frequency bins used in loudness integration. The room samples
// already include the head, reflections, level and dry mix. Other effects are
// evaluated anew. A bad or partial record falls back to the same four FFTs.
// `save` writes a missing record. That takes longer than the FFTs, so it can wait until the sound is running.
using Spectra = std::shared_ptr<const std::array<brir::CVec, 4>>;
inline Spectra calibration_spectra(const brir::IR& ir, size_t nfft, size_t bins, const std::string& dir,
                                   std::function<void()>& save) {
    const auto compute = [&] { return std::make_shared<std::array<brir::CVec, 4>>(brir::compute_ir_spectra(ir, nfft)); };
    if (dir.empty()) return compute();
    uint64_t library = brir::kBrirCacheVer;
    for (const char* s : {fftw_version, fftw_cc, fftw_codelet_optim}) {
        for (; *s; ++s) library = mix64(library ^ static_cast<unsigned char>(*s));
    }
    using Digests = std::array<uint64_t, 8>;
    Digests key{}, saved{}, sums{};
    uint64_t name = 0;
    for (size_t c = 0; c < 4; ++c) {
        if (!digest_samples({library, nfft, bins, c}, ir[c].data(), ir[c].size(), key[2 * c], key[2 * c + 1]))
            return compute();
        name = mix64(name ^ key[2 * c]) ^ key[2 * c + 1];
    }
    const auto path = dir + "/brir_v" + std::to_string(brir::kBrirCacheVer) + "_spectrum_" + std::to_string(name) + ".bin";
    const size_t bytes = bins * sizeof(Cplx);
    const auto digest = [key, bins](const auto& spec, Digests& d) {
        for (size_t c = 0; c < 4; ++c) {
            const double* data = reinterpret_cast<const double*>(spec[c].data());
            if (!digest_samples({key[2 * c], key[2 * c + 1]}, data, 2 * bins, d[2 * c], d[2 * c + 1])) return false;
        }
        return true;
    };
    std::error_code ec;
    if (fs::file_size(path, ec) == 2 * sizeof(Digests) + 4 * bytes) {
        std::ifstream in(path, std::ios::binary);
        if (in.read(reinterpret_cast<char*>(&saved), sizeof saved) && saved == key) {
            auto spec = std::make_shared<std::array<brir::CVec, 4>>();
            for (auto& channel : *spec) {
                channel.resize(bins);
                in.read(reinterpret_cast<char*>(channel.data()), bytes);
            }
            if (in.read(reinterpret_cast<char*>(&saved), sizeof saved) && digest(*spec, sums) && saved == sums) {
                cache_store::touch(path);
                fftw_plan_with_nthreads(1);
                return spec;
            }
        }
    }
    const Spectra spec = compute();
    save = [spec, digest, key, bytes, dir, path] {
        Digests check{};
        if (!digest(*spec, check)) return;
        brir::Stage::write_cache(dir, path, [&](const auto& write) {
            if (!write(&key, sizeof key)) return false;
            for (const auto& channel : *spec) if (!write(channel.data(), bytes)) return false;
            return write(&check, sizeof check);
        });
    };
    return spec;
}

struct AutoGainResult {
    double gk_db = 0.0;
    double dsp_gain_db = 0.0;
    bool limited = false;
    double residual_db = 0.0;
    std::function<void()> save; // what this kept for the next time, to be written after the first output
};

template <class Pipeline>
inline AutoGainResult compute_pipeline_dsp_auto_gain(const Pipeline& p, double passband_boost_db) {
    AutoGainResult res{};
    if (!p.cfg.loudness.enabled || !p.cfg.loudness.dsp_auto_gain) return res;

    const double fi = static_cast<double>(p.cfg.in_rate);
    const double fa = static_cast<double>(p.F_ana);
    const double fo = static_cast<double>(p.out_rate);
    const double fmax = std::min({20000.0, 0.495 * fi, 0.495 * fa, 0.495 * fo});
    if (!(fmax > 25.0)) return res;

    double rme_w = 0.0;
    int rme_j0 = 0, rme_j1 = 0;
    double rme_frac = 0.0;
    if (p.rme_loudness.enabled) {
        // With a live volume the gain is for the largest boost, or it would depend on the volume a track started at.
        rme_w = p.rme_loudness.volume_file.empty() ? std::clamp(p.rme_loudness.w, 0.0, 1.0) : 1.0;
        const double pos = rme_w * static_cast<double>(brand_dsp::RmeLoudness::SLOTS - 1);
        rme_j0 = std::clamp(static_cast<int>(pos), 0, brand_dsp::RmeLoudness::SLOTS - 1);
        rme_j1 = std::min(brand_dsp::RmeLoudness::SLOTS - 1, rme_j0 + 1);
        rme_frac = pos - static_cast<double>(rme_j0);
    }

    const bool nonflat_upols_src =
        (p.up.fast_mode == PolyphaseUltraSincWTA::FastMode::UPOLS) &&
        (p.up.H_poly_ptr != nullptr) && (p.up.plan_inv != nullptr) &&
        (p.special_win || p.cfg.cutoff_frac < 0.999 || (!p.special_win && p.r1 > 1 && has_fir_voicing(p.cfg.voicing)));

    std::vector<double> vf_ir;
    if (!nonflat_upols_src && !p.special_win && p.r1 > 1 && has_fir_voicing(p.cfg.voicing)) {
        vf_ir = PolyphaseUltraSincWTA::build_voicing_fir(fi, p.cfg.voicing, 1);
    }

    // Evaluate smooth pre-BRIR (excluding Stage 1 SRC) and post-BRIR transfer stages at physical frequency f
    auto eval_pre_post = [&](double f, Mat2& T_pre, Cplx& h_post) noexcept {
        Cplx h_in0{1.0, 0.0}, h_in1{1.0, 0.0};
        if (p.deemph_l) {
            const Cplx hd = eval_redbook(*p.deemph_l, f, fi);
            h_in0 *= hd; h_in1 *= hd;
        }
        if (p.quartet_lf.enabled) {
            const Cplx hq = p.quartet_lf.eval_response(f, fi);
            h_in0 *= hq; h_in1 *= hq;
        }
        if (p.linkwitz.enabled) {
            const Cplx hl = eval_bq(p.linkwitz.ch[0], f, fi);
            h_in0 *= hl; h_in1 *= hl;
        }
        if (p.rme_loudness.enabled) {
            const auto& b0 = p.rme_loudness.bank[0][static_cast<size_t>(rme_j0)];
            const auto& b1 = p.rme_loudness.bank[0][static_cast<size_t>(rme_j1)];
            const Cplx h0 = eval_bq(b0.low, f, fi) * eval_bq(b0.high, f, fi);
            const Cplx h1 = eval_bq(b1.low, f, fi) * eval_bq(b1.high, f, fi);
            const Cplx hr = h0 * (1.0 - rme_frac) + h1 * rme_frac;
            h_in0 *= hr; h_in1 *= hr;
        }
        if (p.use_min_peq) {
            for (const auto& bf : p.peq_chain) {
                const Cplx hb = eval_biquad(bf, f, fi);
                if (bf.channels & 1) h_in0 *= hb;
                if (bf.channels & 2) h_in1 *= hb;
            }
        }
        T_pre = {h_in0 * p.channel_peq.eval_mag_at(0, f), Cplx{0.0, 0.0}, Cplx{0.0, 0.0}, h_in1 * p.channel_peq.eval_mag_at(1, f)};
        if (p.field_fir.enabled) {
            const auto [mid, side] = p.field_fir.evaluate(f);
            const Cplx near = 0.5 * (mid + side), far = 0.5 * (mid - side);
            T_pre = mat_mul({near, far, far, near}, T_pre);
        }
        if (p.input_conv.enabled) mat_scale_diag(T_pre, p.input_conv.eval_mag_at(0, f), p.input_conv.eval_mag_at(1, f));

        Cplx h_pre{1.0, 0.0};
        if (p.mojo2_eqL.active) h_pre *= eval_voice_bank(p.mojo2_eqL, f, fa);
        if (p.iir_vL.active)    h_pre *= eval_voice_bank(p.iir_vL, f, fa);
        if (p.dac.enabled) h_pre *= p.dac.magnitude(f);
        if (p.tape.enabled) h_pre *= p.tape.response(f);
        if (p.turntable.sub_on) {
            h_pre *= eval_bq_ld(p.turntable.sub, f, fa);
            if (!p.turntable.wet_on) h_pre *= static_cast<double>(p.turntable.K_m);
        }
        mat_scale_diag(T_pre, h_pre, h_pre);

        if (p.shellac.enabled) {
            // Source-major order: each input reaches both speakers through the same groove.
            const auto [l, r] = p.shellac.response(f);
            T_pre = mat_mul({l, l, r, r}, T_pre);
        }
        if (p.turntable.wet_on) {
            const double fh = static_cast<double>(p.turntable.internal_rate);
            const auto through = [&](const std::vector<brand_dsp::BQLd>& sections, Cplx h) {
                for (const auto& bq : sections) h *= eval_bq_ld(bq, f, fh);
                return h;
            };
            const double c = p.turntable.crosstalk;
            const Cplx h_side = 1.0 - c + c * through(p.turntable.side, 1.0);
            const Cplx ipsi = 0.5 * (1.0 + h_side), contra = 0.5 * (1.0 - h_side);
            T_pre = mat_mul({ipsi, contra, contra, ipsi}, T_pre);
            mat_scale_diag(T_pre, through(p.turntable.W[0], p.turntable.trim[0]), through(p.turntable.W[1], p.turntable.trim[1]));
        }

        Cplx h_amp{1.0, 0.0};
        if (p.neve_1073.enabled) h_amp *= eval_poly_rat(p.neve_1073.N_poly, p.neve_1073.D_poly, 1.0L, f, fa);
        if (p.pultec.enabled)    h_amp *= eval_poly_rat(p.pultec.N_poly, p.pultec.D_poly, 1.0L, f, fa * p.pultec.network_ratio);
        if (p.tube_300b.enabled) h_amp *= eval_poly_rat(p.tube_300b.Nm_poly, p.tube_300b.D_poly, p.tube_300b.K_mix, f, fa);
        mat_scale_diag(T_pre, h_amp, h_amp);

        h_post = {1.0, 0.0};
        // The added square has no fundamental. Use the small-signal gain here and in the panel.
        if (p.otl_hd820.enabled) {
            h_post = eval_poly_rat(p.otl_hd820.N_poly, p.otl_hd820.D_poly, p.otl_hd820.total_gain, f, fa);
        }
    };

    double w_sum = 0.0;
    double e_sum = 0.0;

    // A room at the input comes before everything else, at the rate of the input. Its front pair stands for all of it, because
    // every loudspeaker is as loud there.
    const bool room_first = p.surround.enabled;
    const brir::Stage& room = room_first ? p.surround : p.brir;
    const size_t room_up = room_first ? static_cast<size_t>(p.r1) : 1;
    if (room.enabled && !room.active_ir[0].empty()) {
        // Exact Parseval integration across EVERY FFT bin (df <= 0.25 Hz): exact BRIR spectrum + exact
        // Stage 1 UPOLS prototype spectrum on the same FFT grid (covers narrowband input and the Kaiser cutoff).
        const size_t nfft = std::bit_ceil(std::max<size_t>(2 * room.ir_len * room_up, static_cast<size_t>(4 * p.F_ana)));
        const size_t b_hi = std::min<size_t>(nfft / 2, static_cast<size_t>(std::floor(fmax * static_cast<double>(nfft) / fa)));
        const auto brir_kept = calibration_spectra(room.active_ir, nfft / room_up, b_hi + 1, p.cfg.cache_dir, res.save);
        const auto& brir_spec = *brir_kept;
        std::vector<double> src_mag_bins;
        if (nonflat_upols_src) {
            src_mag_bins = build_exact_stage1_src_mag_bins(p.up, nfft);
        }

        constexpr int kTab = 2048;
        const double log_ratio = std::log(fmax / 20.0);
        std::vector<Mat2> tab_pre(kTab);
        std::vector<double> tab_post2(kTab);
        for (int i = 0; i < kTab; ++i) {
            const double f = 20.0 * std::exp(log_ratio * (static_cast<double>(i) / static_cast<double>(kTab - 1)));
            Cplx hp{1.0, 0.0};
            eval_pre_post(f, tab_pre[static_cast<size_t>(i)], hp);
            tab_post2[static_cast<size_t>(i)] = std::norm(hp);
        }

        const size_t b_lo = std::max<size_t>(1, static_cast<size_t>(std::ceil(20.0 * static_cast<double>(nfft) / fa)));
        const double inv_log_ratio = static_cast<double>(kTab - 1) / log_ratio;
        for (size_t b = b_lo; b <= b_hi; ++b) {
            const double f = static_cast<double>(b) * fa / static_cast<double>(nfft);
            const double w = brir::kw_power(f, 48000.0) / f;
            if (!(w > 0.0)) continue;
            const double src_m = nonflat_upols_src
                ? src_mag_bins[b]
                : eval_stage1_src_mag(f, fi, p.r1, p.up.resolved_window, p.cfg.cutoff_frac, p.dac_req, p.up.M, vf_ir);
            const double u = std::clamp(std::log(f / 20.0) * inv_log_ratio, 0.0, static_cast<double>(kTab - 1));
            const size_t j0 = static_cast<size_t>(u);
            const size_t j1 = std::min<size_t>(kTab - 1, j0 + 1);
            const double fr = u - static_cast<double>(j0);
            const Mat2& p0 = tab_pre[j0];
            const Mat2& p1 = tab_pre[j1];
            const Mat2 T_pre = {
                p0[0] * (1.0 - fr) + p1[0] * fr,
                p0[1] * (1.0 - fr) + p1[1] * fr,
                p0[2] * (1.0 - fr) + p1[2] * fr,
                p0[3] * (1.0 - fr) + p1[3] * fr,
            };
            const double post2 = tab_post2[j0] * (1.0 - fr) + tab_post2[j1] * fr;
            const Mat2 Mb = {brir_spec[0][b], brir_spec[1][b], brir_spec[2][b], brir_spec[3][b]};
            const Mat2 T = room_first ? mat_mul(T_pre, Mb) : mat_mul(Mb, T_pre);
            const double p_unc = 0.5 * post2 * (src_m * src_m)
                               * (std::norm(T[0]) + std::norm(T[1]) + std::norm(T[2]) + std::norm(T[3]));
            w_sum += w;
            e_sum += w * p_unc;
        }
    } else if (nonflat_upols_src) {
        const size_t nfft = std::bit_ceil(static_cast<size_t>(4 * p.F_ana));
        const auto src_mag_bins = build_exact_stage1_src_mag_bins(p.up, nfft);

        constexpr int kTab = 2048;
        const double log_ratio = std::log(fmax / 20.0);
        std::vector<double> tab_p_unc(kTab, 1.0);
        for (int i = 0; i < kTab; ++i) {
            const double f = 20.0 * std::exp(log_ratio * (static_cast<double>(i) / static_cast<double>(kTab - 1)));
            Mat2 T;
            Cplx hp{1.0, 0.0};
            eval_pre_post(f, T, hp);
            if (p.xfeed.enabled) T = mat_mul(eval_xfeed(p.xfeed, f, fa), T);
            mat_scale_diag(T, hp, hp);
            tab_p_unc[static_cast<size_t>(i)] = 0.5 * (std::norm(T[0]) + std::norm(T[1]) + std::norm(T[2]) + std::norm(T[3]));
        }

        const size_t b_lo = std::max<size_t>(1, static_cast<size_t>(std::ceil(20.0 * static_cast<double>(nfft) / fa)));
        const size_t b_hi = std::min<size_t>(nfft / 2, static_cast<size_t>(std::floor(fmax * static_cast<double>(nfft) / fa)));
        const double inv_log_ratio = static_cast<double>(kTab - 1) / log_ratio;
        for (size_t b = b_lo; b <= b_hi; ++b) {
            const double f = static_cast<double>(b) * fa / static_cast<double>(nfft);
            const double w = brir::kw_power(f, 48000.0) / f;
            if (!(w > 0.0)) continue;
            const double u = std::clamp(std::log(f / 20.0) * inv_log_ratio, 0.0, static_cast<double>(kTab - 1));
            const size_t j0 = static_cast<size_t>(u);
            const size_t j1 = std::min<size_t>(kTab - 1, j0 + 1);
            const double fr = u - static_cast<double>(j0);
            const double p_smooth = tab_p_unc[j0] * (1.0 - fr) + tab_p_unc[j1] * fr;
            const double src_m = src_mag_bins[b];
            w_sum += w;
            e_sum += w * p_smooth * (src_m * src_m);
        }
    } else {
        constexpr int kGrid = 4096;
        const double log_ratio = std::log(fmax / 20.0);
        for (int i = 0; i < kGrid; ++i) {
            const double f = 20.0 * std::exp(log_ratio * (static_cast<double>(i) / static_cast<double>(kGrid - 1)));
            const double wk = brir::kw_power(f, 48000.0);
            if (!(wk > 0.0)) continue;
            Mat2 T;
            Cplx hp{1.0, 0.0};
            eval_pre_post(f, T, hp);
            if (p.xfeed.enabled) T = mat_mul(eval_xfeed(p.xfeed, f, fa), T);
            mat_scale_diag(T, hp, hp);
            const double src_m = eval_stage1_src_mag(
                f, fi, p.r1, p.up.resolved_window, p.cfg.cutoff_frac, p.dac_req, p.up.M, vf_ir);
            const double p_unc = 0.5 * (src_m * src_m)
                               * (std::norm(T[0]) + std::norm(T[1]) + std::norm(T[2]) + std::norm(T[3]));
            w_sum += wk;
            e_sum += wk * p_unc;
        }
    }

    if (!(w_sum > 0.0) || !(e_sum > 1e-30)) return res;
    res.gk_db = 10.0 * std::log10(e_sum / w_sum);
    const double d_req = passband_boost_db - res.gk_db;
    res.dsp_gain_db = std::clamp(d_req, -12.0, 12.0);
    res.limited = (std::abs(res.dsp_gain_db - d_req) > 1e-9);
    res.residual_db = res.gk_db - passband_boost_db + res.dsp_gain_db;
    return res;
}

} // namespace loudness
