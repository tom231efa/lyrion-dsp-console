# Third-party notices

The DSP engine embeds tables and figures derived from the works below. Each keeps its own licence; the full texts are in `LICENSES/`.

## SADIE II database, subject D1 (Neumann KU 100)

- Files: `src/hyper_sinc/hrtf_ku100.hpp`, `src/hyper_sinc/hrtf_phase.hpp`; with subjects D2 and H3 to H20 also the far-ear table described below
- Source: <https://doi.org/10.5281/zenodo.12092466>
- Licence: Apache License 2.0 (`LICENSES/Apache-2.0.txt`)
- SADIE Database Copyright 2018 The University of York. This product includes data developed at The Audio Lab,
  University of York, UK (Cal Armstrong, Lewis Thresh, Gavin Kearney) as part of the SADIE Project.
- Reference: C. Armstrong, L. Thresh, D. Murphy, G. Kearney, "A Perceptual Evaluation of Individual and
  Non-Individual HRTFs: A Case Study of the SADIE II Database", Applied Sciences 8(11), 2029, 2018,
  <https://doi.org/10.3390/app8112029>
- Changes: each ear diffuse-field normalised, log-magnitude smoothed to 64 ERB-spaced nodes, fitted with real spherical
  harmonics (order 12, interaural delay order 8) and quantised. The levels and interaural delays for loudspeakers at 15 to
  45 degrees are also kept every 2 degrees, at 96 nodes and without the fit. The far-ear excess phase correction uses eight
  sine coefficients per direction fitted to interaural phase and envelope delays. The original responses are not included.

## FABIAN head-related transfer function data base (neutral head orientation)

- Files: `src/hyper_sinc/hrtf_fabian.hpp`, `src/hyper_sinc/hrtf_phase.hpp`; also the far-ear table described below
- Source: F. Brinkmann, A. Lindau, S. Weinzierl, G. Geissler, S. van de Par, M. Müller-Trapet, R. Opdam, M. Vorländer,
  Technische Universität Berlin, <https://doi.org/10.14279/depositonce-5718.5> (the history inside the
  data file names the edition 10.14279/depositonce-5718.4)
- Licence: Creative Commons Attribution 4.0 International (`LICENSES/CC-BY-4.0.txt`)
- Reference: F. Brinkmann et al., "A High Resolution and Full-Spherical Head-Related Transfer Function Database for
  Different Head-Above-Torso Orientations", J. Audio Eng. Soc. 65(10), 2017, <https://doi.org/10.17743/jaes.2017.0033>
- Changes: same processing as above, loudspeakers at 14 to 46 degrees.

## HUTUBS head-related transfer function database

- Files: `src/hyper_sinc/field_fir.hpp`, `web/dsp_app/static/field_effects.js` (far-ear table)
- Source: F. Brinkmann, M. Dinakaran, R. Pelzer, J. J. Wohlgemuth, F. Seipel, D. Voss, P. Grosche, S. Weinzierl,
  Technische Universität Berlin, <https://doi.org/10.14279/depositonce-8487>
- Licence: Creative Commons Attribution 4.0 International (`LICENSES/CC-BY-4.0.txt`)
- Reference: F. Brinkmann et al., "A Cross-Evaluated Database of Measured and Simulated HRTFs Including 3D Head Meshes,
  Anthropometric Features, and Headphone Impulse Responses", J. Audio Eng. Soc. 67(9), 2019,
  <https://doi.org/10.17743/jaes.2019.0024>
- Changes: the far-ear table holds 17 level differences and 17 delay differences between the two ears, averaged over 114
  heads and seven loudspeaker angles (5 to 35 degrees): 93 subjects of this database (measured responses, without the
  repeated measurements), FABIAN, and the 20 subjects of SADIE II, each laboratory weighted equally, then rounded. No
  impulse responses are included.

## Responses of historical gramophones ("phonograph effect")

- Files: `src/hyper_sinc/shellac_playback.hpp`, `web/dsp_app/static/shellac.js`
- Source: Frithjof Vollmer, Boris-Alexander Bolles, "In Search of the 'Phonograph Effect'" (2024),
  <https://doi.org/10.5281/zenodo.10493795>
- Licence: Creative Commons Attribution 4.0 International (`LICENSES/CC-BY-4.0.txt`)
- Changes: the magnitudes of the close microphone recordings of seven machines with an external horn (median) and of an HMV
  model 163 were smoothed and fitted with a few minimum-phase filter sections. The lowest octaves and the split between
  sound box and horn are this project's own. No impulse responses or recordings are included.

## Impulse responses of the WDR broadcast studios

- Files: `src/hyper_sinc/room_model.hpp`
- Source: Philipp Stade, Benjamin Bernschütz, Maximilian Rühl, "A Spatial Audio Impulse Response Compilation Captured at the
  WDR Broadcast Studios" (2012), <https://doi.org/10.5281/zenodo.3930833>
- Licence: Creative Commons Attribution 4.0 International (`LICENSES/CC-BY-4.0.txt`)
- Changes: the reverberation times of the four built-in rooms were fitted per octave, the absorption of the air was taken out,
  and the results were normalised to the middle octaves. No impulse responses are included.

## Statistics of record noise

- Files: `src/hyper_sinc/shellac_groove.hpp`
- Source: Eloi Moliner, Vesa Välimäki, Gramophone Record Noise Dataset, published with "A Two-Stage U-Net for High-Fidelity
  Denoising of Historical Recordings", ICASSP 2022
- Only the rate, level and duration of clicks were measured on 90 excerpts. No recordings are included.

## Measurements of HQPlayer

- Files: `filter-styles/gauss-2ms.txt`, `gauss-5ms.txt`, `gauss-330ms.txt`, `flat-7ms.txt`, `flat-320ms.txt`; `dsd-modulators/low-noise.txt`
- Source: Sautium, HQPlayer atlas, dataset hqp-atlas v1, HQPlayer engine 6.2.3 / 6.3.3, <https://sautium.net/hqplayer/atlas/>
- Licence: Creative Commons Attribution 4.0 International (`LICENSES/CC-BY-4.0.txt`)
- Changes: the five filter styles are windowed sincs whose cutoff and length were fitted to the published figures. The modulator
  is of the same kind as those measured, of the seventh order with weights that follow the level; its coefficients come from a
  search of this project's own. Neither the measured data nor any coefficients or code of HQPlayer are included. HQPlayer is a
  product of Signalyst, which has no part in this project.

## AutoEq parametric presets (Sennheiser HD 820, HD 800 S, IE 900)

- Files: `headphones/*.txt`
- Source: <https://github.com/jaakkopasanen/AutoEq>, results based on measurements by oratory1990
  ([IE 900 parameters](https://github.com/jaakkopasanen/AutoEq/blob/master/results/oratory1990/in-ear/Sennheiser%20IE%20900/Sennheiser%20IE%20900%20ParametricEQ.txt)).
- Licence: MIT, Copyright (c) 2018-2022 Jaakko Pasanen (`LICENSES/AutoEq-MIT.txt`)
- Changes: the Harman presets use the published filter parameters. The engine calculates headroom from the combined
  response. The diffuse-field presets were fitted for this project from the same measurements and AutoEq's
  "Diffuse field GRAS KEMAR" target. The HD 820 top shelf is limited to +3 dB. Above 7 kHz the IE 900 follows the
  broad trend, with at most +2.5 dB relative to 1 kHz at input rates from 44.1 to 384 kHz.
