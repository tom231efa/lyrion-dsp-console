"""check_elf.py <app>: every program and library needs nothing but glibc up to 2.28; the wheels may also use the C++ library of GCC 8."""
from pathlib import Path
import re
import subprocess
import sys

GLIBC = {"libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1", "libutil.so.1", "ld-linux-x86-64.so.2"}
GCC = {"libstdc++.so.6", "libgcc_s.so.1"}
LIMITS = {"GLIBC": (2, 28), "GLIBCXX": (3, 4, 25), "CXXABI": (1, 3, 11), "GCC": (8, 0, 0)}
app = Path(sys.argv[1])
seen, bad, top = 0, 0, {}
for path in sorted(app.rglob("*")):
    if path.is_symlink():
        print("symbolic link:", path)
        bad += 1
    if not path.is_file() or path.open("rb").read(4) != b"\x7fELF":
        continue
    seen += 1
    text = subprocess.run(["objdump", "-p", path], capture_output=True, text=True, check=True).stdout
    needed = set(re.findall(r"NEEDED\s+(\S+)", text))
    own = {n for n in needed if (path.parent / n).exists() or list(app.glob(f"python/lib/python3.*/site-packages/*.libs/{n}"))}
    allowed = GLIBC | (GCC if "site-packages" in path.parts else set())
    if needed - own - allowed:
        print(path.relative_to(app), "needs", ", ".join(sorted(needed - own - allowed)))
        bad += 1
    for kind, number in re.findall(r"\b(GLIBC|GLIBCXX|CXXABI|GCC)_([0-9.]+)", text.split("Version References:")[-1]):
        version = tuple(map(int, number.split(".")))
        top[kind] = max(top.get(kind, (0,)), version)
        if version > LIMITS[kind]:
            print(path.relative_to(app), "needs", f"{kind}_{number}")
            bad += 1
print(f"{seen} files; newest versions:", ", ".join(f"{k} {'.'.join(map(str, v))}" for k, v in sorted(top.items())), "; bad:", bad or "none")
sys.exit(bool(bad))
