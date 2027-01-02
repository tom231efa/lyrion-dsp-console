# Compiles the engine, sox-dsd and the DSD decoder, prepares Python, collects the licences, and replaces /out/app.
set -euo pipefail
P=/cache/deps
file() { awk -F'\t' -v n="$1" '$1 == n { print "/cache/src/" $5 }' /packaging/sources.tsv; }
A=/tmp/app
mkdir -p $A/bin $A/lib /tmp/static
ln -s "$(g++ -print-file-name=libgomp.a)" /tmp/static/  # found before the shared one

echo "hyper-sinc, sox-dsd and dsd-plus"
# The flags of the project itself, for any processor with AVX2 and FMA instead of the machine at hand. With "-z x86-64-v3" the
# loader of glibc 2.33 and newer says so when the processor has less, instead of an illegal instruction later.
flags=(-O3 -march=x86-64-v3 -fopenmp -std=c++20 -fPIE -Wno-psabi -I$P/include
       -pie -s -L/tmp/static -L$P/lib -static-libstdc++ -static-libgcc -Wl,-z,relro,-z,now,-z,x86-64-v3)
# The start of hyper_sinc.cpp tells why "on".
g++ "${flags[@]}" -ffp-contract=on /src/hyper_sinc.cpp -o $A/bin/hyper-sinc -lfftw3_omp -lfftw3 -lsndfile -lm -lpthread -ldl & engine=$!
g++ "${flags[@]}" /src/sox_dsd.cpp $P/lib/sox-main.o -o $A/bin/sox-dsd -lsox -lm -lpthread -ldl
# The parts of the official Rust compiler that this takes. Its own linker stays out, as it does not know "-z x86-64-v3".
mkdir /tmp/rust /tmp/unwind
tar xf "$(file rustc)" -C /tmp/rust --strip-components=1 --no-same-owner --wildcards '*/rustc/bin/rustc' '*/rustc/lib/lib*' '*/COPYRIGHT-library.html'
tar xf "$(file rust-std)" -C /tmp/rust --strip-components=1 --no-same-owner --wildcards '*/LICENSE-*' '*/lib/rustlib/*'
mv /tmp/rust/rust-std-*/lib/rustlib /tmp/rust/rustc/lib/
ln -s "$(g++ -print-file-name=libgcc_eh.a)" /tmp/unwind/libgcc_s.a  # again found before the shared one
/tmp/rust/rustc/bin/rustc --edition 2024 -C opt-level=3 -C target-cpu=x86-64-v3 -C codegen-units=1 -C panic=abort -C strip=symbols \
    -C linker-features=-lld -L /tmp/unwind -C link-arg=-Wl,-z,x86-64-v3 /src/dsd_plus/main.rs -o $A/bin/dsd-plus
wait $engine
strip -o $A/bin/ffmpeg $P/bin/ffmpeg
strip -o $A/bin/ffprobe $P/bin/ffprobe
strip -o $A/lib/libmysofa.so.1 $P/lib/libmysofa.so.1

echo "Python"
tar xf "$(file cpython)" -C $A --no-same-owner
$A/python/bin/python3 -I -B -m pip --disable-pip-version-check install --quiet --no-index --find-links /cache/wheels --require-hashes --no-deps \
    --no-compile --requirement /packaging/python-requirements.txt
mkdir /tmp/pbs /tmp/cpython
tar xf "$(file python-build-standalone)" -C /tmp/pbs --strip-components=1
tar xf "$(file cpython-source)" -C /tmp/cpython --strip-components=1
$A/python/bin/python3 -I -B /packaging/steps/licences.py /packaging/sources.tsv $P/licenses /tmp/rust /tmp/pbs /tmp/cpython /packaging/python-requirements.txt /cache/wheels $A
$A/python/bin/python3 -I -B /packaging/steps/notices.py /tmp/cpython Include Modules Objects Parser Python > $A/licenses/cpython/NOTICES

# Without the terminal, Tk, Berkeley DB, pip, and what only serves to compile or test. No symbolic links: LMS may not unpack them.
cd $A/python
cp --remove-destination "$(readlink -f bin/python3)" /tmp/python3
rm -rf bin include share lib/libpython3* lib/libncurses* lib/libtcl* lib/pkgconfig lib/itcl* lib/tcl* lib/tk* lib/thread*
install -D /tmp/python3 bin/python3
cd lib/python3.13
rm -rf idlelib tkinter turtledemo turtle.py ensurepip pydoc_data curses dbm _pyrepl config-3.13-* site-packages/pip site-packages/pip-*
rm -f lib-dynload/{_tkinter,_curses,_curses_panel,readline,_dbm,xxsubtype,_xxtestfuzz}.*
cd site-packages
rm -rf numpy/f2py numpy/_core/include numpy/_core/lib numpy/random/lib numpy/_pyinstaller
rm -f multidict/_testcapi.* numpy/_core/{_simd,_multiarray_tests,_umath_tests,_operand_flag_tests,_rational_tests,_struct_ufunc_tests}.*
find .. -depth \( -name __pycache__ -o -name tests -o -name .hash -o -name licenses \) -exec rm -r {} +
find . \( -name '*.pyi' -o -name '*.pyx' -o -name '*.pxd' -o -name '*.c' -o -name '*.h' -o -name RECORD -o -name REQUESTED -o -name INSTALLER \) -delete

find . -name '*.so' -not -path './numpy*' -exec strip {} +  # numpy brings next to nothing here
strip ../lib-dynload/*.so $A/python/bin/python3

chmod -R u=rwX,go=rX $A
find $A -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
[ -z "$(find $A -type l)" ] || { echo "symbolic links are left:"; find $A -type l; exit 1; }
rm -rf /out/app
cp -r --preserve=mode,timestamps $A /out/
du -sh /out/app/* /out/app
