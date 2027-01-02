#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

namespace pcm_in {

struct InputReader {
    bool is_f32 = false;
    size_t channels = 2;
    std::vector<uint8_t> raw_buf;
    uint64_t nonfinite_recoveries = 0;
    const char* error = nullptr; // why the stream ended early; everything read before that is still played
    static constexpr double kCatastrophicPeak = 16.0;
    static constexpr uint64_t kMaxBadSamples = 131072ULL;

    void configure(size_t block_frames, bool f32, size_t channels_) {
        is_f32 = f32;
        channels = channels_;
        raw_buf.resize(block_frames * channels * 4); // a sample of s32le or f32le has 4 bytes
        nonfinite_recoveries = 0;
        error = nullptr;
    }

    // Reads up to block_frames whole frames, interleaved as they come in. A short count means the end of the stream; `error`
    // tells whether that end was regular.
    size_t read_block(std::FILE* fp, size_t block_frames, double headroom_lin, double* frames) {
        if (error) return 0;
        const size_t frame = 4 * channels, want_bytes = block_frames * frame;
        size_t have_bytes = 0;
        while (have_bytes < want_bytes) {
            const size_t n = std::fread(raw_buf.data() + have_bytes, 1, want_bytes - have_bytes, fp);
            if (n == 0) {
                if (std::ferror(fp)) error = "read error on stdin";
                break;
            }
            have_bytes += n;
        }
        if ((have_bytes % frame) != 0 && !error) error = "input ends inside a frame";
        const size_t got = have_bytes / frame;
        if (got == 0) return 0;

        if (!is_f32) {
            const double inv_i32 = 1.0 / 2147483648.0;
            for (size_t i = 0; i < got * channels; ++i) {
                int32_t v = 0;
                std::memcpy(&v, raw_buf.data() + 4 * i, 4);
                frames[i] = static_cast<double>(v) * inv_i32 * headroom_lin;
            }
        } else {
            for (size_t i = 0; i < got * channels; ++i) {
                float f = 0.0f;
                std::memcpy(&f, raw_buf.data() + 4 * i, 4);
                double d = static_cast<double>(f);
                if (!std::isfinite(d) || std::abs(d) > kCatastrophicPeak) {
                    d = 0.0;
                    ++nonfinite_recoveries;
                }
                frames[i] = d * headroom_lin;
            }
            if (nonfinite_recoveries > kMaxBadSamples) {
                error = "too many invalid float samples";
                return 0;
            }
        }
        return got;
    }
};

// Audio waiting to be converted: this track as far as it has been read ahead, or an edge of a neighbour. A file
// that is missing, broken or empty has none.
struct WaitingAudio {
    static constexpr size_t kMaxSeconds = 16;
    size_t channels = 2;
    std::vector<double> frames; // interleaved
    size_t pos = 0; // samples already handed out

    explicit WaitingAudio(size_t channels_ = 2) : channels(channels_) {}

    size_t frame_count() const noexcept { return frames.size() / channels; }
    size_t left() const noexcept { return (frames.size() - pos) / channels; }

    void add(const double* more, size_t n) {
        if (2 * pos >= frames.size()) { // no more is moved than has been handed out
            frames.erase(frames.begin(), frames.begin() + static_cast<std::ptrdiff_t>(pos));
            pos = 0;
        }
        frames.insert(frames.end(), more, more + n * channels);
    }

    void load(const std::string& path, bool f32, int rate, double gain_lin, size_t history = 0) {
        frames.clear();
        pos = 0;
        if (path.empty()) return;
        std::FILE* fp = std::fopen(path.c_str(), "rb");
        if (!fp) {
            std::cerr << "hyper-sinc: neighbouring track not readable\n";
            return;
        }
        constexpr size_t kBlock = 16384;
        // Allow up to three seconds of room history ahead of a long custom headphone decay.
        const size_t limit = channels * std::max(kMaxSeconds * static_cast<size_t>(rate), history + 3 * static_cast<size_t>(rate));
        InputReader reader;
        reader.configure(kBlock, f32, channels);
        std::vector<double> block(kBlock * channels);
        for (size_t got = kBlock; got == kBlock && frames.size() < limit;) {
            got = reader.read_block(fp, kBlock, gain_lin, block.data());
            add(block.data(), got);
        }
        std::fclose(fp);
        if (reader.error) frames.clear(); // where it broke off is not where the track ends or starts
    }

