# Static libraries for the engine, FFmpeg, SoX and libmysofa, from the sources in the cache into /cache/deps.
set -euo pipefail
key=$(cat /packaging/sources.tsv /packaging/steps/{deps.sh,notices.py} /packaging/notices/*/* <(echo "$IMAGE") | sha256sum)
[ "$(cat /cache/deps/key 2>/dev/null)" = "$key" ] && { echo "libraries and FFmpeg: from the cache"; exit; }
rm -rf /cache/deps
P=/tmp/prefix
export PATH=$P/bin:$PATH PKG_CONFIG_PATH=$P/lib/pkgconfig

file() { awk -F'\t' -v n="$1" '$1 == n { print "/cache/src/" $5 }' /packaging/sources.tsv; }
unpack() { mkdir "/tmp/$1"; tar xf "$(file "$1")" -C "/tmp/$1" --strip-components=1 --no-same-owner "${@:2}"; cd "/tmp/$1"; }
quiet() { "$@" >"/tmp/log" 2>&1 || { tail -n 60 /tmp/log; echo "failed: $*"; exit 1; }; }
cmake_lib() { # <directory> <options...>   for the baseline x86-64: these libraries choose their faster code themselves
    quiet cmake -S "$1" -B build -DCMAKE_INSTALL_PREFIX=$P -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
        -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DCMAKE_POLICY_VERSION_MINIMUM=3.5 "${@:2}"
    quiet cmake --build build -j "$JOBS"
    quiet cmake --install build
}

(echo nasm; unpack nasm; quiet ./configure --prefix=$P; quiet make -j "$JOBS"; quiet make install)

(echo fftw; unpack fftw
 # The planner takes the fastest codelets the processor has. The flags are those FFTW sets itself, without -mtune=native.
 quiet ./configure --prefix=$P --disable-shared --enable-static --with-pic --disable-fortran --disable-doc --enable-openmp \
     --enable-sse2 --enable-avx --enable-avx2 CFLAGS="-O3 -fomit-frame-pointer -fstrict-aliasing -fno-schedule-insns"
 quiet make -j "$JOBS"; quiet make install)

(echo libsndfile; unpack libsndfile-patches; unpack libsndfile
 # There has been no release since 2023. These are the security fixes Debian 13 ships.
 while read -r patch; do quiet patch -p1 -i "/tmp/libsndfile-patches/patches/$patch"; done < /tmp/libsndfile-patches/patches/series
 cmake_lib . -DENABLE_EXTERNAL_LIBS=OFF -DENABLE_MPEG=OFF -DBUILD_PROGRAMS=OFF -DBUILD_EXAMPLES=OFF -DBUILD_TESTING=OFF -DENABLE_CPACK=OFF)

(echo soxr; unpack soxr
 cmake_lib . -DBUILD_TESTS=OFF -DBUILD_EXAMPLES=OFF -DWITH_LSR_BINDINGS=OFF -DWITH_OPENMP=OFF)

(echo lame; unpack lame
 quiet ./configure --prefix=$P --disable-shared --enable-static --with-pic --disable-frontend --disable-decoder --disable-gtktest
 quiet make -j "$JOBS"; quiet make install)

(echo zlib; unpack zlib; export CFLAGS="-O3 -fPIC"; quiet ./configure --static --prefix=$P; quiet make -j "$JOBS" libz.a; quiet make install)

(echo libmysofa; unpack libmysofa --exclude='*/share/*' --exclude='*/tests/*.*'  # the archive is mostly test data
 quiet cmake -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTS=OFF -DBUILD_STATIC_LIBS=OFF -DZLIB_INCLUDE_DIR=$P/include -DZLIB_LIBRARY=$P/lib/libz.a \
     -DCMAKE_SHARED_LINKER_FLAGS="-Wl,--exclude-libs,ALL -Wl,-z,relro,-z,now"
 quiet cmake --build build -j "$JOBS"
 cp -L build/src/libmysofa.so.1 $P/lib/)

(echo ffmpeg; unpack ffmpeg
 join() { local IFS=,; echo "$*"; }
 decoders=(flac alac wavpack aac dst dsd_lsbf dsd_msbf dsd_lsbf_planar dsd_msbf_planar 'pcm_*')
 demuxers=(flac wav w64 aiff mov wv dsf iff nut 'pcm_*')
 encoders=(flac libmp3lame 'pcm_[sf]*')
 muxers=(flac mp3 nut null 'pcm_[sf]*')
 filters=(adeclip aformat amerge ametadata anull aresample asetnsamples asetpts asplit astats atrim biquad ebur128 pan volume)
 protocols=(file pipe fd concatf data subfile)  # nothing that reaches the network
 quiet ./configure --prefix=$P --toolchain=hardened --pkg-config-flags=--static --extra-cflags="-I$P/include" --extra-ldflags="-L$P/lib" --extra-libs=-lm \
     --disable-autodetect --disable-everything --disable-doc --disable-debug --disable-ffplay --disable-network \
     --disable-avdevice --disable-swscale --disable-postproc --enable-libsoxr --enable-libmp3lame \
     --enable-decoder="$(join "${decoders[@]}")" --enable-demuxer="$(join "${demuxers[@]}")" --enable-parser=flac \
     --enable-encoder="$(join "${encoders[@]}")" --enable-muxer="$(join "${muxers[@]}")" \
     --enable-filter="$(join "${filters[@]}")" --enable-protocol="$(join "${protocols[@]}")"
 quiet make -j "$JOBS"; quiet make install)

(echo sox; unpack sox
 # The SoX of LMS makes DSD too, but far more slowly: DSD256 would not keep up with playback. This one reads and writes raw samples,
 # DSF and DSDIFF without other libraries. Its results are the same to the last bit as long as FMA may be used.
 quiet autoreconf -i
 without=()
 for format in oggvorbis opus flac amrwb amrnb wavpack sndio coreaudio alsa ao pulseaudio waveaudio sndfile oss sunaudio mp3 gsm lpc10; do
     without+=("--with-$format=no")
 done
 for part in magic png ladspa mad id3tag lame twolame libltdl; do without+=("--without-$part"); done
 quiet ./configure --disable-shared --enable-static "${without[@]}" CFLAGS="-O3 -march=x86-64-v3 -fPIE"
 grep -q "^OPENMP_CFLAGS='-fopenmp'" config.log  # or threads would quietly share its tables without a lock
 for folder in libgsm lpc10; do quiet make -j "$JOBS" -C "$folder"; done
 quiet make -j "$JOBS" -C src libsox.la sox.o
 # What src/sox_dsd.cpp takes: the library, and the program with another name for its main()
 cp src/sox.h $P/include/; cp src/.libs/libsox.a $P/lib/
 objcopy --redefine-sym main=sox_main src/sox.o $P/lib/sox-main.o)

mkdir -p $P/licenses/gcc-runtime
cp /usr/share/licenses/gcc/COPYING3 /usr/share/licenses/gcc/COPYING.RUNTIME $P/licenses/gcc-runtime/
rpm -q --qf '%{VERSION}-%{RELEASE}\n' gcc-toolset-14-gcc > $P/licenses/gcc-runtime/version
texts() { mkdir -p "$P/licenses/$1"; (cd "/tmp/$1"; cp "${@:2}" "$P/licenses/$1/"); }
texts fftw COPYING COPYRIGHT
texts libsndfile COPYING AUTHORS src/GSM610/COPYRIGHT
texts libsndfile-patches copyright
texts soxr LICENCE COPYING.LGPL AUTHORS
texts lame COPYING LICENSE
texts sox LICENSE.GPL LICENSE.LGPL AUTHORS ../libsndfile/src/GSM610/COPYRIGHT  # which its copy of libgsm refers to, but lacks
texts zlib LICENSE
texts libmysofa LICENSE
texts ffmpeg LICENSE.md COPYING.LGPLv2.1 CREDITS
for name in fftw libsndfile soxr lame sox libmysofa ffmpeg; do
    python3.13 -I -B /packaging/steps/notices.py "/tmp/$name" > "$P/licenses/$name/NOTICES"
done
cp /packaging/notices/ffmpeg/* $P/licenses/ffmpeg/  # FFmpeg names these works and their licence, but does not bring its text

rm -rf $P/share $P/bin/nasm $P/bin/ndisasm
cp -r $P /cache/deps
echo "$key" > /cache/deps/key
