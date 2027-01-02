# Changelog

## 1.6.0

- Music with more than two channels is played with all of them: 5.1 and 7.1 in PCM, 5.1 in DSD. A player that accepts them gets every channel. With **Binaural room (BRIR)**, each channel has a loudspeaker of its own in the room. In all other cases, the channels are mixed into stereo, now including the low-frequency channel. Previously, that channel was missing. DSD files were mixed incorrectly or played with their front channels only, and so was PCM by most players if the preset had no effects. Each preset can set how many channels go out and how loud the center, the surrounds, and the subwoofer are. [Multichannel](https://github.com/tom231efa/lyrion-dsp-console/blob/release/docs/effects.md#7-multichannel) has the details.
- DSD output uses more processor cores: on four of them, DSD512 is converted about twice as fast. Without DSD+, DSD files are decoded up to three times as fast, so that DSD512 files no longer bring a slower processor to its limit. The sound is unchanged.
- The loudness scan has a tab of its own. It shows the progress with the time left, the library, the last and the next scan, and the tracks that could not be measured, with the reason. Automatic scans can follow library updates, run every 12 hours, or run every day or week at a time of your choice. A scan can be stopped, and the results for music that is no longer in the library can be cleared. Without any change, scans start when they did before.
- The curves of **Headphone target curve** are text files in the format of AutoEq. To add a headphone, put its `ParametricEQ.txt` into a folder; it appears in the menu without a restart. [Headphone curves as files](https://github.com/tom231efa/lyrion-dsp-console/blob/release/docs/headphones.md) tells how. The files that AutoEq published before September 2022 can be used as well, apart from a few with extreme filters.
- Five more filter styles, **Gaussian** and **Flat-top**, in several lengths. Sources of 64 kHz and above get a gentler edge and shorter ringing automatically.
- A new DSD modulator, **Low noise**. Its measured noise is lower than that of CLANS-7 at DSD512 and, with a few exceptions, at DSD256, and it takes less processor time. Existing presets keep their modulator. A modulator can be a text file, too; [DSD modulators as files](https://github.com/tom231efa/lyrion-dsp-console/blob/release/docs/dsd-modulators.md) has the figures and the format.
- DSD+ takes about a quarter less processor time. Its output is unchanged.
- DSD1024 and DSD2048 files can be played, with or without DSD+. Like other DSD files, they play at the preset's output sample rate, up to 768 kHz or DSD512. Previously, they were silent in presets with DSD+. In other presets, DSD2048 cut out repeatedly, and DSD1024 could do so on slower processors.
- DSD files play even if the sizes in their headers are wrong, for example after an interrupted download. Previously, affected DSF files were often silent, and affected DSDIFF files were often played without DSD+ and therefore 6 dB quieter. With a player that receives the files unchanged, it still depends on the player.
- A room can be imported regardless of its file name. Previously, names with spaces or with an underscore at the beginning were refused.
- A track is no longer silent when the WAV file of a custom room is missing, or when its preset names an effect from a later version that is switched off.
- With **Track loudness alignment** on, tracks with a file name that is not UTF-8, as older Chinese names may be, are no longer silent, and the loudness scan measures them. An album that includes a silent track is aligned as well.
- Tracks with an unusual sample rate, such as 47,952 or 95,904 Hz, are no longer silent when converted to FLAC.
- The custom impedance of the OTL tube headphone amp is kept while another headphone is selected.
- The console shows the bit depth of the current track and, unless it is stereo, its channels.
- An equalizer file with no rules switched on no longer lowers the level.
- Numbers in an equalizer file may use a decimal comma. Previously, such a rule had no effect or the wrong effect. `NO`, Equalizer APO's notch filter, is supported as well.
- DSD tracks are passed through unchanged when the only effects switched on have no file or arguments set, such as **Room correction** in its default state.
- Digital headroom that you set to 0 dB yourself stays at 0 dB when you switch the effects of the preset off and on again after saving.
- The optional blind listening test is no longer part of the project. If it is installed on your server, remove it with `/opt/hifi-abx/uninstall.sh`, run as root.

**Before going back to 1.4.2**, change all presets, including those not in use, and save:

- Headphone target curve: if the headphone is one of your own, choose one that comes with the plug-in. If the effect's switch is grayed out, switch the speaker effects off temporarily.
- DSD modulator: if it is neither CLANS-7 nor CLANS-5, choose one of the two.
- Multichannel: set the output channels to **Follow the player** and the three levels to 0 dB.

The first two matter even in an effect that is off: switch it on to see them, then off again. The modulator also matters when the output sample rate is no longer DSD: choose DSD256 to see it, then switch back to the previous rate.

Otherwise the console of 1.4.2 opens read-only, and with one of the first two, a player with such a preset stays silent. No preset is lost. Presets with one of the five new filter styles need no change; 1.4.2 plays them with Chord WTA (auto).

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

The first two matter even in an effect that is off: switch it on to see them, then off again. If the filter style is grayed out, switch the Discrete R-2R DAC off meanwhile.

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
