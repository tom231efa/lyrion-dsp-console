#!/usr/bin/env python3
"""
hifi-pipeline.py — Symlink-safe executable entry facade for the modular hifi_pipeline package.
Internal modules live under sibling directory hifi_pipeline/.
"""

import os
import sys
import types

_SELF_REAL = os.path.realpath(__file__)
_SELF_DIR = os.path.dirname(_SELF_REAL)
if _SELF_DIR not in sys.path:
    sys.path.insert(0, _SELF_DIR)

from hifi_pipeline import config_routing, constants, dsd_stream, effect_resolver, probe, runner, validators  # noqa: E402
from hifi_pipeline.config_routing import *  # noqa: E402,F403
from hifi_pipeline.constants import *  # noqa: E402,F403
from hifi_pipeline.dsd_stream import *  # noqa: E402,F403
from hifi_pipeline.effect_resolver import *  # noqa: E402,F403
from hifi_pipeline.probe import *  # noqa: E402,F403
from hifi_pipeline.validators import *  # noqa: E402,F403

_PROXY_CONSTS = {
    "CONFIG_PATH",
    "EFFECTS_PATH",
    "PLAYER_CAPS_PATH",
    "HYPER_SINC",
    "DSD_PLUS",
    "SOX_DSD",
    "CAMILLADSP",
    "CACHE_DIR",
    "TELEMETRY_DIR",
    "BRIR_DIR",
    "LUFS_DB_PATH",
    "LUFS_SCAN_STATUS",
    "PIPELINE_ENTRY",
}


def main() -> int:
    return runner.main(entry_script=os.path.abspath(__file__))


class _PipelineModuleProxy(types.ModuleType):
    def __setattr__(self, name: str, value) -> None:
        if name in _PROXY_CONSTS:
            setattr(constants, name, value)
        super().__setattr__(name, value)

    def __getattribute__(self, name: str):
        if name in _PROXY_CONSTS:
            return getattr(constants, name)
        return super().__getattribute__(name)


if __name__ != "__main__" and __name__ in sys.modules:
    _mod = sys.modules[__name__]
    _mod.__class__ = _PipelineModuleProxy


if __name__ == "__main__":
    sys.exit(main())
