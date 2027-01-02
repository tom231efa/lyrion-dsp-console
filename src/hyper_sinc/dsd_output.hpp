#pragma once

#include "config_cache.hpp"
#include "dsd_converter.hpp"
#include "dsf_writer.hpp"
#include "modulator_default.hpp"
#include "modulator_file.hpp"
#include "output_stage.hpp"
#include "turntable_defects.hpp"

// A DSD rate by its usual name: 64 for 2822400 and 3072000 Hz. 0 if it is none of those that the engine makes.
inline int dsd_multiple(int dsd_rate) noexcept {
    for (const int multiple : {64, 128, 256, 512}) if (dsd_rate == multiple * 44100 || dsd_rate == multiple * 48000) return multiple;
    return 0;
}

// What the chosen file says about one DSD rate. If it cannot be used, that is no reason to stop the music: the default plays.
inline DsdCoefficients modulator_for(UpsamplerConfig& cfg) {
    const int multiple = dsd_multiple(cfg.dsd_rate);
    if (!cfg.modulator_file.empty()) {
        try {
            const DsdCoefficients c = ModulatorFile::load(cfg.modulator_file).tried(multiple);
            cfg.modulator = fs::path(cfg.modulator_file).stem().string().substr(0, 64);
            // For the telemetry: the console takes no other letters.
            for (char& ch : cfg.modulator) if (!std::isalnum(static_cast<unsigned char>(ch)) && ch != '-' && ch != '.') ch = '_';
            return c;
        } catch (const std::exception& e) {
            std::cerr << e.what() << "\n";
            cfg.modulator_error = e.what();
        }
    }
    cfg.modulator = kDefaultModulatorId;
    return ModulatorFile(cfg.modulator, kDefaultModulator).rates.at(multiple);
}

// DSD in a DSF file. What goes into the modulator is metered and kept within full scale like PCM.
class DsdOutput final : public OutputStage {
    uint32_t dsd_rate;
    OutputQuantizer meter;
    DsdConverter converter;
    DsfWriter writer;
    std::vector<uint8_t> bytes;                       // of the converter, on their way to the writer
    bool mine = true;                                 // whether the last frames were `counted`
    uint64_t overloads_before = 0, damped_before = 0; // all that the converter had counted by then

    void pass_on(std::vector<uint8_t>& out) {
        writer.run(bytes, out);
        bytes.clear();
        if (mine) {
            overloads += converter.overloads() - overloads_before;
            damped += converter.damped() - damped_before;
        }
        overloads_before = converter.overloads();
        damped_before = converter.damped();
    }

public:
    // The first `frames_before` frames are the end of the track before, which only the modulator hears; see DsdConverter.
    DsdOutput(UpsamplerConfig& cfg, int out_rate, uint64_t frames_before)
        : dsd_rate(static_cast<uint32_t>(cfg.dsd_rate)),
          converter(modulator_for(cfg), static_cast<size_t>(cfg.dsd_rate / out_rate),
                    brand_dsp::tt_ext::acquire_entropy(true, cfg.turntable_seed).seed, frames_before) {
        meter.configure("none", cfg.out_bits);
    }

    void begin(std::vector<uint8_t>& out) override {
        const auto head = DsfWriter::head(dsd_rate, std::nullopt);
        out.insert(out.end(), head.begin(), head.end());
    }

    void process(const double* x, size_t frames, bool counted, std::vector<uint8_t>& out) override {
        mine = counted;
        meter.each_slice(x, frames, counted, [&](const double* slice, size_t n) { converter.run(slice, n, bytes); });
        peak = meter.peak;
        clips = meter.clips;
        pass_on(out);
    }

    void finish(std::vector<uint8_t>& out) override {
        converter.finish(bytes);
        pass_on(out);
        writer.finish(out);
    }

    std::vector<uint8_t> true_head() const override {
        const auto head = DsfWriter::head(dsd_rate, converter.bits());
        return {head.begin(), head.end()};
    }
};
