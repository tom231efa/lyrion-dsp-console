<p align="right"><sub><a href="README.zh-CN.md">中文</a> | English</sub></p>

<h1 align="center">DSP Console for Lyrion Music Server</h1>

<p align="center"><a href="https://github.com/tom231efa/lyrion-dsp-console/releases/latest"><img src="https://img.shields.io/github/v/release/tom231efa/lyrion-dsp-console?style=flat&label=release&color=D9A143" alt="Release"></a> <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-6E7781?style=flat" alt="License: AGPL-3.0"></a> <img src="https://img.shields.io/badge/Lyrion-8.2%2B-6E7781?style=flat" alt="Lyrion Music Server 8.2+"> <img src="https://img.shields.io/badge/Linux-x86--64--v3-6E7781?style=flat" alt="Linux, x86-64-v3"></p>

<p align="center"><img src="docs/images/console-en.png" width="100%" alt="The console: presets on the left, effects in the middle, what is playing on the right"></p>

A plug-in for [Lyrion Music Server](https://lyrion.org/) that prepares lossless music for the player it goes to: long-tap upsampling,
room and headphone correction, loudness matching, and models of classic amplifiers, turntables, tape machines and converters. Each
player has a preset of its own, and tracks follow each other without a gap.

- **Upsampling** to 768 kHz or DSD512 with filters of 26 thousand to 16 million taps. A player that takes less gets the highest rate it can play.
- **Headphones and rooms**: a binaural room with four spaces or your own measurement (WAV or SOFA), headphone target curves, crossfeed,
  parametric EQ, stereo correction filters from REW, Acourate or rePhase.
- **Speakers**: crosstalk cancellation, phase linearization, bass extension for sealed boxes, equal-loudness compensation.
- **Multichannel** music up to 7.1 in PCM and 5.1 in DSD: for players that accept it, with virtual loudspeakers on headphones, or mixed into stereo.
- **Classic equipment**: 300B and OTL tube amplifiers, Pultec EQP-1A, Neve 1073, reel-to-reel tape, four R-2R converters, four turntables,
  and gramophones of 1910 to 1938.
- **Loudness matching** by track or album to EBU R128. Once a preset uses it, the library is scanned in the background, after each library update and on a schedule that you can set.
- **A console** inside Lyrion that shows what is being done to the sound of each player, down to filter length, gain and peaks.
- **Material skin**: a toolbar button that shows the preset in use, and two optional sections of the home page for DSD and Hi-Res albums.

Details on every effect—what each setting does, the measurements behind the models, and when to use them—are in [docs/effects.md](docs/effects.md).

The console is in English, and in Simplified Chinese when the server is set to that language.

## Requirements

- Lyrion Music Server 8.2 or later on 64-bit Linux with glibc 2.28 or later: Debian 10, Ubuntu 20.04, or newer. The official Docker images
  of 8.2 and later are fine.
- An AMD or Intel processor supporting `x86-64-v3` (AVX2, FMA, BMI1/2, F16C, etc.), such as AMD Ryzen or Intel Core. It was tried on AMD Zen 2; no Intel processor was at hand.
  In a virtual machine the processor type must be "host", or another one that passes `x86-64-v3` through.
- Enough speed: at its first start the plug-in measures how fast the default preset runs. Below 3 times playback speed it stays inactive,
  its settings page says so, and Lyrion plays as if it were not installed. Four cores of a Zen 2 processor reach about 20 times.
- About 120 MB of disk space for the plug-in, and up to 2.3 GiB for computed filters in the cache folder.
- A player that accepts FLAC, WAV or DSD at the rate you want, such as squeezelite.

Everything else comes with the plug-in; nothing has to be installed on the system.

## Installation

1. In Lyrion open **Settings → Manage Plugins** (**Plugins** in 8.2 and 8.3), add this address under **Additional Repositories**, and save:

   `https://github.com/tom231efa/lyrion-dsp-console/releases/latest/download/repo.xml`
2. The page now lists **DSP Console**. Select it, save, and restart Lyrion when it asks for it.
3. Open the console: in the Material skin with the DSP button in the toolbar (on a phone, in the **⋮** menu of the side bar), otherwise under **Settings → DSP Console**.

Without any further setting, music is played with the default preset. Under **Players** in the console, each player can get another one.

Updates arrive like those of any other plug-in. When the plug-in is removed, Lyrion plays as it did before; the two
`hifi-dsp` folders named below stay and can then be deleted.

## What is processed

Lossless files of the library: FLAC, WAV, AIFF, ALAC, WavPack, DSF and DFF. MP3, AAC and other lossy files, radio and streaming services are
played by Lyrion as usual, without the effects. If Lyrion limits the bitrate of a player, the plug-in
sends it MP3, which the player has to support.

## Where things are

| | |
|---|---|
| Presets, imported rooms and filters | `hifi-dsp` in the preferences folder of Lyrion. Include it in a backup. |
| Filters that were computed, measured loudness | `hifi-dsp` in the cache folder of Lyrion |
| Log of the console | `hifi-dsp-panel.log` in the log folder of Lyrion |

The plug-in starts an internal service on localhost only; the console is reached through Lyrion and follows the server's access control settings.
The plug-in sends no music or usage data to external services.

## Your own filters

Six effects work with filters of your own: long-tap upsampling ([filter styles](docs/filter-styles.md) and [DSD modulators](docs/dsd-modulators.md)), [headphone target curve](docs/headphones.md), [parametric EQ](docs/effects.md#parametric-eq-peq), [room correction](docs/effects.md#room-correction-room_fir),
[CamillaDSP](docs/effects.md#camilladsp-extension-camilladsp) (installed separately) and [SoX](docs/effects.md#sox-extension-chain-sox_chain). Their descriptions say where each file or setting goes.

## If playback stops now and then

During playback, the console shows the processing **Speed** below the track. Below 1.5×, the computer is at its limit (for example, when running other tasks);
choose fewer taps, a lower output rate, or fewer simultaneous effects. Differences between 1 million and 16 million taps are far smaller than those between any two recordings.

## Building it yourself

Needs Docker, Git and Python 3.11 or later. The programs are built in a pinned container, so no compiler or library has to be installed;
every download is checked against a SHA-256 in `packaging/`.

```sh
packaging/build.sh                                   # the programs and the Python runtime, into packaging/out/app
packaging/check.sh                                   # what they ask of a system, and a run in a bare Debian 10
packaging/package.py https://example.org/download/   # the archive, repo.xml, icon.png and the sources, into packaging/out
```

These four files belong at the address given; that of `repo.xml` is the one to enter in Lyrion.

The tests run with `python3 -m unittest discover -s tests`. They need aiohttp, numpy, FFmpeg, `flac`, Node.js and Perl, plus the built programs in `HYPER_SINC`,
`DSD_PLUS` and `SOX_DSD`; without them, tests are skipped or fail.

## Licenses

Copyright © 2026 tom231efa. DSP Console is free software under the [GNU Affero General Public License, version 3](LICENSE).

The tables made from acoustic measurements keep their own licenses and are listed with their sources in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). So do the programs and libraries that come with the package, among them FFTW, SoX, FFmpeg and
Python: `packaging/sources.tsv` names the version, license and source of each, and their texts are in `app/licenses` of the package.
Every [release](https://github.com/tom231efa/lyrion-dsp-console/releases) has the source of the GPL and LGPL programs beside the package, in the file
that ends in `-sources.tar`. After unpacking it, `packaging/build.sh` builds them from there.

Product names belong to their owners and only say which equipment a model was made after. This project has no connection to any of them.
