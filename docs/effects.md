# DSP Console Effects Reference

[简体中文](effects.zh-CN.md)

This document describes every built-in and external effect in the DSP Console, organized in the same six groups as the console interface: what each effect does, what measurements or designs it is based on, what each control sets, when to use or avoid it, and the numerical specifications and measurement conditions.

All product names belong to their respective owners and are cited only to identify the reference equipment or published measurements behind each model. Acoustic dataset credits and licenses are listed in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## Shared Conventions

- **0 dBFS reference levels**: Analog models map digital full scale (0 dBFS) to a fixed physical level so harmonic distortion behaves realistically as music gets louder:
  - **WE 300B**: 0.06–9 W into 8 Ω, as set with **Full-scale power**
  - **Pass pure class A H2**: 1 V RMS
  - **Pultec EQP-1A & Neve 1073**: +18 dBu (EBU R68)
  - **OTL tube headphone amp**: 0.5 V RMS for the HD 820, scaled to the same apparent power at 1 kHz for other headphones (inferred)
  - **Reel-to-reel tape**: 514 nWb/m at −9 dBFS (EBU R68; +13.1 dB over 320 nWb/m at default recording level)
  - **Classic vinyl turntable**: 30 cm/s peak groove velocity at 1 kHz
  - **Shellac gramophone**: 10 / 10 / 11 cm/s peak groove velocity at 1 kHz (1910 / 1926 / 1938)
  - **Discrete R-2R DAC**: converter digital full scale
- **Hardware-accurate mix**: Where a **Mix** or **Emulation depth** control is provided, **100%** matches the modeled hardware. Lower values reduce coloration.
- **Headphone vs. speaker exclusivity**: Headphone-only effects (Headphone crossfeed, OTL tube headphone amp, Headphone target curve, and active Binaural room) cannot be combined with speaker-only effects (Linkwitz sealed-box bass, Room correction, Crosstalk cancellation, Stereo soundstage, Speaker phase linearization).
- **Per-track independence**: Random components (vinyl defects, shellac noise, tape hiss, tube/R-2R noise) are seeded independently from CPU entropy for each track.
- **Headroom & limiting**: When the settings of a preset first call for digital headroom, the console sets it from 0 to −4.5 dB, unless you have set it yourself. This can happen before the file of an effect is in place; a track in which nothing needs this automatic headroom plays without it. Set back to 0 dB while nothing calls for it, it is automatic again. Polarity inversion, de-emphasis, and loudness matching need none. When true-peak limiting is active, the limiter uses a 5 ms smooth look-ahead attack, 12 ms hold, and 50 ms release.

---

## 1. Upsampling and Filters

### Clipping Repair (`declip_restore`)

- **What it does**: Reconstructs flat-topped peaks in heavily compressed or clipped recordings to restore transient headroom and dynamic range.
- **Basis**: Real-time FFmpeg `adeclip` pre-stage followed by an independent 8× true-peak protection pass.
- **Scope & limits**: Applies only to stereo PCM tracks up to 96 kHz. Not applied to DSD sources, mono/multichannel PCM, or PCM above 96 kHz.
- **Compatibility**: Cannot be enabled together with external pre-stages (SoX or custom command effects) because clipping repair requires a 32-bit float pipe into the engine.

### Long-Tap Upsampling (`wta_upsampler`)

