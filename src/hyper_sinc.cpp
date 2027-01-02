// hyper-sinc: the DSP engine. Its parts are in src/hyper_sinc/*.hpp. Built by packaging/build.sh, or with
//   g++ -std=c++20 -O3 -march=native -ffp-contract=on -fopenmp src/hyper_sinc.cpp -lfftw3 -lfftw3_omp -lsndfile -lpthread -o hyper-sinc
// "on" fuses a multiplication and an addition only within one expression. By default GCC also does so across functions that it
// happens to inline, and then a change in one place can move the last bit of the sound in another. Before GCC 14 "on" fuses
// nothing, which costs some speed.
// SPDX-License-Identifier: AGPL-3.0-only

#include "hyper_sinc/cli_parse.hpp"
#include "hyper_sinc/pipeline_run.hpp"

int main(int argc, char** argv) try {
    if (argc == 3 && std::string_view(argv[1]) == "--check-room") { // the pipeline and the page ask before they count on the file
        SF_INFO info{};
        std::vector<double> samples;
        const std::string why = StereoInputConvolver::read_room(argv[2], info, samples);
        if (!why.empty()) std::cerr << why << "\n";
        return why.empty() ? 0 : 1;
    }
    if (argc == 3 && std::string_view(argv[1]) == "--check-modulator") try { // the same for a modulator, at every rate that it names
        const ModulatorFile file = ModulatorFile::load(argv[2]);
        for (const auto& [rate, coefficients] : file.rates) file.tried(rate);
        return 0;
    } catch (const std::invalid_argument& e) {
        std::cerr << e.what() << "\n";
        return 1;
    }
    UpsamplerConfig cfg;
    bool help_requested = false;
    const int cli_rc = parse_and_validate_cli(argc, argv, cfg, help_requested);
    if (help_requested || cli_rc != 0) return cli_rc;
    if (cfg.brir_preview) {
        return brir::emit_preview_json(cfg.brir, cfg.in_rate, cfg.cache_dir, cfg.brir_dir);
    }
    if (cfg.style_response) return emit_style_response(cfg);
    if (cfg.tail_query) {
        std::cout << tail_output_frames(cfg) << "\n";
        return 0;
    }

    DspPipeline pipe;
    const int init_rc = pipe.init(cfg);
    if (init_rc != 0) return init_rc;

    return pipe.cfg.benchmark ? run_benchmark(pipe) : run_streaming(pipe);
} catch (const std::exception& e) {
    std::cerr << "hyper-sinc error: " << e.what() << "\n";
    return 2;
}
