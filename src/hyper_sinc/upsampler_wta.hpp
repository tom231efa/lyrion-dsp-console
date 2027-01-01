#pragma once

#include "cache_store.hpp"
#include "config_cache.hpp"
#include "style_design.hpp"
#include "wta_spectra.hpp"

class PolyphaseUltraSincWTA {
public:
    enum class FastMode { UPOLS, Bypass, NosZOH, FluencyDirect };
    FastMode fast_mode = FastMode::UPOLS;

    int L = 1;
    size_t N = 0;
    size_t M = 0;
    size_t B = 16384;
    size_t F = 32768;
    size_t K = 16385;
    size_t P = 0;
    size_t delay_in_samples = 0;      // pure trimmable linear delay (0 for NOS / causal Apodizing)
    size_t tail_in_samples = 0;       // causal impulse tail beyond pure delay (for --no-trim-delay)
    double src_peak_l1 = 1.0;         // exact max polyphase branch L1
    bool p0_identity = false;
    double style_stopband_db = 0.0;   // of a filter style, see style_response.hpp
    std::string resolved_window = "p20";

    static constexpr int flu_taps = 2 * brand_dsp::kFluencyRadius;
    std::array<std::array<double, 16>, flu_taps> flu_fir{};
    std::array<double, 2 * flu_taps - 1> flu_left{}, flu_right{};

    // H_poly storage: zero-copy mmap on cache hit, heap array only on cache miss
    std::unique_ptr<double[]> H_owned;
    std::jthread cache_writer; // joins before the immutable H_owned payload is freed
    void* mmap_base = nullptr;
    size_t mmap_bytes = 0;
    const double* H_poly_ptr = nullptr;

    // Pre-allocated hot-path work buffers (zero malloc in process_block!)
    WtaSpectra spectra{};
    std::vector<double> delay_ring[2]; // exact p=0 time-domain delay ring of length R = M/2
    std::vector<double> fwd_tbuf[2];
    std::vector<double> branches; // spectra, then the valid time samples in the same slots
    int omp_team_size = 1;
    std::vector<std::vector<double>> thr_time;
    size_t hist_pos = 0;
    size_t delay_pos = 0;
    size_t block_index = 0;

    fftw_plan plan_fwd = nullptr;
    fftw_plan plan_inv = nullptr;

    ~PolyphaseUltraSincWTA() {
        if (plan_fwd) fftw_destroy_plan(plan_fwd);
        if (plan_inv) fftw_destroy_plan(plan_inv);
        if (mmap_base && mmap_base != MAP_FAILED) {
            munmap(mmap_base, mmap_bytes);
        }
    }

    static bool is_style(const std::string& w) noexcept { return w.starts_with("style:"); }
    static bool is_special_window(const std::string& w) noexcept {
        return w == "fluency" || w == "apodizing" || w == "gauss" ||
               w == "gauss150" || w == "gauss180" || w == "nos" || is_style(w);
    }

    uint32_t resolve_window_id(const UpsamplerConfig& cfg, size_t actual_N) {
        if (cfg.window == "fluency")   { resolved_window = "fluency";   return 4; }
        if (cfg.window == "apodizing") { resolved_window = "apodizing"; return 5; }
        if (cfg.window == "gauss" || cfg.window == "gauss150") { resolved_window = "gauss150"; return 6; }
        if (cfg.window == "nos")       { resolved_window = "nos";       return 7; }
        if (cfg.window == "gauss180")  { resolved_window = "gauss180";  return 8; }
        if (is_style(cfg.window))      { resolved_window = cfg.window;  return 9; }
        if (cfg.window == "kaiser")    { resolved_window = "kaiser";    return 3; }
        if (cfg.window == "q20")       { resolved_window = "q20";       return 2; }
        if (cfg.window == "p20")       { resolved_window = "p20";       return 1; }
        // Q20 for 1M taps at 16x, whose transition is tighter, and P20 everywhere else
        if (cfg.ratio >= 16 && actual_N <= 1048576ULL) {
            resolved_window = "q20";
            return 2;
        }
        resolved_window = "p20";
        return 1;
    }

    static constexpr uint32_t design_revision(uint32_t win_id) noexcept {
        return CACHE_DESIGN_REV + (win_id == 4 || win_id == 5 ? 3u : 0u);
    }

    std::string cache_path(const UpsamplerConfig& cfg, uint32_t win_id, uint32_t fir_voicing_id, const std::array<uint64_t, 2>& design) const {
        std::ostringstream oss;
        oss << cfg.cache_dir << "/hsinc_v" << CACHE_VERSION << "_w" << win_id << "_v" << fir_voicing_id
            << "_r" << cfg.in_rate << "_L" << L << "_N" << N
            << "_b" << static_cast<int64_t>(std::llround(cfg.beta * 10000.0))
            << "_c" << static_cast<int64_t>(std::llround(cfg.cutoff_frac * 1000000.0))
            << "_B" << B;
        if (design_revision(win_id) != CACHE_DESIGN_REV) oss << "_d" << design_revision(win_id);
        if (win_id == 9) oss << "_s" << std::hex << std::setfill('0') << std::setw(16) << design[0] << std::setw(16) << design[1];
        oss << ".bin";
        return oss.str();
    }

