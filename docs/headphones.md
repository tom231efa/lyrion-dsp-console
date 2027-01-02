# Headphone curves as files

[简体中文](headphones.zh-CN.md)

The curves of *Headphone target curve* are small text files in the format of [AutoEq](https://github.com/jaakkopasanen/AutoEq). To add a headphone, download its `ParametricEQ.txt` and put it into the folder `filters/headphones` in the Lyrion `hifi-dsp` preferences folder (create it if it is not there). It appears in the menu *Headphone model* when the page is opened again. A changed file counts from the next track on. Nothing has to be restarted.

A file with a mistake is not in the menu. A preset that uses it, or one that is gone, plays without the correction until the file is there again. The log of the console, `hifi-dsp-panel.log` in the log folder of Lyrion, says what is wrong and where.

The curves that come with the plug-in are in its folder `app/headphones`; to change one of them, copy it to `filters/headphones` and edit the copy. Under the same name the copy replaces the original. If the copy has a mistake, the original is used.

## The name of the file

| File | In the menu |
|---|---|
| `hd650_harman.txt` | The curve of `hd650` for the target *Harman* |
| `hd650_diffuse.txt` | The curve of `hd650` for the target *Diffuse field* |
| `Sennheiser HD 650 ParametricEQ.txt` | A headphone with one curve, which is used for every target |

Capital letters do not matter, and anything but the letters a to z, digits and underscores counts as a hyphen. The name therefore needs a letter from a to z or a digit besides `ParametricEQ`, `_harman` and `_diffuse`; a name in another script goes into the line `name`. Both files of one headphone need the same beginning.

## The file

UTF-8, at most 16 KiB. One line for each filter, as AutoEq and Equalizer APO write it:

```
name Sennheiser HD 650
short HD 650
Preamp: -6.1 dB
Filter 1: ON LSC Fc 105 Hz Gain 5.9 dB Q 0.70
Filter 2: ON PK Fc 205 Hz Gain -2.6 dB Q 0.59
Filter 3: ON HSC Fc 10000 Hz Gain -3.1 dB Q 0.70
```

| Line | Meaning |
|---|---|
| `Filter <n>: ON <type> Fc <Hz> Hz Gain <dB> dB Q <Q>` | `PK` is a peak, `LS` or `LSC` a low shelf, `HS` or `HSC` a high shelf. 10 to 22050 Hz, −24 to +24 dB, Q 0.01 to 10 (0.7 if it is missing). A filter with `OFF` is skipped. 1 to 32 filters |
| `Preamp: …` | Skipped. The level is matched automatically |
| `name`, `short` | Name in the menu, and a shorter one for the signal chain. With a language, such as `name.zh`, for that language only. Without these lines the name of the file is shown |
| `group` | Heading in the menu. Without this line, files of your own are under *Custom* |
| `order` | Place in the menu, a whole number. Files of your own come after those of the plug-in |

Empty lines and lines that begin with `#` are skipped. Any other line makes the file unusable, so that a typing error does not go unnoticed.

A narrow filter in the deep bass rings for a long time, and so does a very wide one in the bass. One that may take more than two seconds to die away by 100 dB is refused, for example 6 dB up or down at 20 Hz with a Q of 10, or 6 dB at 30 Hz with a Q of 0.02.
