# DSD modulators as files

[简体中文](dsd-modulators.zh-CN.md)

With DSD output, a modulator turns the upsampled music into a stream of single bits. *Long-tap upsampling* has a menu *DSD modulator* for it. `CLANS-7` and `CLANS-5` are built in; every other modulator is a small text file with the coefficients for one or more DSD rates. *Low noise* comes with the plug-in.

Put a file into the folder `filters/modulators` in the Lyrion `hifi-dsp` preferences folder (create it if it is not there), and it appears in the menu under *Custom* when the page is opened again. A changed file counts from the next track on. Nothing has to be restarted. The file of *Low noise* is in the plug-in's folder `app/dsd-modulators`; to change it, copy it to `filters/modulators` and edit the copy. Under the same name the copy replaces the original.

A file with an error does not appear in the menu; the console log, `hifi-dsp-panel.log` in Lyrion's log folder, says what is wrong and where. Until the file is fixed, a preset that uses it plays with *Low noise*. A track also plays with *Low noise* if the file has no coefficients for its DSD rate. If the coefficients for only one rate are unstable or too noisy, the other rates still play with the file.

Modulators from files need a DSD rate that is a whole multiple of the sample rate after the upsampling filter. At unusual sample rates, such as 37.8 or 50 kHz, `CLANS-7` plays instead, whichever file is chosen.

The name of the file is the name of the modulator in the settings: 1 to 32 lower-case letters, digits and hyphens, not beginning with a hyphen, then `.txt`. `clans-7` and `clans-5` always stand for the two that are built in.

## Low noise and CLANS-7 compared

Both are of the seventh order. The table shows the noise of *Low noise* minus that of `CLANS-7`, in dB; negative figures mean less noise. Each figure is the worst of seven cases: tones of 997 Hz at −60, −20, −6, −1 and 0 dBFS, thirty tones at once, and the silence after music. The last four columns show all noise above 20 kHz after four analog filters like those in converters: 2nd order at 50 kHz, 3rd order at 100 kHz, 2nd order at 150 kHz, and 3rd order at 47.4 kHz × DSD rate / 64.

| | 20 Hz–20 kHz | 20–40 kHz | 40–50 kHz | 50–100 kHz | 100–200 kHz | 200–400 kHz | 400–800 kHz | 0.8–1.6 MHz | 50 kHz | 100 kHz | 150 kHz | with the rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| DSD64 | −2.4 | −0.8 | +0.2 | +0.8 | −0.1 | +0.5 | | | 0.0 | +0.1 | +0.1 | +0.3 |
| DSD128 | −2.5 | −2.9 | −2.5 | −0.5 | −2.0 | −1.4 | | | −0.4 | −1.2 | −0.3 | −1.2 |
| DSD256 | −1.3 | −11.1 | −1.1 | −2.9 | −2.6 | −1.5 | −0.8 | | −0.3 | −1.6 | −0.3 | −1.3 |
| DSD512 | −8.9 | −3.4 | −10.7 | −0.8 | −1.8 | −3.6 | −3.0 | −0.4 | −0.2 | −2.4 | −0.2 | −2.2 |

The figures are for multiples of 44.1 kHz and are calculated from the output bits, accurate to within about 0.2 dB. They do not say whether any difference can be heard. The console offers DSD256 and DSD512 only.

*Low noise* is not lower everywhere. Compared in steps of a sixth of an octave from 1 kHz up, *Low noise* is more than 0.5 dB higher in these cases:

- **DSD512 and DSD128**: none.
- **DSD256**, in the silence after music: 0.6 dB at 50.8–57 kHz (−113 dBFS) and 0.8 dB at 25–28.5 kHz (−159 dBFS). None while music plays.
- **DSD64**: 0.5 to 1.1 dB in several steps between 50 and 102 kHz and between 320 and 400 kHz, the most at 64–72 kHz with a tone of −60 dBFS. At this rate the two are about equal.
- **Multiples of 48 kHz**: at DSD256 with tones of −60, −1 and 0 dBFS, the total noise from 20 Hz to 20 kHz is 0.7 to 1.8 dB higher, at about −175 dBFS. None above 20 kHz, and none at DSD512. DSD64 and DSD128 were not measured.
- **Music with a constant offset**: with an offset of exactly 0.2% of full scale, 1 to 3 dB in one step each at 10.7 kHz (DSD128) and at 21 and 27 kHz (DSD256), all below −158 dBFS. Up to 0.9 dB at DSD64, none at DSD512.
- **Digital silence before any music**: the output is the pattern that players send in a pause. It has no noise at all up to 20 kHz, but a spectral line at an eighth of the DSD rate, which is 1.4 MHz at DSD256. After the two 2nd-order filters the total is therefore 0.6 to 0.8 dB higher than with `CLANS-7` (0.9 and 1.4 dB at DSD64), and after the other two it is 1.5 to 4.7 dB lower. At DSD64 the line is at 353 kHz, so the 200–400 kHz band is 7.7 dB higher and the step around the line is 13 dB higher.

The comparison leaves out steps in which the noise is below −170 dBFS. At DSD256, most steps between 1 and 18 kHz fall below −170 dBFS and are higher with *Low noise*: by up to 17 dB at multiples of 44.1 kHz and up to 22 dB at multiples of 48 kHz, all below −178 dBFS. At the other rates, a few steps below −170 dBFS are higher, at about −175 dBFS or less.

