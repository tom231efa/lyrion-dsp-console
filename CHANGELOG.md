# Changelog

## 1.4.2

- New filter styles for upsampling: the five positions of the Sony SCD-1, and Lucid, Gentle and Swift, three experimental ones of our own.
- A filter style can be a text file. Files of your own appear in the menu without a restart; [Filter styles as files](https://github.com/tom231efa/lyrion-dsp-console/blob/release/docs/filter-styles.md) describes them.
- Dynamic equal-loudness has a second curve, **Equal loudness (ISO 226)**, which restores the balance that the ear loses at low volume. Presets that use the effect sound as before.
- The CamillaDSP extension now takes effect; in earlier releases it never did. It applies your configuration as room correction, so tracks still run into each other without a gap. It can now be combined with Clipping repair, but no longer with a binaural room. Presets that already have it on sound as the configuration says from now on, unless a binaural room is active as well: choose **Resolve conflicts** in such a preset, which keeps the room, before you save anything. [What a configuration may contain](https://github.com/tom231efa/lyrion-dsp-console/blob/release/docs/effects.md#camilladsp-extension-camilladsp).
- A room-correction file with more than two channels is no longer played with its first two only. It is not applied. A damaged file no longer silences the track; music plays without correction. Where tracks run into each other, a correction of 3 to 14 seconds no longer cuts off the last moments of the previous track.
- DSD output uses a processor core for each channel, so that DSD512 plays in real time on two free cores. Presets with **Dip correction only** for the HD 820 (**Headphone target curve**) need 12 to 23% less processor time, those with shellac or turntables 6 to 9% less, and tracks begin slightly sooner. A room-correction file for another sample rate than that of the track delays its start only a third as long.
- The console shows more with fewer words. One card displays the current track and its cover, another the preset with its players, response and signal chain. Effect cards are shorter, and the processing speed is shown for DSD output, too.
- An effect that cannot be combined with an active one is grayed out. Hover over it to see why.
- Presets are renamed in the list: hover over one and click the pencil. On a touch screen, the open preset shows it.
- The button in the toolbar of the Material skin shows the name of the preset. Its tooltip has the rest.
- The Simplified Chinese texts have been revised.

**Before going back to 1.3.3**, change all presets, including those not in use, and save:

- filter style: if it is not in the groups Chord and Classic, choose Chord WTA (auto). If the menu shows Chord WTA (auto) already, choose Chord P20 first and then Chord WTA (auto) again, because the preset may still name a file that is gone or has a mistake;
- curve of Dynamic equal-loudness: choose RME ADI-2;
- Clipping repair and CamillaDSP: do not leave both on.

The first two matter even in an effect that is off: switch it on to see them, then off again. While the Discrete R-2R DAC is on, the filter style cannot be changed; switch the DAC off meanwhile.

Otherwise a player whose preset has one of these settings stays silent, and with one of the first two in any preset the console of 1.3.3 opens read-only. No preset is lost.

## 1.3.3

- The OTL tube headphone amp no longer assumes the HD 820: choose one of ten measured headphones or enter an impedance. Presets that use it sound as before.

## 1.3.2

- The console and the documentation now describe upsampling by what it does and what was measured.

## 1.3.1

- The package holds the notices of all software in it, and every release comes with the source of the GPL and LGPL programs.
- The console links to its source code.
- The optional blind listening test can be installed on any server that runs Lyrion Music Server directly, and finds the music folders by itself.

## 1.3.0

First public release.

- Long-tap upsampling to 768 kHz or DSD512, a preset for each player, and gapless playback across tracks.
- Effects for headphones, rooms and speakers, and models of classic amplifiers, turntables, tape machines, converters and gramophones.
- Loudness matching by track or album to EBU R128, measured in the background.
- The console inside Lyrion Music Server, in English and Simplified Chinese.

To install, add the address of `repo.xml` as described in the [README](https://github.com/tom231efa/lyrion-dsp-console#installation). Requires 64-bit
Linux on an x86-64-v3 processor (AVX2, FMA, etc.), and Lyrion Music Server 8.2 or later.