    // Build symmetric output-rate Chord Voicing FIR of odd length (2*Rv + 1), Rv = 512*L
    static std::vector<double> build_voicing_fir(double fs_out, VoicingMode mode, int L) {
        const size_t Rv = static_cast<size_t>(512) * static_cast<size_t>(L);
        const size_t J = 262144; // 2^18 frequency grid
        const size_t K = J / 2 + 1;
        std::vector<double> spec(K * 2, 0.0);
        std::vector<double> r(J, 0.0);

        const double f_nyq = 0.5 * fs_out;
        const double f_taper_start = 0.90 * f_nyq;
        for (size_t k = 0; k < K; ++k) {
            const double f = fs_out * static_cast<double>(k) / static_cast<double>(J);
            double m = chord_voicing_mag(f, mode);
            // Smooth cosine taper on final 10% near output Nyquist to prevent Gibbs artifacts
            if (f > f_taper_start) {
                double t = (f - f_taper_start) / (f_nyq - f_taper_start);
                m *= 0.5 * (1.0 + std::cos(PI * std::clamp(t, 0.0, 1.0)));
            }
            spec[2 * k] = m / static_cast<double>(J);
            spec[2 * k + 1] = 0.0;
        }

        fftw_plan plan = fftw_plan_dft_c2r_1d(static_cast<int>(J),
                                              reinterpret_cast<fftw_complex*>(spec.data()),
                                              r.data(), FFTW_ESTIMATE | FFTW_UNALIGNED);
        fftw_execute(plan);
        fftw_destroy_plan(plan);

        // Windowed symmetric extraction of radius Rv with Kaiser beta=16
        const double inv_i0 = 1.0 / bessel_i0(16.0);
        std::vector<double> v(2 * Rv + 1, 0.0);
        v[Rv] = r[0];
        for (size_t m = 1; m <= Rv; ++m) {
            double u = static_cast<double>(m) / static_cast<double>(Rv);
            double rad = std::max(0.0, 1.0 - u * u);
            double w = bessel_i0(16.0 * std::sqrt(rad)) * inv_i0;
            v[Rv - m] = r[m] * w;
            v[Rv + m] = r[m] * w;
        }
        double sum = 0.0;
        for (double val : v) sum += val;
        if (std::abs(sum) > 1e-18) {
            for (double& val : v) val /= sum;
        }
        return v;
    }

    static std::vector<double> linear_convolve_fft(const std::vector<double>& a, const std::vector<double>& b) {
        if (a.empty()) return b;
        if (b.empty()) return a;
        const size_t out_len = a.size() + b.size() - 1;
        size_t nfft = 1;
        while (nfft < out_len) nfft <<= 1;
        const size_t klen = nfft / 2 + 1;
        std::vector<double> pa(nfft, 0.0), pb(nfft, 0.0);
        std::memcpy(pa.data(), a.data(), a.size() * sizeof(double));
        std::memcpy(pb.data(), b.data(), b.size() * sizeof(double));
        std::vector<double> sa(klen * 2, 0.0), sb(klen * 2, 0.0);

        fftw_plan_with_nthreads(std::max(1, omp_get_max_threads()));
        fftw_plan pf = fftw_plan_dft_r2c_1d(static_cast<int>(nfft), pa.data(),
                                            reinterpret_cast<fftw_complex*>(sa.data()),
                                            FFTW_ESTIMATE | FFTW_UNALIGNED);
        fftw_plan pi = fftw_plan_dft_c2r_1d(static_cast<int>(nfft),
                                            reinterpret_cast<fftw_complex*>(sa.data()), pa.data(),
                                            FFTW_ESTIMATE | FFTW_UNALIGNED);
        fftw_execute_dft_r2c(pf, pa.data(), reinterpret_cast<fftw_complex*>(sa.data()));
        fftw_execute_dft_r2c(pf, pb.data(), reinterpret_cast<fftw_complex*>(sb.data()));
        const double inv_n = 1.0 / static_cast<double>(nfft);
        for (size_t k = 0; k < klen; ++k) {
            const double ar = sa[2 * k], ai = sa[2 * k + 1];
            const double br = sb[2 * k], bi = sb[2 * k + 1];
            sa[2 * k]     = (ar * br - ai * bi) * inv_n;
            sa[2 * k + 1] = (ar * bi + ai * br) * inv_n;
        }
        fftw_execute_dft_c2r(pi, reinterpret_cast<fftw_complex*>(sa.data()), pa.data());
        fftw_destroy_plan(pf);
        fftw_destroy_plan(pi);
        fftw_plan_with_nthreads(1);
        pa.resize(out_len);
        return pa;
    }

