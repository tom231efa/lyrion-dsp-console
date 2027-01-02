"""modulator_default.py   writes modulator_default.hpp out of the file below; tests/test_engine_dsd.py checks the one in Git

That modulator plays when none is asked for, and when the file that was asked for cannot be used, so the engine carries it along.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT = HERE.parents[1] / "dsd-modulators/low-noise.txt"


def written():
    return f"""#pragma once

// dsd-modulators/{DEFAULT.name}, written by modulator_default.py

#include <string_view>

inline constexpr std::string_view kDefaultModulatorId = "{DEFAULT.stem}";
inline constexpr std::string_view kDefaultModulator = R"(
{DEFAULT.read_text(encoding="utf-8")})";
"""


if __name__ == "__main__":
    (HERE / "modulator_default.hpp").write_text(written(), encoding="utf-8")
