"""check_ffmpeg.py <directory of our FFmpeg>: makes one file of every input kind with the FFmpeg of the system, and lets both decode and
convert it with the command lines of scripts/. Everything has to be the same, byte for byte."""
from pathlib import Path
import re
import struct
import subprocess
import sys

import numpy as np

ours, theirs, box = sys.argv[1], "/usr/bin", Path("/tmp/kinds")
box.mkdir()
noise = "aevalsrc=exprs='0.4*sin(2*PI*441*t)+0.2*random(0)-0.1|0.3*sin(2*PI*997*t)+0.2*random(1)-0.1':d=2:s="
six = ["-af", "pan=5.1|c0=c0|c1=c1|c2=c0|c3=c1|c4=c0|c5=c1"]
cover = ["-f", "lavfi", "-i", "testsrc=s=1200x1200:d=0.04", "-map", "0", "-map", "1", "-c:v", "png", "-disposition:v", "attached_pic"]
KINDS = {
    "flac16.flac": (44100, "-sample_fmt", "s16"), "flac24.flac": (768000, "-sample_fmt", "s32"), "flac-six.flac": (48000, *six, "-sample_fmt", "s16"),
    "flac-cover.flac": (44100, *cover, "-sample_fmt", "s16"), "alac16.m4a": (44100, "-c:a", "alac", "-sample_fmt", "s16p"),
    "alac24.m4a": (96000, *cover, "-c:a", "alac", "-sample_fmt", "s32p"), "alac-six.m4a": (48000, *six, "-c:a", "alac"), "aac.m4a": (44100, "-c:a", "aac"),
    **{f"wavpack-{f}.wv": (88200, "-c:a", "wavpack", "-sample_fmt", f) for f in ("u8p", "s16p", "s32p", "fltp")},
    **{f"wav-{f}.wav": (48000, "-c:a", "pcm_" + f) for f in ("u8", "s16le", "s24le", "s32le", "f32le", "f64le", "alaw", "mulaw")},
    "wav-six.wav": (48000, *six, "-c:a", "pcm_s24le"), "mono.wav": (44100, "-ac", "1", "-c:a", "pcm_s16le"),
    "rf64.wav": (48000, "-c:a", "pcm_s24le", "-rf64", "always"), "wave64.w64": (48000, "-c:a", "pcm_s24le"),
    **{f"aiff-{f}.aiff": (48000, "-c:a", "pcm_" + f) for f in ("s8", "s16be", "s24be", "s32be", "s16le", "f32be", "f64be")},
}
for name, (rate, *options) in KINDS.items():
    inputs, rest = (options[:4], options[4:]) if options[0] == "-f" else ([], options)
    subprocess.run([f"{theirs}/ffmpeg", "-v", "error", "-f", "lavfi", "-i", noise + str(rate), *inputs, *rest, box / name], check=True)


def one_bit(frames, rate, channels):
    """Second-order modulator."""
    out, a, b = np.empty((frames, channels), np.uint8), np.zeros(channels), np.zeros(channels)
    wave = 0.3 * np.sin(2 * np.pi * np.outer(np.arange(frames) / rate, 997 + 300 * np.arange(channels)))
    for k in range(frames):
        out[k] = b >= 0
        a += wave[k] - (2.0 * out[k] - 1)
        b += a - 0.5 * (2.0 * out[k] - 1)
    return out


for rate, channels in ((2822400, 2), (5644800, 2), (3072000, 1)):
    bits = one_bit(4096 * 8 * 12, rate, channels)
    count, packed = len(bits), np.packbits(bits, axis=0, bitorder="little")
    body = b"".join(packed[k:k + 4096, c].tobytes() for k in range(0, len(packed), 4096) for c in range(channels))
    fmt = b"fmt " + struct.pack("<QIIIIIIQII", 52, 1, 0, channels, channels, rate, 1, count, 4096, 0)
    data = b"data" + struct.pack("<Q", 12 + len(body)) + body
    (box / f"{rate}-{channels}.dsf").write_bytes(b"DSD " + struct.pack("<QQQ", 28, 28 + len(fmt) + len(data), 0) + fmt + data)
    chunk = lambda name, inside: name + struct.pack(">Q", len(inside)) + inside + b"\0" * (len(inside) & 1)
    layout = chunk(b"FS  ", struct.pack(">I", rate)) + chunk(b"CHNL", struct.pack(">H", channels) + (b"SLFTSRGT" if channels == 2 else b"C000"))
    form = b"DSD " + chunk(b"FVER", b"\1\5\0\0") + chunk(b"PROP", b"SND " + layout + chunk(b"CMPR", b"DSD \x0enot compressed\0"))
    form += chunk(b"DSD ", np.packbits(bits, axis=0).tobytes())
    (box / f"{rate}-{channels}.dff").write_bytes(b"FRM8" + struct.pack(">Q", len(form)) + form)

