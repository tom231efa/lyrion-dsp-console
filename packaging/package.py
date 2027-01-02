#!/usr/bin/env python3
"""Puts the plug-in, the panel and the programs of build.sh into one archive that LMS installs, with the repository file for it.

    packaging/build.sh && packaging/package.py https://example.org/download/

The address is where the files will be found. Writes out/HiFiDSPCaps-<version>.zip, out/repo.xml, out/icon.png for the list of
plug-ins, and out/HiFiDSPCaps-<version>-sources.tar with the last commit and the sources of the GPL and LGPL programs in the
archive, which their licences ask for beside it. The version is that of install.xml. Only files known to Git get in. The same
inputs give the same files.
"""

import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from xml.etree import ElementTree as xml
import zipfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PLUGIN = REPO / "lms-plugin/HiFiDSPCaps"
# What is in Git, and where it goes. "app" is what tells the plug-in that it runs from its own package.
PARTS = (
    ("lms-plugin/HiFiDSPCaps", ""), ("packaging/plugin", ""),
    ("scripts/hifi-pipeline.py", "app/scripts/hifi-pipeline.py"), ("scripts/hifi_pipeline", "app/scripts/hifi_pipeline"),
    ("scripts/hifi_lufs", "app/scripts/hifi_lufs"), ("web/dsp_panel.py", "app/web/dsp_panel.py"), ("web/dsp_app", "app/web/dsp_app"),
    ("filter-styles", "app/filter-styles"), ("dsd-modulators", "app/dsd-modulators"), ("headphones", "app/headphones"),
    ("LICENSE", "app/licenses/dsp-console/LICENSE"), ("LICENSES", "app/licenses/data/LICENSES"), ("THIRD_PARTY_NOTICES.md", "app/licenses/data/THIRD_PARTY_NOTICES.md"),
)
# LMS shows an updated page only when its file has another date.
COMMITTED = int(subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%ct"], capture_output=True, check=True).stdout)
WHEN = time.gmtime(COMMITTED)[:6]
NOTICE = """DSP Console {version}
Copyright © 2026 {creator}

This program is free software under the GNU Affero General Public License, version 3 (the file LICENSE beside this one).
Its source, with that of the GPL and LGPL programs that come with it: {sources}
The other folders here hold the licences of everything that comes with it; components.tsv lists the parts.
"""


def strings() -> dict[str, dict[str, str]]:
    out, key = {}, ""
    for line in (PLUGIN / "strings.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("\t"):
            lang, text = line.strip().split("\t", 1)
            out[key][lang] = text
        elif line.strip():
            key = line.strip()
            out[key] = {}
    return out


def collect(stage: Path) -> None:
    for source, target in PARTS:
        listed = subprocess.run(["git", "-C", REPO, "ls-files", "-z", "--", source], capture_output=True, check=True).stdout
        names = [n for n in listed.decode().split("\0") if n]
        if not names:
            raise SystemExit(f"nothing in Git under {source}")
        for name in names:
            to = stage / target / os.path.relpath(name, source) if (REPO / source).is_dir() else stage / target
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / name, to)
    shutil.copytree(HERE / "out/app", stage / "app", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    # Compiled ahead, as LMS may run where it cannot write. They are never checked against the sources, which do not change.
    python = stage / "app/python"
    subprocess.run([python / "bin/python3", "-I", "-B", "-m", "compileall", "-q", "-f", "--invalidation-mode", "unchecked-hash", "-s", stage,
                    python / "lib", stage / "app/scripts", stage / "app/web"], check=True)


def pack(stage: Path, archive: Path) -> None:
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(p for p in stage.rglob("*") if not p.is_dir()):
            if path.is_symlink():
                raise SystemExit(f"LMS cannot unpack the link {path}")
            data = path.read_bytes()
            if str(REPO).encode() in data:
                raise SystemExit(f"{path} names the folder that it was built in")
            info = zipfile.ZipInfo(path.relative_to(stage).as_posix(), WHEN)
            info.external_attr = (0o100755 if path.stat().st_mode & 0o100 else 0o100644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data, compresslevel=9)


def sources(archive: Path) -> None:
    """The last commit, as a folder in which packaging/build.sh finds the sources of the copyleft programs already downloaded."""
    top = archive.stem
    archive.write_bytes(subprocess.run(["git", "-C", REPO, "archive", "--format=tar", f"--prefix={top}/", "HEAD"], capture_output=True, check=True).stdout)
    with tarfile.open(archive, "a") as tar:
        for line in (HERE / "sources.tsv").read_text(encoding="utf-8").splitlines():
            _, _, licence, sha256, file, _, shipped, *_ = line.split("\t")
            if shipped != "yes" or "GPL" not in licence:
                continue
            data = (HERE / "cache/src" / file).read_bytes()
            if hashlib.sha256(data).hexdigest() != sha256:
                raise SystemExit(f"{file} in packaging/cache is not the one that sources.tsv names")
            info = tarfile.TarInfo(f"{top}/packaging/cache/src/{file}")
            info.size, info.mtime = len(data), COMMITTED
            tar.addfile(info, io.BytesIO(data))


def repository(version: str, link: str, creator: str, icon: str, url: str, sha: str) -> str:
    root = xml.Element("extensions")
    text = strings()
    details = xml.SubElement(root, "details")
    plugin = xml.SubElement(xml.SubElement(root, "plugins"), "plugin", name=PLUGIN.name, version=version, target="unix",
                            minTarget="8.2", maxTarget="*")
    for lang, title in text["PLUGIN_HIFIDSPCAPS"].items():
        xml.SubElement(details, "title", lang=lang).text = title
        xml.SubElement(plugin, "title", lang=lang).text = title
    for lang, desc in text["PLUGIN_HIFIDSPCAPS_DESC"].items():
        xml.SubElement(plugin, "desc", lang=lang).text = desc
    for tag, value in (("category", "tools"), ("link", link), ("creator", creator), ("icon", icon), ("url", url), ("sha", sha)):
        if value:
            xml.SubElement(plugin, tag).text = value
    xml.indent(root)
    # In ASCII: the script that makes the list of all plug-ins garbles anything else.
    return '<?xml version="1.0" encoding="utf-8"?>\n' + xml.tostring(root, encoding="us-ascii", xml_declaration=False).decode() + "\n"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    about = xml.parse(PLUGIN / "install.xml").getroot()
    version = about.findtext("version")
    creator = about.findtext("creator")
    at = sys.argv[1].rstrip("/") + "/"
    archive = HERE / f"out/{PLUGIN.name}-{version}.zip"
    source = archive.with_name(archive.stem + "-sources.tar")
    sources(source)
    with tempfile.TemporaryDirectory(dir=HERE / "out") as tmp:
        stage = Path(tmp)
        collect(stage)
        (stage / "app/licenses/dsp-console").mkdir(parents=True, exist_ok=True)
        (stage / "app/licenses/dsp-console/NOTICE").write_text(NOTICE.format(version=version, creator=creator, sources=at + source.name), encoding="utf-8")
        pack(stage, archive)
    sha = hashlib.sha1(archive.read_bytes()).hexdigest()  # what LMS checks
    icon = HERE / "out/icon.png"
    shutil.copy(PLUGIN / "HTML/EN" / about.findtext("icon"), icon)
    (HERE / "out/repo.xml").write_text(
        repository(version, about.findtext("homepageURL") or "", creator, at + icon.name, at + archive.name, sha), encoding="utf-8")
    for path in (archive, HERE / "out/repo.xml", icon, source):
        print(f"{path} ({path.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
