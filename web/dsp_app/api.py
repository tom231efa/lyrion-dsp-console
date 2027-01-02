"""HTTP routes, same-origin CSRF guard, static asset delivery, and aiohttp app factory."""

import asyncio
import functools
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlparse

from aiohttp import ClientSession, ClientTimeout, web
from hifi_pipeline.effect_rules import RULES

from . import brir_lufs_api, constants, effective_rules, filter_styles_api, headphones, i18n, live_api, lms_bridge, lms_state, lufs_api, lufs_schedule, managed, storage, upload_parts, validation
from .i18n import shipped, tr

STATIC_DIR = Path(__file__).resolve().parent / "static"
CSS_BUNDLE_ORDER = ("theme.css", "console.css", "monitor.css", "effects.css", "loudness.css")
JS_BUNDLE_ORDER = (
    "i18n.js",
    "effect_rules.js",
    "field_effects.js",
    "shellac.js",
    "models_rules.js",
    "filter_styles.js",
    "draft.js",
    "players.js",
    "dsp_preview_math.js",
    "brir_preview.js",
    "curve_view.js",
    "spatial_controls.js",
    "effect_bodies.js",
    "rack_filter.js",
    "panel_views.js",
    "preset_order.js",
    "recovery.js",
    "live_monitor.js",
    "loudness.js",
    "effect_actions.js",
    "app_controller.js",
)


LMS_RESTART_TIMEOUT_SEC = 90.0
HTML_LANG = {"en": "en", "zh_CN": "zh-CN"}


@functools.lru_cache(maxsize=1)
def _hash_assets(stamps: tuple[tuple[str, int, int], ...]) -> str:
    h = hashlib.sha256()
    for name, _mtime, _size in stamps:
        h.update(name.encode("utf-8"))
        h.update((STATIC_DIR / name).read_bytes())
    return h.hexdigest()[:12]


def _compute_asset_version() -> str:
    """Content hash of all assets, recomputed only when a file's timestamp or size changes."""
    stamps = []
    for name in ("index.html", "zh_CN.js", *CSS_BUNDLE_ORDER, *JS_BUNDLE_ORDER):
        try:
            st = (STATIC_DIR / name).stat()
        except OSError:
            continue
        stamps.append((name, st.st_mtime_ns, st.st_size))
    return _hash_assets(tuple(stamps))


