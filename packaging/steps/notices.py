"""notices.py <source folder of a library, after its build>     the notices in the files that it was made of
notices.py <source folder> <subfolder>...                    the notices in all C files there

Many libraries contain files with terms of their own that ask for this, beside the licence of the whole. A comment that only
applies the GPL or the LGPL is left out; it is in the sources, which are published together with the package."""
from pathlib import Path
import re
import sys

COMMENT = re.compile(r"/\*.*?\*/|(?:^[ \t]*(?://|;)[^\n]*(?:\n|\Z))+", re.S | re.M)
OWNER = r"copyright|\(c\) "
TERMS = r"permission|\b(re)?distribut(e|ed|able)\b|licen[cs]|warrant|unrestricted|public domain|\bBSD\b"
GPL = r"GNU (Lesser |Library )?General Public Licen[cs]e"
APPLIED = re.compile(  # the paragraphs that apply the GPL to a file, as the FSF words them
    rf"(\S+ ){{1,2}}is free software[;:,]? you can redistribute it and/or modify it under the terms of the {GPL} as published by the Free Software Foundation[;,:]? "
    r"either version [\d.]+ of the Licen[cs]e,? or,? \(at your option\) any later version\.?"
    rf"|(\S+ ){{1,2}}is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY[;,]? without even the implied warranty of MERCHANTABILITY or FITNESS FOR A "
    rf"PARTICULAR PURPOSE\. See the {GPL} for more details\.?"
    rf"|You should have received a copy of the {GPL} along with [^.;]{{0,60}}[.;]( if not,? (write to|see) (the )?(Free Software Foundation|<?https?://www\.gnu\.org)[^*]{{0,120}}?"
    r"(USA|\d{4}|licenses/?>?)\.?)?", re.I)


def compiled(root: Path) -> set[Path]:
    """What the compiler read for each object, by its own account."""
    out = set()
    for listed in root.rglob("*"):
        if listed.suffix in (".d", ".Po", ".Plo") and listed.is_file():
            for name in re.findall(r"[^\s\\:]+\.\w+(?=[\s\\:]|$)", listed.read_text(encoding="utf-8", errors="replace")):
                found = next((p for p in (folder / name for folder in listed.parents if folder.is_relative_to(root)) if p.is_file()), None)
                if found and found.resolve().is_relative_to(root):
                    out.add(found.resolve())
    return out


def is_notice(comment: str) -> bool:
    text = " ".join(re.sub(r"^[ \t]*(\*|//|;)+|\*/$", " ", comment.replace("/*", "  "), flags=re.M).split()).replace(" ;", ";")
    rest = APPLIED.sub(" ", text)
    return bool(re.search(TERMS if rest != text else f"{OWNER}|{TERMS}", rest, re.I))


def main() -> None:
    root = Path(sys.argv[1]).resolve()
    sources = {p for folder in sys.argv[2:] for p in (root / folder).rglob("*.[ch]")} if sys.argv[2:] else compiled(root)
    if not sources:
        sys.exit(f"nothing says what {root} was made of")
    seen = {}
    for path in sorted(sources):
        for comment in COMMENT.findall(path.read_text(encoding="utf-8", errors="replace")):
            if is_notice(comment):
                seen.setdefault(comment.strip(), []).append(str(path.relative_to(root)))
    for comment, files in seen.items():
        print(f"{', '.join(files)}:\n\n{comment}\n\n{'-' * 78}\n")


if __name__ == "__main__":
    main()
