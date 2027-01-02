# check_run.sh <app> <scripts>   starts every program once, in a system without any of our libraries
set -euo pipefail
app=$1 scripts=$2
python() { "$app/python/bin/python3" -I "$@"; }

python - "$app" <<'P'
import ctypes, hashlib, json, sqlite3, ssl, sys, urllib.request, uuid, zlib
import aiohttp, numpy, yaml
from aiohttp import _http_parser, _http_writer, web
from aiohttp._websocket import mask, reader_c
from frozenlist import _frozenlist
from multidict import _multidict
from propcache import _helpers_c
from yarl import _quoting_c
assert sys.prefix.startswith(sys.argv[1]), sys.prefix
db = sqlite3.connect("/tmp/x.sqlite")
assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
assert yaml.safe_load(yaml.safe_dump({"devices": {"samplerate": 44100}}))["devices"]["samplerate"] == 44100
assert numpy.allclose(numpy.linalg.norm(numpy.eye(3) @ numpy.ones(3)), 3**.5)
version = [ctypes.c_int() for _ in range(3)]
ctypes.CDLL(sys.argv[1] + "/lib/libmysofa.so.1").mysofa_getversion(*map(ctypes.byref, version))
listed = dict(line.split("\t")[:2] for line in open(sys.argv[1] + "/licenses/components.tsv"))
import decimal, pyexpat
real = {"python-openssl-3.5": ssl.OPENSSL_VERSION.split()[1], "python-zlib": zlib.ZLIB_RUNTIME_VERSION, "python-mpdecimal": decimal.__libmpdec_version__,
        "python-expat": pyexpat.EXPAT_VERSION.removeprefix("expat_"), "numpy": numpy.__version__, "aiohttp": aiohttp.__version__,
        "python-sqlite": "%d%02d%02d00" % sqlite3.sqlite_version_info}
assert all(listed[k] == v for k, v in real.items()), (listed, real)
print("Python", sys.version.split()[0], "with aiohttp", aiohttp.__version__, "numpy", numpy.__version__, "SQLite", sqlite3.sqlite_version, ssl.OPENSSL_VERSION,
      "libmysofa", ".".join(str(v.value) for v in version))
P
while read -r part files; do
    for file in $files; do
        grep -qE "(^|, )[^ ,]*\b$file[:,]" "$app/licenses/$part/NOTICES" || { echo "the notice in $file of $part is missing"; exit 1; }
    done
done <<'N'
fftw cycle.h
libsndfile g72x.c alac_decoder.c gsm_create.c
soxr pffft.c
libmysofa kdtree.c speex_resampler.c
ffmpeg avsscanf.c oggparsevorbis.c x86inc.asm
sox g711.c prc.c raw.c fft4g.c gsm_create.c synth.c
cpython Hacl_Hash_SHA3.c mimalloc.h
N
for text in dsd2pcm sha2; do grep -q "Redistributions in binary form" "$app/licenses/ffmpeg/$text.txt"; done
for program in ffmpeg ffprobe; do "$app/bin/$program" -version | head -1; done

