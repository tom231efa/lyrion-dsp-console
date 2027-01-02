#pragma once

#include "r2r_dac.hpp"
#include "field_fir.hpp"
#include "loudness_proof.hpp"
#include "otl_load.hpp"
#include "surround_room.hpp"
#include <initializer_list>

// ============================================================
// Configuration & Polyphase Ultra-Sinc WTA Engine
// ============================================================
struct ShellacParams {
    std::string model, needle;
    double level_db = 0.0, noise = 1.0, crackle = 1.0, wow = 1.0;
};

struct StyleFilter; // style_design.hpp

struct UpsamplerConfig {
    int in_rate = 44100;
    int ratio = 4;
    size_t taps = 4194304;
    std::string window = "wta";        // wta|p20|q20|kaiser|fluency|apodizing|gauss|gauss150|gauss180|nos|style:<id>
    std::shared_ptr<const StyleFilter> style; // the filter out of the file of style:<id>, which is read once
    std::string style_error;           // or why it cannot be used; `window` is wta then
    bool style_response = false;
    double beta = 22.0;                // used only when window == "kaiser"
    double cutoff_frac = 1.0;          // exact Nyquist 1.0 for WTA (0.995 legacy for kaiser)
    VoicingMode voicing = VoicingMode::WTA_REF;
    std::string shaper = "auto";       // auto (WTA_NS_192 / WTA_NS_768) | tpdf | none
    std::string peq_mode = "linear";   // linear (Quartet-style FIR) | minimum (extended-precision long double biquad)
    std::string crossfeed = "off";     // off|low|mid|high|meier*|bs2b-*
    int mojo2_eq[4] = {0, 0, 0, 0};    // Mojo 2 UHD DSP 4-band gains: 20Hz, 125Hz, 3kHz, 20kHz (-9..+9 dB)
    int mojo2_fit = 2;                 // 2=measured unit, 0=plain shelves, 1=plain shelves with a wide 125 Hz
    tonal::Gains quartet_eq{};         // Quartet 10-band zero-phase EQ (20Hz..16kHz, Chord Quartet Manual V1.2 p28; +/-18 dB cap is engineering range)
    bool quartet_strict = false;       // true=Blackman autocorrelation strict zero-overshoot window
    std::string quartet_hf = "off";    // off|18k|40k (Quartet Manual V1.2 p29; 48th-order zero-phase Butterworth engineering fit)
    std::string quartet_lf = "off";    // off|15|10|3 Hz (Quartet Manual V1.2 p30; 2nd-order Butterworth subsonic HPF engineering fit)
    DeemphMode deemph = DeemphMode::Off; // IEC 60908 50/15 us Redbook de-emphasis
    bool phase_invert = false;         // Chord DAVE / TT 2 180-deg absolute polarity invert
    // Linkwitz Transform
    bool linkwitz_on = false;
    double lt_f0 = 80.0, lt_q0 = 0.707, lt_fp = 40.0, lt_qp = 0.707;
    // RME ADI-2 Dynamic Loudness
    bool rme_loudness_on = false, rme_iso226 = false;
    double rme_bass_db = 7.0, rme_treble_db = 7.0, rme_ref_db = -30.0, rme_vol_db = -25.0;
    std::string volume_file;
    bool volume_squeezeplay = true;
    // Open-reel tape machine (CLI optional asym/speed default 0/0)
    bool tape_on = false;
    double tape_drive = 0.5, tape_sat = 0.8, tape_width = 0.17, tape_mix = 0.25, tape_asym = 0.0;
    int tape_speed_ips = 0;
    // 5 High-End Analog Coloration Modules
    bool tube_300b_on = false;
    double tube_300b_drive = 0.35, tube_300b_mix = 0.50;
    bool pass_h2_on = false;
    double pass_h2_level = 0.5;
    bool pass_h2_pos = false;
    bool pultec_on = false;
    int pultec_lf_freq = 60, pultec_hf_freq = 10000, pultec_hf_atten_freq = 10000;
    double pultec_lf_boost = 0.0, pultec_lf_atten = 0.0, pultec_hf_boost = 0.0, pultec_hf_bw = 5.0, pultec_hf_atten = 0.0;
    bool neve_1073_on = false;
    double neve_1073_drive = 0.45, neve_1073_mix = 0.65;
    bool otl_hd820_on = false;
    double otl_r_out = 43.0, otl_chamber_pct = 50.0;
    brand_dsp::OtlLoad otl_load = brand_dsp::OTL_LOADS[0];
    // Discrete Multi-Bit R-2R Ladder DAC (Philips TDA1541A / Burr-Brown PCM63K / Holo May / MSB Premier)
    r2r::Params dac_params{};
    bool dac_arg = false;
    // Legendary Turntable / Cartridge / Phono Stage (+ optional spectrogram vinyl defects & wow/flutter)
    bool turntable_on = false;
    std::string turntable_model = "lp12_mc";
    double turntable_mix = 0.70, turntable_groove = 0.35, turntable_crosstalk = 0.75;
    int turntable_subsonic = 0;
    double turntable_defects = 0.0, turntable_wow = 0.0;
    ShellacParams shellac;
    std::optional<uint64_t> turntable_seed;
    // Crosstalk cancellation, stereo field, loudspeaker phase and headphone target (mid/side FIR at the input rate)
    field::Params field{};
    // 2x2 Matrix BRIR & ITU-R BS.1770-4 Auto Loudness Matching
    brir::Params brir{};
    bool brir_arg = false;
    bool brir_wav_arg = false;
    brir::SurroundParams surround{}; // the room at the input, for more than two channels; `brir` is off then
    bool brir_preview = false;
    bool tail_query = false;
    std::string brir_dir = brir::kDefaultBrirDir;
    loudness::Params loudness{};
    bool loudness_arg = false;
    // Raw PCM of the neighbouring tracks for joins without a gap, in the format of stdin or, with lead_in_as, of that one
    std::string lead_in_file, lead_out_file;
    double lead_in_gain_db = 0.0, lead_out_gain_db = 0.0;
    std::shared_ptr<const UpsamplerConfig> lead_in_as; // the previous track's own conversion, if that was another one
    bool lead_in_short = false; // the previous track was no longer than what a track leaves to the next one, so it left nothing
    bool soft_start = false; // the input begins in the middle of a sound
    int edge_frames = 0; // output frames of each neighbour that are put out as well
    std::string route_id;
    std::string stream_id;
    std::string preset_id;
    std::string client_mac;
    size_t block_size = 16384;
    double headroom_db = -4.5;         // safe base headroom (auto-scaled for active boosts)
    int out_bits = 24;
    std::string peq_file;
    std::string conv_wav;
    std::string cache_dir = "/var/cache/hyper-sinc";
    std::string telemetry_file = "/mnt/hifi-dsp/telemetry.json";
    int threads = 0;
    bool benchmark = false;
    bool wav_header = false;
    int dsd_rate = 0;            // bits per second and channel of a DSF file; 0 = PCM
    std::string modulator_file;  // the coefficients for it; empty = the default
    std::string modulator;       // what plays, by the name of its file
    std::string modulator_error; // why it is not `modulator_file`
    bool trim_delay = true;
    bool in_f32 = false;
    bool force_proof = false;
    double in_peak = 1.0; // as loud as the input can be, in times of full scale
    enum class Pair { Only, Front, Other } pair = Pair::Only; // which loudspeakers these are, when several pairs have an engine each
};