runs, bad = 0, 0


def both(program, *args, given=b""):
    global runs, bad
    a, b = (subprocess.run([f"{place}/{program}", "-v", "error", *args], input=given, capture_output=True) for place in (ours, theirs))
    said = [re.sub(r" @ 0x[0-9a-f]+", "", r.stderr.decode(errors="replace")) for r in (a, b)]
    runs += 1
    if (a.returncode, a.stdout, said[0]) != (b.returncode, b.stdout, said[1]) or b.returncode or not b.stdout:
        bad += 1
        print("DIFFERENT:", program, *args, "\n ", a.returncode, len(a.stdout), said[0], "\n ", b.returncode, len(b.stdout), said[1])


for path in sorted([*box.iterdir(), *map(Path, sys.argv[2:])]):
    dsd = path.suffix in (".dsf", ".dff")
    source = ("-i", path, "-map", "0:a:0")
    both("ffmpeg", *source, "-f", "s32le", "-")
    both("ffmpeg", *source, "-ar", "176400" if dsd else "32000", "-ac", "2", "-f", "s32le", "-")
    both("ffmpeg", "-ss", "0.05", *source, "-af", "atrim=start_sample=100:end_sample=3000,asetpts=N/SR/TB,volume=-6dB", "-ac", "2", "-f", "s32le", "-")
    both("ffmpeg", *source, "-af", "pan=stereo|c0=c0|c1=c0", "-c:a", "pcm_s32le", "-f", "nut", "-")
    both("ffmpeg", *source, "-ar", "96000", "-c:a", "flac", "-compression_level", "0", "-f", "flac", "-")
    if not dsd:
        repair = "adeclip=m=s:w=20:o=75:a=2:t=10,aresample=88200:resampler=soxr:precision=28"
        both("ffmpeg", *source, "-af", repair, "-ac", "2", "-c:a", "pcm_f32le", "-f", "f32le", "-")
    both("ffprobe", "-select_streams", "a:0", "-show_entries",
         "format=format_name,duration:stream=sample_rate,channels,codec_name:format_tags:stream_tags", "-of", "json", path)
sound = (np.random.default_rng(1).standard_normal((88200, 2)) * 2**28).astype("<i4").tobytes()
raw = ("-f", "s32le", "-ar", "192000", "-ac", "2", "-i", "-")
for kind in ("s8", "s16be", "s24be", "s32be", "s16le", "s24le"):
    both("ffmpeg", *raw, "-ac", "1", "-f", kind, "-", given=sound)
for rate in (8000, 22050, 44100, 48000):
    both("ffmpeg", *raw, "-ar", str(rate), "-ac", "2", "-c:a", "libmp3lame", "-b:a", "320k", "-f", "mp3", "-", given=sound)
(box / "pair").write_bytes(sound[:600000])
one = ("-f", "s24le", "-ar", "192000", "-ac", "2", "-i", box / "pair")
merged = "[0:a][1:a][2:a]amerge=inputs=3,pan=5.1|c0=1.0*c0|c1=1.0*c1|c2=1.0*c2|c3=0*c0|c4=1.0*c4|c5=1.0*c5"
both("ffmpeg", *one, *one, *one, "-filter_complex", merged, "-c:a", "flac", "-compression_level", "0", "-f", "flac", "-")
mixed = "aformat=sample_fmts=dblp,pan=stereo|c0=1.0*c4+0.7071067811865476*c2|c1=1.0*c5+0.7071067811865476*c2"
both("ffmpeg", "-i", box / "flac-six.flac", "-af", mixed, "-ac", "2", "-f", "f32le", "-")
print(f"{len(list(box.iterdir()))} files, {runs} runs of each, different: {bad or 'none'}")
sys.exit(bool(bad))