    bool init(const UpsamplerConfig& cfg, double& design_ms, bool& cache_hit) {
        auto t0 = std::chrono::steady_clock::now();
        L = std::max(1, cfg.ratio);
        B = std::bit_floor(std::clamp<size_t>(cfg.block_size, 64, 16384));
        F = 2 * B;
        K = B + 1;
        cache_hit = false;
        fast_mode = FastMode::UPOLS;
        omp_team_size = std::max(1, omp_get_max_threads());
        src_peak_l1 = 1.0;

        const bool special = is_special_window(cfg.window);
        const bool fir_voicing = has_fir_voicing(cfg.voicing);
        const uint32_t fir_voicing_id = (fir_voicing && L > 1) ? static_cast<uint32_t>(cfg.voicing) : 0u;
        const bool apply_fir_voicing_here = (fir_voicing && L > 1);

        // Resolve window_id early for special windows & L==1 handling
        uint32_t win_id = 0;
        if (special) {
            win_id = resolve_window_id(cfg, 0);
        }

        // Fast bypass for L == 1 EXCEPT Craven Apodizing (win_id == 5), which actively filters at 1x, and styles that ask for it
        if (L <= 1 && win_id != 5 && !(win_id == 9 && !cfg.style->taps.empty())) {
            if (!special) (void)resolve_window_id(cfg, 0);
            fast_mode = FastMode::Bypass;
            N = 1; M = 1; P = 0;
            delay_in_samples = 0; tail_in_samples = 0;
            p0_identity = true;
            design_ms = 0.0;
            return true;
        }

        // Direct zero-FFT fast paths for NOS ZOH and Fluency M3 when no FIR voicing is folded
        if (win_id == 7 && !apply_fir_voicing_here) {
            fast_mode = FastMode::NosZOH;
            N = static_cast<size_t>(L);
            M = 1; P = 0;
            delay_in_samples = 0; tail_in_samples = 0;
            src_peak_l1 = 1.0;
            p0_identity = false;
            design_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
            return true;
        }

        if (win_id == 4 && !apply_fir_voicing_here) {
            fast_mode = FastMode::FluencyDirect;
            N = static_cast<size_t>(flu_taps * L);
            M = flu_taps; P = 0;
            delay_in_samples = tail_in_samples = brand_dsp::kFluencyRadius;
            p0_identity = false;
            for (int p = 0; p < L; ++p) {
                double l1 = 0.0;
                for (int k = 0; k < flu_taps; ++k) {
                    const double h = brand_dsp::fluency_tap((k - brand_dsp::kFluencyRadius) * L + p, L);
                    flu_fir[k][p] = h;
                    l1 += std::abs(h);
                }
                src_peak_l1 = std::max(src_peak_l1, l1);
            }
            flu_left.fill(0.0);
            flu_right.fill(0.0);
            design_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
            return true;
        }

        // UPOLS modes: determine N, M, B, P, delay, tail
        if (!special) {
            const auto plan = compute_layout(cfg.taps, L, cfg.block_size);
            N = plan.N;
            M = plan.M;
            B = plan.B;
            P = plan.P;
            delay_in_samples = plan.R;
            tail_in_samples = plan.R;
            win_id = resolve_window_id(cfg, N);
        } else {
            const size_t voicing_extra = apply_fir_voicing_here ? (static_cast<size_t>(1024) * static_cast<size_t>(L)) : 0;
            if (win_id == 5) { // Apodizing
                N = static_cast<size_t>(brand_dsp::kApodizingSpan) * static_cast<size_t>(L) + 1 + voicing_extra;
                delay_in_samples = apply_fir_voicing_here ? 512 : 0;
                tail_in_samples = brand_dsp::kApodizingSpan + delay_in_samples;
            } else if (win_id == 6) { // Gaussian 150 (448*L + 1)
                N = static_cast<size_t>(448) * static_cast<size_t>(L) + 1 + voicing_extra;
                delay_in_samples = 224 + (apply_fir_voicing_here ? 512 : 0);
                tail_in_samples = delay_in_samples;
            } else if (win_id == 8) { // Gaussian 180 (512*L + 1)
                N = static_cast<size_t>(512) * static_cast<size_t>(L) + 1 + voicing_extra;
                delay_in_samples = 256 + (apply_fir_voicing_here ? 512 : 0);
                tail_in_samples = delay_in_samples;
            } else if (win_id == 9) { // from a file
                if (cfg.style->ratio != L) throw std::runtime_error("Internal ratio mismatch between filter style and Stage 1 engine");
                N = cfg.style->taps.size() + voicing_extra;
                delay_in_samples = static_cast<size_t>(cfg.style->delay) + (apply_fir_voicing_here ? 512 : 0);
                tail_in_samples = static_cast<size_t>(cfg.style->tail) + (apply_fir_voicing_here ? 512 : 0);
            } else if (win_id == 4) { // Fluency + FIR voicing
                N = static_cast<size_t>(flu_taps * L) + voicing_extra;
                delay_in_samples = tail_in_samples = brand_dsp::kFluencyRadius + 512;
            } else { // NOS + FIR voicing (win_id == 7)
                N = static_cast<size_t>(L) + voicing_extra;
                delay_in_samples = 512;
                tail_in_samples = 512;
            }
            M = (N + static_cast<size_t>(L) - 1) / static_cast<size_t>(L);
            P = (M - 1) / B + 1;
        }
        F = 2 * B;
        K = B + 1;

        const bool exact_nyquist = !special && (std::abs(cfg.cutoff_frac - 1.0) < 1e-12);
        // Exact p=0 bit-identical delay-ring passthrough ONLY for exact-Nyquist WTA/Kaiser without FIR voicing
        p0_identity = exact_nyquist && !apply_fir_voicing_here && (L > 1);

        std::vector<double> tmp_r(F, 0.0);
        std::vector<double> tmp_c(K * 2, 0.0);
        plan_fwd = fftw_plan_dft_r2c_1d(static_cast<int>(F), tmp_r.data(),
                                        reinterpret_cast<fftw_complex*>(tmp_c.data()),
                                        FFTW_ESTIMATE | FFTW_UNALIGNED);
        plan_inv = fftw_plan_dft_c2r_1d(static_cast<int>(F),
                                        reinterpret_cast<fftw_complex*>(tmp_c.data()), tmp_r.data(),
                                        FFTW_ESTIMATE | FFTW_UNALIGNED);

        spectra = {B, P, static_cast<size_t>(L - p0_identity), {}};
        const size_t total_doubles = spectra.doubles();
        const size_t expected_file_bytes = sizeof(CacheHeader) + total_doubles * sizeof(double);

        // Zero-copy mmap cache hit with strict 128-bit payload + header integrity verification
        const std::array<uint64_t, 2> design = win_id == 9 ? cfg.style->digest() : std::array<uint64_t, 2>{};
        std::string cpath = cache_path(cfg, win_id, fir_voicing_id, design);
        if (!cfg.cache_dir.empty()) {
            int fd = ::open(cpath.c_str(), O_RDONLY);
            if (fd >= 0) {
                struct stat st{};
                if (::fstat(fd, &st) == 0 && static_cast<size_t>(st.st_size) == expected_file_bytes) {
                    void* mapped = ::mmap(nullptr, expected_file_bytes, PROT_READ, MAP_PRIVATE, fd, 0);
                    if (mapped != MAP_FAILED) {
                        const auto* hdr = reinterpret_cast<const CacheHeader*>(mapped);
                        const double* payload_ptr = reinterpret_cast<const double*>(
                            static_cast<const uint8_t*>(mapped) + sizeof(CacheHeader)
                        );
                        bool hdr_match =
                            hdr->magic == CACHE_MAGIC && hdr->version == CACHE_VERSION &&
                            hdr->design_rev == design_revision(win_id) &&
                            hdr->ratio == static_cast<uint32_t>(L) && hdr->in_rate == static_cast<uint32_t>(cfg.in_rate) &&
                            hdr->window_id == win_id && hdr->voicing_id == fir_voicing_id &&
                            hdr->p0_identity == (p0_identity ? 1u : 0u) &&
                            hdr->taps == N && hdr->block_size == B && hdr->partitions == P &&
                            hdr->delay_in_samples == delay_in_samples && hdr->tail_in_samples == tail_in_samples &&
                            std::abs(hdr->beta - cfg.beta) < 1e-9 &&
                            std::abs(hdr->cutoff_frac - cfg.cutoff_frac) < 1e-9 &&
                            std::isfinite(hdr->src_peak_l1) && hdr->src_peak_l1 >= 1.0;
                        bool digest_ok = false;
                        if (hdr_match) {
                            ::madvise(mapped, expected_file_bytes, MADV_WILLNEED);
                            uint64_t calc_lo = 0, calc_hi = 0;
                            digest_ok = compute_cache_digest128(*hdr, design, payload_ptr, total_doubles, calc_lo, calc_hi)
                                     && calc_lo == hdr->hash_lo && calc_hi == hdr->hash_hi;
                        }
                        if (hdr_match && digest_ok) {
                            mmap_base = mapped;
                            mmap_bytes = expected_file_bytes;
                            H_poly_ptr = payload_ptr;
                            src_peak_l1 = hdr->src_peak_l1;
                            cache_hit = true;
                            cache_store::touch(cpath);
                            cache_store::tidy(cfg.cache_dir, "hsinc_v", cache_store::kFilterBytes, cpath);
                        } else {
                            ::munmap(mapped, expected_file_bytes);
                        }
                    }
                }
                ::close(fd);
            }
        }

        if (!cache_hit) {
            // Each non-identity branch writes its complete spectrum.
            if (cache_writer.joinable()) cache_writer.join();
            H_owned = std::make_unique_for_overwrite<double[]>(total_doubles);
            H_poly_ptr = H_owned.get();
            const double inv_F = 1.0 / static_cast<double>(F);
            const double inv_i0 = (win_id == 3) ? (1.0 / bessel_i0(cfg.beta)) : 1.0;

            auto eval_window = [&](double u) noexcept -> double {
                if (win_id == 1) return wta_transient_window(u, true);
                if (win_id == 2) return wta_transient_window(u, false);
                const double rad = 1.0 - u * u;
                if (rad <= 0.0) return 0.0;
                return bessel_i0(cfg.beta * std::sqrt(rad)) * inv_i0;
            };

            auto load_proto_into_upols = [&](const std::vector<double>& proto, bool branch_dc_norm) {
                double max_l1 = 1.0;
                #pragma omp parallel for schedule(static) reduction(max:max_l1)
                for (int p = 0; p < L; ++p) {
                    std::vector<double> gp(P * B, 0.0);
                    double sum_p = 0.0;
                    for (size_t k = 0; k < M; ++k) {
                        const size_t idx = k * static_cast<size_t>(L) + static_cast<size_t>(p);
                        if (idx < proto.size()) {
                            const double val = proto[idx];
                            gp[k] = val;
                            sum_p += val;
                        }
                    }
                    const double dc_scale = (branch_dc_norm && std::abs(sum_p) > 1e-18) ? (1.0 / sum_p) : 1.0;
                    double br_l1 = 0.0;
                    for (size_t k = 0; k < M; ++k) br_l1 += std::abs(gp[k] * dc_scale);
                    if (br_l1 > max_l1) max_l1 = br_l1;

                    const double scale = dc_scale * inv_F;
                    std::vector<double> tbuf(F, 0.0);
                    std::vector<double> fbuf(K * 2, 0.0);
                    for (size_t part = 0; part < P; ++part) {
                        std::fill(tbuf.begin(), tbuf.end(), 0.0);
                        const size_t base = part * B;
                        for (size_t i = 0; i < B; ++i) tbuf[i] = gp[base + i] * scale;
                        fftw_execute_dft_r2c(plan_fwd, tbuf.data(), reinterpret_cast<fftw_complex*>(fbuf.data()));
                        spectra.put(H_owned.get(), p - p0_identity, part, fbuf.data());
                    }
                }
                src_peak_l1 = max_l1;
            };

            if (special) {
                std::vector<double> proto;
                bool branch_dc_norm = true;
                if (win_id == 5) {
                    proto = brand_dsp::build_apodizing_minphase(L, cfg.in_rate);
                    branch_dc_norm = false;
                } else if (win_id == 6) {
                    proto = brand_dsp::build_gaussian_proto(L, 224, 0.9175, 2.8 * PI, false);
                } else if (win_id == 8) {
                    proto = brand_dsp::build_gaussian_proto(L, 256, 0.9175, 8.8, false);
                } else if (win_id == 9) {
                    proto = cfg.style->taps;
                } else if (win_id == 4) {
                    proto.resize(static_cast<size_t>(flu_taps * L));
                    for (int n = 0; n < flu_taps * L; ++n)
                        proto[n] = brand_dsp::fluency_tap(n - brand_dsp::kFluencyRadius * L, L);
                } else {
                    proto.assign(static_cast<size_t>(L), 1.0);
                }
                if (apply_fir_voicing_here) {
                    auto v = build_voicing_fir(static_cast<double>(cfg.in_rate) * L, cfg.voicing, L);
                    proto = linear_convolve_fft(proto, v);
                }
                load_proto_into_upols(proto, branch_dc_norm);
            } else if (!apply_fir_voicing_here) {
                const int64_t R = static_cast<int64_t>(M / 2);
                const int64_t D = static_cast<int64_t>(N / 2);
                const double inv_D = 1.0 / static_cast<double>(D);
                const double two_fc = cfg.cutoff_frac / static_cast<double>(L);
                double max_l1 = 1.0;

                #pragma omp parallel for schedule(static) reduction(max:max_l1)
                for (int p = 0; p < L; ++p) {
                    if (p == 0 && p0_identity) continue;
                    std::vector<double> gp(P * B, 0.0);
                    double sum_p = 0.0;

                    const double sin_p = exact_nyquist ? std::sin(PI * static_cast<double>(p) / static_cast<double>(L)) : 0.0;

                    for (size_t k = 0; k < M; ++k) {
                        const int64_t n = static_cast<int64_t>(k) * L + p;
                        if (n == 0) continue;
                        const int64_t d = n - D;
                        const double u = static_cast<double>(d) * inv_D;
                        const double w = eval_window(u);
                        if (w == 0.0) continue;

                        double s;
                        if (exact_nyquist) {
                            if (p == 0) {
                                s = (d == 0) ? 1.0 : 0.0;
                            } else {
                                const int64_t kmr = static_cast<int64_t>(k) - R;
                                const double sign = ((kmr & 1) == 0) ? 1.0 : -1.0;
                                const double denom = PI * static_cast<double>(d) / static_cast<double>(L);
                                s = (sign * sin_p) / denom;
                            }
                        } else {
                            s = sinc_norm(two_fc * static_cast<double>(d));
                        }
                        const double val = s * w;
                        gp[k] = val;
                        sum_p += val;
                    }

                    const double dc_scale = (std::abs(sum_p) > 1e-18) ? (1.0 / sum_p) : 1.0;
                    double br_l1 = 0.0;
                    for (size_t k = 0; k < M; ++k) br_l1 += std::abs(gp[k] * dc_scale);
                    if (br_l1 > max_l1) max_l1 = br_l1;

                    const double scale = dc_scale * inv_F;
                    std::vector<double> tbuf(F, 0.0);
                    std::vector<double> fbuf(K * 2, 0.0);
                    for (size_t part = 0; part < P; ++part) {
                        std::fill(tbuf.begin(), tbuf.end(), 0.0);
                        const size_t base = part * B;
                        for (size_t i = 0; i < B; ++i) tbuf[i] = gp[base + i] * scale;
                        fftw_execute_dft_r2c(plan_fwd, tbuf.data(), reinterpret_cast<fftw_complex*>(fbuf.data()));
                        spectra.put(H_owned.get(), p - p0_identity, part, fbuf.data());
                    }
                }
                src_peak_l1 = max_l1;
            } else {
                const size_t Rv = static_cast<size_t>(512) * static_cast<size_t>(L);
                if (N <= 2 * Rv) {
                    throw std::invalid_argument("FIR voicing exceeds prototype support");
                }
                const size_t N_base = N - 2 * Rv;
                const int64_t D_base = static_cast<int64_t>(N_base / 2);
                const double inv_Db = 1.0 / static_cast<double>(D_base);
                const double two_fc = cfg.cutoff_frac / static_cast<double>(L);

                std::vector<double> proto(N, 0.0);
                #pragma omp parallel for schedule(static)
                for (size_t n = 1; n < N_base; ++n) {
                    const int64_t d = static_cast<int64_t>(n) - D_base;
                    const double u = static_cast<double>(d) * inv_Db;
                    const double w = eval_window(u);
                    if (w == 0.0) continue;
                    double s;
                    if (exact_nyquist) {
                        const int64_t rem = ((d % L) + L) % L;
                        if (rem == 0) {
                            s = (d == 0) ? 1.0 : 0.0;
                        } else {
                            const int64_t q = (d - rem) / L;
                            const double sign = ((q & 1) == 0) ? 1.0 : -1.0;
                            const double sp = std::sin(PI * static_cast<double>(rem) / static_cast<double>(L));
                            s = (sign * sp) / (PI * static_cast<double>(d) / static_cast<double>(L));
                        }
                    } else {
                        s = sinc_norm(two_fc * static_cast<double>(d));
                    }
                    proto[n] = s * w;
                }

                std::vector<double> v = build_voicing_fir(static_cast<double>(cfg.in_rate) * L, cfg.voicing, L);
                std::vector<double> v_pad(N, 0.0);
                std::memcpy(v_pad.data(), v.data(), v.size() * sizeof(double));

                fftw_plan_with_nthreads(omp_get_max_threads());
                const size_t Kn = N / 2 + 1;
                std::vector<double> H_spec(Kn * 2, 0.0);
                std::vector<double> V_spec(Kn * 2, 0.0);

                fftw_plan pf_n = fftw_plan_dft_r2c_1d(static_cast<int>(N), proto.data(),
                                                      reinterpret_cast<fftw_complex*>(H_spec.data()),
                                                      FFTW_ESTIMATE | FFTW_UNALIGNED);
                fftw_plan pi_n = fftw_plan_dft_c2r_1d(static_cast<int>(N),
                                                      reinterpret_cast<fftw_complex*>(H_spec.data()),
                                                      proto.data(),
                                                      FFTW_ESTIMATE | FFTW_UNALIGNED);
                fftw_execute_dft_r2c(pf_n, proto.data(), reinterpret_cast<fftw_complex*>(H_spec.data()));
                fftw_execute_dft_r2c(pf_n, v_pad.data(), reinterpret_cast<fftw_complex*>(V_spec.data()));
                v_pad.clear(); v_pad.shrink_to_fit();

                const double inv_N = 1.0 / static_cast<double>(N);
                #pragma omp parallel for schedule(static)
                for (size_t k = 0; k < Kn; ++k) {
                    const double hr = H_spec[2 * k], hi = H_spec[2 * k + 1];
                    const double vr = V_spec[2 * k], vi = V_spec[2 * k + 1];
                    H_spec[2 * k]     = (hr * vr - hi * vi) * inv_N;
                    H_spec[2 * k + 1] = (hr * vi + hi * vr) * inv_N;
                }
                V_spec.clear(); V_spec.shrink_to_fit();
                fftw_execute_dft_c2r(pi_n, reinterpret_cast<fftw_complex*>(H_spec.data()), proto.data());
                fftw_destroy_plan(pf_n);
                fftw_destroy_plan(pi_n);
                fftw_plan_with_nthreads(1);
                H_spec.clear(); H_spec.shrink_to_fit();

                load_proto_into_upols(proto, true);
            }

            // A slow cache volume must not hold up the first audio block.
            if (!cfg.cache_dir.empty()) {
                CacheHeader hdr{
                    CACHE_MAGIC, CACHE_VERSION, static_cast<uint32_t>(L),
                    static_cast<uint32_t>(cfg.in_rate), win_id, fir_voicing_id,
                    p0_identity ? 1u : 0u, design_revision(win_id),
                    N, B, P, delay_in_samples, tail_in_samples,
                    cfg.beta, cfg.cutoff_frac, src_peak_l1, 0ULL, 0ULL
                };
                try {
                    if (compute_cache_digest128(hdr, design, H_poly_ptr, total_doubles, hdr.hash_lo, hdr.hash_hi)) {
                        auto save = [dir = cfg.cache_dir, cpath, hdr, data = H_poly_ptr, total_doubles] {
                            cache_store::write(dir, cpath, "hsinc_v", cache_store::kFilterBytes, [&](const auto& write) {
                                return write(&hdr, sizeof hdr) && write(data, total_doubles * sizeof(double));
                            });
                        };
                        if (expected_file_bytes >= (8U << 20)) cache_writer = std::jthread(save);
                        else save();
                    }
                } catch (...) {} // The cache is optional, including its writer thread.
            }
        }

        // Pre-allocate ALL hot-path buffers once (zero malloc inside process_block!)
        for (int ch = 0; ch < 2; ++ch) {
            // live_parts excludes every slot that has not been filled yet.
            spectra.history[ch] = std::make_unique_for_overwrite<double[]>(P * K * 2);
            fwd_tbuf[ch].assign(F, 0.0);
            if (p0_identity) {
                delay_ring[ch].assign(delay_in_samples, 0.0);
            }
        }
        branches.resize(static_cast<size_t>(2 * L) * 2 * K);
        const int nthr = omp_team_size;
        thr_time.resize(static_cast<size_t>(nthr));
        for (int t = 0; t < nthr; ++t) {
            thr_time[static_cast<size_t>(t)].assign(F, 0.0);
        }
        hist_pos = 0;
        delay_pos = 0;
        block_index = 0;

        auto t1 = std::chrono::steady_clock::now();
        design_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
        return true;
    }

