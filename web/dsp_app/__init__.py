"""Modular Hi-Fi DSP Web Console package."""

from pathlib import Path
import sys

_SCRIPTS = str(Path(__file__).resolve().parents[2] / "scripts")  # for what the page shares with the pipeline
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
