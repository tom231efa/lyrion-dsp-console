#pragma once

#include "room_model.hpp"
#include "simd_kernels.hpp"
#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <complex>
#include <cstdint>
#include <fftw3.h>
#include <numbers>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace brir {

using Vec = std::vector<double>;
using Cplx = std::complex<double>;
using CVec = std::vector<Cplx>;
using IR = std::array<Vec, 4>; // 0=LL, 1=LR, 2=RL, 3=RR (source-major)

struct Params {
    bool enabled = false;
    std::string room = "reference_room"; // studio_nearfield|reference_room|jazz_salon|concert_hall|custom
    std::string head = hrtf::kHeadIds[0];  // ku100|fabian, ignored for custom
    std::string wav_file;
    double mix = 0.0;
    double ambience = 1.0;
    double angle = 30.0;

    bool active() const noexcept { return enabled && mix > 0.0; }
};

inline fftw_complex* raw_cplx(Cplx* x) noexcept {
    return reinterpret_cast<fftw_complex*>(x);
}

// ITU-R BS.1770-4 two-stage K-weighting power response |W_K(f)|^2
inline double kw_power(double f, double fs) noexcept {
    if (f <= 0.0 || fs <= 0.0 || f >= 0.5 * fs) return 0.0;
    const Cplx z = std::polar(1.0, -2.0 * kPi * f / fs);
    double k = std::tan(kPi * 1681.974450955533 / fs);
    double q = 0.7071752369554196;
    const double vh = std::pow(10.0, 3.999843853973347 / 20.0);
    const double vb = std::pow(vh, 0.4996667741545416);
    const Cplx h1 = (vh + vb * k / q + k * k + 2.0 * (k * k - vh) * z + (vh - vb * k / q + k * k) * z * z)
                  / (1.0 + k / q + k * k + 2.0 * (k * k - 1.0) * z + (1.0 - k / q + k * k) * z * z);
    k = std::tan(kPi * 38.13547087602444 / fs);
    q = 0.5003270373238773;
    const Cplx h2 = (1.0 - z) * (1.0 - z) * (1.0 + k / q + k * k)
                  / (1.0 + k / q + k * k + 2.0 * (k * k - 1.0) * z + (1.0 - k / q + k * k) * z * z);
    return std::norm(h1 * h2);
}

inline std::array<CVec, 4> compute_ir_spectra(const IR& ir, size_t nfft) {
    std::array<CVec, 4> out;
    std::array<Vec, 4> buf;
    const size_t bins = nfft / 2 + 1;
    for (int c = 0; c < 4; ++c) {
        if (ir[static_cast<size_t>(c)].size() > nfft) {
            throw std::runtime_error("BRIR FFT size smaller than IR length");
        }
        out[static_cast<size_t>(c)].resize(bins);
        buf[static_cast<size_t>(c)].assign(nfft, 0.0);
    }
    fftw_plan_with_nthreads(1);
    fftw_plan plan = fftw_plan_dft_r2c_1d(static_cast<int>(nfft), buf[0].data(),
                                          raw_cplx(out[0].data()), FFTW_ESTIMATE | FFTW_UNALIGNED);
    if (!plan) throw std::runtime_error("BRIR spectra FFTW plan failed");
    #pragma omp parallel for schedule(static)
    for (int c = 0; c < 4; ++c) {
        const size_t i = static_cast<size_t>(c);
        std::copy(ir[i].begin(), ir[i].end(), buf[i].begin());
        fftw_execute_dft_r2c(plan, buf[i].data(), raw_cplx(out[i].data()));
    }
    fftw_destroy_plan(plan);
    return out;
}

// The weighting is that of a meter at the rate `meter_fs`.
inline double compute_matrix_gk_db(const IR& ir, int fs, size_t nfft, int meter_fs) {
    // Called through a pointer so that it stays a call: merged into this loop, the compiler rounds the last bit differently.
    auto* volatile weight = &kw_power;
    const auto h = compute_ir_spectra(ir, nfft);
    const double fmax = std::min(20000.0, 0.5 * static_cast<double>(fs));
    double norm = 0.0;
    double sum = 0.0;
    for (size_t i = 1; i <= nfft / 2; ++i) {
        const double f = static_cast<double>(i) * static_cast<double>(fs) / static_cast<double>(nfft);
        if (f < 20.0 || f > fmax) continue;
        const double w = weight(f, static_cast<double>(meter_fs)) / f;
        norm += w;
        for (int c = 0; c < 4; ++c) {
            sum += 0.5 * w * std::norm(h[static_cast<size_t>(c)][i]);
        }
    }
    if (!(norm > 0.0) || !(sum > 1e-30)) {
        throw std::runtime_error("BRIR has zero passband K-weighted energy");
    }
    return 10.0 * std::log10(sum / norm);
}

