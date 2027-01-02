#pragma once

#include "brir_convolver.hpp"
#include <functional>

// ============================================================
// The entrance for music with more than two channels: each of them is a loudspeaker in a room, and what comes out is the sound
// at both ears. Everything behind it works on two channels, as it does for stereo.
//
// The front pair is that of the stereo room, with the same responses and the same level. In a built-in room the others stand
// where ITU-R BS.775-4 and BS.2051-3 put them, as far away and as loud. One gain for each pair, and one for a single
// loudspeaker, makes it as loud in the room as its channel is without the room, which leaves the differences between the ears
// as they are. In a room of the listener's own, all of them have the gain of the front pair: they stay as loud and as far
// away as they were measured. The low-frequency effects come from both loudspeakers in front, at half the level each (-6 dB,
// as in figure 5 of BS.775-4), which add up to the level of the channel at such low frequencies.
// ============================================================
namespace brir {

enum Channel { FL, FR, FC, LFE, BL, BR, SL, SR, BC, kChannels };
constexpr std::array<std::string_view, kChannels> kChannelNames = {"FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR", "BC"};

struct SurroundParams : Params {
    std::vector<Channel> layout; // the channels in the order of the input; none for stereo

    size_t channels() const noexcept { return active() ? layout.size() : 2; }
    bool has(Channel c) const noexcept { return std::find(layout.begin(), layout.end(), c) != layout.end(); }

    // From names with commas between them.
    static std::vector<Channel> parse_layout(const std::string& text) {
        const auto wrong = [&](const std::string& why) { return std::invalid_argument("Invalid --in-layout " + text + " (" + why + ")"); };
        SurroundParams p;
        std::stringstream in(text + ",");
        for (std::string name; std::getline(in, name, ',');) {
            const auto at = std::find(kChannelNames.begin(), kChannelNames.end(), name);
            if (at == kChannelNames.end()) throw wrong("unknown channel \"" + name + "\", expected FL, FR, FC, LFE, BL, BR, SL, SR or BC");
            const auto channel = static_cast<Channel>(at - kChannelNames.begin());
            if (p.has(channel)) throw wrong(name + " is there twice");
            p.layout.push_back(channel);
        }
        if (!p.has(FL) || !p.has(FR)) throw wrong("FL and FR are missing");
        if (p.has(BL) != p.has(BR) || p.has(SL) != p.has(SR)) throw wrong("one channel of a pair is missing");
        return p.layout;
    }
};

struct Surround : Stage {
    // Loudspeakers at +-`angle` degrees, or a single one at 0 or 180, and how much of them a mix to two channels has on either side.
    struct Place {
        double angle;
        std::vector<Channel> who;
        double dry;
    };

    size_t tail = 0; // how long the room goes on after the input, in frames
    std::optional<size_t> low; // the channel of the input with the low-frequency effects

    static constexpr double kLow = 0.5; // of the low-frequency effects in either loudspeaker in front

    // The front pair comes first. An only pair beside or behind the listener is that of 5.1; without a centre it makes the
    // four corners of quadraphony.
    static std::vector<Place> places(const SurroundParams& p) {
        constexpr double q = std::numbers::sqrt2 / 2.0;
        std::vector<Place> out = {{p.angle, {FL, FR}, 1.0}};
        if (p.has(FC)) out.push_back({0.0, {FC}, q});
        if (p.has(SL) && p.has(BL)) {
            out.push_back({90.0, {SL, SR}, q});
            out.push_back({135.0, {BL, BR}, q});
        } else if (p.has(SL) || p.has(BL)) {
            const double angle = p.has(FC) ? 110.0 : 135.0;
            out.push_back(p.has(SL) ? Place{angle, {SL, SR}, q} : Place{angle, {BL, BR}, q});
        }
        if (p.has(BC)) out.push_back({180.0, {BC}, 0.5});
        return out;
    }

    // Where the responses are made. `stereo_rate` is that of the room of a stereo track with the same settings, behind the first
    // upsampler. With the same origin the front pair sounds the same to the last detail. More than 192 kHz would take long and
    // sound the same, so they are only used if the input has them.
    static int making_rate(int rate, int stereo_rate) {
        while (stereo_rate > 192000 && stereo_rate > rate) stereo_rate /= 2;
        return stereo_rate;
    }

