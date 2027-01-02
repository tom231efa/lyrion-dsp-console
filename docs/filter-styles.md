# Filter styles as files

[简体中文](filter-styles.zh-CN.md)

A filter style of *Long-tap upsampling* can be a small text file. Put a file into the folder `filters/styles` in the Lyrion `hifi-dsp` preferences folder (create it if it is not there), and it appears in the menu *Filter style* under *Custom* when the page is opened again. A changed file counts from the next track on. Nothing has to be restarted. The styles that come with the plug-in are in its folder `app/filter-styles`; to change one of them, copy it to `filters/styles` and edit the copy. Under the same name the copy replaces the original.

A file with a mistake is not in the menu, and a preset that uses it plays with *Chord WTA (auto)* until it is mended. The log of the console, `hifi-dsp-panel.log` in the log folder of Lyrion, says what is wrong and where.

The name of the file is the name of the style in the settings: 1 to 32 lower-case letters, digits and hyphens, not beginning with a hyphen, then `.txt`.

## A first style

```
fir 1
name My filter
edge 19300 23000
tone 5000 -0.6
tone 10000 -1.9
tone 20000 -4.8
```

The three `tone` lines lower the treble as a slope; to halve the effect, halve the three levels. The `edge` line is the low-pass: hardly anything is lost up to 19.3 kHz, and nothing is left from 23 kHz on.

## The file

UTF-8, at most 256 KiB. Empty lines and lines that begin with `#` are skipped; there are no comments at the end of a line. Every other line begins with a word, or with a number that continues the list before it. Numbers are decimal, with a point. A word that is unknown, has the wrong number of values or comes twice makes the file unusable, so that a typing error does not go unnoticed. Only `tone`, `stage` and `rate` may be repeated; after each `rate`, the words that describe a filter start anew.

| Line | Meaning |
|---|---|
| `fir 1` | First line. The version of this format |
| `name`, `short`, `group` | Name in the menu, a shorter one for the signal chain and the playback status, heading in the menu. With a language, such as `name.zh`, for that language only. Files of your own are always under *Custom* |
| `order` | Place in the menu, a whole number |
| `at-1x <Hz>` | Also filter tracks that are not upsampled, if their sample rate is at least this. Without this line such tracks pass unchanged. Not with coefficients |
| `rate <Hz>` | What follows is a complete description for this input rate and those above, up to the next `rate`. The rates rise; below the first one, the first holds. Without such lines one description holds for all rates |

A filter that raises a part of the music turns the whole down by as much, so that nothing clips.

Then one of these four ways to describe the filter, only one in a file or section:

### An edge and a curve

| Line | Meaning |
|---|---|
| `edge <A> <B>` | Full level up to A Hz (−0.1 dB there), silent from B Hz (−100 dB there and less beyond), at least 2000 Hz apart. If B is above half the input rate, it moves down to it, and A as far as the 2000 Hz need |
| `tone <Hz> <dB>` | The level passes through this point. Any number of lines with rising frequencies above 0, −24 to +6 dB. The curve starts with 0 dB at 0 Hz and stays level after the last point |
| `phase <0 to 100>` | 0 (or no line): linear phase, as much ringing before as after. 100: minimum phase, all but a trace of it after. In between: a mixture |
| `reach <samples>` | Length on each side in input samples, 16 to 2048. Without it 4 ms, at most 1024. A short one makes the edge less steep |

### A measured curve

| Line | Meaning |
|---|---|
| `points hz` or `points rate` | Then pairs of frequency and level in dB, at least two, frequencies rising. `hz`: in Hz. `rate`: in parts of the input rate, so that 0.5 is half of it and the filter scales with the rate. Straight lines in between, level before the first and after the last. −320 to +48 dB |
| `phase`, `reach` | As above. With `points rate` give a `reach`, so that the length is the same at every rate |

Nothing is added to such a curve. If it does not fall far enough towards its end, images of the music come through up to half the output rate.

### A windowed sinc

| Line | Meaning |
|---|---|
| `sinc <cutoff> <length> <window>` | An ideal low-pass whose impulse response a window limits to `length` input samples on each side, 16 to 262144, decimals allowed. `cutoff` is where the level is −6 dB, in parts of the input rate, 0.05 to 0.5. With `gauss` the ringing dies away the fastest; with `flat`, a flat-top window, the edge is steeper at the same length |

Such a filter scales with the input rate, and the edge is as narrow as the filter is long: with `gauss` the level is −0.1 dB at cutoff − 2.90 / length and −100 dB at cutoff + 5.43 / length, with `flat` at cutoff − 2.50 / length and cutoff + 4.05 / length. It has at most 1,048,576 taps, which at 16× are 32768 input samples on each side.

