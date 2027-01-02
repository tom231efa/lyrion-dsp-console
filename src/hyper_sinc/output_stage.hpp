#pragma once

#include "output_quantizer.hpp"

// ============================================================
// The last stage: frames at the output rate become the bytes of the output
//
// PCM is made here, DSD in dsd_output.hpp. A stage has no thread of its own and does not touch a file. Every call goes on where
// the last one ended, and how the audio is cut into calls changes nothing.
// ============================================================
struct OutputStage {
    double peak = 0.0; // the audio of a neighbouring track is not `counted` in any of these
    uint64_t clips = 0, overloads = 0;
    uint64_t damped = 0; // how often a DSD modulator was calmed down before it could run away

    virtual ~OutputStage() = default;
    // They all add to `out`.
    virtual void begin(std::vector<uint8_t>&) {} // what stands in front of the audio
    virtual void process(const double* x, size_t frames, bool counted, std::vector<uint8_t>& out) = 0; // interleaved stereo
    virtual void finish(std::vector<uint8_t>&) {} // what was still on its way
    virtual std::vector<uint8_t> true_head() const { return {}; } // after that, to replace what begin() gave, if the output is a file
};

// Unknown-length streaming RIFF/WAVE marker (0xFFFFFFFF) required by Squeezelite pcm.c
// so continuous streams > 2 GiB (e.g. > 5m49s at 768kHz/32-bit) never terminate early.
// The JUNK chunk pads the header to 72 bytes, a whole number of 24- and 32-bit frames: Squeezelite 2.0 drops
// the rest of the track when a frame straddles the end of its stream buffer after the server has disconnected.
inline void add_wav_header(std::vector<uint8_t>& out, int sample_rate, int bits) {
    const auto text = [&](std::string_view s) { out.insert(out.end(), s.begin(), s.end()); };
    const auto number = [&](uint32_t v, size_t bytes) { for (size_t i = 0; i < bytes; ++i) out.push_back(static_cast<uint8_t>(v >> 8 * i)); };
    const uint32_t frame = 2 * static_cast<uint32_t>(bits / 8);
    text("RIFF");
    number(0xFFFFFFFFu, 4);
    text("WAVEfmt ");
    number(16, 4);
    number(1, 2); // PCM
    number(2, 2); // stereo
    number(static_cast<uint32_t>(sample_rate), 4);
    number(static_cast<uint32_t>(sample_rate) * frame, 4);
    number(frame, 2);
    number(static_cast<uint32_t>(bits), 2);
    text("JUNK");
    number(20, 4);
    out.insert(out.end(), 20, 0);
    text("data");
    number(0xFFFFFFFFu, 4);
}

class PcmOutput final : public OutputStage {
    OutputQuantizer quant;
    int bits, wav_rate;

public:
    // `rate` is for the WAV header; 0 = without one.
    PcmOutput(const std::string& shaper, int out_bits, bool common_dither, int rate) : bits(out_bits), wav_rate(rate) {
        quant.configure(shaper, out_bits, common_dither);
    }

    void begin(std::vector<uint8_t>& out) override {
        if (wav_rate > 0) add_wav_header(out, wav_rate, bits);
    }

    void process(const double* x, size_t frames, bool counted, std::vector<uint8_t>& out) override {
        const size_t at = out.size(), bytes = frames * OutputQuantizer::bytes_per_frame(bits);
        out.resize(at + bytes + OutputQuantizer::kPadBytes);
        quant.process(x, frames, out.data() + at, counted);
        out.resize(at + bytes);
        peak = quant.peak;
        clips = quant.clips;
        overloads = quant.overloads;
    }
};