    // Brings what was made at a multiple of `rate` down to it. The direct sound then arrives at a whole frame, which leaves room
    // for what the low-pass rings ahead of it, and `tail` frames follow.
    static void bring_down(detail::RoomParts& made, int made_rate, int rate, size_t tail) {
        const size_t ratio = static_cast<size_t>(made_rate / rate), ahead = (ratio - made.delay % ratio) % ratio;
        size_t pad = 0;
        for (IR* part : {&made.direct, &made.tail}) {
            size_t used = (*part)[0].size(); // the direct sound is over long before the end
            while (used > 0 && std::all_of(part->begin(), part->end(), [&](const Vec& v) { return v[used - 1] == 0.0; })) --used;
            for (Vec& v : *part) {
                v.resize(used);
                v.insert(v.begin(), ahead, 0.0);
            }
            *part = resample_kaiser_ir(*part, made_rate, rate, pad);
            for (Vec& v : *part) v.resize(pad + (made.delay + ahead) / ratio + 1 + tail);
        }
        made.delay = pad + (made.delay + ahead) / ratio;
    }

    // The loudspeaker of a file that is nearest to a place, the left one of two. It has one pair beside the listener and one
    // further back. Between the latter two is the one behind.
    static Channel nearest(const Place& at) { return at.who[0] == FL || at.who[0] == FC ? at.who[0] : at.angle < 120.0 ? SL : BL; }

    // What a file of the listener's own has for these places.
    static WavFile measured(const SurroundParams& p, const std::vector<Place>& where, int made_rate, const std::string& brir_dir) {
        WavFile file = read_wav(brir_dir, p.wav_file, made_rate, [&](int channels) {
            if (channels < 7) throw std::runtime_error("BRIR WAV has only the two loudspeakers in front (--in-layout needs one with 7 or 14 channels)");
            std::vector<WavPair> pairs;
            for (const Place& at : where) {
                const Channel left = nearest(at);
                const int centre = channels == 14 ? 13 : 6; // at the right ear
                pairs.push_back(left == FC ? WavPair{6, centre, 6, centre} : hesuvi_pair(left == FL ? 0 : left == SL ? 2 : 4, channels));
            }
            return pairs;
        });
        std::string missing;
        for (size_t i = 0; i < where.size(); ++i) {
            const Channel left = nearest(where[i]);
            for (const size_t side : {0, 1}) {
                const std::string name(kChannelNames[static_cast<size_t>(left) + (left == FC ? 0 : side)]);
                if (file.peak[i][3 * side] <= 1e-10 && missing.find(name) == std::string::npos) { // at the ear on its own side
                    missing += (missing.empty() ? "" : ", ") + name;
                }
            }
        }
        if (!missing.empty()) throw std::runtime_error("BRIR WAV is silent for a loudspeaker that --in-layout needs: " + missing);
        return file;
    }

    // How long a room made at `made_rate` goes on after the direct sound, in frames at `rate`.
    static size_t tail_of(const detail::RoomParts& made, int made_rate, int rate) {
        const size_t ratio = static_cast<size_t>(made_rate / rate);
        return (made.direct[0].size() - 1 - made.delay + ratio - 1) / ratio;
    }
    static size_t tail_length(const SurroundParams& p, int rate, int stereo_rate, const std::string& brir_dir) {
        if (p.room != "custom") return brir::tail_length(p, rate);
        const int made_rate = making_rate(rate, stereo_rate);
        const WavFile file = measured(p, places(p), made_rate, brir_dir);
        return tail_of(split_wav(file.pairs[0], file.first[0], file.rate, made_rate), made_rate, rate);
    }

