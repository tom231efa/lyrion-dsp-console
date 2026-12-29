// hyper-sinc: the DSP engine. Its parts are in src/hyper_sinc/*.hpp. Built by packaging/build.sh, or with
//   g++ -std=c++20 -O3 -march=native -fopenmp src/hyper_sinc.cpp -lfftw3 -lfftw3_omp -lsndfile -lpthread -o hyper-sinc
// SPDX-License-Identifier: AGPL-3.0-only

#include "hyper_sinc/cli_parse.hpp"
#include "hyper_sinc/pipeline_run.hpp"

int main(int argc, char** argv) try {
    UpsamplerConfig cfg;
    bool help_requested = false;
    const int cli_rc = parse_and_validate_cli(argc, argv, cfg, help_requested);
    if (help_requested || cli_rc != 0) return cli_rc;
    if (cfg.brir_preview) {
        return brir::emit_preview_json(cfg.brir, cfg.in_rate, cfg.cache_dir, cfg.brir_dir);
    }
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