// Welch 1 kHz (+/-62.5 Hz) signed interaural coherence of late/tail IR
inline bool estimate_tail_ic_1khz(const IR& tail, int fs, size_t start_frame, double& out_ic) {
    out_ic = 0.0;
    const size_t n = tail[0].size();
    if (fs < 8000 || start_frame >= n) return false;
    const size_t win_len = std::max<size_t>(256, static_cast<size_t>(std::llround(0.032 * static_cast<double>(fs))));
    const size_t nfft = std::bit_ceil(win_len);
    const size_t hop = std::max<size_t>(1, win_len / 2);
    if (n - start_frame < win_len) return false;

    Vec hann(win_len);
    for (size_t i = 0; i < win_len; ++i) {
        hann[i] = 0.5 * (1.0 - std::cos(2.0 * kPi * static_cast<double>(i) / static_cast<double>(win_len)));
    }
    Vec buf_l(nfft, 0.0), buf_r(nfft, 0.0);
    CVec fl(nfft / 2 + 1), fr(nfft / 2 + 1);
    fftw_plan_with_nthreads(1);
    fftw_plan pf = fftw_plan_dft_r2c_1d(static_cast<int>(nfft), buf_l.data(), raw_cplx(fl.data()),
                                        FFTW_ESTIMATE | FFTW_UNALIGNED);
    if (!pf) return false;

    double cross_re = 0.0, p_l = 0.0, p_r = 0.0;
    const double df = static_cast<double>(fs) / static_cast<double>(nfft);
    const size_t k_lo = std::max<size_t>(1, static_cast<size_t>(std::ceil((1000.0 - 62.5) / df)));
    const size_t k_hi = std::min(nfft / 2, static_cast<size_t>(std::floor((1000.0 + 62.5) / df)));

    for (int side = 0; side < 2; ++side) {
        const auto& vl = tail[static_cast<size_t>(side * 2)];
        const auto& vr = tail[static_cast<size_t>(side * 2 + 1)];
        for (size_t pos = start_frame; pos + win_len <= n; pos += hop) {
            std::fill(buf_l.begin(), buf_l.end(), 0.0);
            std::fill(buf_r.begin(), buf_r.end(), 0.0);
            for (size_t i = 0; i < win_len; ++i) {
                buf_l[i] = vl[pos + i] * hann[i];
                buf_r[i] = vr[pos + i] * hann[i];
            }
            fftw_execute_dft_r2c(pf, buf_l.data(), raw_cplx(fl.data()));
            fftw_execute_dft_r2c(pf, buf_r.data(), raw_cplx(fr.data()));
            for (size_t k = k_lo; k <= k_hi; ++k) {
                cross_re += std::real(fl[k] * std::conj(fr[k]));
                p_l += std::norm(fl[k]);
                p_r += std::norm(fr[k]);
            }
        }
    }
    fftw_destroy_plan(pf);
    const double denom = std::sqrt(p_l * p_r);
    if (!(denom > 1e-24)) return false;
    out_ic = std::clamp(cross_re / denom, -1.0, 1.0);
    return std::isfinite(out_ic);
}

namespace detail {

inline double sqr(double x) noexcept { return x * x; }

inline Cplx cis(double x) noexcept { return {std::cos(x), std::sin(x)}; }

// Interaural coherence of a diffuse field with a head present (Lindevald & Benade, JASA 80, 1986).
inline double diffuse_coherence(double f) noexcept {
    const double x = 2.0 * kPi * f * 0.15 / kSoundSpeed;
    if (x < 1e-9) return 1.0;
    return std::sin(2.2 * x) / (2.2 * x) / std::sqrt(1.0 + sqr(sqr(0.5 * x)));
}

// FFT grid shared by all short filters; maps ERB-node levels to minimum-phase spectra.
struct AtomGrid {
    int fs, w, bins;
    Vec pos, front_pos; // node positions per bin
    Vec taper;  // band limit just below Nyquist
    fftw_plan to_time = nullptr, to_freq = nullptr;

    AtomGrid(int rate, double seconds) : fs(rate),
        w(static_cast<int>(std::bit_ceil(static_cast<unsigned>(std::ceil(rate * seconds))))), bins(w / 2 + 1),
        pos(static_cast<size_t>(bins)), front_pos(static_cast<size_t>(bins)), taper(static_cast<size_t>(bins)) {
        for (int k = 0; k < bins; ++k) {
            const double f = static_cast<double>(k) * fs / w;
            pos[static_cast<size_t>(k)] = hrtf::node_position(f);
            front_pos[static_cast<size_t>(k)] = hrtf::front_position(f);
            taper[static_cast<size_t>(k)] = 0.5 * (1.0 + std::cos(kPi * std::clamp((f / (0.5 * fs) - 0.92) / 0.08, 0.0, 1.0)));
        }
        CVec h(static_cast<size_t>(bins));
        Vec x(static_cast<size_t>(w));
        fftw_plan_with_nthreads(1);
        to_time = fftw_plan_dft_c2r_1d(w, raw_cplx(h.data()), x.data(), FFTW_ESTIMATE | FFTW_UNALIGNED);
        to_freq = fftw_plan_dft_r2c_1d(w, x.data(), raw_cplx(h.data()), FFTW_ESTIMATE | FFTW_UNALIGNED);
        if (!to_time || !to_freq) throw std::runtime_error("BRIR synth FFTW plan failed");
    }
    AtomGrid(const AtomGrid&) = delete;
    AtomGrid& operator=(const AtomGrid&) = delete;
    ~AtomGrid() {
        if (to_time) fftw_destroy_plan(to_time);
        if (to_freq) fftw_destroy_plan(to_freq);
    }