cd /tmp
python -c "
import math, struct, sys
sys.stdout.buffer.write(b''.join(struct.pack('<2i', *[int(2**30 * math.sin(k * w)) for w in (.06, .1)]) for k in range(44100)))" > tone.s32
"$app/bin/hyper-sinc" --in-rate 44100 --ratio 4 --taps 262144 --window wta --voicing wta-warm-iir --out-bits 32 --threads 2 --cache-dir /tmp/cache < tone.s32 > out.s32
"$app/bin/ffmpeg" -v error -f s32le -ar 176400 -ac 2 -i out.s32 -c:a flac -f flac - > out.flac
python - <<'P'
import struct
bits = b"\x69" * (4096 * 2 * 20)  # silence
fmt = b"fmt " + struct.pack("<QIIIIIIQII", 52, 1, 0, 2, 2, 2822400, 1, len(bits) * 4, 4096, 0)
data = b"data" + struct.pack("<Q", 12 + len(bits)) + bits
open("x.dsf", "wb").write(b"DSD " + struct.pack("<QQQ", 28, 28 + len(fmt) + len(data), 0) + fmt + data)
P
"$app/bin/dsd-plus" x.dsf --mode dsd-30k --rate 176400 > dsd.s32
"$app/bin/sox-dsd" modulate 176400 32 11289600 clans-7 0 new.dsf < out.s32  # as the pipeline starts it, and what SoX itself makes of the same
"$app/bin/sox-dsd" -q -t raw -r 176400 -e signed-integer -b 32 -c 2 -L out.s32 sox.dsf rate -v -s 11289600 sdm -f clans-7
"$app/bin/sox-dsd" decode 176400 new.dsf > new.s32
"$app/bin/sox-dsd" -q new.dsf -t raw -e signed-integer -b 32 -c 2 -L sox.s32 gain -6.0 rate -v -s 176400
cmp new.dsf sox.dsf
cmp new.s32 sox.s32
"$app/bin/hyper-sinc" --in-rate 44100 --ratio 4 --taps 262144 --dsd 11289600 --threads 2 --cache-dir /tmp/cache < tone.s32 > own.dsf  # the modulator of the engine
cmp -n 92 new.dsf own.dsf  # the same head, and so the same length
mkdir plugin
ln -s "$app/python" "$scripts" plugin
HIFI_DSP_BIN="$app/bin" PATH="$app/bin:$PATH" "$app/python/bin/python3" -ISB - <<'P'  # as the plug-in starts the pipeline
import os, subprocess, sys
sys.path.insert(0, "/tmp/plugin/scripts")
from hifi_pipeline import constants, discrete, effect_resolver
from hifi_pipeline.camilla import room_of
from hifi_pipeline.room_file import why_not
open("camilladsp", "w").write("#!/bin/sh\ncat $3 > asked\nexec cat\n")
os.chmod("camilladsp", 0o755)
constants.CAMILLADSP, constants.CACHE_DIR = "/tmp/camilladsp", "/tmp/cache"
open("c.yml", "w").write("devices:\n  samplerate: 44100\npipeline: []\n")
room, why = room_of("c.yml", 96000)
assert "samplerate: 96000" in open("asked").read() and why_not(room) == "", (room, why)
open("c.yml", "w").write("devices: [")
assert room_of("c.yml") == ("", "cannot be used (ParserError)"), room_of("c.yml")
assert why_not("c.yml") == "cannot be read", why_not("c.yml")
tape = effect_resolver.resolve_active_effects({"analog_tape": {"enabled": True}}, constants.FALLBACK_EFFECTS, "", "", False, 44100, False)
assert "--tape" in effect_resolver.build_hyper_sinc_cmd(tape, "p", 44100, 44100, 1, 32, "wav", -3.0), tape
pairs = [open("out.s32", "rb") for _ in range(4)]  # four pairs of channels become one file
merge = discrete._merge_cmd(176400, 24, list(discrete.PAIRS), [pair.fileno() for pair in pairs], 8, set(sum(discrete.PAIRS, ())))
subprocess.run(merge, stdout=open("eight.flac", "wb"), pass_fds=[pair.fileno() for pair in pairs], check=True)
P
"$app/bin/ffprobe" -v error -show_entries stream=codec_name,sample_rate -of csv=p=0 out.flac
[ "$("$app/bin/ffprobe" -v error -show_entries stream=codec_name,channel_layout -of csv=p=0 eight.flac)" = flac,7.1 ]
sizes=$(stat -c %s out.s32 dsd.s32 new.dsf own.dsf | tr '\n' ' ')
[ "$sizes" = "1411200 327680 2826332 2826332 " ] && echo "engine, DSD decoder, encoder and both modulators: ok" || { echo "unexpected lengths: $sizes"; exit 1; }
