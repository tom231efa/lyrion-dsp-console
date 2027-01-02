#!/bin/bash
# Builds the native programs and the Python runtime of the plug-in into packaging/out/app.
#
#   packaging/build.sh [jobs]        8 jobs unless told otherwise; needs only Docker
#   packaging/build.sh <jobs> deps   only what is kept in cache/
#
#   out/app/bin/       hyper-sinc, dsd-plus, sox-dsd, ffmpeg, ffprobe: x86-64-v3 (AVX2, FMA, BMI2), glibc 2.28 or newer, no other library
#   out/app/lib/       libmysofa.so.1, which the import of SOFA files loads
#   out/app/python/    CPython with aiohttp and numpy; can be moved anywhere, start it as python/bin/python3 -I
#   out/app/licenses/  licence texts, and components.tsv with version, source, SHA-256 and licence of every part
#
# Everything runs in the official PyPA image, pinned by digest. sources.tsv and python-requirements.txt name every download with
# its SHA-256. Downloads stay in cache/, so only the first build uses the network; libraries and FFmpeg are kept in cache/deps until
# their versions or steps/deps.sh change. hyper-sinc, sox-dsd and dsd-plus are compiled from ../src every time.
# The same inputs give the same files. check.sh tests the result.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
image=quay.io/pypa/manylinux_2_28_x86_64@sha256:277f0f39fe27975b3e40beaab66f459089f574bd0429b84baa319052a9fada8a
mkdir -p "$here/cache" "$here/out"

step() { # <network> <script> [argument]
    docker run --rm --network="$1" --user "$(id -u):$(id -g)" -e HOME=/tmp -e JOBS="${jobs}" -e IMAGE="$image" -e SOURCE_DATE_EPOCH=1767225600 \
        -v "$here:/packaging:ro" -v "$here/../src:/src:ro" -v "$here/cache:/cache" -v "$here/out:/out" -w /tmp \
        "$image" nice bash "/packaging/steps/$2" "${@:3}"
}
jobs=${1:-8}

step none fetch.sh check || step bridge fetch.sh
step none deps.sh
[ "${2-}" = deps ] || step none app.sh