    // Spectrum of an arrival's mirror image and scattered part together.
    void shape(const room::Arrival& a, double fs_per_m, CVec& out) const {
        using simd::V4;
        out.resize(static_cast<size_t>(bins));
        const size_t n = (a.late.size() + 3) / 4 * 4;
        Vec v(4 * n, 0.0); // one phasor and its step per arrival
        double *re = v.data(), *im = re + n, *cr = im + n, *ci = cr + n;
        for (size_t j = 0; j < a.late.size(); ++j) {
            const Cplx step = cis(-2.0 * kPi * a.late[j] * fs_per_m / w);
            re[j] = a.amp[j], cr[j] = step.real(), ci[j] = step.imag();
        }
        for (size_t k = 0; k < out.size(); ++k) {
            V4 sr = V4::zero(), si = V4::zero();
            for (size_t j = 0; j < n; j += 4) {
                const V4 x = V4::load(re + j), y = V4::load(im + j), c = V4::load(cr + j), s = V4::load(ci + j);
                sr = simd::add(sr, x), si = simd::add(si, y);
                simd::fma(x, c, simd::mul(simd::mul(y, s), V4::set1(-1.0))).store(re + j);
                simd::fma(x, s, simd::mul(y, c)).store(im + j);
            }
            double p[4], q[4];
            sr.store(p), si.store(q);
            out[k] = a.mirror + hrtf::node_interp(a.scatter, pos[k]) * Cplx(p[0] + p[1] + p[2] + p[3], q[0] + q[1] + q[2] + q[3]);
        }
    }

    // Log magnitude divided by w in, complex log spectrum out.
    void minimum_phase(CVec& h, Vec& x) const {
        fftw_execute_dft_c2r(to_time, raw_cplx(h.data()), x.data());
        for (int n = 1; n < w / 2; ++n) {
            x[static_cast<size_t>(n)] *= 2.0;
            x[static_cast<size_t>(w - n)] = 0.0;
        }
        fftw_execute_dft_r2c(to_freq, x.data(), raw_cplx(h.data()));
    }

    // Limit the phase correction to 0.22 ms before the far-ear arrival, including at high
    // sample rates. Divide out its minimum-phase factor to restore unity magnitude. Remove
    // the residual low-band delay so the independently measured ITD still sets the timing.
    void correct_far_ear(const hrtf::Head::FarPhase& phase, Vec& atom) const {
        const double df = static_cast<double>(fs) / w;
        CVec h(static_cast<size_t>(bins)), out(h.size());
        Vec x(static_cast<size_t>(w));
        for (size_t k = 0; k < h.size(); ++k) h[k] = cis(phase.radians(k * df));
        fftw_execute_dft_c2r(to_time, raw_cplx(h.data()), x.data());
        for (int n = 1; n <= w / 2; ++n) {
            const double t = std::clamp((n / static_cast<double>(fs) - 0.00018) / 0.00004, 0.0, 1.0);
            x[static_cast<size_t>(w - n)] *= 0.5 + 0.5 * std::cos(kPi * t);
        }
        fftw_execute_dft_r2c(to_freq, x.data(), raw_cplx(out.data()));
        for (size_t k = 0; k < h.size(); ++k) h[k] = std::log(std::max(1e-12, std::abs(out[k]) / w)) / w;
        minimum_phase(h, x);
        double num = 0.0, den = 0.0;
        for (size_t k = 1; k * df <= 1500.0; ++k) {
            if (k * df < 100.0) continue;
            num += k * (std::arg(out[k]) - h[k].imag());
            den += k * k;
        }
        const double slope = num / den;
        for (size_t k = 0; k < out.size(); ++k) {
            // Leave the ultrasonic phase alone, including the Nyquist bin.
            const double f = k * df / 10000.0;
            const double trim = k * slope * std::exp(-f * f * f * f);
            out[k] = cis(std::arg(out[k]) - h[k].imag() - trim);
        }

        std::copy(atom.begin(), atom.end(), x.begin());
        std::fill(x.begin() + atom.size(), x.end(), 0.0);
        fftw_execute_dft_r2c(to_freq, x.data(), raw_cplx(h.data()));
        for (size_t k = 0; k < h.size(); ++k) h[k] *= out[k] / static_cast<double>(w);
        fftw_execute_dft_c2r(to_time, raw_cplx(h.data()), x.data());
        std::copy_n(x.begin(), atom.size(), atom.begin());
    }

