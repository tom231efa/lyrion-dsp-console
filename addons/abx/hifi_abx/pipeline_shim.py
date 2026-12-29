"""Runs the installed DSP pipeline unchanged, but with every file it might write moved into a private directory.

usage: python3 -m hifi_abx.pipeline_shim PRIVATE_DIR [hifi-pipeline arguments...]
"""

import os
from pathlib import Path
import sys

from . import config


def main() -> int:
    private = Path(sys.argv[1])
    entry = config.pipeline_entry()
    if entry is None:
        sys.stderr.write("hifi-abx: the DSP pipeline was not found\n")
        return 3
    os.environ["HIFI_TELEMETRY_DIR"] = str(private)
    os.environ["HIFI_LUFS_MISS_QUEUE"] = str(private / "lufs_miss_queue.jsonl")
    os.environ["HIFI_LUFS_DB"] = str(private / "lufs.sqlite")
    os.environ["HIFI_PLAYER_CAPS"] = str(config.PLAYER_CAPS_FILE)
    sys.path.insert(0, str(entry.parent))
    from hifi_pipeline import constants, runner

    moved = {
        "CONFIG_PATH": private / "profiles.json",
        "EFFECTS_PATH": private / "effects.json",
        "CACHE_DIR": private / "kernels",
        "TELEMETRY_DIR": private,
        "LUFS_DB_PATH": private / "lufs.sqlite",
        "LUFS_SCAN_STATUS": private / "lufs_scan_status.json",
        "PLAYER_CAPS_PATH": config.PLAYER_CAPS_FILE,
    }
    for name, path in moved.items():
        if not hasattr(constants, name):
            sys.stderr.write(f"hifi-abx: this DSP version has no constants.{name}\n")
            return 3
        setattr(constants, name, str(path))
    sys.argv = [str(entry), *sys.argv[2:]]
    return runner.main(entry_script=sys.argv[0])


if __name__ == "__main__":
    sys.exit(main())