- **What it does**: Resamples lossless audio up to 768 kHz PCM or DSD512 before output, so that a long filter on the server does the interpolation instead of the short one in the converter. With the default filter, a 44.1 kHz source stays flat up to 22.04 kHz, and images are more than 170 dB down. Tap length only matters close to half the sample rate: below 20 kHz, the shortest and the longest filter differ by −183 dB, far below audibility. If a player has a lower maximum sample rate, the pipeline automatically outputs at the highest rate the player supports.
- **Settings**:
  - **Tap length**: 10 tiers from 26k (Mojo) to 16M (2²⁴), matching reference tap counts of Chord Mojo (26,368), Mojo 2 (40,960), Hugo 2 (49,152), TT 2 (98,304), DAVE (164,000), M Scaler (1,015,808), 1M (2²⁰), Quartet (4,194,304), 8M (2²³), and 16M (2²⁴). Higher tap counts increase filter latency. Tap length is ignored when **Discrete R-2R DAC** is active or when a fixed-length filter style is chosen.
  - **Output sample rate**: `PCM 176.4 / 192 kHz · 24-bit`, `PCM 352.8 / 384 kHz · 24-bit`, `PCM 705.6 / 768 kHz · WAV`, `DSD256`, or `DSD512`. Clock family (44.1 kHz vs. 48 kHz) is preserved automatically.
  - **Filter style**:
    - **Chord WTA (auto)**: Linear-phase windowed-sinc upsampling. Automatically selects **Q20** for 16× upsampling up to 1M taps (tighter transition) and **P20** otherwise.
    - **Chord P20 / Q20 / Kaiser**: Explicit linear-phase window choices with full tap-length control. (P20 and Q20 show up to +1.66 dB / +1.09 dB passband ripple within the final 1–52 Hz just below Nyquist; for 44.1 kHz sources, frequencies below 21,998 Hz are unaffected.)
    - **Esoteric Fluency** (fixed length): Based on the Katagishi/Toraichi (2009) m = 3 spline with a 1/16-frame phase correction table (12 points per phase; 6-sample input delay and tail), calibrated to Esoteric DV-50 measurements (figs. 2 and 4). Produces smooth highs with brief overshoot; bypassed at 1×. For 44.1 kHz sources after upsampling, attenuation is roughly −1.0 dB at 15 kHz, −1.7 dB at 18 kHz, and −2.2 dB at 20 kHz.
    - **Meridian Apodizing** (fixed length): Minimum-phase apodizing filter (Craven, JAES 2004; calibrated to Meridian 808i.2 figs. 2, 3, and 11), length 448 × ratio + 1. Eliminates pre-ringing completely (moving ringing after the transient) and remains active even at 1×. Attenuation is roughly −0.2 dB at 20 kHz for 44.1/48 kHz sources and −1.0 dB at 38 kHz for 88.2/96 kHz sources.
    - **Gaussian 150 dB / 180 dB** (fixed length): Linear-phase Gaussian-sinc filters with 150 dB (`gauss150`) or 189 dB (`gauss180`) stopband rejection. For 44.1 kHz sources, both are flat within 0.1 dB up to 19.6 kHz; attenuation at 20 kHz is roughly −1.9 dB and −1.6 dB.
    - **NOS (no filter)** (fixed length): Zero-order hold upsampling that preserves original sample-and-hold texture with natural high-frequency sinc roll-off and an analog character.
    - **Gaussian and flat-top** (fixed length): Linear-phase windowed-sinc filters, with cutoffs and lengths fitted to Sautium's published HQPlayer measurements (HQPlayer atlas, CC BY 4.0); these are not the original coefficients. The response scales with the sample rate. Sources of 64 kHz and above get a gentler edge and shorter ringing: at 88.2 kHz, **Gaussian 2 ms** is flat to 26.8 kHz and the others to 35 kHz. At 44.1 kHz:
      - **Gaussian 5 ms**: −0.09 dB at 20 kHz, more than 100 dB down from 21.45 kHz.
      - **Flat-top 7 ms**: −0.02 dB at 20 kHz, more than 100 dB down from 21.22 kHz.
      - **Flat-top 320 ms**: Flat to 21.02 kHz, more than 100 dB down from 21.04 kHz.
      - **Gaussian 2 ms**: The shortest ringing of the five; flat to 18.1 kHz, −3 dB at 19.1 kHz, −16.8 dB at 20 kHz.
      - **Gaussian 330 ms**: Flat to 20.5 kHz, more than 100 dB down from 20.52 kHz.
    - **Sony SCD-1** (fixed length): The five digital filter positions of the 1999 SACD player for CD, worked out from the structure of its filter chip that Sony published and from Stereophile's measurements of the SCD-1 and the SCD-C333ES, which has the same chip. The coefficients of the factory are not public. Apart from the slope common to all positions, the curves agree with the clearer of the two measurements within 0.013 dB rms; the ultrasonic part of **Plain** is the least certain. At 44.1 kHz:
      - **Standard**: Steep and flat to 20 kHz, images below −125 dB.
      - **Clear** (position 1): Falls slowly from about 8 kHz, −2.7 dB at 20 kHz.
      - **Plain** (2): Shortest ringing, −1.4 dB at 18 kHz, −2.1 dB at 20 kHz; lets strong ultrasonic images through.
      - **Fine** (3): Flat to 17 kHz, −2.7 dB at 20 kHz, more than 83 dB down from 26 kHz.
      - **Silky** (4): Flat to 18 kHz with a ripple of ±0.04 dB, −0.9 dB at 20 kHz.
      - The player used them for CD only. For other source rates they scale with the rate: at 48 kHz the fall of **Clear** at 20 kHz is 1.9 dB, at 88.2 kHz less than 0.1 dB.
    - **Experimental** (fixed length): Filters of our own. Their curves are set in Hz and work at every source rate, also without upsampling.
      - **Lucid**: Flat to 20 kHz with the shortest ringing that allows it, nothing above half the source rate or 44.1 kHz. Quietens the ultrasonic noise of DSD tracks when **DSD+** is off.
      - **Gentle**: Softer treble: −0.6 dB at 5 kHz, −1.9 dB at 10 kHz, −3.3 dB at 15 kHz, −4.2 dB at 18 kHz, nothing above 23 kHz. The amount is the treble setting that 249 listeners chose on average (Olive and Welti, 2015).
      - **Swift**: The curve of **Lucid** with most of the ringing after the transient instead of before it.
    - **Custom**: Your own filters, see [Filter styles as files](filter-styles.md).
  - **Noise shaping**: `Auto`, `11th-order (192k)`, `15th-order (384k+)`, `Standard dither` (TPDF), or `Off`. Applies to 24-bit PCM output.
  - **DSD modulator** (shown for DSD256 / DSD512; DoP players capped at 768 kHz reach at most DSD256):
    - **CLANS-7** (7th-order, default) and **CLANS-5** (5th-order): Run in `sox-dsd`, with a thread for each step of each channel. For DSD512 they reach about 1.8 times playback speed on two cores of a Zen 2 processor, and about 3 times on four.
    - **Low noise** (7th-order): Measured noise is lower than with **CLANS-7** up to 1.6 MHz at DSD512, and up to 800 kHz at DSD256 with a few exceptions, all at −113 dBFS or less. Takes less processor time. [Figures and exceptions](dsd-modulators.md#low-noise-and-clans-7-compared).
    - **Custom**: Your own modulators, see [DSD modulators as files](dsd-modulators.md).
    - At unusual sample rates, such as 37.8 or 50 kHz, **CLANS-7** plays instead of **Low noise** or custom modulators.
- **Compatibility**: When **Discrete R-2R DAC** is active, tap length and filter style do not apply (R-2R uses either NOS or its own OS digital filter).

### WTA Filter Voicing (`chord_voicing`)

- **What it does**: Shapes high-frequency and ultrasonic roll-off to match Chord Electronics DAC filter profiles.
- **Basis**: Fitted within 0.1 dB up to 50 kHz to published full-unit measurements (including analog output stage):
  - **DAVE · flat**: Neutral reference (bypass).
  - **DAVE · HF Filter**: −0.19 dB at 10 kHz, −0.8 dB at 20 kHz, −3 dB at 40 kHz, −8 dB at 60 kHz (GoldenSound March 2022; Stereophile June 2017).
  - **Warm filter**: Gentle warmth, −0.6 dB at 20 kHz.
  - **Warm + DAVE HF**: Combined warmth and HF roll-off, −1.4 dB at 20 kHz.
  - **Hugo 2 · Green** (also TT 2 / Qutest): −0.9 dB at 20 kHz, −4.7 dB at 45 kHz (Hi-Fi News Aug 2018; Qutest Stereophile Jan 2019).
  - **Hugo 2 · Orange**: Minimum-phase IIR roll-off, −0.1 dB at 20 kHz, −1.4 dB at 45 kHz.
  - **Hugo 2 · Red**: Minimum-phase IIR roll-off, −0.9 dB at 20 kHz, −4.8 dB at 45 kHz.
  - **Mojo 1**: Original 2015 Mojo into 100 kΩ (Stereophile Jan 2016, fig. 3), flat to 15 kHz, −0.1 dB at 20 kHz, −3.2 dB at 45 kHz.
- **Compatibility**: Requires **Long-tap upsampling** enabled with a Chord-compatible linear-phase filter (`wta`, `p20`, `q20`, `kaiser`, `gauss150`, `gauss180`). Cannot be used with any other filter style or with an active **Discrete R-2R DAC**.

### DSD+ Native Demodulation (`dsd_plus`)

- **What it does**: Demodulates 1-bit DSD files from DSD64 to DSD2048 (DSF and uncompressed DFF, 44.1 kHz and 48 kHz families) directly into high-rate PCM (352.8 / 384 kHz, or 176.4 / 192 kHz when the output is at that rate) with deep ultrasonic noise rejection before further DSP.
- **Basis**: Two-stage (three-stage for DSD1024 and DSD2048) 64-bit linear-phase Kaiser FIR decimator with ≥277 dB stopband attenuation and exact SACD 0 dB → −6.000 dBFS level scaling.
- **Settings**:
  - **30 kHz standard bandwidth (recommended)**: Flat to 30 kHz, ≥277 dB stopband from 50 kHz upward. Removes more ultrasonic sigma-delta noise.
  - **50 kHz wide bandwidth**: Flat to 50 kHz, ≥277 dB stopband from 85 kHz upward. Retains more ultrasonic content.
- **Scope**: Active on DSD tracks only, and only if the player accepts 176.4 kHz or more; PCM tracks bypass this stage. Files with up to six channels (5.1) are supported; see [Multichannel](#7-multichannel).

---

## 2. Analog Coloration

### WE 300B Single-Ended Triode (`tube_300b`)

- **What it does**: Adds single-ended class A triode warmth, full midrange body, and relaxed bass.
- **Basis**: Western Electric 300A/300B data sheet (36 operating points, fig. 3 and p. 851) combined with the Air Tight ATM-300R amplifier on its 8 Ω tap into an 8 Ω load (Stereophile Feb 2019, figs. 1–14), including output transformer magnetizing core behavior, frequency response, inter-channel crosstalk, and residual 60 Hz hum and noise floor.
- **Settings**:
  - **Full-scale power**: Maps 0 dBFS from 0.06 W to 9 W rated output. Harmonic distortion rises naturally with signal level from roughly 0.15% to 3%.
  - **Mix**: 0–100%; 100% matches the real amplifier.
- **Compatibility**: Mutually exclusive with **Pass pure class A H2**.

### Pass Pure Class A H2 (`pass_h2`)

- **What it does**: Adds predominantly second-order harmonic warmth and density whose amount grows with signal level.
- **Basis**: Nelson Pass H2 Harmonic Generator DIY V1 (2019), a single common-source J112 JFET stage with a 332 Ω drain resistor calibrated at 0 dBFS = 1 V RMS, fitted to published gain, distortion-versus-level, spectrum, scope, and bias curves.
- **Settings**:
  - **2nd harmonic level**: 0–5% full-scale H2.
  - **Sound character**: **Negative phase** produces a relaxed, deeper soundstage; **Positive phase** brings vocals forward with fuller body.
- **Compatibility**: Mutually exclusive with **WE 300B single-ended triode**.

### Pultec EQP-1A Equalizer (`pultec_eqp1a`)

- **What it does**: Models a classic studio tube program equalizer famous for allowing simultaneous low-frequency boost and attenuation (tightening the upper bass while lifting sub-bass) alongside smooth high-frequency boost.
- **Basis**: Exact passive LC network and tube make-up amplifier circuit from the factory schematic, fitted to Audio Precision measurements of a Pulse Techniques EQP-1A (Sound On Sound Dec 2018, figs. 4–8) at 0 dBFS = +18 dBu (EBU R68). When processing below 176.4 kHz, the high-frequency section runs at 2× or 4× oversampling to preserve curve accuracy. No artificial noise floor is added.
- **Settings**:
  - **Low frequency**: 20, 30, 60, or 100 Hz; independent **Low boost** (0–10) and **Low attenuation** (0–10).
  - **High boost frequency**: 3, 4, 5, 8, 10, 12, or 16 kHz; **High boost** (0–10) and **High bandwidth** (0–10, narrow to broad).
  - **High attenuation freq.**: 5, 10, or 20 kHz; **High attenuation** (0–10).
  - **Apply classic bass**: Sets 20 Hz boost 3.0 / attenuation 3.0 with gentle 12 kHz lift (2.0, bandwidth 5.0).
- **Compatibility**: Mutually exclusive with **Quartet 10-band EQ** and **Mojo 2 4-band EQ**.

### Neve 1073 Transformer (`neve_1073`)

- **What it does**: Imparts British studio console weight, focused bass, and dense midrange without adding an artificial noise floor.
- **Basis**: AMS Neve 1073N line stage at 0 dB gain (Sound On Sound 2013), LO1166-pattern output transformer core loss (20 Hz–1 kHz, −36 to +16 dBu, scaled to 0.0027% at 1 kHz / +4 dBu), and BA283 class A output amplifier (H2/H3 at +24 dBu), referenced to 0 dBFS = +18 dBu (EBU R68). Frequency response spans roughly 6 Hz–85 kHz (−3 dB at 85 kHz when processing at ≥176.4 kHz). Core distortion increases naturally at lower frequencies and lower signal levels.
- **Settings**:
  - **Drive**: 0–100%; **45%** matches measured hardware distortion, and higher values intensify transformer coloration.
  - **Mix**: 0–100%; adjusts bandwidth corners and distortion depth without phase cancellation against a dry path.

### OTL Tube Headphone Amp (`otl_hd820`)

- **What it does**: Models the relaxed bass damping and second-order tube warmth of an output-transformerless (OTL) tube headphone amplifier driving the selected headphone.
- **Headphone model**: With a high output impedance, the amplifier's frequency response follows the headphone's impedance curve, so bass is boosted most where that curve peaks. The listed models use measured impedance curves, with bass peaks at:

  | Headphone | Bass peak | Source |
  |---|---|---|
  | Sennheiser HD 820 (default) | 512 Ω at 69 Hz | Headphone Test Lab |
  | Sennheiser HD 800 S | 599 Ω at 129 Hz | Headphone Test Lab |
  | Sennheiser HD 650 | 433 Ω at 91 Hz | Headphone Test Lab |
  | Sennheiser HD 600 | 478 Ω at 104 Hz | Reference Audio Analyzer |
  | Sennheiser HD 660 S | 384 Ω at 101 Hz | Reference Audio Analyzer |
  | beyerdynamic T1 (2nd gen) | 907 Ω at 91 Hz | Headphone Test Lab |
  | beyerdynamic DT 880 Pro, 250 Ω | 287 Ω at 55 Hz | Reference Audio Analyzer |
  | beyerdynamic DT 990 Pro, 250 Ω | 367 Ω at 62 Hz | Reference Audio Analyzer |
  | beyerdynamic DT 990, 600 Ω | 830 Ω at 75 Hz | Reference Audio Analyzer |
  | Audio-Technica ATH-ADX5000 | 817 Ω at 92 Hz | Headphone Test Lab |

  **Custom impedance** takes the rated impedance (16–1000 Ω), bass peak impedance (from the rated impedance to ten times that, at most 2000 Ω), and bass peak frequency (20–300 Hz), all of which can be read from a published impedance graph. The width of the peak is that of a typical dynamic headphone (Q = 0.6). Planar headphones have no peak: set the bass peak impedance to the rated impedance, and the frequency response stays flat. A measured model uses the full impedance curve and matches hardware more closely than three entered values. This selection is independent of **Headphone target curve**.
- **Harmonics**: Second-order distortion rises with signal level and depends on the headphone.
  - With the HD 820, 25 Ω and 43 Ω are calibrated to Schiit Valhalla 3 Audio Precision measurements (May 2025, low-gain and high-gain modes); 120 Ω is inferred from Crack 6080-family amps (~−45 dBc at 1 kHz, ±3 dB). 0 dBFS is inferred as 0.5 V RMS, giving roughly 0.077% H2 at 43 Ω.
  - Every headphone is assumed to be played at the same apparent power at 1 kHz, so 0 dBFS corresponds to a higher voltage into a higher impedance and a lower voltage into a lower one (inferred). As output impedance rises from 43 Ω to 75 Ω, the effect of the load itself on distortion is gradually factored in; it follows a Crack measured into 300 Ω, 600 Ω, and 100 kΩ, where a lower impedance produces noticeably higher distortion. Only total distortion was measured there; the phase of the second harmonic is inferred.
  - Third harmonics, hum/noise, crosstalk, hard clipping, and the output capacitor are not modeled.
- **Settings**: **Output impedance** from 0 to 120 Ω (quick buttons: 25, 43, and 120 Ω). Setting 0 Ω disables the effect.
- **Compatibility**: Headphone-only; cannot be combined with speaker effects. Can be used alongside **Headphone target curve**.

### Reel-to-Reel Tape (`analog_tape`)

- **What it does**: Reproduces quarter-inch two-track studio tape recording and playback, including head bass contour ("head bump"), smooth high-frequency self-erasure/saturation at high levels, subtle flutter, crosstalk, and tape hiss.
- **Basis**: Sony APR-5000 transport (factory test sheet, Sept 1989: response, crosstalk, flutter) loaded with RTM SM911 studio tape at recommended bias (2022 data sheet: H3 at 320 and 514 nWb/m, 1% and 3% points at 1 kHz, 10/16 kHz saturation, A-weighted and CCIR 468 noise). Reference level sets 514 nWb/m (European broadcast program peak) at −9 dBFS (EBU R68), placing 0 dBFS at +13.1 dB above 320 nWb/m at default settings. Noise spectrum follows McKnight (JAES Jan 1959) and the APR-5000 unweighted noise floor.
- **Settings**:
  - **Drive** (0–1.00) & **Tape saturation** (0–1.00): `Drive = 0.50` and `Saturation = 0.80` correspond to the reference recording level.
  - **Hysteresis width** (0–0.96): Models residual magnetic hysteresis from under-biasing; values above `0.17` introduce progressively more audible distortion.
  - **Mix** (0–100%): 100% reproduces the full character of the recorder.
  - **Even harmonics** (`asym`, −0.15 to +0.15): Adds static magnetic bias asymmetry.
  - **Tape speed**:
    - **15 ips** (NAB): 20 Hz −6 dB, 20 kHz −0.4 dB; tape noise floor around −74 dBFS(A) at reference level.
    - **30 ips** (AES): 40 Hz −6 dB, 20 kHz −0.3 dB; tape noise floor around −77 dBFS(A) at reference level.
    - **Off**: Removes head contour and tape noise while keeping magnetic saturation.
- **Compatibility**: Mutually exclusive with **Classic vinyl turntable**, **Shellac gramophone**, and active **Discrete R-2R DAC**.

---

## 3. Classic Sources

### Discrete R-2R DAC (`r2r_dac`)

- **What it does**: Models the ladder linearity, bit-transition glitches, analog output filter, clock jitter, crosstalk, and noise floor of four classic 16- to 24-bit R-2R converters.
- **Basis** (each model calibrated to published measurements):
  - **Philips CD960 · TDA1541A** (16-bit): SAA7220 4× digital filter (1987 data sheet) + TDA1541A (Hi-Fi News lab report; 160 ps clock jitter). Rich midrange, gentle highs.
  - **Theta Gen III · PCM63P-K** (20-bit): Burr-Brown PCM63P-K & DF1700 8× digital filter (data sheets) with Theta DS Pro Generation III output stage, power-supply hum, and noise (Stereophile Oct 1992). Fine low-level detail, clean definition.
  - **Holo Audio May KTE** (24-bit): Holo Audio May Level 3 (Stereophile Aug 2020, Audio Precision SYS2722). Clean, neutral, quiet background.
  - **MSB Premier DAC** (24-bit): MSB Premier (Hi-Fi News Aug 2019; used as reference because Select/Reference lack published lab sweeps). Wide bandwidth, fine texture.
- **Settings**:
  - **Operating mode**: **NOS** (non-oversampling, no digital filter) or **OS** (uses each DAC's built-in 4× or 8× oversampling filter up to its rate limit). In both modes, the upsampler card's tap length and filter style are bypassed.
  - **Mix** (0–100%): 100% matches the measured converter.
  - **Resistor tolerance** (0–100%): Scales ladder bit-weight mismatch (50% = measured specimen).
  - **Analog output stage** (0–100%): Scales output stage bandwidth and nonlinearity (50% = measured specimen).
- **Compatibility**: Cannot be active together with **Classic vinyl turntable**, **Reel-to-reel tape**, **Shellac gramophone**, or **WTA filter voicing**. **OS** mode cannot be combined with **NOS** in Long-tap upsampling; **NOS** mode cannot be active with **Mojo 2 4-band EQ**.

### Classic Vinyl Turntable (`turntable_vinyl`)

- **What it does**: Reproduces cartridge frequency response, tracing and generator distortion, lateral tracking error across the record radius, channel crosstalk, and optional surface noise, dust, groove echo, and speed wow/flutter.
- **Basis** (four measured deck/arm/cartridge combinations; 0 dBFS = 30 cm/s peak groove velocity at 1 kHz; assumed 20° commercial cutting angle):
  - **Linn Sondek LP12 · MC**: Ekos SE tonearm (229 mm, 18 mm overhang, 24° offset) + Linn Kandid MC (Hi-Fi News Sept 2013); quiet-groove noise −70.1 dB DIN-B / −55.0 dB unweighted. Flat bass, bright highs.
  - **Technics SL-1200G · MM**: Stock arm (230 mm, 15 mm, 22°) + Shure V15 Type V into 47 kΩ / 262 pF (B. Pisha, Audio Nov 1982); quiet-groove noise −75.9 / −65.2 dB (SL-1300G). Stable speed, flat response.
  - **Garrard 301 · SPU 124**: Ortofon RS-309D 12-inch arm (329 mm, 15 mm, 19°) + SPU 124 8/18 µm elliptical stylus at 3 g (Hi-Fi News Aug 2021); quiet-groove noise −70.9 / −57.0 dB. Gentle highs.
  - **EMT 927 · TSD 15**: EMT 997 arm (307 mm, 10 mm, 15.5° inferred from 57.5/107 mm nulls) + TSD 15 SPH (EMT data sheet; generator/separation from JSD 6, Hi-Fi News Aug 2019; quiet-groove noise borrowed from Garrard 301). Solid midrange, clear detail.
- **Settings**:
  - **Emulation depth** (0–100%): Scales coloration in dB; 100% matches hardware.
  - **Groove position** (146 mm outer → 60 mm inner; quick presets Outer / Middle / Inner): Changes inner-groove tracing distortion, high-frequency scanning loss, off-center wow, and displays real-time lateral tracking angle error.
  - **Channel crosstalk** (0–100%): Applies cartridge channel separation.
  - **Subsonic filter**: Optional 20 Hz IEC rumble filter.
  - **Record defects**: Quick presets (**Clean**, **Mint pressing**, **Classic record**, **Vintage record**) or independent **Surface defects** (vinyl hiss target in dBFS(A), dust clicks, and groove echo 1.8 s before and after) and **Wow and flutter** (weighted RMS %, including up to 0.2 mm off-center eccentricity).
- **Compatibility**: Mutually exclusive with **Reel-to-reel tape**, **Shellac gramophone**, and active **Discrete R-2R DAC**.

### Shellac Gramophone (`shellac_78`)

- **What it does**: Recreates historical 78.26 rpm mono shellac record playback through period recording chains, needles, and acoustic or early electrical reproducers. Intended for historical listening rather than hi-fi transparency.
- **Basis**: Fitted to close-microphone gramophone measurements by Vollmer & Bolles (2024, Zenodo 10493795, CC BY 4.0) alongside historical WE/RCA recording curves, BBC/JSMPE cutting limits, and gramophone noise datasets.
- **Settings**:
  - **Era and model**:
    - **1910 external-horn gramophone**: Acoustic horn recording and external-horn playback; very narrow bandwidth, prominent upper midrange, horn resonances.
    - **1926 cabinet gramophone**: Early Western Electric electrical recording and folded-horn cabinet playback (HMV 163); warm, balanced, forward vocals.
    - **1938 radiogram**: Mature RCA electrical recording with crystal pickup, open-back cabinet, and 6F6 tube stage; fuller bass, rounded tone, mild tube warmth.
  - **Needle**: **Soft**, **Medium**, or **Loud** steel needle. Soft needles produce gentler highs; loud needles yield brighter highs and stronger crackle. All three needles are loudness-normalized to roughly the same output level.
  - **Cutting level** (−6 to +6 dB): Adjusts drive into the 10 / 10 / 11 cm/s groove cutter and reproducer nonlinearities (output gain compensates automatically so higher values add distortion rather than loudness).
  - **Surface noise**, **Crackle and scratches**, **Speed variation** (0–200%): Setting all three to **100%** reproduces typical period playback.
- **Compatibility**: Mutually exclusive with **Classic vinyl turntable**, **Reel-to-reel tape**, and active **Discrete R-2R DAC**.

---

## 4. EQ and Correction

### Dynamic Equal-Loudness (`rme_loudness`)

- **What it does**: Compensates for reduced ear sensitivity at quiet listening levels, tapering smoothly to flat as volume rises.
- **Basis**: A low and a high shelf (see **Curve**) smoothed across a 17-bank convex filter interpolator to avoid zipper noise during live volume changes.
- **Settings**:
  - **Curve**:
    - **RME ADI-2** (default): Low shelf at 70 Hz and high shelf at 3.5 kHz (both Q = 0.7), each with an adjustable boost.
    - **Equal loudness (ISO 226)**: Follows the difference between the equal-loudness contours of ISO 226:2023 within 0.3 dB from 25 Hz to 10 kHz (relative to 1 kHz, for sources of 44.1 kHz and higher), for listening up to 20 dB below the reference level. The boost grows evenly with the distance and reaches 10.7 dB at 20 Hz and 2 dB at 10 kHz: a low shelf at 130 Hz (Q = 0.35, 11.5 dB) and a high shelf at 10 kHz (Q = 0.85, 4 dB). The reference level is the volume above which the card is off, 20 dB above **Full compensation volume**. Set it to your normal listening volume, with the card switched on, because the headroom it reserves lowers the level.
  - **Max. bass boost** / **Max. treble boost** (RME ADI-2 only): 0–10 dB.
  - **Full compensation volume**: −90 to −20 dB. Full boost applies at and below this volume, tapering linearly over 20 dB to 0 dB (unchanged) at `ref + 20 dB`.
  - **Volume tracking**: **Follow player volume** reads the player's live LMS volume curve automatically; **Manual** uses a fixed **Manual volume** (−120 to 0 dB) for players with fixed digital output volume.
- **Level**: Headroom for the boost is reserved for the whole track: with **Follow player volume** always for the full boost (11.5 dB with ISO 226), with **Manual** for the boost at that volume.
- **When to use**: One reference level suits all tracks only when they are equally loud, so combine it with the **Track loudness alignment** of **Auto loudness matching**. A change of volume is compensated once the audio already buffered by the player has been played.

### Linkwitz Sealed-Box Bass (`linkwitz_transform`)

- **What it does**: Extends the low-frequency response of a sealed loudspeaker or sealed subwoofer by electronically shifting its resonant frequency (`f0`) and Q factor (`Q0`) to a lower target cutoff (`fp`) and desired damping (`Qp`).
- **Basis**: Exact pre-warped bilinear biquad implementation of Siegfried Linkwitz's transform.
- **Settings**: **Original resonance f0** (10–500 Hz), **Original Q0** (0.2–5.0), **Target cutoff fp** (10–500 Hz), **Target Qp** (0.2–5.0).
- **When to use / avoid**: **Sealed enclosures only.** Do not use on ported (bass-reflex) speakers, whose response rolls off at 24 dB/oct below tuning and risks excessive driver excursion. Watch the live low-frequency and peak gain readout; boosts above +18 dB demand substantial amplifier power and speaker excursion headroom.
- **Compatibility**: Speaker-only; cannot be combined with headphone effects.

### Quartet 10-Band EQ (`quartet_eq`)

- **What it does**: Ten-band linear-phase graphic equalizer with selectable ultrasonic low-pass and subsonic high-pass filters.
- **Basis**: Chord Quartet official band centers (20, 40, 80, 160, 320, 640 Hz, 2, 4, 8, 16 kHz) quantized to 0.5 dB steps (±18 dB), built as a linear-phase FIR (65,537 taps up to 96 kHz, scaled up at 192/384/768 kHz for low-frequency resolution), plus a 48th-order linear-phase ultrasonic low-pass and an 80-bit 2nd-order subsonic high-pass.
- **Settings**:
  - **10 band sliders**: −18 to +18 dB in 0.5 dB steps.
  - **Ultrasonic filter**: `Off`, `Above 40 kHz` (active only on >80 kHz sources), or `Above 18 kHz`.
  - **Subsonic filter**: `Off`, `Below 3 Hz`, `Below 10 Hz`, or `Below 15 Hz`.
  - **Response style**: **Standard** or **No overshoot** (uses a stricter window to eliminate frequency-response overshoot; does not alter time-domain ringing).
- **Compatibility**: Mutually exclusive with **Pultec EQP-1A equalizer** and **Mojo 2 4-band EQ**.

### Mojo 2 4-Band EQ (`mojo2_uhd_dsp`)

- **What it does**: Quick four-band tone shaping at 20 Hz (sub-bass), 125 Hz (mid-bass), 3 kHz (upper mids), and 20 kHz (high treble), ±9 dB in 1 dB steps.
- **Basis & Curve styles**:
  - **Measured curve** (default): Fitted to Hi-Fi News 2022 Lab Report graph 2 of the Mojo 2 (±4 and ±9 dB, within 0.1 dB): peaking bells near 20 Hz and 20 kHz, and Butterworth shelves near 125 Hz and 3 kHz.
  - **Standard curve**: Classic 2nd-order low and high shelves.
  - **Gentle bass**: Uses a gentler 1st-order low shelf at 125 Hz.
- **Compatibility**: Mutually exclusive with **Pultec EQP-1A equalizer**, **Quartet 10-band EQ**, and active **Discrete R-2R DAC** in **NOS** mode.

### Parametric EQ (`peq`)

- **What it does**: Applies multiband parametric EQ rules loaded from `filters/peq.txt` (in the Lyrion `hifi-dsp` preferences folder) to correct headphone or room peaks and dips.
- **Format**: Supports REW and Equalizer APO text formats (`Filter N:` or unnumbered `Filter:`, `ON`/`OFF`, types `PK`, `PEQ`, `LS`, `LSC`, `HS`, `HSC`, `LP`, `HP`, `NOTCH`, `NO`, `Q` or `BW Oct`, and `Channel: L / R / all` for independent left/right equalization; when every channel goes to the player, L and R are the two in front). The decimal mark may be a point or a comma. Write frequencies without a thousands separator: `1000 Hz`, not `1,000 Hz` or `1.000 Hz`. `NO` is Equalizer APO's notch filter, with a Q of 30 unless the rule specifies one.
- **Settings (Phase mode)**:
  - **Minimum phase** (recommended default): 80-bit extended-precision transposed Direct Form II biquads. Natural transient behavior at all frequencies.
  - **Linear phase**: Converts the combined magnitude response to a symmetric FIR (65,537 taps at ≤48 kHz, doubling with rate up to 1,048,577 taps). Preserves phase linearity, but narrow high-Q low-frequency boosts or cuts can introduce 10–50 ms of audible pre-ringing (bass arriving slightly early). A narrow notch in the bass is too shallow in this mode (`NO` at 50 Hz is only about 13 dB deep); use minimum phase instead.
- **Updating the file**: Changes to `peq.txt` take effect on the next track (or immediately after toggling the card off, saving, toggling back on, and saving).

### Room Correction (`room_fir`)

- **What it does**: Convolves stereo audio with a measured mono or stereo WAV room-correction impulse response generated by REW, Acourate, or rePhase.
- **Limits**: Files with more than two channels, such as true-stereo corrections (LL, LR, RL, RR), and damaged files are not applied; music plays without correction.
- **Multichannel output**: The correction applies only to the two loudspeakers in front. The others get the same delay and the same headroom, so that all channels stay in sync and in balance.
- **Setup**: Place the WAV file in `filters/` under the `hifi-dsp` preferences folder and set `config.wav` for `room_fir` in `configs/effects.json` to its full path. A changed file takes effect as with **Parametric EQ**.
- **Compatibility**: Speaker-only; mutually exclusive with **CamillaDSP extension** and headphone effects.

### CamillaDSP Extension (`camilladsp`)

- **What it does**: Applies a CamillaDSP configuration of your own, for example one made in CamillaGUI, as room correction: gain, delay, equalization and convolution for each channel.
- **Setup**: Install CamillaDSP separately as `/usr/local/bin/camilladsp` and set `config.config_yml` for `camilladsp` in `configs/effects.json` to your YAML file. The effect reads the saved file, so what is only applied to a running CamillaDSP does not reach it. Changes take effect from the next track.
- **Sample rates**: A WAV filter is adapted to the sample rate of each track, as with **Room correction**. Raw files and filters given as coefficients (`Free`, `DiffEq`, `Values`) do not tell their rate: they have to be made for the `samplerate` under `devices`, and are then adapted in the same way. Next to a WAV filter, that also has to be the rate of the WAV file. Delays in samples are counted at the same `samplerate`. If there are files for several rates, write `$samplerate$` in place of the rate in the file name. Nothing else under `devices` is used.
- **Limits**: Stereo in and out. A configuration that mixes the two channels, or has a compressor, a noise gate or a filter that rings for more than about twelve seconds, is not applied at all; music plays without it. Limiters and dither in a configuration are skipped, because the console has its own; the rest still applies. The volume faders of CamillaDSP count as set to 0 dB, or to the `limit` of a `Volume` filter where that is lower, so its `Loudness` filter does not follow the volume; use **Dynamic equal-loudness** instead.
- **If it cannot be used**: When CamillaDSP is not installed or refuses the configuration, music plays without the effect. The reason goes to Lyrion's error output, which is the system journal or the log of the container. Tested with CamillaDSP 2.0.3 to 5.0 beta.
- **Compatibility**: Mutually exclusive with **Room correction** and **Binaural room (BRIR)**.

---

## 5. Soundstage

### Binaural Room (`brir`)

- **What it does**: Simulates listening to stereo loudspeakers in an acoustic room over headphones using 2×2 binaural room impulse response (BRIR) convolution.
- **Basis**:
  - **Built-in rooms**: Direct sound uses measured HRTFs at 2° intervals with measured far-ear high-frequency phase correction. Surface decay curves follow 110-point WDR broadcasting house measurements (Stade, Bernschuetz & Ruehl 2012, Zenodo 3930833), while the **Reference listening room** adopts WDR CR7 geometry and listening height (keeping a tonally neutral bass without room-mode resonances).
    - **Near-field mixing room**: 0.25 s reverb, close monitors (1.35 m), precise imaging, tight bass.
    - **Hi-Fi reference listening room**: 0.25 s reverb, standard stereo layout (3.1 m), dense early reflections, neutral tonal balance.
    - **Wooden jazz lounge**: 0.45 s reverb, warm ambience, natural vocals.
    - **Symphony concert hall**: 1.2 s reverb, large volume (22 × 34 × 13 m), upholstered seating, deep soundstage.
  - **Head models** (built-in rooms only): **Neumann KU 100** (SADIE II subject D1, Apache 2.0) and **FABIAN** (TU Berlin, CC BY 4.0). Head shape affects vertical and distance cues; if the image sounds too high or too close, try the other head model.
  - **Custom room import**: Accepts WAV (2, 4, 7, or 14 channels; PCM or IEEE Float; 44.1–384 kHz; ≤2.5 s; ≤128 MiB) or AES69 SOFA (`SimpleFreeFieldHRIR` or `SingleRoomSRIR`; ≤64 MiB; extracted at 15–45° single-side azimuth via an isolated `libmysofa` worker and baked with fractional delays into a 4-channel WAV).
  - **Multichannel tracks**: The built-in rooms have a virtual loudspeaker in the direction of each channel: surrounds at 110° for 5.1, and at the sides and behind the listener for 7.1. An imported room does the same if its WAV file has 7 or 14 channels in the HeSuVi order, such as the rooms of the [ASH Listening Set](https://github.com/ShanonPearce/ASH-Listening-Set). With any other imported room, tracks are played as a stereo mix.
- **Settings**: **Room mix** (default 100% for natural room balance), **Reflections and reverb** (default 100%), **Speaker azimuth** (15–45° single-side angle, built-in rooms only), **Head model**.
- **Scope & limits**: Built-in rooms require a processing sample rate of at least 44.1 kHz (tracks played below 44.1 kHz without upsampling bypass the room). Active BRIR enables smooth true-peak limiting (−0.6 dBTP target) and hands off room decay tails seamlessly into the next gapless track. Without head tracking, centered vocals are externalized less completely than panned instruments.
- **Compatibility**: Mutually exclusive with active **Headphone crossfeed** and speaker effects.

### Headphone Target Curve (`headphone_target`)

- **What it does**: Equalizes a headphone toward a neutral Harman or diffuse-field reference curve, automatically reserving headroom to avoid overload.
- **Basis**:
  - **Harman**: 10-band parametric presets from AutoEq based on oratory1990 measurements (MIT license) for Sennheiser **HD 820**, **HD 800 S**, and **IE 900**.
  - **Diffuse field**: Fitted from the same oratory1990 measurements against AutoEq's GRAS KEMAR diffuse-field target (HD 820 top shelf limited to +3 dB; IE 900 tracks the broad trend above 7 kHz within +2.5 dB of 1 kHz).
  - **Dip correction only** (HD 820 only): 7-band EQ correcting the HD 820's ~280–300 Hz glass-chamber dip while preserving the rest of the headphone's tonal balance.
- **Settings**:
  - **Headphone model**: Sennheiser HD 820, HD 800 S, or IE 900, and every headphone whose curve you add as a file; [Headphone curves as files](headphones.md) tells how.
  - **Target curve**: **Auto (recommended)** selects **Diffuse field** only when an imported custom BRIR room is active (since measured rooms already contribute room tilt) and **Harman** in all other cases (including with the neutral built-in BRIR rooms). You can also select **Harman**, **Diffuse field**, or (for HD 820) **Dip correction only** explicitly, as far as there is such a curve for the headphone. A file that names no target is used for every one.
  - **Correction level**: 0–100%.
  - **Extra bass**: 0–6 dB low shelf at 105 Hz.
- **Compatibility**: Headphone-only; works together with BRIR, crossfeed, and OTL tube headphone amp.

### Headphone Crossfeed (`crossfeed`)

- **What it does**: Feeds a filtered, delayed fraction of each channel into the opposite ear to reduce headphone listening fatigue and unnaturally hard-panned stereo separation.
- **Basis & Settings (12 levels across 3 styles)**:
  - **Chord X-PHD** (`Low` / `Mid` / `High`): Corresponds from mild to strong to the **red, green, and blue** LED settings on the Chord Hugo 2 (labeled 3, 6, and 9 dB in the Chord manual). Implemented with the BS2B equations and the parameters published by its designer, **650 Hz / 9.5 dB** (Low), **700 Hz / 6.0 dB** (Mid), and **700 Hz / 4.5 dB** (High) via bilinear transform. The dB value shown in each option is the single-channel interaural low-frequency level difference: a smaller dB figure pulls the stereo image closer to the center and adds slight bass fullness (roughly +1.0 to +1.9 dB).
  - **Meier Corda** (`gentle (0.5×)` / `standard (646 Hz)` / `strong (1.25×)`): Jan Meier Natural Crossfeed centered at 646.47 Hz with exact 0 dB mono response.
  - **BS2B** (`Default 700 Hz / 4.5 dB`, `Chu Moy 700 Hz / 6.0 dB`, `Jan Meier 650 Hz / 9.5 dB`, plus three **flat center** variants): Boris Mikhaylov's Bauer stereophonic-to-binaural filter extended to 768 kHz; flat-center variants keep centered mono tone unchanged.
- **Compatibility**: Headphone-only; cannot be active together with **Binaural room (BRIR)** or speaker effects.

### Crosstalk Cancellation (`speaker_xtc`)

- **What it does**: Cancels the acoustic cross-path from the left speaker to the right ear (and vice versa) so stereo imaging extends past the physical speaker edges with sharper focus.
- **Basis**: Mid/side 2×2 FIR inverse using a 114-head averaged far-ear response table (93 HUTUBS subjects, FABIAN, and 20 SADIE II subjects, weighted equally per laboratory). Offers **Standard** (constant-regularized Kirkeby & Nelson inverse, flatter tone) and **RACE** (Glasgal & Miller). Automatically reduces gain to prevent overload.
- **Settings**:
  - **Style**: `Standard · flatter tone` or `RACE`.
  - **Speaker span angle** (10–70°): The **total** angle between left and right speakers as seen from the listening seat (not single-side azimuth).
  - **Cancellation level** (0–100%; default 60%).
- **When to use / avoid**: Best suited to near-field desktop or narrow-angle speaker layouts with a centered listening position. Wider speaker angles make cancellation increasingly sensitive to sideways head movement; usable head movement varies by listener and placement. At 60% strength, hard-panned sounds incur some tonal coloration (~3.5 dB) and slight pre-ringing (−44.5 dB, 10 ms ahead at 125–400 Hz).
- **Compatibility**: Speaker-only; mutually exclusive with **Stereo soundstage** and headphone effects.

### Stereo Soundstage (`stereo_field`)

- **What it does**: Broadens low-frequency stereo width to match the midrange and treble, and optionally corrects phantom-center tonal coloration on loudspeakers.
- **Basis**: Blumlein/Gerzon bass shuffler below ~600 Hz plus phantom-center tonal compensation (Gunnarsson 2024). Automatically reduces overall gain to avoid clipping.
- **Settings**:
  - **Bass widening** (0–8 dB): Widens stereo separation below ~600 Hz.
  - **Center correction** (0–100%): Applies a subtle tonal adjustment within ±3 dB designed for a standard **±30°** stereo speaker triangle. Primarily affects centered vocals, with minor changes to off-center images.
- **Compatibility**: Speaker-only; mutually exclusive with **Crosstalk cancellation** and headphone effects.

### Speaker Phase Linearization (`speaker_phase`)

- **What it does**: Removes phase rotation caused by loudspeaker crossovers and enclosure roll-off so low- and mid-frequency transients arrive together without changing amplitude response.
- **Basis**: Linear mid/side inverse all-pass FIR filters matching Linkwitz-Riley crossover phase (LR2, LR4, LR8) and sealed (2nd-order) or ported (4th-order Butterworth) high-pass enclosure phase.
- **Settings**:
  - **Crossover 1 / 2**: `Off`, `LR2 · 12 dB/oct`, `LR4 · 24 dB/oct`, or `LR8 · 48 dB/oct` at 40–12,000 Hz.
  - **Enclosure**: `No correction`, `Sealed` (system resonance `Fc` 20–200 Hz and `Qtc` 0.3–2.0), or `Ported` (tuning frequency `Fb` 20–200 Hz).
- **When to use / avoid**: Use confirmed manufacturer or measured specifications—only Linkwitz-Riley crossovers are supported, and wrong frequencies or orders can degrade transient response (if unsure, leave off). Ported enclosures are modeled as a 4th-order Butterworth alignment; other alignments are corrected only approximately. Phase alignment is most audible at lower crossover or enclosure frequencies; differences around 2–3 kHz are typically difficult to hear. When combining a sealed box with **Linkwitz sealed-box bass**, enter the transformed target `fp` and `Qp` (or set Enclosure to **No correction** if outside the allowed range).
- **Compatibility**: Speaker-only; cannot be combined with headphone effects.

---

## 6. Loudness and Tools

### Auto Loudness Matching (`loudness_match`)

- **What it does**: Compensates automatically for volume shifts introduced by active DSP effects, optionally aligns tracks or albums to a target loudness, and limits peaks to prevent clipping.
- **Basis**: ITU-R BS.1770-4 / EBU R128 K-weighted integrated loudness and true-peak measurement stored in a local SQLite cache (`lufs_cache.sqlite`), separated by decode method.
- **Settings**:
  - **Compensate for volume changes from effects**: Automatically offsets gain changes caused by active DSP stages.
  - **Track loudness alignment**: `Off`, `By track` (normalizes every track independently), or `By album` (applies one gain per album to preserve relative loudness between tracks). Tracks of a CUE sheet are not aligned.
  - **Target loudness**: −23 to −14 LUFS (default −18 LUFS); shown when alignment is on.
  - **Prevent clipping**: Caps upward loudness gain so tracks do not clip; shown when alignment is on.
- **Scans**: Alignment needs the measured loudness of each track. See **Loudness scan** below.

### Loudness Scan

- **What it does**: Scans the library in the background, so that tracks and albums can be aligned. The **Loudness** tab shows the progress, the number of tracks and albums scanned, and the times of the last and the next scan. It also lists the tracks that could not be measured, with the reason.
- **Manual scans**: **Scan new tracks** scans new and changed files; **Rescan all** scans the whole library. **Stop** ends a scan; everything measured up to that point is kept.
- **Automatic scans**: Scans can run after each library update in LMS and on a schedule: every 12 hours, or every day or week at a time of your choice (on the server's clock). Either can be turned off. Until you change these settings, scans start only if a preset in use has **Track loudness alignment** on or the library has been scanned before.
- **Tracks at the same time**: 1, 2, or 4 (default 2). Scans use only processor time that nothing else needs. If the music is on a hard disk, 1 puts less strain on it.
- **Not in the library**: Tracks that were scanned earlier but cannot be found at the moment, for example because a network share is offline. Their results are kept until you choose **Clear**.

### Redbook De-Emphasis (`deemphasis`)

- **What it does**: Reverses the 50/15 µs high-frequency pre-emphasis applied to some early CDs (IEC 60908), restoring normal treble balance.
- **Basis**: Minimum-phase mode uses a 3rd-order extended-precision IIR accurate within 0.0008 dB up to 20 kHz at sample rates from 44.1 to 768 kHz; linear-phase mode folds the exact de-emphasis magnitude into a linear-phase FIR.
- **Settings**: **Auto** (detects pre-emphasis metadata tags such as `PRE_EMPHASIS` / `EMPHASIS`) or **Forced**, each with **minimum phase** or **linear phase**.

### Absolute Phase Inversion (`phase_invert`)

- **What it does**: Flips the polarity of both left and right channels simultaneously by 180°.
- **When to use**: Intended for recordings mastered with inverted absolute polarity, where correcting polarity can tighten bass impact and stabilize imaging. Has no effect on frequency response.

### SoX Extension Chain (`sox_chain`)

- **What it does**: Inserts custom SoX effect arguments (`config.args` of `sox_chain` in `configs/effects.json`) as a pre-stage before the main DSP engine.
- **Level**: It runs ahead of the digital headroom. Lower the level among the arguments first if they raise it, for example with `gain -6`.
- **Limits & compatibility**: Mutually exclusive with **Clipping repair**. Disables gapless track handover; when outputting DSD (DSF), the full track is rendered before playback starts.

---

## 7. Multichannel

Tracks with more than two channels, up to 7.1 in PCM and 5.1 in DSD, are played in one of three ways:

- **All channels**: If the player accepts them, each channel goes to its own loudspeaker. For a 5.1 player, the side and rear channels of a 7.1 track are combined. Loudspeakers without a channel in the track stay silent. The output is FLAC at up to 352.8 or 384 kHz, even if the preset is set to DSD.
- **Binaural**: With **Binaural room (BRIR)**, each channel comes from its own direction in the room, and the low-frequency channel from both loudspeakers in front.
- **Stereo**: In all other cases, the channels are mixed into two according to ITU-R BS.775, with the center at −3 dB on both sides and each surround at −3 dB on its own side. The low-frequency channel is added at −6 dB on both sides.

For binaural and stereo playback, the level is 7.7 dB lower (1.6 dB for DSD), so that the sum of all channels keeps its full dynamics. **Track loudness alignment** makes up for the difference.

**Settings** (below the effects; each preset has its own):

- **Output channels**: `Follow the player` (default), `Stereo`, or `5.1 at most`. If a player is silent only with multichannel tracks, its sound card probably supports fewer channels than the player reports. Choose a lower setting. If it is silent with stereo tracks as well, lower its maximum sample rate in the player list.
- **Center level**, **Surround level**, and **Subwoofer level**: −12 to +6 dB. 0 dB is the standard level, and the lowest position switches the channels off. They apply to all three playback modes.

**Effects**: The turntable, the shellac gramophone, the OTL headphone amp, headphone target curve, headphone crossfeed, crosstalk cancellation, stereo soundstage, CamillaDSP, and the SoX chain are made for two channels. With any of them, the track is played in stereo, or in binaural if **Binaural room (BRIR)** is on as well. The SoX chain always gets the stereo mix. **Clipping repair** does not apply to multichannel tracks. The other effects work on every channel, apart from **Room correction** and equalizer rules for one side, which apply to the two front channels. With all channels, the peak and limiter readings are those of the two front channels.

**Players**: Multichannel output requires a player that reports support for it (`mch8`); in a sync group, all players must do so. Official squeezelite (including the version bundled with piCorePlayer) and Squeezebox devices play only two channels. The unofficial variant [squeezelite-multichannel](https://github.com/gorman42/squeezelite-multichannel) plays 5.1 and 7.1. Set a larger buffer and have it open the sound card directly, for example with `-o hdmi:CARD={card name} -b 8192:65536 -r :200` (`-l` lists the cards). For a USB sound card, use `-o hw:CARD={card name}`; adding `-h 100` shortens the pause when the number of channels changes. With `-r :200`, the player detects which sample rates the card supports. If you enter a range yourself, do not exceed the card's maximum supported sample rate, or every track will be silent. Do not install lms-multichannel-audio, the companion LMS plug-in for squeezelite-multichannel. Otherwise, multichannel tracks will be played by that plug-in, bypassing the console.