struct Layout {
    size_t N;
    size_t M;
    size_t B;
    size_t P;
    size_t R;
};

static inline Layout compute_layout(size_t requested_taps, int ratio, size_t cap = 16384) {
    if (ratio <= 1) {
        return {0, 0, std::bit_floor(std::clamp<size_t>(cap, 64, 16384)), 0, 0};
    }
    const size_t L = static_cast<size_t>(ratio);
    const size_t align = 2 * L;
    // Align cleanly to 2*L so all 10 Chord tap tiers (26368..16777216) remain exact
    size_t N = std::max<size_t>(requested_taps, align * 64);
    if (N % align != 0) N = ((N + align - 1) / align) * align;
    const size_t M = N / L;
    const size_t R = M / 2;
    const size_t B = std::bit_floor(std::min(cap, R));
    const size_t P = (M - 1) / B + 1;
    return {N, M, B, P, R};
}

static inline void delay_copy(double* ring, size_t R, size_t pos,
                              const double* src, double* dst, size_t B) noexcept {
    const size_t n = std::min(B, R - pos);
    std::memcpy(dst, ring + pos, n * sizeof(double));
    std::memcpy(ring + pos, src, n * sizeof(double));
    if (B > n) {
        std::memcpy(dst + n, ring, (B - n) * sizeof(double));
        std::memcpy(ring, src + n, (B - n) * sizeof(double));
    }
}