    // Returns what each ear hears of every loudspeaker, for loudest().
    std::vector<Vec> configure(const SurroundParams& p, int rate, int stereo_rate, size_t block, int threads, const std::string& cache_dir, const std::string& brir_dir) {
        enabled = false;
        if (!p.active()) return {};
        params = p;
        fs = rate;
        const bool own = p.room == "custom";
        const auto where = places(p);
        const int made_rate = making_rate(rate, stereo_rate), room = parse_room_id(p.room), head = hrtf::parse_head_id(p.head);
        bool centred = false;
        WavFile file;
        uint64_t name = 0;                      // of a file, made of its samples
        size_t origin = 0;                      // when the sound of the front pair arrives in the file
        std::optional<detail::RoomSynth> synth; // takes a while, and is not needed for what is in the cache
        std::function<detail::RoomParts(size_t)> make;
        if (own) {
            file = measured(p, where, made_rate, brir_dir);
            name = stirred(kBrirCacheMagic, static_cast<uint64_t>(file.rate));
            for (const IR& pair : file.pairs) {
                for (const Vec& v : pair) {
                    for (const double x : v) name = stirred(name, std::bit_cast<uint64_t>(x));
                }
            }
            make = [&](size_t i) {
                const auto of_pair = [&](size_t j) { return split_wav(file.pairs[j], file.first[j], file.rate, made_rate); };
                auto parts = of_pair(i);
                if (!origin) origin = i == 0 ? parts.delay : of_pair(0).delay;
                parts.delay = origin; // another pair stays as much earlier or later as it was measured
                if (where[i].who[0] == BC) both_sides(parts);
                return parts;
            };
        } else {
            // The seat in the concert hall is off the centre, and a loudspeaker at 90 degrees would stand behind the wall.
            const auto& m = kRooms[static_cast<size_t>(room)];
            const double aside = m.x * std::min(m.listener_x, 1.0 - m.listener_x);
            centred = std::any_of(where.begin(), where.end(), [&](const Place& at) { return m.dist * std::sin(at.angle * kPi / 180.0) > aside; });
            make = [&](size_t i) {
                if (!synth) synth.emplace(room, head, p.angle, centred);
                return i == 0 ? synth->stereo_pair(made_rate) : synth->others(where[i].angle, made_rate);
            };
        }

        std::vector<Vec> responses;
        const auto channel = [&](Channel c) { return static_cast<size_t>(std::find(p.layout.begin(), p.layout.end(), c) - p.layout.begin()); };
        low = p.has(LFE) ? std::optional(channel(LFE)) : std::nullopt;
        mat.stride = p.layout.size();
        mat.from.clear();
        for (size_t i = 0; i < where.size(); ++i) {
            const Place& at = where[i];
            const bool front = i == 0;
            const std::string more = std::string(centred ? "_m" : "") + (front ? "" : "_s" + std::to_string(std::lround(at.angle))) +
                                     (made_rate == rate ? "" : "_from" + std::to_string(made_rate));
            IR direct, reflected, wet;
            bool ic_ok = false;
            double ic = 0.0;
            const std::string path = own ? room_cache_path(cache_dir, name, more, rate) : room_cache_path(cache_dir, room, head, p.angle, rate, more);
            load_room(cache_dir, path, direct, reflected, delay, ic_ok, ic, [&] {
                auto parts = make(i);
                ic_ok = front && estimate_tail_ic_1khz(parts.tail, made_rate, parts.diffuse_from, ic);
                if (made_rate != rate) bring_down(parts, made_rate, rate, own ? tail_of(parts, made_rate, rate) : brir::tail_length(p, rate));
                direct = std::move(parts.direct);
                reflected = std::move(parts.tail);
                delay = parts.delay;
            });
            const double gain_db = make_wet(direct, reflected, rate, made_rate, cache_dir, wet, own && !front ? std::optional(norm_db) : std::nullopt);
            for (size_t c = 0; c < 2 * at.who.size(); ++c) {
                if (at.who.size() == 1 || c == 0 || c == 3) wet[c][delay] += (1.0 - p.mix) * at.dry;
            }
            if (front) {
                norm_db = gain_db;
                ic_valid = ic_ok && p.ambience > 0.0;
                ic_1khz = ic_valid ? ic : 0.0;
                active_ir = wet;
            }
            for (size_t side = 0; side < at.who.size(); ++side) {
                mat.from.push_back(channel(at.who[side]));
                for (size_t ear = 0; ear < 2; ++ear) responses.push_back(std::move(wet[2 * side + ear]));
            }
        }
        ir_len = responses[0].size();
        tail = ir_len - 1 - delay;
        src_channels = own ? file.channels : static_cast<int>(responses.size());
        mat.init(responses, partition(block), threads);
        enabled = true;
        return responses;
    }

