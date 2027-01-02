"""licences.py <sources.tsv> <licence texts of the libraries> <Rust> <source of python-build-standalone> <source of CPython> <python-requirements.txt> <wheels> <app>
Puts the licence texts of everything in the package into <app>/licenses, and a list of the parts into components.tsv."""
import email
import hashlib
import json
from pathlib import Path
import shutil
import sys
import zipfile

sources, texts, rust, pbs, cpython, requirements, wheels, app = map(Path, sys.argv[1:])
out = app / "licenses"
rows = []


def add(name, version, licence, url, sha256, part_of):
    if not any((out / name).iterdir()):
        sys.exit(f"no licence text for {name}")
    rows.append((name, version, licence, url, sha256, part_of))


users = {
    "fftw": "bin/hyper-sinc", "libsndfile": "bin/hyper-sinc", "libsndfile-patches": "bin/hyper-sinc", "soxr": "bin/ffmpeg, bin/ffprobe",
    "lame": "bin/ffmpeg, bin/ffprobe", "ffmpeg": "bin/ffmpeg, bin/ffprobe",
    "sox": "bin/sox-dsd", "zlib": "lib/libmysofa.so.1", "libmysofa": "lib/libmysofa.so.1", "cpython": "python",
    "rust-std": "bin/dsd-plus",
}
shutil.copytree(texts, out)
gcc = (out / "gcc-runtime/version").read_text().strip()
(out / "gcc-runtime/version").unlink()
python = app / "python/lib/python3.13"
(out / "cpython").mkdir()
shutil.copy(python / "LICENSE.txt", out / "cpython")
shutil.copy(cpython / "Doc/license.rst", out / "cpython")
(out / "rust-std").mkdir()
for text in ("LICENSE-MIT", "LICENSE-APACHE", "rustc/share/doc/rust/COPYRIGHT-library.html"):
    shutil.copy(rust / text, out / "rust-std")
for line in sources.read_text().splitlines():
    name, version, licence, sha256, _, url, shipped, *_ = line.split("\t")
    if shipped == "yes":
        add(name, version, licence, url, sha256, users[name])
add("gcc-runtime", gcc, "GPL-3.0-or-later WITH GCC-exception-3.1", "https://gcc.gnu.org/ as gcc-toolset-14 of AlmaLinux 8: libstdc++, libgcc, libgomp", "part of the pinned build image",
    "bin/hyper-sinc, bin/dsd-plus, bin/sox-dsd")

# What python-build-standalone links into the parts of CPython that are kept
linked = json.loads((pbs / "pythonbuild/downloads.json").read_text())
for name in ("bzip2", "expat", "libffi", "mpdecimal", "openssl-3.5", "sqlite", "uuid", "xz", "zlib"):
    part = linked[name]
    folder = "python-" + name
    (out / folder).mkdir()
    shutil.copy(pbs / part["license_file"], out / folder)
    add(folder, part["version"], " AND ".join(part["licenses"]) or "blessing (public domain)", part["url"], part["sha256"], "python")

wanted = requirements.read_text()
for wheel in sorted(wheels.glob("*.whl")):
    sha256 = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if sha256 not in wanted:  # left in the cache from an earlier version
        continue
    with zipfile.ZipFile(wheel) as z:
        info = next(n for n in z.namelist() if n.endswith(".dist-info/METADATA"))
        meta = email.message_from_bytes(z.read(info))
        name = meta["Name"].lower()
        prefix = info.removesuffix("METADATA")
        for member in z.namelist():
            inside = member.removeprefix(prefix)
            if member.startswith(prefix) and not member.endswith("/") and ("licen" in inside.lower() or "notice" in inside.lower()):
                target = out / name / inside.removeprefix("licenses/").replace("/", "__")
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(z.read(member))
    tag, version = wheel.stem.split("-")[2], meta["Version"]
    url = f"https://files.pythonhosted.org/packages/{tag}/{name[0]}/{name}/{wheel.name}"
    add(name, version, meta["License-Expression"] or meta["License"], url, sha256, "python")

head = ("component", "version", "licence", "source", "sha256", "part of")
(out / "components.tsv").write_text("".join("\t".join(r) + "\n" for r in [head, *rows]))