    // Each even-length partition starts in phase at input Nyquist. Include any folded voicing.
    double input_nyquist_mag() const noexcept {
        if (fast_mode == FastMode::Bypass) return 1.0;
        if (fast_mode == FastMode::FluencyDirect) return brand_dsp::fluency_mag(0.5, L);
        std::complex<double> sum{};
        const size_t k = (B - 1) / spectra.tile * spectra.tile;
        for (int p = p0_identity; p < L; ++p) {
            double branch = 0.0;
            for (size_t part = 0; part < P; ++part)
                branch += H_poly_ptr[spectra.offset(k, p - p0_identity, part) + 2 * (B - k)];
            sum += branch * std::polar(1.0, -PI * p / L);
        }
        return std::abs(sum) * F / L;
    }

    // The first few dot products straddle blocks. All later ones read directly from the input.
    template<int Ratio>
    void fluency_block(const double* in0, const double* in1, double* out) noexcept {
        constexpr int history = flu_taps - 1;
        // At 2x two adjacent frames fill four SIMD lanes. B is always a power of two >= 64.
        constexpr int frames = Ratio == 2 ? 2 : 1;
        std::copy_n(in0, history + frames - 1, flu_left.begin() + history);
        std::copy_n(in1, history + frames - 1, flu_right.begin() + history);
        for (size_t i = 0; i < B; i += frames) {
            const double* l = i < history ? flu_left.data() + history + i : in0 + i;
            const double* r = i < history ? flu_right.data() + history + i : in1 + i;
            #pragma omp simd
            for (int p = 0; p < frames * Ratio; ++p) {
                // Independent even and odd tap sums keep the FMA pipelines busy.
                double le = 0.0, lo = 0.0, re = 0.0, ro = 0.0;
                for (int k = 0; k < flu_taps; k += 2) {
                    const int j = p / Ratio - k;
                    const double even = flu_fir[k][p % Ratio], odd = flu_fir[k + 1][p % Ratio];
                    le = std::fma(even, l[j], le);
                    re = std::fma(even, r[j], re);
                    lo = std::fma(odd, l[j - 1], lo);
                    ro = std::fma(odd, r[j - 1], ro);
                }
                out[2 * (i * Ratio + p)] = le + lo;
                out[2 * (i * Ratio + p) + 1] = re + ro;
            }
        }
        std::copy_n(in0 + B - history, history, flu_left.begin());
        std::copy_n(in1 + B - history, history, flu_right.begin());
    }

