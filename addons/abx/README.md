# Blind listening test (ABX)

[简体中文](README.zh-CN.md)

Compares two presets of the DSP console by ear, on the track that is playing. The same clip can be heard with preset A, with preset B,
and as X, which is one of the two and stays secret. Each question is whether X is A or B. At the end the page shows the score and how
likely it is to reach that score by guessing.

This is an optional add-on with a directory, a user and a service of its own. It changes no file of the DSP console, the audio pipeline
or the LMS plug-in. If it is not installed, has stopped or fails, only the address `/abx/` is affected.

The page is in English, and in Simplified Chinese when the Lyrion Music Server is set to that language. An open page follows a change
within half a minute, a reload at once.

## Installation, update and removal

Run as root on the server that has the DSP console, while Lyrion Music Server is running. The server has to run directly on a system with
systemd, not in a container, and must not ask for a password. Running the installer again updates the add-on:

```
./install.sh
/opt/hifi-abx/uninstall.sh
```

The installer first checks what it needs (Python 3.12 or later, numpy, ffmpeg, flac).

The page is then available at `http://127.0.0.1:8091/` on the server itself. To open it from other devices, nginx has to stand in front of
Lyrion Music Server. Put this line into the `server` block of that site, on a line of its own, and reload nginx:

```
include snippets/hifi-abx*.conf;
```

The page is now at `/abx/` on the address of the site, for example `https://music.example/abx/`. The installer never changes a site; it only
keeps the file that this line refers to. After the add-on has been removed, the line has no effect.

Access restrictions that are set only for the location of Lyrion Music Server do not cover `/abx/`. Those of the whole `server` block do.

Music is read from the folders that Lyrion Music Server scans for audio. If only a group may read a folder, the installer grants the add-on
read access through that group; run it again after such a folder has been added.

## Requirements

- The player is connected and switched on, supports Ogg FLAC, is not in a sync group, and has a local lossless track as its current track.
- Presets with DSD output are not supported.
- A clip lasts 10 to 25 seconds, and a test has 10, 16 or 20 questions. The loudness of both presets is matched to within 0.05 dB.
- If the player can play the DSD format of the current track itself, both presets need upsampling enabled. Without it the player may
  receive the DSD signal itself, which a PCM clip does not represent.

## Meaning of the result

- A test is passed when guessing alone would reach the same number of correct answers in less than 5% of all tests: 9 of 10, 12 of 16,
  or 15 of 20.
- The chance shown with the result is that of reaching the same score or a better one by guessing. 12 of 16 corresponds to 3.8%.
- A test that is not passed does not prove that the presets sound the same. It only did not confirm a difference.
- When the presets have different output sample rates, every change goes through a short silence, but the pause and the display of the
  converter may still give the answer away. Such a result is for reference only.

## What happens to the player

- During a test, one item named ABX is inserted after the current track and repeated. The queue itself is not changed.
- After the test this item is removed, the repeat mode is restored, and the music continues where it was. If nothing was playing before,
  the player stays stopped at the start of the original track.
- After 10 minutes without use, or if the service ends unexpectedly, the player is handed back and stays stopped. If it is off the network
  at that moment, this is done when it returns.
- If the track is changed, the queue is cleared or the player joins a sync group during a test, the test ends at once and the player is
  left to its new use.
- A test needs two free places in the queue and does not start without them, because LMS would drop tracks from it.
- The volume is never changed.

## Resources

- When nobody uses it, the service ends and only a listening port remains. Opening the page starts it again.
- It can write only to `/var/cache/hifi-abx` and `/var/lib/hifi-abx`. Clips are deleted after use, and the rest of the file system is
  read-only to it.
- After 5 unexpected ends within 5 minutes it stays off. Running `install.sh` again enables it.
- Clips are prepared at the lowest priority with at most 2 GiB of memory. A test does not start with less than 2 GiB of free disk space.

## Development

```
python3 -m unittest discover -s addons/abx/tests
```

The texts are in English in the sources, and `hifi_abx/locale/zh_CN.json` holds the Chinese. The tests report a text that is missing there,
one that is no longer used, and names of built-in presets that differ from those of the console.
