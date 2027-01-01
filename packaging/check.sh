#!/bin/bash
# Tests packaging/out/app. Needs Docker; nothing in it changes the package.
#
#   packaging/check.sh                          what every program asks of the system, and a run in a bare Debian 10
#   packaging/check.sh <image with a full FFmpeg> [cpus]
#                                               also decodes one file of every kind with both FFmpegs and compares the bytes
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
app="$here/out/app"
oldest=debian:buster-slim  # glibc 2.28, the oldest that is supported
cpus=${2:-$(nproc)}; [ $# -ge 2 ] || [ "$cpus" -le 4 ] || cpus=4
box=(docker run --rm --network=none --user "$(id -u):$(id -g)" --cpus="$cpus" -v "$here/steps:/steps:ro" -w /tmp)

echo "== symbols and libraries"
"${box[@]}" -v "$app:/app:ro" quay.io/pypa/manylinux_2_28_x86_64@sha256:277f0f39fe27975b3e40beaab66f459089f574bd0429b84baa319052a9fada8a \
    python3.13 -I -B /steps/check_elf.py /app

echo "== run in $oldest, from a directory with a space in its name"
"${box[@]}" -v "$app:/some where/app:ro" -v "$here/../scripts:/scripts:ro" "$oldest" bash /steps/check_run.sh "/some where/app" /scripts

[ $# -gt 0 ] || exit 0
echo "== FFmpeg against the one in $1"
"${box[@]}" -v "$app:/app:ro" "$1" python3 -I -B /steps/check_ffmpeg.py /app/bin