    // With `history_only` (UPOLS mode) the block enters the filter history and nothing is written to the output.
    void process_block(const double* in0, const double* in1, double* out_interleaved, bool history_only = false) {
        if (fast_mode == FastMode::Bypass) {
            for (size_t i = 0; i < B; ++i) {
                out_interleaved[2 * i]     = in0[i];
                out_interleaved[2 * i + 1] = in1[i];
            }
            return;
        }
        if (fast_mode == FastMode::NosZOH) {
            for (size_t i = 0; i < B; ++i) {
                const double l = in0[i], r = in1[i];
                double* dst = &out_interleaved[i * static_cast<size_t>(L) * 2];
                for (int p = 0; p < L; ++p) {
                    dst[2 * p]     = l;
                    dst[2 * p + 1] = r;
                }
            }
            return;
        }
        if (fast_mode == FastMode::FluencyDirect) {
            switch (L) {
                case 2:  fluency_block<2>(in0, in1, out_interleaved); break;
                case 4:  fluency_block<4>(in0, in1, out_interleaved); break;
                case 8:  fluency_block<8>(in0, in1, out_interleaved); break;
                case 16: fluency_block<16>(in0, in1, out_interleaved); break;
            }
            return;
        }

        const double* ins[2] = {in0, in1};

        const int team_n = std::min(omp_team_size, static_cast<int>(thr_time.size()));
        const int first = p0_identity ? 1 : 0;
        const size_t live_parts = std::min(P, block_index + 1);
        const size_t stride = 2 * K;
        const bool parallel = B * L >= 4096 || (!history_only && B * L * live_parts >= 65536);

        #pragma omp parallel num_threads(team_n) if (team_n > 1 && parallel)
        {
            #pragma omp for schedule(static)
            for (int ch = 0; ch < 2; ++ch) {
                // Out-of-place R2C preserves its input, including the next overlap.
                double* tbuf = fwd_tbuf[ch].data();
                std::memcpy(tbuf, tbuf + B, B * sizeof(double));
                std::memcpy(tbuf + B, ins[ch], B * sizeof(double));
                // Phase zero is free until the delay or the accumulation below.
                double* slot = branches.data() + ch * L * stride;
                fftw_execute_dft_r2c(plan_fwd, tbuf, reinterpret_cast<fftw_complex*>(slot));
                spectra.push(ch, hist_pos, slot);
                if (p0_identity) {
                    delay_copy(delay_ring[ch].data(), delay_in_samples, delay_pos,
                               ins[ch], branches.data() + ch * L * stride, B);
                }
            }
            if (!history_only) {
                // Short FFTs have too few tiles to divide by frequency alone.
                const size_t step = B < WtaSpectra::tile * team_n ? 1 : spectra.phases;
                #pragma omp for collapse(2) schedule(static)
                for (size_t k = 0; k < B; k += WtaSpectra::tile) {
                    for (size_t p = 0; p < spectra.phases; p += step) {
                        double* left = branches.data() + first * stride;
                        spectra.accumulate(k, H_poly_ptr, hist_pos, live_parts, left, left + L * stride, stride, p, step);
                    }
                }

                double* t = thr_time[static_cast<size_t>(omp_get_thread_num())].data();
                #pragma omp for collapse(2) schedule(static)
                for (int ch = 0; ch < 2; ++ch) {
                    for (int p = first; p < L; ++p) {
                        double* a = branches.data() + (ch * L + p) * stride;
                        fftw_execute_dft_c2r(plan_inv, reinterpret_cast<fftw_complex*>(a), t);
                        std::memcpy(a, t + B, B * sizeof(double));
                    }
                }
                simd::interleave_polyphase(branches.data(), stride, L, out_interleaved, B);
            }
        }
        if (p0_identity) {
            delay_pos += B;
            if (delay_pos >= delay_in_samples) delay_pos -= delay_in_samples;
        }
        // Write backwards so older partitions are contiguous in the inner loop.
        hist_pos = hist_pos ? hist_pos - 1 : P - 1;
        ++block_index;
    }
};