    // Minimum-phase impulse response of `level_db` (plus `front`), times `shape`, delayed by `delay` samples. Thread-safe on
    // separate buffers.
    void render(const hrtf::Nodes& level_db, const hrtf::FrontNodes* front, const CVec& shape, double delay, CVec& h, Vec& x) const {
        h.resize(static_cast<size_t>(bins));
        x.resize(static_cast<size_t>(w));
        const double inv = 1.0 / w;
        for (size_t k = 0; k < h.size(); ++k) {
            const double db = hrtf::node_interp(level_db, pos[k]) + (front ? hrtf::node_interp(*front, front_pos[k]) : 0.0);
            h[k] = db * (std::numbers::ln10 / 20.0) * inv;
        }
        minimum_phase(h, x);
        for (size_t k = 0; k < h.size(); ++k) {
            const double mag = std::exp(h[k].real()) * taper[k] * inv;
            h[k] = mag * cis(h[k].imag() - 2.0 * kPi * static_cast<double>(k) * delay * inv) * shape[k];
        }
        fftw_execute_dft_c2r(to_time, raw_cplx(h.data()), x.data());
    }
};

// Second-order Butterworth high-pass, applied to reflections so that the bass stays free of room modes.
inline void highpass(Vec& v, double fc, int fs) noexcept {
    const double w = std::tan(kPi * fc / fs), q = std::numbers::sqrt2 / 2.0;
    const double n = 1.0 / (1.0 + w / q + w * w);
    const double a1 = 2.0 * (w * w - 1.0) * n, a2 = (1.0 - w / q + w * w) * n;
    double z1 = 0.0, z2 = 0.0;
    for (double& x : v) {
        const double y = n * x + z1;
        z1 = -2.0 * n * x - a1 * y + z2;
        z2 = n * x - a2 * y;
        x = y;
    }
}

struct RoomParts {
    IR direct, tail;
    size_t delay = 0;       // arrival of the direct sound (samples)
    size_t diffuse_from = 0;
};

constexpr double kLeadSec = 0.002;
constexpr double kAtomSec = 0.0055, kDirectSec = 0.007;
constexpr double kLateSec = 0.012;     // longest scattering that one atom holds
constexpr double kImageShare = 0.85;   // later mirror images are more than 12 dB below the diffuse field that covers them
constexpr double kScatterShare = 0.97; // of the energy of the first scattering, in its strongest directions
constexpr double kReverbTopHz = 24000.0;

struct RoomLength {
    size_t lead = 0, total = 0; // samples before the direct sound, whole response
    double blend_from = 0.0, blend_to = 0.0, tail_sec = 0.0;

