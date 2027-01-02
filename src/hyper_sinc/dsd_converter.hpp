#pragma once

#include "dsd_interpolator.hpp"
#include "dsd_loop.hpp"

// ============================================================
// Music at the rate of the engine becomes DSD: the interpolator and the modulator in a row
//
// Every frame of music is `ratio` bits of each channel, no more and no less, however the music is cut into blocks. The bytes are
// for the left and the right in turn, the first bit on top.
// ============================================================
class DsdConverter {
    DsdInterpolator interpolator;
    DsdLoop loop;
    size_t ratio;
    size_t late;                     // samples of each channel that are still to be dropped
    uint64_t before;                 // bytes that are still to come of the track before
    uint64_t due = 0;                // samples of the music that have not been to the loop
    uint64_t given = 0;              // bits of each channel that came out
    std::vector<double> left, right; // at the rate of the bits
    size_t held = 0;                 // so many in front of them wait for the rest of their byte

    void convert(const double* in, size_t frames, std::vector<uint8_t>& bytes) {
        const size_t made = frames * ratio;
        if (left.size() < held + made) {
            left.resize(held + made);
            right.resize(held + made);
        }
        interpolator.run(in, frames, left.data() + held, right.data() + held);
        const size_t skip = std::min(late, made); // as long as something is late, nothing is held
        late -= skip;
        const size_t ready = static_cast<size_t>(std::min<uint64_t>(held + made - skip, due)), whole = ready / 8 * 8, at = bytes.size();
        bytes.resize(at + whole / 4);
        loop.run(left.data() + skip, right.data() + skip, whole, bytes.data() + at);
        due -= whole;
        held = ready - whole;
        for (double* side : {left.data(), right.data()}) std::copy_n(side + skip + whole, held, side);
        const size_t other = static_cast<size_t>(std::min<uint64_t>(before, whole / 4));
        const auto from = bytes.begin() + static_cast<std::ptrdiff_t>(at);
        bytes.erase(from, from + static_cast<std::ptrdiff_t>(other));
        before -= other;
        given += whole - 4 * other;
    }

public:
    // The interpolator is 10 frames late. That is dropped in front of the loop, so that the first bit of the loop is the first bit
    // of the stream. One bit more, and the music comes exactly when it comes from sox-dsd. The first `frames_before` frames are the
    // end of the track before: the loop hears them, so that it can go on from there, but their bits do not come out. `most` is for
    // tests, see DsdLoop.
    DsdConverter(const DsdCoefficients& c, size_t whole_ratio, uint64_t seed, uint64_t frames_before = 0, double most = 0.5)
        : interpolator(whole_ratio), loop(c, seed, most), ratio(whole_ratio), late(DsdInterpolator::kDelay * whole_ratio + 1), before(frames_before * whole_ratio / 4) {
        if (frames_before * whole_ratio % 8 != 0) throw std::invalid_argument("the end of the track before must fill whole bytes of DSD");
    }

    // Interleaved stereo. Adds the bytes that are complete; the rest of the music comes with the next call or with finish().
    void run(const double* in, size_t frames, std::vector<uint8_t>& bytes) {
        due += uint64_t{frames} * ratio;
        convert(in, frames, bytes);
    }

    // The music is over. Silence brings out what the interpolator still holds. In a last byte that is not full, 0 follows the music.
    void finish(std::vector<uint8_t>& bytes) {
        constexpr size_t kFrames = DsdInterpolator::kDelay + 1;
        convert(std::array<double, 2 * kFrames>{}.data(), kFrames, bytes);
        if (held == 0 || before > 0) return;
        for (double* side : {left.data(), right.data()}) std::fill(side + held, side + 8, 0.0);
        std::array<uint8_t, 2> last;
        loop.run(left.data(), right.data(), 8, last.data());
        for (const uint8_t byte : last) bytes.push_back(static_cast<uint8_t>(byte & 0xFF00 >> held));
        given += held;
        due = held = 0;
    }

    // Of each channel, all that came out. After finish() this is the length that belongs into the head of the file.
    uint64_t bits() const noexcept { return given; }

    uint64_t damped() const noexcept { return loop.damped; }
    uint64_t overloads() const noexcept { return loop.overloads; }
};
