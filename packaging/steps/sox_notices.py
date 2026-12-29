"""sox_notices.py <src of SoX, after its build>: the notices in the files that sox was made of. Several files have terms of
their own that ask for this, beside the GPL and the LGPL."""
from pathlib import Path
import re
import sys

src = Path(sys.argv[1])
objects = {re.sub(r"^(libsox_la|sox)-", "", path.stem) for path in src.glob("*.o")}
sources = [path for path in sorted(src.glob("*.c")) if path.stem in objects]
if len(sources) != len(objects):
    sys.exit(f"no source for {sorted(objects - {path.stem for path in sources})}")
seen = {}
for path in [*sources, *sorted(src.glob("*.h"))]:
    for comment in re.findall(r"/\*.*?\*/|(?:^[ \t]*//.*\n)+", path.read_text(encoding="utf-8", errors="replace"), re.S | re.M):
        if re.search(r"copyright|\(c\) |permission|unrestricted use|public domain", comment, re.I):
            seen.setdefault(comment.strip(), []).append(path.name)
for comment, files in seen.items():
    print(f"{', '.join(dict.fromkeys(files))}:\n\n{comment}\n\n{'-' * 78}\n")