    double blend(double t) const noexcept {
        return 0.5 * kPi * std::clamp((t - blend_from) / (blend_to - blend_from), 0.0, 1.0);
    }
};

// Specular reflections hand over to the diffuse field over the first mixing time or so.
inline RoomLength room_length(const RoomModel& m, int fs) {
    RoomLength out;
    out.blend_from = 0.003;
    out.blend_to = m.mixing_times * room::mixing_time(m);
    out.tail_sec = std::max(1.08 * m.rt60, out.blend_to + 0.05);
    out.lead = static_cast<size_t>(std::nearbyint(kLeadSec * fs));
    out.total = out.lead + static_cast<size_t>(std::ceil(out.tail_sec * fs));
    return out;
}

// Equaliser common to every path, so interaural and direct-to-reverberant cues stay as they are, plus a small
// broadband trim per ear that helps to centre mono material despite the asymmetry of a real dummy head.
struct Tone {
    hrtf::Nodes db{};
    double ear_db[2] = {0.0, 0.0};
};

// Both passes trace the same paths. Only the second one needs the requested sample rate and tone.
inline std::vector<room::Arrival> trace_room(const RoomModel& m, const room::Acoustics& ac, double angle_deg) {
    const auto len = room_length(m, 48000);

    const double max_range = m.dist + kSoundSpeed * (len.blend_from + kImageShare * (len.blend_to - len.blend_from));
    const double max_late = kLateSec * kSoundSpeed;
    const auto since_direct = [&](double range) { return std::max(0.0, (range - m.dist) / kSoundSpeed); };
    auto arrivals = room::mirror_images(m, ac, angle_deg, max_range, max_late);
    auto scattered = room::scattered(m, ac, angle_deg, max_range, max_late);
    for (auto* list : {&arrivals, &scattered}) {
        for (auto& a : *list) {
            a.mirror *= std::cos(len.blend(since_direct(a.range)));
            for (size_t j = 0; j < a.late.size(); ++j) a.amp[j] *= std::cos(len.blend(since_direct(a.range + a.late[j])));
        }
    }
    std::vector<std::pair<double, size_t>> strength;
    double left = 0.0;
    for (size_t i = 0; i < scattered.size(); ++i) {
        double e = 0.0;
        for (double v : scattered[i].amp) e += v * v;
        e *= std::pow(10.0, 0.1 * hrtf::node_interp(scattered[i].level_db, hrtf::node_position(2000.0)));
        strength.emplace_back(-e, i);
        left += e * kScatterShare;
    }
    std::sort(strength.begin(), strength.end());
    for (size_t i = 0; i < strength.size() && left > 0.0; ++i) {
        left += strength[i].first;
        arrivals.push_back(std::move(scattered[strength[i].second]));
    }
    return arrivals;
}

// Loudspeakers at +-`angle_deg`, or the one at 0 or 180 degrees, whose responses then stand in both halves of the result.
// The stereo pair at +-`front_deg` sets the time for all of them.
inline RoomParts render_room(const RoomModel& m, const room::Acoustics& ac, const std::vector<room::Arrival>& arrivals,
                             int head_id, double angle_deg, int fs, const Tone& tone, double front_deg) {
    const bool pair = angle_deg == front_deg, single = angle_deg == 0.0 || angle_deg == 180.0;
    const hrtf::Head head(head_id);
    const double fsd = fs;
    const RoomLength len = room_length(m, fs);
    // The near ear hears a loudspeaker half the interaural delay early. Starting everything that much later puts it at
    // `delay`, where the dry signal is added; otherwise the two would cancel in the presence range at mixes below 1.
    // To a fraction of a sample: rounded, the sum with the dry signal would jump from one angle to the next.
    const double front_itd = 0.5 * (head.front_itd_sec(0, front_deg) - head.front_itd_sec(1, front_deg));
    const double onset = static_cast<double>(len.lead) + 0.5 * front_itd * fsd;
    const int n_len = static_cast<int>(len.total);

    RoomParts out;
    out.delay = len.lead;
    out.diffuse_from = len.lead + static_cast<size_t>(std::min(0.4 * len.tail_sec, len.blend_to) * fsd);
    for (auto* arr : {&out.direct, &out.tail}) {
        for (auto& v : *arr) v.assign(static_cast<size_t>(n_len), 0.0);
    }

    const auto since_direct = [&](double range) { return std::max(0.0, (range - m.dist) / kSoundSpeed); };
    const AtomGrid grid(fs, kAtomSec + kLateSec);
    const int fade = static_cast<int>(std::nearbyint(0.0015 * fsd));
    const int count = static_cast<int>(arrivals.size());
    std::vector<Vec> atoms(static_cast<size_t>(2 * count));
    #pragma omp parallel
    {
        CVec h, shape;
        Vec x;
        #pragma omp for schedule(dynamic, 8)
        for (int i = 0; i < count; ++i) {
            const auto& a = arrivals[static_cast<size_t>(i)];
            if (single && a.side) continue;
            // Only the directions of the stereo pair are known in detail. Straight ahead and behind, both ears hear the same.
            const bool direct = i < 2, fine = direct && pair, centred = direct && single;
            const auto basis = hrtf::sh_basis(a.az, a.el);
            const double itd = (fine ? head.front_itd_sec(a.side, angle_deg) : centred ? 0.0 : head.excess_itd_sec(basis)) * fsd;
            const double t = since_direct(a.range) * fsd;
            const int keep = static_cast<int>(std::nearbyint((direct ? kDirectSec : a.late.empty() ? kAtomSec : kAtomSec + kLateSec) * fsd));
            grid.shape(a, fsd / kSoundSpeed, shape);
            for (int ear = 0; ear < 2; ++ear) {
                const auto front = head.front_db(a.side, ear, angle_deg);
                auto level = fine ? hrtf::Nodes{} : head.level_db(ear, basis);
                if (centred) {
                    const auto other = head.level_db(1 - ear, basis);
                    for (size_t k = 0; k < level.size(); ++k) level[k] = 0.5 * (level[k] + other[k]);
                }
                const double trim = centred ? 0.0 : tone.ear_db[ear];
                for (size_t k = 0; k < level.size(); ++k) level[k] += a.level_db[k] + tone.db[k] + trim;
                grid.render(level, fine ? &front : nullptr, shape, onset + t - std::floor(t) + (ear ? 0.5 : -0.5) * itd, h, x);
                auto& y = atoms[static_cast<size_t>(2 * i + ear)];
                y.assign(x.begin(), x.begin() + keep);
                for (int n = keep - fade; n < keep; ++n) y[static_cast<size_t>(n)] *= 0.5 * (1.0 + std::cos(kPi * (n - keep + fade) / fade));
            }
        }
    }
    // Keep the measured phase correction separate from the shared arrival loop. Only the
    // two far-ear direct atoms change, so partial mixes retain their dry/near-ear alignment.
    for (int side = 0; pair && side < 2; ++side) {
        const size_t far = static_cast<size_t>(2 * side + (1 - side));
        grid.correct_far_ear(head.far_phase(side, angle_deg), atoms[far]);
    }
    for (int i = 0; i < count; ++i) {
        const auto& a = arrivals[static_cast<size_t>(i)];
        const size_t start = static_cast<size_t>(std::floor(since_direct(a.range) * fsd));
        for (int ear = 0; ear < 2; ++ear) {
            const auto& x = atoms[static_cast<size_t>(2 * i + ear)];
            auto& y = (i < 2 ? out.direct : out.tail)[static_cast<size_t>(a.side * 2 + ear)];
            for (size_t n = 0; n < x.size() && start + n < y.size(); ++n) y[start + n] += x[n];
        }
    }

    // Diffuse field: overlapping noise frames with the energy the room model predicts at each time and frequency. The
    // frames start on a whole sample, the noise in them is turned to the exact time.
    const int lead = static_cast<int>(std::lround(onset));
    const int hop = static_cast<int>(std::nearbyint(0.016 * fsd));
    const int bins = std::min(hop + 1, static_cast<int>(kReverbTopHz * 2.0 * hop / fsd) + 1);
    const int rows = (n_len - lead + hop - 1) / hop + 1;
    const double emitted = m.dist / kSoundSpeed;
    Vec coherence(static_cast<size_t>(bins)), start_db(static_cast<size_t>(bins)), decay_db(static_cast<size_t>(bins));
    CVec turn(static_cast<size_t>(bins));
    for (int k = 0; k < bins; ++k) {
        const size_t i = static_cast<size_t>(k);
        const double f = fsd * k / (2.0 * hop), pos = hrtf::node_position(f);
        coherence[i] = diffuse_coherence(f);
        turn[i] = cis(-kPi * k * (onset - lead) / hop);
        hrtf::Nodes lv, dc;
        const int n0 = std::min(static_cast<int>(pos), hrtf::kNodes - 2);
        for (int n = n0; n < n0 + 2; ++n) {
            const size_t q = static_cast<size_t>(n);
            lv[q] = 10.0 * std::log10(ac.energy_density(n, m.dist, emitted)) + tone.db[q];
            dc[q] = 60.0 / ac.rt60[q];
        }
        const double band = f > 0.9 * kReverbTopHz ? -400.0 * (f / kReverbTopHz - 0.9) : 0.0;
        start_db[i] = hrtf::node_interp(lv, pos) + m.reverb_db + m.diffuse_trim_db + band + 10.0 * std::log10(2.0 * hop / fsd);
        decay_db[i] = hrtf::node_interp(dc, pos);
    }
    // The level falls within a frame as well, at the mean rate of 250 Hz to 8 kHz. Frames of constant level would add up to
    // steps: 62.5 swells a second in the decay, up to 1 dB in the smaller rooms.
    double fall = 0.0;
    for (size_t b = 1; b < 7; ++b) fall += hrtf::node_interp(ac.rt60, hrtf::node_position(kBands[b])) / 6.0;
    Vec window(static_cast<size_t>(2 * hop));
    for (int t = 0; t < 2 * hop; ++t) {
        window[static_cast<size_t>(t)] = std::sin(kPi * (t + 0.5) / (2.0 * hop)) * std::pow(10.0, 3.0 * (hop - t) / (fall * fsd));
    }
    fftw_plan_with_nthreads(1);
    CVec plan_h(static_cast<size_t>(hop + 1));
    Vec plan_x(static_cast<size_t>(2 * hop));
    fftw_plan frame = fftw_plan_dft_c2r_1d(2 * hop, raw_cplx(plan_h.data()), plan_x.data(), FFTW_ESTIMATE | FFTW_UNALIGNED);
    if (!frame) throw std::runtime_error("BRIR synth FFTW plan failed");
    IR noise;
    for (auto& v : noise) v.assign(static_cast<size_t>(n_len), 0.0);
    #pragma omp parallel for schedule(static)
    for (int side = 0; side < 2; ++side) {
        if (single && side) continue;
        const int seed = m.seed + (side ? 5000 : 4000);
        CVec h[2] = {CVec(static_cast<size_t>(hop + 1)), CVec(static_cast<size_t>(hop + 1))};
        Vec x(static_cast<size_t>(2 * hop));
        const double scale[2] = {std::pow(10.0, tone.ear_db[0] / 20.0) / (2.0 * hop), std::pow(10.0, tone.ear_db[1] / 20.0) / (2.0 * hop)};
        for (int b = 0; b < rows; ++b) {
            for (int k = 0; k < bins; ++k) {
                const uint64_t idx = (static_cast<uint64_t>(b) << 32) + 4ULL * static_cast<uint64_t>(k);
                const auto gauss = [&](uint64_t i) noexcept {
                    return std::sqrt(-std::log(room::uniform_seq(idx + i, seed))) * cis(2.0 * kPi * room::uniform_seq(idx + i + 1, seed));
                };
                const size_t i = static_cast<size_t>(k);
                const double amp = std::pow(10.0, 0.05 * (start_db[i] - decay_db[i] * b * hop / fsd));
                const Cplx common = gauss(0) * turn[i], own = gauss(2) * turn[i];
                const double c = coherence[i];
                h[0][i] = amp * common;
                h[1][i] = amp * (c * common + std::sqrt(std::max(0.0, 1.0 - c * c)) * own);
                if (k == 0 || k == hop) for (auto& e : h) e[i] = std::numbers::sqrt2 * e[i].real();
            }
            for (int ear = 0; ear < 2; ++ear) {
                std::fill(h[ear].begin() + bins, h[ear].end(), Cplx{}); // c2r overwrites its input
                fftw_execute_dft_c2r(frame, raw_cplx(h[ear].data()), x.data());
                auto& y = noise[static_cast<size_t>(side * 2 + ear)];
                for (int t = 0; t < 2 * hop; ++t) {
                    const int idx = lead + (b - 1) * hop + t;
                    if (idx < lead || idx >= n_len) continue;
                    y[static_cast<size_t>(idx)] += x[static_cast<size_t>(t)] * scale[ear] * window[static_cast<size_t>(t)];
                }
            }
        }
    }
    fftw_destroy_plan(frame);

    const int end_fade = std::min(hop, n_len);
    #pragma omp parallel for schedule(static)
    for (int c = 0; c < 4; ++c) {
        auto& y = out.tail[static_cast<size_t>(c)];
        const auto& v = noise[static_cast<size_t>(c)];
        for (int n = lead; n < n_len; ++n) {
            y[static_cast<size_t>(n)] += v[static_cast<size_t>(n)] * std::sin(len.blend((n - onset) / fsd));
        }
        highpass(y, m.reflection_hp, fs);
        for (int n = n_len - end_fade; n < n_len; ++n) {
            y[static_cast<size_t>(n)] *= 0.5 * (1.0 + std::cos(kPi * (n - n_len + end_fade + 1.0) / end_fade));
        }
    }
    if (single) {
        for (auto* part : {&out.direct, &out.tail}) std::copy_n(part->begin(), 2, part->begin() + 2);
    }
    return out;
}

// Broad (about one octave) equaliser that keeps the tonal balance of music intact at the natural room level.
inline Tone neutral_tone(const RoomModel& m, const room::Acoustics& ac, const std::vector<room::Arrival>& arrivals,
                         int head_id, double angle_deg) {
    constexpr int kRate = 48000;
    const auto parts = render_room(m, ac, arrivals, head_id, angle_deg, kRate, Tone{}, angle_deg);
    IR wet = parts.direct;
    for (size_t c = 0; c < 4; ++c) {
        for (size_t n = 0; n < wet[c].size(); ++n) wet[c][n] += parts.tail[c][n];
    }
    const size_t nfft = std::bit_ceil(wet[0].size());
    const auto h = compute_ir_spectra(wet, nfft);
    const double df = static_cast<double>(kRate) / static_cast<double>(nfft);
    // The reference room has stronger early reflections. Give more weight to the individual
    // loudspeakers and smooth less to keep the third-octave balance of the stereo pair neutral.
    const bool reference = m.reference;
    const bool nearfield = std::string_view(m.id) == "studio_nearfield";
    // inferred: at narrow spacing the two monitors behave more like a single source.
    // Weight their coherent sum more heavily there, without changing the gain reference.
    // The two head responses give different energy in the HD 820 passband.
    const double narrow = head_id == 1 ? 0.375 * std::exp(-sqr((angle_deg - 15.0) / 3.2))
                                       : 0.33 * std::exp(-sqr((angle_deg - 15.0) / 2.85));
    const double kSigmaOct = reference ? 0.10 - 0.04 * narrow : nearfield ? 0.20 : 0.35;
    const double kStrength = reference ? 0.98 : nearfield ? 0.70 : 0.60;
    const double centre_share = reference ? 0.21 + narrow : nearfield ? 0.30 : 0.50;
    constexpr int kPerOctave = 48;    // the power is summed in narrow bands before it is smoothed
    const double kMaxLean = reference ? 0.38 : 0.4;  // dB; keeps level differences within 0.5 dB of the measured heads at every angle
    using Narrow = std::array<double, 12 * kPerOctave>; // from 10 Hz up
    Narrow energy{}, width{}, centred[2] = {{}, {}};
    for (size_t k = 1; k <= nfft / 2; ++k) {
        const double f = static_cast<double>(k) * df, at = std::log2(f / 10.0) * kPerOctave;
        if (at < 0.0) continue;
        const size_t b = std::min(static_cast<size_t>(at), energy.size() - 1);
        const double sides = std::norm(h[0][k]) + std::norm(h[1][k]) + std::norm(h[2][k]) + std::norm(h[3][k]);
        const double centre[2] = {std::norm(h[0][k] + h[2][k]), std::norm(h[1][k] + h[3][k])};
        energy[b] += 0.5 * ((1.0 - centre_share) * sides + centre_share * (centre[0] + centre[1])) / f;
        width[b] += 1.0 / f;
        if (f < 20.0 || f > 20000.0) continue;
        for (int ear = 0; ear < 2; ++ear) centred[ear][b] += centre[ear] * kw_power(f, kRate) / f;
    }
    Tone tone;
    for (int n = 0; n < hrtf::kNodes; ++n) {
        const double fc = std::clamp(hrtf::node_hz(n), 40.0, 15000.0);
        double num = 0.0, den = 0.0;
        for (size_t b = 0; b < energy.size(); ++b) {
            const double octaves = (static_cast<double>(b) + 0.5) / kPerOctave - std::log2(fc / 10.0);
            if (std::abs(octaves) > 1.32) continue;
            const double w = std::exp(-0.5 * sqr(octaves / kSigmaOct));
            num += w * energy[b];
            den += w * width[b];
        }
        tone.db[static_cast<size_t>(n)] = -10.0 * std::log10(num / den);
    }
    double mean = 0.0, count = 0.0;
    for (int n = 0; n < hrtf::kNodes; ++n) {
        if (const double f = hrtf::node_hz(n); f >= 300.0 && f <= 3000.0) mean += tone.db[static_cast<size_t>(n)], count += 1.0;
    }
    mean /= count;
    for (double& v : tone.db) v = mean + std::clamp(kStrength * (v - mean), -6.0, 6.0);
    double heard[2] = {0.0, 0.0}; // of a centred sound, in the final colour
    for (size_t b = 0; b < energy.size(); ++b) {
        const double at = hrtf::node_position(10.0 * std::exp2((static_cast<double>(b) + 0.5) / kPerOctave));
        for (int ear = 0; ear < 2; ++ear) heard[ear] += centred[ear][b] * std::pow(10.0, 0.1 * hrtf::node_interp(tone.db, at));
    }
    const double lean = std::clamp(10.0 * std::log10(heard[0] / heard[1]), -kMaxLean, kMaxLean);
    tone.ear_db[0] = -0.5 * lean;
    tone.ear_db[1] = 0.5 * lean;
    return tone;
}

// A room around a listener. All loudspeakers have the tone that suits the stereo pair in front.
class RoomSynth {
    RoomModel m;
    room::Acoustics ac;
    int head_id;
    double front;
    std::vector<room::Arrival> arrivals; // from the stereo pair
    Tone tone;

public:
    // `centred` puts the listener halfway between the side walls.
    RoomSynth(int room_id, int head, double front_deg, bool centred = false)
        : m(kRooms[static_cast<size_t>(room_id)]), ac(m), head_id(head), front(front_deg) {
        if (centred) m.listener_x = 0.5;
        arrivals = trace_room(m, ac, front);
        tone = neutral_tone(m, ac, arrivals, head_id, front);
    }