struct CacheHeader {
    uint32_t magic;
    uint32_t version;
    uint32_t ratio;
    uint32_t in_rate;
    uint32_t window_id;   // 1=p20, 2=q20, 3=kaiser, 4=fluency, 5=apodizing, 6=gauss150, 7=nos, 8=gauss180, 9=style:<id>
    uint32_t voicing_id;
    uint32_t p0_identity;
    uint32_t design_rev;
    uint64_t taps;
    uint64_t block_size;
    uint64_t partitions;
    uint64_t delay_in_samples;
    uint64_t tail_in_samples;
    double beta;
    double cutoff_frac;
    double src_peak_l1;
    uint64_t hash_lo;
    uint64_t hash_hi;
};

static inline uint64_t mix64(uint64_t z) noexcept {
    z ^= z >> 30;
    z *= 0xbf58476d1ce4e5b9ULL;
    z ^= z >> 27;
    z *= 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

// 128-bit integrity digest over the header fields and the whole payload, plus a NaN/Inf scan. The payload is hashed in
// fixed 1 MiB chunks of four interleaved lanes, so the result does not depend on how many threads share the chunks.
static inline bool digest_samples(std::initializer_list<uint64_t> fields, const double* payload, size_t count,
                                  uint64_t& out_lo, uint64_t& out_hi) {
    constexpr size_t kChunk = 131072;
    constexpr uint64_t kInf = 0x7FF0000000000000ULL;
    const size_t chunks = (count + kChunk - 1) / kChunk;
    std::vector<std::array<uint64_t, 2>> part(chunks);
    bool finite = true;
    #pragma omp parallel for schedule(static) reduction(&&:finite)
    for (size_t c = 0; c < chunks; ++c) {
        const size_t end = std::min(count, (c + 1) * kChunk);
        std::array<uint64_t, 4> h = {0x243f6a8885a308d3ULL, 0x13198a2e03707344ULL, 0xa4093822299f31d0ULL, 0x082efa98ec4e6c89ULL};
        bool ok = true;
        // Expose the four independent rotate/multiply chains to the scheduler.
        size_t i = c * kChunk;
        const auto absorb_word = [&](size_t lane, double v) {
            const uint64_t u = std::bit_cast<uint64_t>(v);
            ok &= (u & kInf) != kInf;
            h[lane] = std::rotl(h[lane] ^ u, 29) * 0x9e3779b185ebca87ULL;
        };
        for (; i + 4 <= end; i += 4) {
            absorb_word(0, payload[i]);
            absorb_word(1, payload[i + 1]);
            absorb_word(2, payload[i + 2]);
            absorb_word(3, payload[i + 3]);
        }
        for (; i < end; ++i) absorb_word(i & 3, payload[i]);
        part[c] = {mix64(h[0]) ^ mix64(h[1] + 1ULL), mix64(h[2]) ^ mix64(h[3] + 1ULL)};
        finite = finite && ok;
    }

    uint64_t lo = 0x452821e638d01377ULL, hi = 0xbe5466cf34e90c6cULL;
    const auto absorb = [&](uint64_t a, uint64_t b) noexcept {
        lo = mix64(lo ^ a);
        hi = mix64((hi + 0x9e3779b97f4a7c15ULL) ^ std::rotl(b, 23));
    };
    for (uint64_t v : fields) absorb(v, v);
    absorb(count, count);
    for (const auto& p : part) absorb(p[0], p[1]);
    out_lo = lo;
    out_hi = hi;
    return finite;
}

// `design` is the digest of a filter style, so that an entry of another one never passes, and 0 for the engine's own filters.
static inline bool compute_cache_digest128(const CacheHeader& hdr, const std::array<uint64_t, 2>& design,
                                           const double* payload, size_t count, uint64_t& out_lo, uint64_t& out_hi) {
    const auto pack = [](uint32_t a, uint32_t b) noexcept { return (static_cast<uint64_t>(a) << 32) | b; };
    const bool finite = digest_samples({
        pack(hdr.magic, hdr.version), pack(hdr.ratio, hdr.in_rate), pack(hdr.window_id, hdr.voicing_id),
        pack(hdr.p0_identity, hdr.design_rev), hdr.taps, hdr.block_size, hdr.partitions,
        hdr.delay_in_samples, hdr.tail_in_samples, std::bit_cast<uint64_t>(hdr.beta),
        std::bit_cast<uint64_t>(hdr.cutoff_frac), std::bit_cast<uint64_t>(hdr.src_peak_l1)
    }, payload, count, out_lo, out_hi);
    out_lo ^= design[0];
    out_hi ^= design[1];
    return finite;
}
