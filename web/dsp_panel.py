#!/usr/bin/env python3
"""
dsp_panel.py — Entry facade and backward-compatible proxy for the modular dsp_app package.
Backend modules live under web/dsp_app/*.py and frontend assets live under web/dsp_app/static/.
"""

import os
import sys
import types

_SELF_DIR = os.path.dirname(os.path.realpath(__file__))
if _SELF_DIR not in sys.path:
    sys.path.insert(0, _SELF_DIR)

from dsp_app import api, constants, lms_bridge, presets, storage, validation  # noqa: E402
from dsp_app.api import (  # noqa: E402
    JS_BUNDLE_ORDER,
    STATIC_DIR,
    api_save,
    api_state,
    check_same_origin,
    create_app,
    index,
    render_index_html,
    run_server,
)
from dsp_app.constants import *  # noqa: E402,F403
from dsp_app.lms_bridge import (  # noqa: E402
    build_lms_custom_convert,
    emit_container_rules,
    generate_lms_custom_convert,
    query_lms_players,
    query_lms_players_strict,
    seamless_reapply_playing_players,
    summarize_effect_status,
)
from dsp_app.presets import *  # noqa: E402,F403
from dsp_app.storage import (  # noqa: E402
    ConfigCommitError,
    ConfigConflictError,
    _commit_effects_catalog,
    _config_file_lock,
    _digest_bytes_state,
    _encode_json_utf8,
    _ensure_catalog_peq_files,
    _ensure_config_and_catalog,
    _filter_preset_to_catalog,
    _load_effects_catalog,
    _load_effects_catalog_with_snapshot,
    _prepare_config_in_memory,
    _read_bytes_if_present,
    _restore_file_snapshot,
    _write_effects_catalog_file,
    atomic_write_bytes,
    atomic_write_text,
    ensure_config,
    ensure_effects_catalog,
    ensure_peq_file,
    is_lms_restart_pending,
    load_player_caps,
    save_config,
    set_lms_restart_pending,
)
from dsp_app.validation import (  # noqa: E402
    HEADPHONE_ONLY_FX,
    SPEAKER_ONLY_FX,
    SWITCH_MUTEX_GROUPS,
    DeviceConflictError,
    _canonicalize_active_effect_for_sig,
    _is_noop_effect,
    _validate_preset_switch_rules,
    effective_dsp_signature,
    preset_output_container,
    validate_and_sanitize_config,
)

_PROXY_CONSTS = {
    "CONFIG_DIR",
    "FILTERS_DIR",
    "PROFILES_FILE",
    "EFFECTS_FILE",
    "LMS_RESTART_MARKER",
    "PLAYER_CAPS_FILE",
    "LMS_CUSTOM_CONVERT",
    "LMS_URL",
    "LMS_RESTART_PENDING",
    "SAVE_LOCK",
}
_PROXY_BRIDGE = {
    "query_lms_players",
    "query_lms_players_strict",
    "seamless_reapply_playing_players",
    "generate_lms_custom_convert",
}
_PROXY_STORAGE = {
    "atomic_write_bytes",
    "atomic_write_text",
    "load_player_caps",
    "_restore_file_snapshot",
}


class _DspPanelModuleProxy(types.ModuleType):
    def __setattr__(self, name: str, value) -> None:
        if name in _PROXY_CONSTS:
            setattr(constants, name, value)
        elif name in _PROXY_BRIDGE:
            setattr(lms_bridge, name, value)
        elif name in _PROXY_STORAGE:
            setattr(storage, name, value)
        super().__setattr__(name, value)

    def __getattribute__(self, name: str):
        if name in _PROXY_CONSTS:
            return getattr(constants, name)
        if name in _PROXY_BRIDGE:
            return getattr(lms_bridge, name)
        if name in _PROXY_STORAGE:
            return getattr(storage, name)
        return super().__getattribute__(name)


if __name__ != "__main__" and __name__ in sys.modules:
    sys.modules[__name__].__class__ = _DspPanelModuleProxy


if __name__ == "__main__":
    run_server()
