#pragma once

// dsd-modulators/low-noise.txt, written by modulator_default.py

#include <string_view>

inline constexpr std::string_view kDefaultModulatorId = "low-noise";
inline constexpr std::string_view kDefaultModulator = R"(
dsd 1
name Low noise
name.zh 低噪声
order 10
rate 64
sum 1 0.368905 0.0857291 0.00909436 0.000476071 2.48553e-06 -6.8927e-07
zeros 8975 16358 20748
adapt -0.0859159 -0.00205191
drive 0.616067
dither 0.00655857
rate 128
sum 1 0.375804 0.0667855 0.00910676 0.000546921 2.51617e-05 1.87021e-08
zeros 7754 15764 20607
adapt -0.144695 0.00237404
drive 0.91309
dither 0.0110335
rate 256
sum 1 0.327739 0.0623251 0.00639903 0.000268499 4.09564e-06 4.03511e-09
zeros 9607 19768 36284
adapt -0.181826 0.0323156
drive 1.13874
dither 0.00442242
rate 512
sum 1 0.38893 0.0740259 0.00718691 0.000307694 7.64067e-06 2.97102e-10
zeros 10537 21980 49367
adapt -0.152655 -0.0285124
drive 0.607491
dither 0.0102961
)";
