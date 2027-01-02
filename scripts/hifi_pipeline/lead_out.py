"""Run as a script: python3 -I lead_out.py <fd> <ticket> <note> <command...>

Waits until every holder of the other end of <fd> has closed it, which is when the track has been decoded to its end.
Then claims the ticket and hands over the output of the command, the start of the next track. Ends without output when
nothing follows directly after all: the plugin has taken the ticket away, the track would sound different if it were
converted now, or the next track cannot be decoded in time. The track then plays its decay itself. An empty <ticket> has
been claimed already. <note> is what note() returns.

With more than two channels there is an engine for each pair of them. <fd> is then a list with commas, in which the ends
of their pipes follow, and there are as many commands, with NEXT between them. All the engines get their part, or none.
They keep pace with each other, so none of them may have to wait until another one has taken its part.
"""

from dataclasses import asdict
import json
import os
import signal
import subprocess
import sys
import threading

PATIENCE_SEC = 5.0  # for about one second of audio; meanwhile the player lives on its buffer
NEXT = "\x1f"


def note(settings, track: str, kind: tuple) -> str:
    """What still_as_noted() has to know about a conversion that begins with these settings."""
    from . import constants
    from .settings import sound_of

    places = {name: value for name, value in vars(constants).items() if name.isupper() and isinstance(value, str)}
    return json.dumps([places, asdict(settings.order), track, sound_of(settings, track, kind)])


def still_as_noted(noted: str) -> bool:
    """Whether the settings, the filters and the file are still what they were, as far as that can be heard."""
    places, order, track, sound = json.loads(noted)
    from hifi_pipeline import constants

    tell, constants.tell = constants.tell, lambda text: None  # the track itself has said what there is to say about its files
    try:
        from hifi_pipeline.probe import probe_audio_meta_with_channels
        from hifi_pipeline.settings import Order, Settings, sound_of

        vars(constants).update(places)
        rate, preemph, is_dst, fmt, _samples, _be, ok, channels = probe_audio_meta_with_channels(track, "")
        return ok and sound_of(Settings.read(Order(**order)), track, (rate, fmt, preemph, is_dst, channels)) == sound
    except Exception as exc:  # whatever is wrong with the settings now, the track can still play its own decay
        tell(f"not running into the next track: {exc}")
        return False
    finally:
        constants.tell = tell


def rename(old: str, new: str) -> bool:
    try:
        os.rename(old, new)
        return True
    except OSError:
        return False


def output_of(cmd: list[str]) -> bytes:
    try:
        decoder = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    except OSError as exc:
        from hifi_pipeline.constants import tell

        tell(f"cannot decode the next track: {exc}")
        return b""
    try:
        audio = decoder.communicate(timeout=PATIENCE_SEC)[0]
        return audio if decoder.returncode == 0 else b""
    except subprocess.TimeoutExpired:
        return b""
    finally:
        if decoder.returncode is None:
            decoder.kill()
            decoder.stdout.close()
            try:
                decoder.wait(timeout=0.02)
            except subprocess.TimeoutExpired:
                pass  # A drive that does not answer must never hold up the player.


def hand_over(out: int, audio: bytes) -> bool:
    left = memoryview(audio)
    try:
        while left:
            left = left[os.write(out, left):]
        return True
    except OSError:
        return False


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))  # takes the decoder along
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    (fd, *outs), ticket, noted = map(int, sys.argv[1].split(",")), *sys.argv[2:4]
    cmds: list[list[str]] = [[]]
    for word in sys.argv[4:]:
        if word == NEXT:
            cmds.append([])
        else:
            cmds[-1].append(word)
    while os.read(fd, 4096):
        pass
    os.close(fd)
    if ticket and not (still_as_noted(noted) and rename(ticket, ticket + ".claimed")):
        return 0
    parts: list[bytes] = []
    for cmd in cmds:
        audio = output_of(cmd)
        if len(audio) < 8 or len(audio) % 4:  # not whole samples of at least two channels
            break
        parts.append(audio)
    joined = len(parts) == len(cmds) and (bool(outs) or hand_over(1, parts[0]))
    if ticket:
        # The engine goes on when this process ends, so the next conversion cannot start before the name is right.
        rename(ticket + ".claimed", ticket + (".done" if joined else ".off"))

    def give(out: int, audio: bytes) -> None:
        if not hand_over(out, audio):
            rename(ticket + ".done", ticket + ".off")
        os.close(out)  # and this engine goes on

    for out, audio in zip(outs, parts if joined else ()):
        threading.Thread(target=give, args=(out, audio)).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
