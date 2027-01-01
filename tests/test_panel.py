#!/usr/bin/env python3
"""The panel's HTTP interface, run in this process on private files. Needs aiohttp and numpy.

    python3 -m unittest tests.test_panel
"""

import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "web"), str(REPO / "scripts")]

try:
    from aiohttp.test_utils import TestClient, TestServer
    import numpy  # noqa: F401
except ImportError:
    api = None
else:
    from dsp_app import api, constants, i18n, lms_bridge, lms_state, live_api, lufs_api, presets, sofa_import, storage
    from hifi_pipeline.route_plan import canonical_in_fmt


@unittest.skipUnless(api, "needs aiohttp and numpy")
class PanelTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)
        pending = mock.patch.object(constants, "LMS_RESTART_PENDING", False)
        pending.start()
        self.addCleanup(pending.stop)
        paths = {"CONFIG_DIR": ".", "PROFILES_FILE": "profiles.json", "EFFECTS_FILE": "effects.json",
                 "LMS_RESTART_MARKER": "marker", "FILTERS_DIR": "filters", "BRIR_DIR": "filters/brir", "PLAYER_CAPS_FILE": "caps.json",
                 "LMS_CUSTOM_CONVERT": "custom-convert.conf", "LMS_STATE_FILE": "server.json"}
        for name, path in paths.items():
            patch = mock.patch.object(constants, name, self.box / path)
            patch.start()
            self.addCleanup(patch.stop)
        catalog = json.dumps(constants.DEFAULT_EFFECTS_CATALOG).replace("/opt/hifi-dsp", str(self.box))
        (self.box / "effects.json").write_text(catalog)
        (self.box / "profiles.json").write_text("{ broken")
        (self.box / "server.json").write_text('{"language": "ZH_CN"}')

    async def client(self):
        client = TestClient(TestServer(api.create_app()))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def recover(self, config):
        client = await self.client()
        body = {"config": config, "recovery": True, "apply_lms": False, "live_reapply": False}
        reply = await client.post("/api/save", json=body)
        return reply.status, await reply.json()

    async def test_presets_stay_in_the_order_they_were_saved_in(self):
        made = {pid: presets.make_preset(pid) for pid in ("c", "a", "b")}
        status, _ = await self.recover({"version": constants.CURRENT_PROFILE_VERSION, "default_preset": "a", "presets": made})
        state = await (await (await self.client()).get("/api/state")).json()
        self.assertEqual((status, list(state["config"]["presets"])), (200, ["c", "a", "b"]))

    async def test_page_can_tell_its_own_save(self):
        """The number of the last save comes with the settings, until any other save."""
        client, seen = await self.client(), []
        body = {"config": presets.DEFAULT_CONFIG, "recovery": True, "apply_lms": False, "live_reapply": False}
        for own in ({"save_id": "mine"}, {}, {"save_id": "other"}):
            digest = (await (await client.post("/api/save", json=body | own)).json())["config_digest"]
            body.update(recovery=False, expected_digest=digest)
            state = await (await client.get("/api/state")).json()
            seen.append((state["last_save"], digest == state["config_digest"] == state["last_save"]["digest"]))
        self.assertEqual([(last["id"], same) for last, same in seen], [("mine", True), ("", True), ("other", True)])
        for bad in (7, None, "x" * 65):
            self.assertEqual((await client.post("/api/save", json=body | {"save_id": bad})).status, 400)
        self.assertEqual((await (await client.get("/api/state")).json())["last_save"]["id"], "other")
        self.assertEqual((await (await (await self.client()).get("/api/state")).json())["last_save"], {})  # a new server knows of none

    async def test_old_backup_pasted_in_recovery_is_migrated(self):
        def preset(mix):
            brir = {"enabled": True, "room": "reference_room", "mix": mix, "ambience": 0.5}
            return {"name": "p", "headroom_db": -4.5, "effects": {"brir": brir}}

        old = {"version": 12, "default_preset": "p", "presets": {"p": preset(0.70), "own": preset(0.60)}}
        status, reply = await self.recover(old)
        self.assertEqual(status, 200, reply)
        stored = json.loads((self.box / "profiles.json").read_text())
        self.assertEqual(stored["version"], constants.CURRENT_PROFILE_VERSION)
        mixes = {pid: stored["presets"][pid]["effects"]["brir"]["mix"] for pid in ("p", "own")}
        self.assertEqual(mixes, {"p": 1.0, "own": 0.60})
        self.assertEqual(set(stored["presets"]), {"p", "own", "shellac_78"})  # the last one is new

    async def test_backup_without_version_is_refused(self):
        status, _ = await self.recover({"default_preset": "p", "presets": {"p": {"name": "p", "effects": {}}}})
        self.assertEqual(status, 400)
        self.assertEqual((self.box / "profiles.json").read_text(), "{ broken")

    async def test_saving_tells_what_the_music_does(self):
        """A change reaches what is playing or waits for the next track; a paused player keeps the old sound when it goes on."""
        client = await self.client()
        config = {"version": constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": 0, "effects": {}}}}
        await client.post("/api/save", json={"config": config, "recovery": True, "apply_lms": False, "live_reapply": False})
        for level, (result, ok, message) in enumerate((((0, 0), True, "从下一首曲目开始生效"), ((1, 0), True, "应用于 1 路播放"),
                                                       ((0, 1), False, "从下一首曲目开始生效"), ((1, 1), True, "另有 1 路将从下一首曲目开始生效"))):
            config["presets"]["p"]["headroom_db"] = -1 - level
            with self.subTest(result), mock.patch.object(api.lms_bridge, "seamless_reapply_playing_players", mock.AsyncMock(return_value=result)):
                reply = await (await client.post("/api/save", json={"config": config, "apply_lms": False})).json()
                self.assertEqual((reply["ok"], reply["saved"]), (ok, True), reply)
                self.assertTrue(reply["message"].startswith("设置已保存") and message in reply["message"], reply["message"])

    async def test_saving_what_no_player_uses_promises_nothing(self):
        mac, other = "02:00:00:00:00:01", "02:00:00:00:00:02"
        client = await self.client()
        config = {"version": constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "device_bindings": {}, "device_max_rates": {},
                  "presets": {pid: {"name": pid, "headroom_db": 0, "effects": {}} for pid in "pqr"}}
        body = {"config": config, "apply_lms": False}
        await client.post("/api/save", json={**body, "recovery": True})
        (self.box / "caps.json").write_text(json.dumps({mac: {"max_rate": 192000}}))
        p, q = config["presets"]["p"], config["presets"]["q"]
        for change, heard in ((lambda: None, False), (lambda: q.update(headroom_db=-3), False), (lambda: p.update(name="new"), False),
                              (lambda: config.update(presets=dict(reversed(config["presets"].items()))), False), (lambda: p.update(headroom_db=-3), True),
                              (lambda: config["device_bindings"].update({mac: "r"}), True), (lambda: config["device_bindings"].update({other: "p"}), False),
                              (lambda: config["device_max_rates"].update({mac: 384000}), False), (lambda: config["device_max_rates"].update({mac: 96000}), True)):
            change()
            with mock.patch.object(lms_bridge, "seamless_reapply_playing_players", return_value=(0, 0)):
                reply = await (await client.post("/api/save", json=body)).json()
            self.assertEqual((reply["ok"], reply["message"]), (True, "设置已保存，将从下一首曲目开始生效" if heard else "设置已保存"), config)

    async def test_live_answer_tells_of_the_settings_and_the_players(self):
        """Pages that stay open follow both with it."""
        client = await self.client()
        cap = {"max_rate": 192000, "volume_curve": "squeezeplay"}
        (self.box / "caps.json").write_text(json.dumps({"00:11:22:33:44:55": {**cap, "formats": ["flc"], "live_route": {"kind": "hyper"}}}))
        rpc = {"players": {"players_loop": [{"playerid": "00:11:22:33:44:55", "name": "Box", "connected": 1, "ip": "10.0.0.2:3483"}]}, "status": {"mode": "stop"}}
        seen = set()
        for mode in ("pcm768", "dsd256"):
            constants.PROFILES_FILE.write_text(json.dumps(self.rule_config(mode)))
            for pending in (True, False):
                if not pending:
                    lms_bridge.generate_lms_custom_convert(storage.ensure_config())
                    storage.set_lms_restart_pending(False)
                with mock.patch.object(live_api, "_LIVE_RECENT", None), mock.patch.object(lms_bridge, "query_lms_players", mock.AsyncMock(return_value=[])), \
                        mock.patch.object(live_api, "_rpc_call", mock.AsyncMock(side_effect=lambda _sess, _who, cmd, **_: rpc[cmd[0]])):
                    state = await (await client.get("/api/state")).json()
                    live = await (await client.get("/api/live")).json()
                self.assertEqual([state["restart_pending"], live["restart_pending"]], [pending] * 2)
                self.assertGreater(len(live["config_revision"]), 8)
                self.assertTrue(state["config_digest"].startswith(live["config_revision"]))
                seen.add(live["config_revision"])
        self.assertEqual(len(seen), 2)
        self.assertEqual([live["players"][0]["ip"], live["player_caps"]], ["10.0.0.2:3483", {"00:11:22:33:44:55": cap}])

    def test_pcm_route_uses_the_same_rules_after_rebinding(self):
        def preset(mode):
            return {"effects": {"wta_upsampler": {"enabled": True, "mode": mode}}}
        mac = "02:00:00:00:00:01"
        cfg = {"default_preset": "a", "presets": {"a": preset("pcm768"), "b": preset("pcm192"), "c": preset("dsd256")}}
        common = lms_bridge.build_lms_custom_convert(cfg)
        for default, bound in (("a", "b"), ("b", "a"), ("b", "b")):
            self.assertEqual(lms_bridge.build_lms_custom_convert(dict(cfg, default_preset=default, device_bindings={mac: bound})), common)
        rules = lms_bridge.build_lms_custom_convert(dict(cfg, device_bindings={mac: "c"}))
        self.assertIn(f"flc dsf * {mac}", rules)
        self.assertNotIn("flc dsf * *", rules)
        self.assertIn("flc dsf * *", lms_bridge.build_lms_custom_convert(dict(cfg, default_preset="c")))

    async def test_old_tab_cannot_save_after_resetting_against_the_new_server(self):
        constants.PROFILES_FILE.write_text(json.dumps(presets.DEFAULT_CONFIG))
        client = await self.client()
        with mock.patch.object(lms_bridge, "query_lms_players", mock.AsyncMock(return_value=[])):
            state = await (await client.get("/api/state")).json()
        before = constants.PROFILES_FILE.read_bytes()
        config = state["config"]
        config["presets"][config["default_preset"]]["effects"]["wta_upsampler"]["mode"] = "dsd256"
        with mock.patch.object(api.asyncio, "create_subprocess_exec", side_effect=OSError("no service")) as launch:
            for digest in (state["config_digest"], "before-upgrade"):
                body = {"config": config, "apply_lms": True, "recovery": False, "expected_digest": digest}
                reply = await client.post("/api/save", json=body)
                self.assertEqual(reply.status, 409)
                self.assertIn("刷新浏览器页面", (await reply.json())["message"])
            launch.assert_not_called()
        self.assertEqual(constants.PROFILES_FILE.read_bytes(), before)
        self.assertFalse(constants.LMS_CUSTOM_CONVERT.exists() or constants.LMS_RESTART_MARKER.exists())

    async def rule_server(self, answer):
        async def handle(request):
            body = await request.json()
            self.assertEqual(body["params"][0], "")
            cmd = body["params"][1]
            self.assertEqual(cmd[:2], ["hifidsp", "rules"])
            return api.web.json_response(await answer(cmd[2]))

        app = api.web.Application()
        app.router.add_post("/jsonrpc.js", handle)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        endpoint = mock.patch.object(constants, "LMS_URL", str(server.make_url("/jsonrpc.js")))
        endpoint.start()
        self.addCleanup(endpoint.stop)

    @staticmethod
    def rule_config(mode="pcm768"):
        return {"version": constants.CURRENT_PROFILE_VERSION, "default_preset": "p",
                "presets": {"p": presets.make_preset("p", mode=mode)}}

    async def test_reload_on_recovery_binding_default_and_pending_marker(self):
        calls = []

        async def answer(arg):
            calls.append(arg)
            if arg == "probe":
                return {"result": {"supported": 1}}
            self.assertTrue(constants.LMS_RESTART_MARKER.exists())
            digest = hashlib.sha256(constants.LMS_CUSTOM_CONVERT.read_bytes()).hexdigest()
            self.assertEqual(arg, digest)
            return {"result": {"sha256": digest}}

        await self.rule_server(answer)
        client = await self.client()
        cfg = self.rule_config()
        cfg["presets"]["d"] = presets.make_preset("d", mode="dsd256")
        body = {"config": cfg, "recovery": True, "allow_restart": False}
        mac = "02:00:00:00:00:01"
        with mock.patch.object(api.asyncio, "create_subprocess_exec") as launch, \
             mock.patch.object(lms_bridge, "seamless_reapply_playing_players", return_value=(1, 0)) as seek:
            for i, (default, bound) in enumerate([("p", "p"), ("p", "d"), ("d", "p"), ("p", "p"), ("p", "p"), ("p", "p")]):
                cfg.update(default_preset=default, device_bindings={mac: bound})
                if i == 4:
                    constants.LMS_RESTART_MARKER.write_text("pending")
                calls.clear()
                response = await client.post("/api/save", json=body)
                reply = await response.json()
                self.assertEqual(response.status, 200, reply)
                self.assertTrue(reply["ok"] and reply["saved"])
                self.assertFalse(reply["restarted"] or reply["restart_pending"])
                self.assertEqual(reply["reapplied"], 1)
                self.assertEqual(seek.await_count, i + 1)
                self.assertFalse(constants.LMS_RESTART_MARKER.exists())
                self.assertEqual(calls, ["probe", hashlib.sha256(reply["custom_convert"].encode()).hexdigest()] if i < 5 else [])
                body.update(recovery=False, expected_digest=reply["config_digest"])
            launch.assert_not_called()

    async def test_failed_reload_keeps_saved_revision_pending_without_seeking_or_restarting(self):
        async def answer(arg):
            return {"result": {"supported": 1} if arg == "probe" else {"sha256": "0" * 64}}

        await self.rule_server(answer)
        client = await self.client()
        with mock.patch.object(api.asyncio, "create_subprocess_exec", side_effect=OSError("no service")) as launch, \
             mock.patch.object(lms_bridge, "seamless_reapply_playing_players") as seek:
            body = {"config": self.rule_config("dsd512"), "recovery": True, "allow_restart": True}
            response = await client.post("/api/save", json=body)
            reply = await response.json()
            self.assertEqual(response.status, 200, reply)
            self.assertTrue(reply["saved"] and reply["restart_pending"])
            self.assertFalse(reply["ok"] or reply["restarted"])
            self.assertIn("重启", reply["message"])
            self.assertTrue(constants.LMS_RESTART_MARKER.exists())
            self.assertIn("flc dsf * *", constants.LMS_CUSTOM_CONVERT.read_text())
            self.assertEqual(reply["config_digest"], api.storage._digest_bytes_state(constants.PROFILES_FILE.read_bytes(), True))
            launch.assert_not_called()
            seek.assert_not_awaited()

    async def test_reload_retry_only_seeks_players_still_on_the_old_settings(self):
        old = self.rule_config()
        old["presets"]["d"] = presets.make_preset("d", mode="dsd256")
        constants.PROFILES_FILE.write_text(json.dumps(old))
        constants.LMS_CUSTOM_CONVERT.write_text(lms_bridge.build_lms_custom_convert(old))
        client = await self.client()
        a, b = "02:00:00:00:00:01", "02:00:00:00:00:02"
        body = {"config": dict(old, device_bindings={a: "d"})}
        with mock.patch.object(lms_bridge, "can_reload_rules", return_value=True), \
             mock.patch.object(lms_bridge, "reload_rules", side_effect=[False, False, True, True]), \
             mock.patch.object(lms_bridge, "seamless_reapply_playing_players", return_value=(1, 0)) as seek:
            for _ in range(2):
                failed = await (await client.post("/api/save", json=body)).json()
                self.assertTrue(failed["saved"] and failed["restart_pending"] and not failed["ok"])
                body["expected_digest"] = failed["config_digest"]
            seek.assert_not_awaited()
            retry = await (await client.post("/api/save", json=body)).json()
            self.assertTrue(retry["ok"] and not retry["restart_pending"])
            seek.assert_awaited_once()
            before, after = seek.await_args.args
            signature = lms_bridge.effective_dsp_signature
            self.assertEqual(signature(before, b), signature(after, b))
            self.assertNotEqual(signature(before, a), signature(after, a))
            await client.post("/api/save", json=body)
            self.assertEqual(seek.await_args.args, (after, after))

            deferred = await client.post("/api/save", json={"config": old, "apply_lms": False, "live_reapply": False})
            self.assertTrue((await deferred.json())["restart_pending"])
            self.assertEqual(seek.await_count, 2)
            applied = await client.post("/api/save", json={"config": old})
            self.assertFalse((await applied.json())["restart_pending"])
            self.assertEqual(seek.await_args.args[0], after)
            self.assertEqual(signature(seek.await_args.args[1], a), signature(before, a))

    async def test_probe_timeout_no_writes_then_confirm_or_save_only(self):
        calls = []

        async def answer(arg):
            calls.append(arg)
            if len(calls) == 1:
                await asyncio.sleep(1.5)
            return {"error": {"code": -1}, "result": {"supported": 1}}

        await self.rule_server(answer)
        client = await self.client()
        body = {"config": self.rule_config(), "recovery": True, "live_reapply": False}
        proc = mock.Mock(returncode=0, communicate=mock.AsyncMock(return_value=(b"", b"")))
        with mock.patch.object(api.asyncio, "create_subprocess_exec", return_value=proc) as launch:
            response = await asyncio.wait_for(client.post("/api/save", json=body), 1.3)
            self.assertEqual(response.status, 409)
            self.assertEqual((await response.json())["conflict_reason"], "restart_required")
            self.assertEqual(constants.PROFILES_FILE.read_text(), "{ broken")
            self.assertFalse(constants.LMS_CUSTOM_CONVERT.exists() or constants.LMS_RESTART_MARKER.exists())
            self.assertFalse(constants.SAVE_LOCK.locked())
            launch.assert_not_called()
            reply = await (await client.post("/api/save", json=dict(body, apply_lms=False))).json()
            self.assertTrue(reply["saved"] and reply["restart_pending"])
            self.assertEqual(calls, ["probe"])
            body.update(recovery=False, expected_digest=reply["config_digest"], allow_restart=True)
            reply = await (await client.post("/api/save", json=body)).json()
            self.assertTrue(reply["restarted"] and reply["ok"])
            self.assertFalse(reply["restart_pending"])
            self.assertEqual(calls, ["probe", "probe"])
            launch.assert_awaited_once()

    async def test_plug_in_is_given_the_time_of_a_reload(self):
        """A slow LMS that does take the rules in the end is not reported as one that did not."""
        async def answer(arg):
            await asyncio.sleep(1)
            return {"result": {"supported": 1, "sha256": arg}}

        await self.rule_server(answer)
        client = await self.client()
        with mock.patch.object(constants, "MANAGED", True), mock.patch.object(lms_bridge, "seamless_reapply_playing_players", return_value=(0, 0)):
            reply = await (await client.post("/api/save", json={"config": self.rule_config(), "recovery": True, "allow_restart": False}, headers={"Sec-Fetch-Site": "same-origin"})).json()
        self.assertEqual([reply["ok"], reply["restart_pending"], reply["restarted"]], [True, False, False], reply)

    async def test_failed_confirmed_restart_is_not_reported_as_restarted(self):
        async def unsupported(arg):
            return {"result": {"supported": 0}}

        await self.rule_server(unsupported)
        client = await self.client()
        body = {"config": self.rule_config(), "recovery": True, "allow_restart": True}
        proc = mock.Mock(returncode=1, communicate=mock.AsyncMock(return_value=(b"", b"unavailable")))
        with mock.patch.object(api.asyncio, "create_subprocess_exec", return_value=proc):
            reply = await (await client.post("/api/save", json=body)).json()
        self.assertTrue(reply["saved"] and reply["restart_pending"])
        self.assertFalse(reply["restarted"] or reply["ok"])
        self.assertIn("无法重启", reply["message"])

    async def test_failed_rule_write_rolls_back_after_probe(self):
        async def answer(arg):
            self.assertEqual(arg, "probe")
            return {"result": {"supported": 1}}

        await self.rule_server(answer)
        client = await self.client()
        body = {"config": self.rule_config(), "recovery": True, "allow_restart": False}
        constants.LMS_CUSTOM_CONVERT.write_text("old rules")
        old = api.storage.atomic_write_bytes

        def write(path, *args, **kwargs):
            if path == constants.LMS_CUSTOM_CONVERT:
                raise OSError("cannot replace")
            return old(path, *args, **kwargs)

        with mock.patch.object(api.storage, "atomic_write_bytes", side_effect=write):
            response = await client.post("/api/save", json=body)
        self.assertEqual(response.status, 500)
        self.assertTrue((await response.json())["rollback_ok"])
        self.assertEqual(constants.PROFILES_FILE.read_text(), "{ broken")
        self.assertEqual(constants.LMS_CUSTOM_CONVERT.read_text(), "old rules")
        self.assertFalse(api.storage.is_lms_restart_pending())

    async def test_reapply_leaves_lossy_tracks_alone(self):
        mac = "02:00:00:00:00:01"
        players = [{"playerid": mac, "connected": 1, "isplaying": 1}]
        status = {"mode": "play", "can_seek": 1, "time": 2, "playlist_loop": [{"type": "mp3"}]}
        with mock.patch.object(lms_bridge, "query_lms_players_strict", return_value=(players, True)), \
             mock.patch.object(lms_bridge, "_fetch_player_status", return_value=(status, True)), \
             mock.patch.object(lms_bridge.ClientSession, "post") as post:
            result = await lms_bridge.seamless_reapply_playing_players(self.rule_config(), self.rule_config("dsd256"))
            post.assert_not_called()
            self.assertEqual(result, (0, 0))

    async def test_restart_warning_precedes_any_change_and_retry_checks_revision(self):
        async def unsupported(arg):
            return {"result": {}}

        await self.rule_server(unsupported)
        client = await self.client()
        config = {"version": 15, "default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": 0, "effects": {}}}}
        body = {"config": config, "recovery": True, "allow_restart": False, "live_reapply": False}
        with mock.patch.object(api.asyncio, "create_subprocess_exec") as launch:
            response = await client.post("/api/save", json=body)
            self.assertEqual(response.status, 409)
            self.assertEqual((await response.json())["conflict_reason"], "restart_required")
            self.assertEqual(constants.PROFILES_FILE.read_text(), "{ broken")
            self.assertFalse(constants.LMS_CUSTOM_CONVERT.exists() or constants.LMS_RESTART_MARKER.exists())
            res = await client.post("/api/save", json=dict(body, expected_digest="stale", allow_restart=True))
            self.assertEqual(res.status, 409)
            launch.assert_not_called()

    async def test_recovery_without_revision_does_not_overwrite_a_repaired_file(self):
        config = {"version": 15, "default_preset": "p", "presets": {"p": {"name": "p", "headroom_db": 0, "effects": {}}}}
        self.assertEqual((await self.recover(config))[0], 200)
        before = constants.PROFILES_FILE.read_bytes()
        config["presets"]["p"]["name"] = "older"
        self.assertEqual((await self.recover(config))[0], 409)
        self.assertEqual(constants.PROFILES_FILE.read_bytes(), before)

    async def test_old_invalid_chamber_is_not_silently_discarded(self):
        for old, target in ((-1, {}), (True, {}), (50, []), (50, {"bass_db": "3"})):
            fx = {"otl_hd820": {"enabled": True, "chamber_pct": old}, "headphone_target": target}
            config = {"version": 14, "default_preset": "p", "presets": {"p": {"name": "p", "effects": fx}}}
            with self.subTest(old=old, target=target):
                status, _ = await self.recover(config)
                self.assertEqual(status, 400)
                self.assertEqual(constants.PROFILES_FILE.read_text(), "{ broken")

    async def test_v13_custom_peq_default_survives_catalog_upgrade(self):
        catalog = json.loads(constants.EFFECTS_FILE.read_bytes())
        catalog["version"] = 15
        constants.EFFECTS_FILE.write_text(json.dumps(catalog))
        profile = {"name": "peq", "effects": {"peq": {"enabled": True}}}
        constants.PROFILES_FILE.write_text(json.dumps({"version": 13, "presets": {"p": profile}}))
        await self.client()
        self.assertEqual(json.loads(constants.PROFILES_FILE.read_bytes())["presets"]["p"]["effects"]["peq"]["mode"], "minimum")

    async def test_page_opens_without_a_peq_file_that_can_be_read(self):
        os.mkfifo(self.box / "pipe")  # that nobody writes into
        constants.PROFILES_FILE.write_text(json.dumps(presets.DEFAULT_CONFIG))
        client = await self.client()
        (self.box / "closed").write_text("Filter 1: ON PK Fc 100 Hz Gain 6 dB Q 2\n")
        (self.box / "closed").chmod(0)
        for path in ("pipe", "long" * 99, *["closed"] * (os.getuid() != 0)):
            catalog = json.loads(constants.EFFECTS_FILE.read_bytes())
            next(e for e in catalog["effects"] if e["id"] == "peq")["config"]["file"] = str(self.box / path)
            constants.EFFECTS_FILE.write_text(json.dumps(catalog))
            reply = await client.get("/api/state")
            self.assertEqual(reply.status, 200)
            state = await reply.json()
            peq = next(e for e in state["effects_catalog"] if e["id"] == "peq")
            self.assertEqual((state["peq_text"], peq["configured"], peq["config_hint"]), ("", False, ""))

    async def test_only_the_current_asset_version_is_cached_for_good(self):
        client = await self.client()
        for query, immutable in ((f"?v={api._compute_asset_version()}", True), ("?v=0123456789ab", False), ("", False)):
            reply = await client.get("/static/models_rules.js" + query)
            self.assertEqual("immutable" in reply.headers["Cache-Control"], immutable, query)

    async def test_texts_are_translated_for_each_request_and_never_stored(self):
        class Marked(dict):
            def __init__(self, lang):
                self.lang = lang

            def get(self, text, default=None):
                return f"<{self.lang}>{text}"

        name = presets.DEFAULT_CONFIG["presets"]["pcm_768k"]["name"]
        config = {"version": constants.CURRENT_PROFILE_VERSION, "default_preset": "p", "presets": {
            "q": {"name": "Players", "headroom_db": -4.5, "effects": {}},  # the user's word, though the page has the same
            "p": {"name": name, "headroom_db": -4.5, "effects": {"tube_300b": {"enabled": True}, "pass_h2": {"enabled": True}}}}}
        constants.PROFILES_FILE.write_text(json.dumps(config))
        client, server = await self.client(), self.box / "server.json"
        i18n._sources.cache_clear()
        self.addCleanup(i18n._sources.cache_clear)
        disk = {f: f.read_bytes() for f in (constants.PROFILES_FILE, constants.EFFECTS_FILE)}
        rpc = {"players": {"players_loop": [{"playerid": "00:11:22:33:44:55", "name": "Box", "connected": 1}]}, "status": {"mode": "stop"}}
        for told, lang in (("ZH_CN", "zh_CN"), ("EN", "en"), ("ZH_CN", "zh_CN")):
            server.write_text(json.dumps({"language": told}))
            with self.subTest(lang), mock.patch.object(i18n, "table", Marked), \
                    mock.patch.object(live_api, "_LIVE_RECENT", None), mock.patch.object(lms_bridge, "query_lms_players", mock.AsyncMock(return_value=[])), \
                    mock.patch.object(live_api, "_rpc_call", mock.AsyncMock(side_effect=lambda _sess, _who, cmd, **_: rpc[cmd[0]])):
                state = await (await client.get("/api/state")).json()
                live = await (await client.get("/api/live")).json()
                refused = await (await client.post("/api/save", json={"config": config})).json()
            self.assertEqual(state["config"]["presets"]["p"]["name"], name)
            self.assertEqual(state["shipped_names"], {name: f"<{lang}>{name}"})
            self.assertEqual(live["players"][0]["preset_name"], f"<{lang}>{name}")
            for shown, stored in zip(state["effects_catalog"], json.loads(disk[constants.EFFECTS_FILE])["effects"]):
                for key in ("name", "vendor", "official_desc"):
                    self.assertEqual(shown[key], f"<{lang}>{stored[key]}")
                for a, b in zip(shown.get("options", {}).get("choices", []), stored.get("options", {}).get("choices", [])):
                    self.assertEqual(a, {"value": b["value"], "label": f"<{lang}>{b['label']}"})
            tube = next(e["name"] for e in constants.DEFAULT_EFFECTS_CATALOG["effects"] if e["id"] == "tube_300b")
            self.assertTrue(refused["message"].startswith(f"<{lang}>") and f"<{lang}>{tube}" in refused["message"], refused["message"])
            self.assertEqual({f: f.read_bytes() for f in disk}, disk)

    def test_reader_of_sofa_files_cannot_have_a_text_of_its_own_expanded(self):
        for text, values, shown in (("a {n} b {unit}", {"n": 1.5, "unit": "{n}"}, "a 1.5 b {n}"), ("a", None, "a"), ("", {}, ""), ("a {n}", None, "a {n}"),
                                    ("a {n:>999999999}", {"n": 1}, "a {n:>999999999}"), ("{n.real}", {"n": 1}, "{n.real}"), ("{n}", {"n": [1]}, "{n}"),
                                    ("{n} {m}", {"n": 1}, "{n} {m}"), ("{text}", {"text": "x"}, "{text}"), ("{n} }", {"n": 1}, "{n} }")):
            with self.subTest(text):
                self.assertEqual(sofa_import._worker_error({"ok": False, "error": text, "values": values}), shown)

    def test_files_follow_their_folder(self):
        """The catalogue names files with their full path; the folder of LMS can move."""
        new, old, elsewhere = self.box / "new/hifi-dsp", self.box / "old/hifi-dsp", self.box / "mnt/hifi-dsp"
        for name in ("configs/x", "filters/room.wav", "filters/peq.txt"):
            (new / name).parent.mkdir(parents=True, exist_ok=True)
            (new / name).write_bytes(b"x")
        (old / "filters").mkdir(parents=True)
        (old / "filters/left.wav").write_bytes(b"x")
        for name in ("old/out.wav", "new/out.wav"):
            (self.box / name).write_bytes(b"x")
        paths = [f"{old}/filters/room.wav", f"{old}/filters/lost.wav", f"{old}/filters/left.wav", f"{old}/../out.wav", f"{elsewhere}/filters/peq.txt", "", None]
        doc = {"version": 21, "notes": "mine", "effects": [{"id": "x", "config": {"wav": p}} for p in paths] + [{"config": None}, 3]}
        file, note = new / "configs/effects.json", new / "configs/folder.txt"
        file.write_text(json.dumps(doc))
        with mock.patch.multiple(constants, DATA_DIR=new, CONFIG_DIR=new / "configs", EFFECTS_FILE=file):
            storage.follow_moved_folder()  # where the settings were before is not known
            self.assertEqual(json.loads(file.read_text()), doc)
            note.write_text(str(old))
            storage.follow_moved_folder()
            for i, name in enumerate(("room", "lost")):  # a file in neither folder may still arrive in the new one
                doc["effects"][i]["config"]["wav"] = f"{new}/filters/{name}.wav"
            self.assertEqual([json.loads(file.read_text()), note.read_text()], [doc, str(new)])
            # One that cannot be looked at now may still be there.
            file.write_text(json.dumps(hidden := {"effects": [{"config": {"wav": f"{old}/filters/hidden.wav"}}]}))
            note.write_text(str(old))
            with mock.patch.object(storage.os, "stat", side_effect=PermissionError):
                self.assertFalse(storage._is_gone(f"{old}/filters/hidden.wav"))
            with mock.patch.object(storage, "_is_gone", return_value=False):
                storage.follow_moved_folder()
            self.assertEqual(json.loads(file.read_text()), hidden)
            note.write_text(str(old))
            file.write_text("{ broken")
            self.assertRaises(ValueError, storage.follow_moved_folder)
            self.assertEqual([file.read_text(), note.read_text()], ["{ broken", str(old)])

    async def test_a_scan_takes_the_folders_of_lms(self):
        for told, roots in (({}, ["/music"]), ({"music_dirs": []}, []), ({"music_dirs": ["/a", "/b"]}, ["/a", "/b"])):
            (self.box / "server.json").write_text(json.dumps(told))
            with mock.patch.object(lufs_api.subprocess, "Popen", side_effect=OSError("no")) as started, \
                    mock.patch.object(lufs_api, "_SCAN_LOCK_FILE", self.box / "scan.lock"), mock.patch.object(constants, "SCRIPTS_DIR", REPO / "scripts"):
                reply = await lufs_api.start_scan("missing", False)
                command = started.call_args.args[0] if started.called else []
            self.assertEqual([command[i + 1] for i, part in enumerate(command) if part == "--root"], roots)
            self.assertEqual(reply.status, 503 if roots else 400)

    def test_a_scan_that_was_killed_is_over(self):
        status, lock = self.box / "status.json", self.box / "scan.lock"
        status.write_text(json.dumps({"state": "running", "queued": 9, "measured": 4}))
        with mock.patch.object(constants, "LUFS_SCAN_STATUS_FILE", status), mock.patch.object(lufs_api, "_SCAN_LOCK_FILE", lock), \
                lock.open("w") as held, lock.open() as asked:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual([live_api._load_scanner_summary()[k] for k in ("state", "queued", "measured")], ["running", 9, 4])
            fcntl.flock(held, fcntl.LOCK_UN)
            fcntl.flock(asked, fcntl.LOCK_SH)  # another page that looks at the same moment
            self.assertEqual(live_api._load_scanner_summary()["state"], "idle")
            self.assertEqual(lufs_api._read_lufs_status_sync()["state"], "idle")
            # The folder of the lock may be closed to the console. Root gets in anyway, so the refusal is made here.
            with mock.patch.object(lufs_api.os, "stat", side_effect=PermissionError(13, "no")), mock.patch.object(lufs_api.os, "open", side_effect=PermissionError(13, "no")):
                self.assertFalse(lufs_api._is_scanner_locked())
            status.write_text(json.dumps({"state": "done"}))
            with mock.patch.object(lufs_api, "_is_scanner_locked", side_effect=AssertionError):  # looking could get in the way of a new scan
                self.assertEqual(live_api._load_scanner_summary()["state"], "done")

    def test_lms_is_asked_where_it_listens(self):
        for told, url in (({}, "127.0.0.1:9000"), ({"http_port": 9001}, "127.0.0.1:9001"), ({"http_addr": "10.0.0.5", "http_port": 9002}, "10.0.0.5:9002")):
            (self.box / "server.json").write_text(json.dumps(told))
            self.assertEqual(lms_state.rpc_url(), f"http://{url}/jsonrpc.js")

    def test_every_lossless_type_goes_through_the_dsp(self):
        plugin = (REPO / "lms-plugin/HiFiDSPCaps/Plugin.pm").read_text()
        types = re.search(r"%LOSSLESS_IN = .*qw\((.*)\)", plugin)[1].split()
        self.assertIn("alcx", types)  # what LMS calls ALAC in an MP4 file whose audio comes before its index
        rules = lms_bridge.build_lms_custom_convert(presets.DEFAULT_CONFIG)
        for kind in types:
            for out in ("flc", "wav", "pcm", "mp3"):
                found = re.findall(rf"^{kind} {out} \* \*\n\t#.*\n\t(\S+)", rules, re.M)
                self.assertEqual(found, ["[hifi-pipeline]"], (kind, out))
                # LMS limits the bitrate of a player with rules that take it, and MP3 alone can keep to it.
                self.assertEqual(bool(re.search(rf"^{kind} {out} \* \*\n\t# FB:{{BITRATE=--bitrate=%B}}T.*\n.* \$BITRATE\$$", rules, re.M)),
                                 out == "mp3", (kind, out))
        for kind in ("alc", "alcx"):
            self.assertEqual(canonical_in_fmt("mov,mp4,m4a,3gp,3g2,mj2", kind), "alc")


if __name__ == "__main__":
    unittest.main()