    RoomParts stereo_pair(int fs) const { return render_room(m, ac, arrivals, head_id, front, fs, tone, front); }

    // Other loudspeakers in the same room. Each place has random numbers of its own: with the same reverberation, what is
    // alike in two channels would come from a point between them.
    RoomParts others(double angle_deg, int fs) const {
        RoomModel own = m;
        own.seed += 101 * (1 + static_cast<int>(angle_deg));
        return render_room(own, ac, trace_room(own, ac, angle_deg), head_id, angle_deg, fs, tone, front);
    }
};

} // namespace detail

// Deterministic, un-normalised room matrix with wet(ambience) = direct + ambience * tail; ambience 1 is the natural room.
inline void synthesize_room_parts(int room_id, int head_id, double angle_deg, int fs,
                                  IR& direct_out, IR& tail_out,
                                  size_t& out_delay, bool& ic_valid, double& out_ic_1khz) {
    if (room_id < 0 || room_id >= static_cast<int>(kRooms.size())) throw std::invalid_argument("Invalid BRIR room id");
    if (head_id < 0 || head_id >= static_cast<int>(hrtf::kHeadIds.size())) throw std::invalid_argument("Invalid BRIR head id");
    if (fs < 44100 || fs > 768000) {
        throw std::invalid_argument("BRIR unsupported sample rate (requires 44100..768000 Hz)");
    }
    const double angle = std::clamp(angle_deg, 15.0, 45.0);
    auto parts = detail::RoomSynth(room_id, head_id, angle).stereo_pair(fs);
    direct_out = std::move(parts.direct);
    tail_out = std::move(parts.tail);
    out_delay = parts.delay;
    ic_valid = estimate_tail_ic_1khz(tail_out, fs, parts.diffuse_from, out_ic_1khz);
}

} // namespace brir