    void keep_last(size_t most) {
        if (frame_count() > most) frames.erase(frames.begin(), frames.end() - static_cast<std::ptrdiff_t>(channels * most));
    }

    // Puts silence in front until there are at least `least` frames.
    void pad_front(size_t least) {
        if (frame_count() < least) frames.insert(frames.begin(), channels * (least - frame_count()), 0.0);
    }

    // Copies up to `want` frames and returns how many there were.
    size_t take(size_t want, double* out) noexcept {
        const size_t n = std::min(want, left());
        std::copy_n(frames.data() + pos, n * channels, out);
        pos += n * channels;
        return n;
    }

    // The largest sample of frame `i` of those that are waiting, in any channel.
    double peak(size_t i) const noexcept {
        double most = 0.0;
        for (size_t c = 0; c < channels; ++c) most = std::max(most, std::abs(frames[pos + i * channels + c]));
        return most;
    }
};

// Gives the previous and the next track their own level. Filters ring across a join, so the level has to change at the
// input. But some stages sound different when they are driven harder, or even limit. What is loud should therefore not
// enter them louder than when it is played alone: right in front of them the louder side of a join gets its natural level
// back and the quieter side is lowered by as much, fading out within `fade` frames; behind them all of that is undone.
struct EdgeLevel {
    bool split = false;    // there are such stages
    double hold = 0.0;     // input frames for which the previous track rings on in front of them, if it is louder; less than
                           // 0 if it is quiet before its end
    double delay_to = 0.0; // input frames by which a track reaches them later than expected
    double fade = 1.0;     // on the quieter side it lies in what the next conversion plays, whichever track that is for
    double first = 0.0, last = 1e300; // input frame where this track starts, and where the next one does
    double before = 0.0, after = 0.0; // levels in nepers, relative to this track

    static double nepers(double db) noexcept { return db * std::log(10.0) / 20.0; }
    // How far ahead the end of this track has to be known.
    size_t look_ahead() const noexcept { return split ? static_cast<size_t>(3.0 * fade) + 1 : 0; }

    void at_input(double* frames, size_t channels, size_t n, int64_t pos) const noexcept {
        if (before == 0.0 && after == 0.0) return;
        for (size_t i = 0; i < n; ++i) {
            const double at = static_cast<double>(pos + static_cast<int64_t>(i));
            const double level = at < first ? before : (at < last ? 0.0 : after);
            if (level == 0.0) continue;
            for (size_t c = 0; c < channels; ++c) frames[i * channels + c] *= std::exp(level);
        }
    }

    // `delay` counts, like `pos`, in frames at `ratio` times the input rate.
    void in_front(double* frames, size_t n, uint64_t pos, uint64_t delay, int ratio) const noexcept { shift(frames, n, pos, delay, ratio, -1.0); }
    void behind(double* frames, size_t n, uint64_t pos, uint64_t delay, int ratio) const noexcept { shift(frames, n, pos, delay, ratio, 1.0); }

private:
    void shift(double* frames, size_t n, uint64_t pos, uint64_t delay, int ratio, double sign) const noexcept {
        const auto input = [&](uint64_t at) { return (static_cast<double>(at) - static_cast<double>(delay)) / ratio; };
        if (!split || (before == 0.0 && after == 0.0) || (input(pos) >= first + std::max(hold, delay_to) + fade && input(pos + n) < last - fade)) return;
        for (size_t i = 0; i < n; ++i) {
            const double g = std::exp(sign * raised(input(pos + i)));
            frames[2 * i] *= g;
            frames[2 * i + 1] *= g;
        }
    }

    double raised(double at) const noexcept {
        const auto risen = [&](double from) {
            const double u = std::clamp((at - from) / fade, 0.0, 1.0);
            return u * u * (3.0 - 2.0 * u);
        };
        // The next conversion starts with this track at its natural level, and the stages need a moment to settle there.
        const double latest = std::max(first, last - 3.0 * fade);
        return before * (1.0 - risen(before > 0.0 ? std::min(first + hold, latest) : std::min(first + delay_to, latest) - fade)) +
               after * risen(after > 0.0 ? last + delay_to - fade : last + delay_to);
    }
};

} // namespace pcm_in