The total power of a stream of single bits is fixed, so less noise in one place means more in another. In octave bands, that is above 400 kHz at DSD128 (up to 2.3 dB), above 0.8 MHz at DSD256 (up to 1.8 dB) and above 1.6 MHz at DSD512.

## The file

```
dsd 1
name My modulator
rate 512
sum 1 0.38893 0.0740259 0.00718691 0.000307694 7.64067e-06 2.97102e-10
zeros 10537 21980 49367
adapt -0.152655 -0.0285124
drive 0.607491
dither 0.0102961
```

UTF-8, at most 256 KiB. Empty lines and lines that begin with `#` are skipped; there are no comments at the end of a line. Every other line begins with a word. Numbers are decimal, with a point, and may have an exponent. A word that is unknown, has the wrong number of values or comes twice makes the file unusable, so that a typing error does not go unnoticed. Only `rate` may come more than once, each time with another DSD rate. After each `rate`, the five words that describe a modulator start anew, and all five are needed.

| Line | Meaning |
|---|---|
| `dsd 1` | First line. The version of this format |
| `name`, `short`, `group` | Name in the menu, a shorter one for the signal chain and the playback status, heading in the menu. With a language, such as `name.zh`, for that language only. Files of your own are always under *Custom* |
| `order` | Place in the menu, a whole number |
| `rate <64, 128, 256 or 512>` | What follows is for this DSD rate. At least one |
| `sum` | 7 numbers from −2 to 2: the weights of x, p₀, q₀, p₁, q₁, p₂ and q₂ below. The first is 1 |
| `zeros` | 3 frequencies in Hz, 0 to 1000000, at which the noise is pressed down most. They are for the multiples of 44.1 kHz; with those of 48 kHz they move up in proportion |
| `adapt` | 2 numbers from −1 to 1: what is added to the weights of x and p₀ in silence, and less and less of it up to full level |
| `drive` | −4 to 4: the weight of the music itself |
| `dither` | 0 to 0.1: the largest random number that is added |

## What is refused

Coefficients can stay within these limits and still make a modulator that does not work. Each rate in a file of your own is therefore tried out before the file is listed in the menu, and the track's rate again before playback: a tone of 200 Hz for 262144 bits, once at −30 dBFS and once at full level. The file is refused if

- protection was triggered (see below),
- the difference between the output and the tone is more than −90 dBFS within 20 kHz, or
- an error in the loop would not die away by itself.

The last one is worked out rather than tried: in silence, with v = g s in place of the sign (for the loop see below), an error has to die away for at least one g out of 0.25, 0.35, 0.5, 0.7, 1, 1.4, 2 and 2.8. Resonators at the end that have no weight do not count.

All this takes a fraction of a second and catches nearly every faulty modulator, but it does not prove that a modulator is stable with all music.

## How the bits are made

For anybody who wants to compute the same stream; `tests/modulator_reference.py` does it with the standard library of Python. All in double precision, for each channel on its own. The reference also shows which multiplications and additions are fused: a difference in the last digit leads after a while to another stream of the same quality.

**To the DSD rate.** The output of the engine is clipped at full scale and interpolated by the whole ratio L from 4 to 192, with a sinc of 20 taps under a Kaiser window of β = 16 and a level of 0.5 (1 − 2⁻¹⁷). Full scale is then ±0.5, which is 0 dB in DSD. Up to 20 kHz the level is accurate within 0.0001 dB.

**The loop.** With u for a sample at the DSD rate, limited to ±0.5, and f = 1 − 4 u², each bit v = ±1 is the sign of

s = drive u + (sum₀ + adapt₀ f) x + (sum₁ + adapt₁ f) p₀ + sum₂ q₀ + sum₃ p₁ + sum₄ q₁ + sum₅ p₂ + sum₆ q₂ + r

where r is a random number between −`dither` and +`dither`. Then, in this order:

- p₂ ← p₂ − g₂ q₂ + q₁, q₂ ← q₂ + p₂
- p₁ ← p₁ − g₁ q₁ + q₀, q₁ ← q₁ + p₁
- p₀ ← p₀ − g₀ q₀ + x, q₀ ← q₀ + p₀
- x ← x + u − v

with gᵢ = 4 sin²(π zerosᵢ / F) and F = 44100 Hz × `rate`. The random numbers of every track begin with a new seed.

**Initial state.** The loop starts as if it had put out the pause pattern, the byte 0x69, forever: x = 0, p = (0, 0.5, −1), q = (−1, 2, −3.5). Digital silence at the start of a track therefore continues the pause of the player.

**Protection.** This is checked after every four bits: if |s| has reached 2.75 in any of them, p and q are multiplied by numbers below 1, and if |x| is above 32 as well, x is set to 0. With *Low noise*, neither was triggered in any test with synthetic music or test signals up to full scale at ratios of 16 and above (13,200 seconds in the longest series). At DSD64 with a ratio of 4 or 8, a tone between 160 and 226 kHz close to full scale triggers the first; the plug-in does not offer DSD64.

## Sources

The coefficients of *Low noise* come from a search of our own for the least noise. Its seventh-order structure, with weights that follow the level, draws on published measurements of such modulators: Sautium, HQPlayer atlas, dataset hqp-atlas v1, HQPlayer engine 6.2.3 / 6.3.3, <https://sautium.net/hqplayer/atlas/>, [CC BY 4.0](../LICENSES/CC-BY-4.0.txt).