    // How loud a steady tone can get at one ear if all channels have it at full scale, and so that it arrives from every loudspeaker
    // at the same time. That is more than the sum of the channels: at some frequencies the room adds a lot.
    double loudest(const std::vector<Vec>& responses) const {
        const size_t taps = responses[0].size(), size = std::bit_ceil(4 * taps), bins = size / 2 + 1;
        const size_t all = responses.size() + (low ? 2 : 0); // the low-frequency effects come from both loudspeakers in front
        std::array<Vec, 2> ears{Vec(bins, 0.0), Vec(bins, 0.0)};
        CVec h(bins);
        fftw_plan_with_nthreads(1);
        const fftw_plan plan = fftw_plan_dft_r2c_1d(static_cast<int>(size), reinterpret_cast<double*>(h.data()), raw_cplx(h.data()), FFTW_ESTIMATE | FFTW_UNALIGNED);
        if (!plan) throw std::runtime_error("BRIR spectra FFTW plan failed");
        #pragma omp parallel for ordered schedule(static, 1) num_threads(mat.nth) firstprivate(h)
        for (size_t i = 0; i < all; ++i) {
            const size_t ear = i % 2;
            double* x = reinterpret_cast<double*>(h.data());
            std::fill(h.begin(), h.end(), Cplx{});
            if (i < responses.size()) std::copy(responses[i].begin(), responses[i].end(), x);
            else for (size_t n = 0; n < taps; ++n) x[n] = kLow * (responses[ear][n] + responses[2 + ear][n]);
            fftw_execute_dft_r2c(plan, x, raw_cplx(h.data()));
            #pragma omp ordered // the last digit of the sum must not depend on the number of threads
            for (size_t k = 0; k < bins; ++k) ears[ear][k] += std::sqrt(std::norm(h[k]));
        }
        fftw_destroy_plan(plan);
        double most = 0.0;
        for (const Vec& sums : ears) most = std::max(most, *std::max_element(sums.begin(), sums.end()));
        // Between two of these frequencies it can be a little higher, by 0.7 dB at most (Ehlich and Zeller, 1964).
        return most / std::cos(0.5 * kPi * static_cast<double>(taps) / static_cast<double>(size));
    }

    // One channel from two loudspeakers, each with half the power.
    static void both_sides(detail::RoomParts& parts) {
        for (IR* part : {&parts.direct, &parts.tail}) {
            IR& v = *part;
            for (size_t ear = 0; ear < 2; ++ear) {
                for (size_t i = 0; i < v[ear].size(); ++i) v[ear][i] = v[2 + ear][i] = (v[ear][i] + v[2 + ear][i]) * std::numbers::sqrt2 / 2.0;
            }
        }
    }

    // Turns frames of the input into what both ears hear.
    void play(double* io, size_t frames, Matrix::Past& past) {
        if (low) {
            for (double* x = io; x != io + frames * mat.stride; x += mat.stride) {
                for (const size_t side : {0, 1}) x[mat.from[side]] += kLow * x[*low];
            }
        }
        mat.process(io, frames, past);
    }

    // What the ears hear of `frames` alone, from their start until the room has died away.
    std::vector<double> alone(const std::vector<double>& frames) {
        const size_t heard = frames.size() / mat.stride + tail, whole = (heard + delay + mat.P - 1) / mat.P * mat.P;
        std::vector<double> io(whole * mat.stride);
        std::copy(frames.begin(), frames.end(), io.begin());
        auto past = mat.silent_past();
        play(io.data(), whole, past);
        return {io.begin() + static_cast<std::ptrdiff_t>(2 * delay), io.begin() + static_cast<std::ptrdiff_t>(2 * (delay + heard))};
    }
};

} // namespace brir