### Coefficients

| Line | Meaning |
|---|---|
| `stage <factor> <taps> <divisor>` | A symmetrical filter that raises the rate by 2, 4, 8 or 16. Then its coefficients from the center outwards, one half only: ⌈taps/2⌉ numbers, the center first if the number of taps is odd. Several stages in a row make a cascade, up to 16 in all |
| `taps <factor> <taps> <divisor> <delay>` | One filter with all its coefficients in the order of time. `delay`: how many input samples after the first tap the sound is, a whole number |

Such a filter scales with the input rate.

## How the filter is made

For anybody who wants to compute the same filter; `tests/filter_style_reference.py` does it with NumPy. F is the input rate and L the ratio of the stage that the style runs in, 1, 2, 4, 8 or 16; with effects at a lower rate than the output it is less than the whole ratio. All in double precision. The level at 0 Hz may be 10⁻⁹ beyond its limits, so that it does not matter how a sum is rounded. Where nothing is to be done at L = 1 the filter is a single 1.

**Edge.** B′ = min(B, F/2), A′ = min(A, B′ − 2000), s = (B′ − A′) / (p + q) with p = 2.2752020712245065 and q = 4.264890793922845. The level at f is ½ erfc((f − A′ − p s) / (√2 s)) times 10^(tone/20). The tone curve is a cubic in dB over Hz through (0, 0) and the points, with the slopes of Fritsch and Butland: zero at both ends and wherever one of the neighboring chords is flat or the two point in opposite directions, else 3 (h₁ + h₂) / ((2 h₂ + h₁) / d₁ + (h₂ + 2 h₁) / d₂) for the widths h and chords d on the left (1) and right (2).

**Points.** Linear in dB over Hz, or over f/F.

**Phase.** On a grid of n = 8192 L points, F/8192 Hz apart, the level A is even in frequency. The natural logarithm of max(A, 10⁻⁷) goes through the inverse transform (with 1/n); of its real part, places 1 to n/2 − 1 are doubled, 0 and n/2 kept and the rest set to zero; φ is the imaginary part of the forward transform of that, never reduced to ±π. The spectrum is A exp(i φ · phase/100). Only the logarithm has the lower limit.

**Length.** R = `reach`, or min(1024, ⌈F/250⌉). L times the inverse transform of the spectrum (again with 1/n) is taken from −R L to +R L, 2 R L + 1 values, and faded with cos²(π u / 2), u = max(0, 4 |j| / (R L) − 3). Delay and tail are R input samples for every phase; the peak is not moved.

**Windowed sinc.** With c = cutoff, T = length and d = ⌈T⌉, the value at j = −d L … ⌊T L⌋ is 2 c sinc(2 c j/L) w(j / (T L)), and zero where |j| > T L. `gauss`: w(x) = exp(−32 x²). `flat`: w(x) = Σₖ aₖ cos(π k x) / Σₖ aₖ, the window HFT248D of Heinzel, Rüdiger and Schilling (2002), a₀ … a₁₀ = 1, 1.985844164102, 1.791176438506, 1.282075284005, 0.667777530266, 0.240160796576, 0.056656381764, 0.008134974479, 0.000624544650, 0.000019808998, 0.000000132974. Delay and tail are d input samples.

**Coefficients.** Each list is divided by its divisor, a `stage` is mirrored. From stage to stage, factor − 1 zeros go between the values so far, and the result is convolved with the next stage. This gives N values h with K per input sample, centered on m = (N − 1)/2, or on m = delay × K for `taps`.

- For L = K they are used as they are. Delay d = ⌈m/K⌉ and tail t = ⌈(N − 1 − m)/K⌉ input samples; h starts at place d K − ⌈m⌉ of (d + t) K + 1 values, or of (d + t) K if m is not whole. A center between two values then lies between places d K − 1 and d K.
- For other ratios, with c = min(K, L), d = ⌈m/K + 16/c⌉ and t = ⌈(N − 1 − m)/K + 16/c⌉, the value at j = −d L … t L is Σᵢ (c/K) h[i] sinc(x) w(x/16) with x = c (j/L − (i − m)/K), |x| ≤ 16, sinc(x) = sin(πx)/(πx), exactly zero at whole x other than 0, and the Kaiser window w of β = 15.

**Level.** At the end every branch of the polyphase filter, that is every L-th value from the same start, is divided by its sum. A file is refused when such a sum is not between 0.5 and 2 before, when a branch could then raise the peak by more than 30 dB, when a windowed sinc has more than 1,048,576 taps, or when with coefficients delay and tail together exceed 4096 input samples. Mistakes in words and lists are found in all sections, these limits only for the rate and ratio that are played.