def page_rules() -> str:
    """The rules of the effects for the page, with what they say in its language."""
    told = [{**rule, "text": tr(rule["text"])} if "text" in rule else rule for rule in RULES["conflicts"]]
    return json.dumps({**RULES, "conflicts": told}, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def render_index_html() -> str:
    ver = _compute_asset_version()
    raw = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    if i18n.current() != "en":  # before the scripts, which look their texts up as they load
        raw = raw.replace('<script src="static/', f'<script src="static/{i18n.current()}.js?v=__ASSET_VER__"></script>\n<script src="static/', 1)
    page = i18n.fill(raw.replace("__LANG__", HTML_LANG[i18n.current()])).replace("__ASSET_VER__", ver)
    return page.replace('<script src="static/', f'<script>const RULES = {page_rules()};</script>\n<script src="static/', 1)


def _load_preset_telemetries(cfg: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    tel_dir = constants.PLAYER_CAPS_FILE.parent
    if not tel_dir.is_dir():
        return out
    for pid in (cfg.get("presets") or {}).keys():
        safe_id = "".join(c if c.isalnum() or c in "_-" else "_" for c in str(pid)) or "default"
        fp = tel_dir / f"telemetry_{safe_id}.json"
        try:
            if fp.is_file():
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    out[str(pid)] = data
        except Exception:
            pass
    return out


async def api_state(request: web.Request) -> web.Response:
    async with constants.SAVE_LOCK:
        try:
            cfg, catalog, config_digest = storage._ensure_config_and_catalog()
            runtime_cfg = cfg
            try:
                rt_bytes, rt_existed = storage._read_bytes_if_present(constants.PROFILES_FILE)
                if rt_existed and rt_bytes is not None:
                    rt_parsed = storage.loads_strict_unique_json(rt_bytes.decode("utf-8"))
                    if isinstance(rt_parsed, dict):
                        runtime_cfg = rt_parsed
            except Exception:
                runtime_cfg = cfg
        except storage.ConfigConflictError as exc:
            return web.json_response({"ok": False, "conflict_reason": "digest_mismatch", "message": str(exc)}, status=409)
        except storage.ConfigCommitError as exc:
            if not exc.written:
                msg = tr("Configuration file validation failed (original file unchanged): {error}", error=exc.orig)
            elif exc.rollback_ok:
                msg = tr("Failed to write migrated configuration; original file restored: {error}", error=exc.orig)
            else:
                msg = tr("The upgraded configuration could not be written or rolled back. Check disk space and permissions: {error}", error=exc.orig)
            return web.json_response(
                {"ok": False, "rollback_ok": exc.rollback_ok, "config_digest": exc.config_digest, "message": msg},
                status=500,
            )
        except (ValueError, OSError) as exc:
            err_digest = ""
            try:
                eb, ee = storage._read_bytes_if_present(constants.PROFILES_FILE)
                err_digest = storage._digest_bytes_state(eb, ee)
            except OSError:
                pass
            return web.json_response(
                {
                    "ok": False,
                    "config_digest": err_digest,
                    "conflict_reason": "device_conflict" if isinstance(exc, validation.DeviceConflictError) else "",
                    "message": tr("Configuration file validation failed (original file unchanged): {error}", error=exc),
                },
                status=500,
            )

        restart_pending = lms_bridge.rules_pending(cfg)
        last_save = dict(request.app["last_save"])
    players = await lms_bridge.query_lms_players()

    peq_text = ""
    for item in catalog:
        if item.get("engine") == "builtin_peq":
            fp = (item.get("config") or {}).get("file", "")
            if fp:
                try:
                    peq_text = Path(fp).read_bytes().decode("utf-8", errors="replace") if Path(fp).is_file() else ""
                except OSError:
                    peq_text = ""
                break

    enriched = await asyncio.to_thread(lambda: [lms_bridge.summarize_effect_status(it) for it in catalog])
    return web.json_response({
        "config": cfg,
        "shipped_names": {n: shipped(n, "preset") for n in (p["name"] for p in cfg["presets"].values()) if shipped(n, "preset") != n},
        "runtime_config": runtime_cfg,
        "restart_pending": restart_pending,
        "config_digest": config_digest,
        "last_save": last_save,
        "effects_catalog": enriched,
        "filter_styles": await filter_styles_api.offered(),
        "dsd_modulators": await filter_styles_api.offered_modulators(),
        "headphones": await asyncio.to_thread(headphones.offered),
        "players": players,
        "player_caps": storage.load_player_caps(),
        "peq_text": peq_text,
        "telemetry": _load_preset_telemetries(cfg),
    })


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def _split_host_port(host_hdr: str, scheme: str) -> tuple[str, int] | None:
    try:
        parsed = urlparse(f"{scheme}://{host_hdr.strip()}")
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    return parsed.hostname.lower(), (port if port is not None else _default_port(scheme))


def check_same_origin(request: web.Request) -> bool:
    """Reject cross-site POST requests by strictly comparing scheme + host + effective port."""
    # Browsers set this themselves on HTTPS pages, where a sparse proxy may hide the scheme or the port from us.
    if constants.MANAGED and request.headers.get("Sec-Fetch-Site") == "same-origin":
        return True
    host = request.headers.get("X-Panel-Host" if constants.MANAGED else "Host", "").strip()
    if not host:
        return False
    xf_proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    req_scheme = xf_proto if xf_proto in ("http", "https") else request.scheme.lower()
    req_hp = _split_host_port(host, req_scheme)
    if req_hp is None:
        return False

    origin = request.headers.get("Origin", "").strip()
    referer = request.headers.get("Referer", "").strip()
    hdr = origin or referer
    if not hdr:
        return True
    try:
        parsed = urlparse(hdr)
        hdr_scheme = (parsed.scheme or "").lower()
        if hdr_scheme not in ("http", "https") or not parsed.hostname:
            return False
        hdr_port = parsed.port if parsed.port is not None else _default_port(hdr_scheme)
    except ValueError:
        return False
    if hdr_scheme != req_scheme:
        return False
    return (parsed.hostname.lower(), hdr_port) == req_hp


def _changes_a_player(old_cfg: dict | None, new_cfg: dict) -> bool:
    """Whether the default preset or a known player sounds different after a save."""
    if old_cfg is None:
        return True
    macs = {"", *storage.load_player_caps()}
    for cfg in (old_cfg, new_cfg):
        macs.update(cfg.get("device_bindings") or {}, cfg.get("device_max_rates") or {})
    signature = effective_rules.effective_dsp_signature
    return any(signature(old_cfg, mac) != signature(new_cfg, mac) for mac in macs)


async def api_save(request: web.Request) -> web.Response:
    if not check_same_origin(request):
        return web.json_response({"ok": False, "message": tr("Cross-site save request rejected (origin mismatch)")}, status=403)

    try:
        raw_body = await request.read()
        body = storage.loads_strict_unique_json(raw_body.decode("utf-8"))
    except ValueError as exc:
        return web.json_response({"ok": False, "message": tr("Invalid JSON request body: {error}", error=exc)}, status=400)
    except Exception:
        return web.json_response({"ok": False, "message": tr("Invalid JSON request body")}, status=400)

    if not isinstance(body, dict):
        return web.json_response({"ok": False, "message": tr("Request body must be a JSON object")}, status=400)

    allowed_body_keys = {"config", "apply_lms", "live_reapply", "recovery", "expected_digest", "allow_restart", "save_id"}
    extra_body_keys = sorted(set(body.keys()) - allowed_body_keys)
    if extra_body_keys:
        return web.json_response(
            {"ok": False, "message": tr("Request body contains unknown fields: {fields}", fields=", ".join(extra_body_keys))},
            status=400,
        )

    raw_apply = body.get("apply_lms", True)
    raw_live = body.get("live_reapply", True)
    raw_recovery = body.get("recovery", False)
    raw_expected_digest = body.get("expected_digest", None)
    if not isinstance(raw_apply, bool) or not isinstance(raw_live, bool) or not isinstance(raw_recovery, bool):
        return web.json_response({"ok": False, "message": tr("apply_lms, live_reapply, and recovery must be booleans")}, status=400)
    if raw_expected_digest is not None and not isinstance(raw_expected_digest, str):
        return web.json_response({"ok": False, "message": tr("expected_digest must be a string or null")}, status=400)
    save_id = body.get("save_id", "")
    if not isinstance(save_id, str) or len(save_id) > 64:
        return web.json_response({"ok": False, "message": tr("save_id must be a short string")}, status=400)
    # An old tab can fetch today's revision with "Reset" but still cannot confirm a restart or edit the new cards.
    panel_save = request.headers.get("Origin") or ("recovery" in body and raw_expected_digest is not None)
    if panel_save and raw_apply and "config" in body and "allow_restart" not in body:
        return web.json_response({"ok": False, "message": tr("The console was updated, and these changes were not saved. Reload the page in the browser before editing again")}, status=409)
    allow_restart = body.get("allow_restart", False)
    if not isinstance(allow_restart, bool):
        return web.json_response({"ok": False, "message": tr("allow_restart must be a boolean")}, status=400)
    apply_lms = raw_apply
    live_reapply = raw_live
    is_recovery = raw_recovery
    expected_digest = raw_expected_digest

    if is_recovery and "config" not in body:
        return web.json_response({"ok": False, "message": tr("Recovery mode requires a complete config object")}, status=400)

    async with constants.SAVE_LOCK:
        with storage._config_file_lock():
            try:
                catalog, pending_cat_data, old_eff_bytes, old_eff_existed = storage._load_effects_catalog_with_snapshot()
            except (ValueError, OSError) as exc:
                return web.json_response({"ok": False, "message": tr("Effects catalog validation failed (original file unchanged): {error}", error=exc)}, status=500)

            try:
                old_profiles_bytes, old_profiles_existed = storage._read_bytes_if_present(constants.PROFILES_FILE)
            except OSError as exc:
                return web.json_response({"ok": False, "message": tr("Failed to read existing configuration file (original file unchanged): {error}", error=exc)}, status=500)

            try:
                old_marker_bytes, old_marker_existed = storage._read_bytes_if_present(constants.LMS_RESTART_MARKER)
            except OSError as exc:
                return web.json_response({"ok": False, "message": tr("Failed to read restart flag (original file unchanged): {error}", error=exc)}, status=500)

            cur_digest = storage._digest_bytes_state(old_profiles_bytes, old_profiles_existed)

            old_cfg: dict | None
            old_cfg_err: ValueError | None = None
            try:
                old_cfg, _ = storage._prepare_config_in_memory(catalog, old_profiles_bytes, old_profiles_existed, old_eff_bytes)
            except ValueError as exc:
                old_cfg = None
                old_cfg_err = exc

            if is_recovery and old_cfg is not None and old_profiles_existed and not expected_digest:
                return web.json_response({"ok": False, "conflict_reason": "digest_mismatch",
                                          "message": tr("A valid configuration already exists on disk; review it before saving")}, status=409)

            if "config" in body:
                try:
                    submitted = body["config"]
                    ver = submitted.get("version") if isinstance(submitted, dict) else None
                    if is_recovery or (isinstance(ver, int) and ver < constants.CURRENT_PROFILE_VERSION):
                        # A pasted backup may be older than this panel: migrate it exactly like a file on disk
                        submitted, _ = storage._prepare_config_in_memory(catalog, storage._encode_json_utf8(submitted), True, old_eff_bytes)
                    new_cfg = validation.validate_and_sanitize_config(
                        submitted,
                        catalog,
                        preserve_existing=True,
                        enforce_mutex=True,
                        check_files=True,
                        normalize_quartet_gains=True,
                    )
                except ValueError as exc:
                    return web.json_response({"ok": False, "message": tr("Configuration validation failed: {error}", error=exc)}, status=400)
            else:
                if expected_digest is not None and expected_digest != cur_digest:
                    return web.json_response(
                        {
                            "ok": False,
                            "conflict_reason": "disk_invalid" if old_cfg is None else "digest_mismatch",
                            "config_digest": cur_digest,
                            "message": tr("The configuration on disk was changed elsewhere (file unchanged); reload the page before saving"),
                        },
                        status=409,
                    )
                if old_cfg is None:
                    return web.json_response(
                        {
                            "ok": False,
                            "config_digest": cur_digest,
                            "message": tr("Existing configuration file validation failed (original file unchanged): {error}", error=old_cfg_err),
                        },
                        status=500,
                    )
                try:
                    new_cfg = validation.validate_and_sanitize_config(
                        old_cfg, catalog, preserve_existing=True, enforce_mutex=True, check_files=True
                    )
                except ValueError as exc:
                    return web.json_response({"ok": False, "message": tr("Configuration validation failed: {error}", error=exc)}, status=400)

            if old_cfg is None and not is_recovery:
                return web.json_response(
                    {
                        "ok": False,
                        "conflict_reason": "disk_invalid",
                        "config_digest": cur_digest,
                        "message": tr("The configuration on disk is damaged or not supported (file unchanged). Repair it in recovery mode: {error}", error=old_cfg_err),
                    },
                    status=409,
                )
            if expected_digest is not None and expected_digest != cur_digest:
                return web.json_response(
                    {
                        "ok": False,
                        "conflict_reason": "disk_invalid" if old_cfg is None else "digest_mismatch",
                        "config_digest": cur_digest,
                        "message": tr("The configuration on disk was changed elsewhere (file unchanged); reload the page before saving"),
                    },
                    status=409,
                )

            try:
                pending_eff_bytes = storage._encode_json_utf8(pending_cat_data) if pending_cat_data is not None else None
                new_prof_bytes = storage._encode_json_utf8(new_cfg)
            except ValueError as exc:
                return web.json_response({"ok": False, "message": tr("Configuration encoding check failed (original file unchanged): {error}", error=exc)}, status=400)

            try:
                cc_text, cc_changed = lms_bridge.planned_lms_custom_convert(new_cfg)
                needs_apply = apply_lms and (cc_changed or storage.is_lms_restart_pending())
                # Under the plug-in there is no restart to ask about, so the answer to the reload itself decides.
                can_reload = needs_apply and (constants.MANAGED or await lms_bridge.can_reload_rules(request.app["http_client"]))
                if needs_apply and not can_reload and not allow_restart:
                    return web.json_response({
                        "ok": False, "conflict_reason": "restart_required",
                        "message": tr("Saving restarts the music server and interrupts playback on all players. Continue?"),
                    }, status=409)
                storage._ensure_catalog_peq_files(catalog)
            except (ValueError, OSError) as exc:
                return web.json_response({"ok": False, "message": tr("Failed to write configuration (original file unchanged): {error}", error=exc)}, status=500)

            try:
                pre_eff_bytes, pre_eff_existed = storage._read_bytes_if_present(constants.EFFECTS_FILE)
                pre_prof_bytes, pre_prof_existed = storage._read_bytes_if_present(constants.PROFILES_FILE)
            except OSError as exc:
                return web.json_response({"ok": False, "message": tr("Failed to verify configuration file before writing (original file unchanged): {error}", error=exc)}, status=500)
            if (
                pre_eff_existed != old_eff_existed or (old_eff_existed and pre_eff_bytes != old_eff_bytes)
                or pre_prof_existed != old_profiles_existed or (old_profiles_existed and pre_prof_bytes != old_profiles_bytes)
            ):
                latest_digest = storage._digest_bytes_state(pre_prof_bytes, pre_prof_existed)
                return web.json_response(
                    {
                        "ok": False,
                        "conflict_reason": "digest_mismatch",
                        "config_digest": latest_digest,
                        "message": tr("The configuration on disk changed during saving (file unchanged); reload the page before saving"),
                    },
                    status=409,
                )

            effects_written = False
            profiles_written = False
            write_phase = "config"
            try:
                if pending_eff_bytes is not None:
                    effects_written = True
                    constants.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                    storage.atomic_write_bytes(constants.EFFECTS_FILE, pending_eff_bytes, mode=0o644)
                profiles_written = True
                storage.atomic_write_bytes(constants.PROFILES_FILE, new_prof_bytes, mode=0o644)
                if cc_changed:
                    write_phase = "route"
                    cc_text, _ = lms_bridge.generate_lms_custom_convert(new_cfg)
            except OSError as exc:
                marker_ok = (
                    storage._restore_file_snapshot(constants.LMS_RESTART_MARKER, old_marker_bytes, old_marker_existed)
                    if write_phase == "route"
                    else True
                )
                if write_phase == "route":
                    constants.LMS_RESTART_PENDING = old_marker_existed if marker_ok else True
                prof_ok = (
                    storage._restore_file_snapshot(
                        constants.PROFILES_FILE, old_profiles_bytes, old_profiles_existed, expected_written_bytes=new_prof_bytes
                    )
                    if profiles_written
                    else True
                )
                eff_ok = (
                    storage._restore_file_snapshot(
                        constants.EFFECTS_FILE, old_eff_bytes, old_eff_existed, expected_written_bytes=pending_eff_bytes
                    )
                    if effects_written
                    else True
                )
                rollback_ok = prof_ok and eff_ok and marker_ok
                if write_phase == "route":
                    msg = (
                        tr("Failed to write LMS routing; configuration rolled back: {error}", error=exc)
                        if rollback_ok
                        else tr("The LMS rules could not be written, and the configuration could not be rolled back. Check disk space and permissions: {error}", error=exc)
                    )
                else:
                    msg = (
                        tr("Failed to write configuration; original file restored: {error}", error=exc)
                        if rollback_ok
                        else tr("The configuration could not be saved or rolled back. Check disk space and permissions: {error}", error=exc)
                    )
                return web.json_response({"ok": False, "rollback_ok": rollback_ok, "message": msg}, status=500)

            new_digest = storage._digest_bytes_state(new_prof_bytes, True)
            request.app["last_save"].update(id=save_id, digest=new_digest)

            ok = True
            restarted = False
            reapplied = 0
            reapply_failed = 0

            if can_reload:
                if await lms_bridge.reload_rules(request.app["http_client"], cc_text):
                    storage.set_lms_restart_pending(False)
                else:
                    storage.set_lms_restart_pending(True)
                    ok = False
                    message = tr("Settings saved, but the music server did not confirm them. Save again; if that fails, restart the music server")
            elif needs_apply:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "systemctl", "restart", "lyrionmusicserver",
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )
                    try:
                        _, err = await asyncio.wait_for(proc.communicate(), LMS_RESTART_TIMEOUT_SEC)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
                        err = tr("systemctl did not respond within {seconds} s", seconds=f"{LMS_RESTART_TIMEOUT_SEC:.0f}").encode()
                    restarted = proc.returncode == 0
                    if not restarted:
                        storage.set_lms_restart_pending(True)
                        ok = False
                        message = tr("Settings saved, but the music server could not be restarted: {error}", error=err.decode(errors="ignore").strip().rstrip("."))
                    else:
                        storage.set_lms_restart_pending(False)
                        message = tr("Settings saved and the music server has restarted")
                except OSError as exc:
                    storage.set_lms_restart_pending(True)
                    ok = False
                    message = tr("Settings saved, but the music server could not be restarted: {error}", error=exc)

            # A failed apply advances the disk revision while players keep the earlier settings.
            retry = request.app["pending_reapply"]
            sig_old_cfg = retry.get(cur_digest, old_cfg) if old_marker_existed else old_cfg
            retry.clear()
            if not ok or (not live_reapply and storage.is_lms_restart_pending()):
                retry[new_digest] = sig_old_cfg

            if ok and not restarted:
                if live_reapply:
                    reapplied, reapply_failed = await lms_bridge.seamless_reapply_playing_players(sig_old_cfg, new_cfg)
                if reapply_failed > 0 and reapplied == 0:
                    ok = False
                    message = tr("Settings saved; they take effect on the next track at the latest")
                elif reapply_failed > 0:
                    message = tr(
                        "Settings saved and applied to {applied} active stream(s); {failed} other(s) will follow on the next track",
                        applied=reapplied, failed=reapply_failed,
                    )
                elif reapplied > 0:
                    message = tr("Settings saved and applied to {applied} active stream(s)", applied=reapplied)
                elif not _changes_a_player(sig_old_cfg, new_cfg):
                    message = tr("Settings saved")
                elif can_reload:
                    message = tr("Settings saved; they take effect on the next playback")
                else:
                    message = tr("Settings saved; they take effect on the next track")

            return web.json_response({
                "ok": ok,
                "saved": True,
                "restarted": restarted,
                "restart_pending": storage.is_lms_restart_pending(),
                "reapplied": reapplied,
                "reapply_failed": reapply_failed,
                "message": message,
                "config_digest": new_digest,
                "custom_convert": cc_text,
            })


async def index(request: web.Request) -> web.Response:
    return web.Response(
        text=render_index_html(),
        content_type="text/html",
        headers={"Cache-Control": "no-cache"},
    )


async def _static_cache_headers(request: web.Request, response: web.StreamResponse) -> None:
    """Browsers may keep an asset for good only when its URL names the version being served; others are revalidated."""
    if request.path.startswith("/static/") and response.status in (200, 206, 304):
        current = request.query.get("v") == _compute_asset_version()
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if current else "no-cache"


async def _apply_rules(sess: ClientSession) -> None:
    """Hands the plug-in the rules of the current settings. LMS starts this panel before it answers requests itself."""
    try:
        cfg, _, _ = storage._ensure_config_and_catalog()
        content, _ = lms_bridge.generate_lms_custom_convert(cfg)
    except (ValueError, OSError) as exc:
        print(f"[dsp_panel] rules not written: {exc}", file=sys.stderr)
        return
    for _ in range(120):
        if await lms_bridge.reload_rules(sess, content):
            storage.set_lms_restart_pending(False)
            return
        await asyncio.sleep(1.0)
    print("[dsp_panel] the music server did not take the rules", file=sys.stderr)


@web.middleware
async def _panel_language(request: web.Request, handler) -> web.StreamResponse:
    i18n.use(lms_state.language())
    return await handler(request)


async def _on_startup(app: web.Application) -> None:
    app["http_client"] = ClientSession(timeout=ClientTimeout(total=2.0))
    app["pending_reapply"] = {}
    app["last_save"] = {}  # which save of which page wrote the settings, for a page that was closed before the answer
    if constants.MANAGED:
        app["tasks"] = [asyncio.create_task(_apply_rules(app["http_client"]))]
    else:  # otherwise the plug-in's loop looks for new music
        app["tasks"] = [asyncio.create_task(lufs_schedule.follow())]


async def _on_cleanup(app: web.Application) -> None:
    for task in app.get("tasks", ()):
        task.cancel()
    sess = app.get("http_client")
    if sess is not None and not sess.closed:
        await sess.close()


def create_app(middlewares=()) -> web.Application:
    try:
        storage._ensure_config_and_catalog()
    except (ValueError, OSError) as exc:
        print(
            f"[dsp_panel] WARNING: existing config invalid ({exc}); serving recovery mode until repaired",
            file=sys.stderr,
        )
    app = web.Application(client_max_size=132 * 1024 * 1024, middlewares=[*middlewares, _panel_language])
    app.on_startup.append(_on_startup)
    app.on_response_prepare.append(_static_cache_headers)
    app.on_cleanup.append(_on_cleanup)
    app.router.add_get("/", index)
    app.router.add_get("/api/state", api_state)
    app.router.add_post("/api/save", api_save)
    app.router.add_get("/api/live", live_api.api_live)
    app.router.add_get("/api/brir/files", brir_lufs_api.api_brir_files)
    app.router.add_post("/api/brir/upload", brir_lufs_api.api_brir_upload)
    app.router.add_post("/api/brir/upload/part", upload_parts.api_upload_part)
    for method in ("POST", "DELETE"):  # LMS 8.3 and older pass no DELETE on
        app.router.add_route(method, "/api/brir/files/{name}", brir_lufs_api.api_brir_delete)
    app.router.add_post("/api/brir/preview", brir_lufs_api.api_brir_preview)
    app.router.add_post("/api/styles/response", filter_styles_api.api_style_response)
    app.router.add_get("/api/lufs/status", lufs_api.api_lufs_status)
    app.router.add_post("/api/lufs/scan", lufs_api.api_lufs_scan)
    app.router.add_post("/api/lufs/stop", lufs_api.api_lufs_stop)
    app.router.add_post("/api/lufs/schedule", lufs_schedule.api_lufs_schedule)
    app.router.add_post("/api/lufs/forget", lufs_api.api_lufs_forget)
    app.router.add_static("/static", STATIC_DIR, show_index=False)
    return app


def run_server() -> None:
    if constants.MANAGED:
        managed.run(create_app)
        return
    bind_host = os.environ.get("DSP_PANEL_HOST", "127.0.0.1")
    bind_port = int(os.environ.get("DSP_PANEL_PORT", "8088"))
    web.run_app(create_app(), host=bind_host, port=bind_port)
