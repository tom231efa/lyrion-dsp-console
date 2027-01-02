"""When the library is scanned by itself. The clock and the scans are stood in for, apart from the last test.

    python3 -m unittest tests.test_lufs_schedule
"""

import asyncio
import contextlib
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "scripts"), str(REPO / "web")]

from hifi_lufs import progress  # noqa: E402

try:
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from dsp_app import api, constants, lms_state, lufs_api, lufs_schedule, presets
except ImportError:
    api = None

DAY = {"after_update": True, "repeat": "day", "time": "03:00", "weekday": 0, "parallel": 2}
WEEK, OFF = DAY | {"repeat": "week", "weekday": 2}, DAY | {"repeat": "off"}
HOUR = 3600


@unittest.skipUnless(api, "needs aiohttp")
class ScheduleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)
        self.addCleanup(time.tzset)
        zone = mock.patch.dict(os.environ, {"TZ": "CET-1CEST,M3.5.0,M10.5.0/3"})  # Berlin, also where there are no files of the time zones
        zone.start()
        self.addCleanup(zone.stop)
        time.tzset()
        self.up, self.ahead = 1000.0, 0.0  # the clock that nobody can set, and how far the other one is ahead of it
        self.updated, self.long, self.ends, self.until, self.wanted = None, 60, "done", 0.0, True
        self.scans, self.began, self.job = [], 0.0, 0
        replaced = {(constants, "CONFIG_DIR"): self.box, (constants, "LUFS_DB_FILE"): self.box / "db", (constants, "LUFS_SCAN_STATUS_FILE"): self.box / "status",
                    (lufs_schedule, "time"): SimpleNamespace(monotonic=lambda: self.up, time=self.wall, tzset=time.tzset), (lms_state, "library_scanned"): lambda: self.updated,
                    (lufs_schedule, "_wanted"): lambda cfg: self.wanted, (lufs_schedule.storage, "ensure_config"): dict, (lufs_schedule, "_RUNNING"): None,
                    (lufs_api, "start_scan"): self.start_scan, (lufs_api, "_is_scanner_locked"): lambda: self.up < self.until, (lufs_api, "_read_lufs_status_sync"): self.status}
        for (owner, name), stand_in in replaced.items():
            patch = mock.patch.object(owner, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)
        meta = mock.patch.dict(lufs_api._ACTIVE_SCAN_META, clear=True)
        meta.start()
        self.addCleanup(meta.stop)

    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 60  # days pass without a pause

    def wall(self):
        return self.up + self.ahead

    def at(self, text):
        """Sets the clock."""
        self.ahead = datetime.fromisoformat(text).timestamp() - self.up

    async def start_scan(self, scope, force):
        self.assertEqual([scope, force], ["missing", False])
        self.scans.append(datetime.fromtimestamp(self.wall()).strftime("%d %H:%M"))
        self.until, self.began, self.job = self.up + self.long, self.wall(), self.job + 1
        lufs_api._ACTIVE_SCAN_META["job_id"] = str(self.job)
        self.note("failed", "interrupted")
        return web.Response(status=202)

    def note(self, state, error="", settled=None):
        """What the scanner keeps of a scan."""
        before = progress.read_last(str(constants.LUFS_DB_FILE)).get("settled", 0)
        (self.box / "lufs_last_scan.json").write_text(json.dumps({
            "job_id": str(self.job), "state": state, "scope": "missing", "force": False, "started_at": int(self.began), "seconds": 1, "measured": 0, "failed": 0,
            "error": error, "settled": int(before if settled is None else settled)}))

    def status(self):
        return {"state": self.ends, "job_id": str(self.job), "retry": False}

    def set(self, plan):
        new = self.box / "new"
        new.write_text(json.dumps(plan) if isinstance(plan, dict) else plan)
        os.utime(new, (self.wall(), self.wall()))
        new.replace(self.box / "loudness_scan.json")

    def restart(self):
        self.music, self.until = lufs_schedule.begin(), 0.0

    async def pass_time(self, seconds, step=20):
        """What was started meanwhile."""
        self.scans.clear()
        for _ in range(int(seconds / step)):
            self.up += step
            if 0 < self.until <= self.up:
                if self.ends in ("done", "stopped"):
                    self.note(self.ends, settled=self.began if self.ends == "done" else self.wall())
                else:
                    self.note("failed", "no")
                self.until = 0.0 if self.until <= self.up else self.until
            await self.music.measure_when_due()
        return self.scans[:]

    async def test_every_day_or_week_at_that_time(self):
        self.at("2027-01-02T14:00")  # a Saturday
        self.set(DAY)
        self.restart()
        self.assertEqual(self.music.next_start(), "2027-01-03T03:00")
        self.assertEqual(await self.pass_time(72 * HOUR), ["03 03:00", "04 03:00", "05 03:00"])
        self.set(WEEK | {"time": "23:59"})
        self.assertEqual(self.music.next_start(), "2027-01-06T23:59")
        self.assertEqual(await self.pass_time(14 * 24 * HOUR), ["06 23:59", "13 23:59"])

    async def test_a_new_schedule_counts_at_once(self):
        self.at("2027-01-02T14:00")
        self.restart()
        self.assertEqual(await self.pass_time(HOUR), ["02 14:02"])
        self.assertEqual(self.music.next_start(), "2027-01-03T02:02")
        self.set(DAY | {"time": "14:59"})  # which has just passed
        self.assertEqual(self.music.next_start(), "2027-01-03T14:59")
        self.set(DAY | {"time": "15:01"})
        self.assertEqual(await self.pass_time(13 * HOUR), ["02 15:01"])
        self.set(DAY | {"time": "03:30"})  # since the last scan, but not since it was set
        self.assertEqual([await self.pass_time(600), self.music.next_start()], [[], "2027-01-04T03:30"])
        self.at("2027-01-03T04:00")
        self.set(DAY | {"repeat": "12h"})
        self.assertEqual(self.music.next_start(), "2027-01-03T16:00")
        self.set(DAY | {"repeat": "12h", "parallel": 4})  # says nothing about the time
        self.up += HOUR
        self.assertEqual(self.music.next_start(), "2027-01-03T16:00")
        self.set(OFF)
        self.assertEqual([self.music.next_start(), await self.pass_time(48 * HOUR)], [None, []])

    async def test_the_time_comes_while_another_scan_runs(self):
        self.at("2027-01-02T02:00")
        self.set(DAY)
        self.restart()
        self.until = self.up + 2 * HOUR
        self.assertEqual(await self.pass_time(24 * HOUR), ["02 04:00"])

    async def test_what_came_while_the_server_was_off_is_made_up_for(self):
        """If the last scan that went through the library started before, and only then. Otherwise the start is no reason for one."""
        at = datetime.fromisoformat
        for plan, settled, updated, scans in (
            (DAY, "2027-01-02T02:59", None, ["02 14:02"]), (DAY, "2027-01-02T03:00", None, []), (WEEK, "2026-12-30T02:00", None, ["02 14:02"]), (WEEK, "2026-12-30T04:00", None, []),
            (DAY, "2027-01-02T09:00", "2027-01-02T10:00", ["02 14:02"]), (DAY, "2027-01-02T11:00", "2027-01-02T10:00", []), (OFF, "2027-01-02T09:00", "2027-01-02T10:00", ["02 14:02"]),
            (OFF, "2026-01-02T09:00", None, []), (DAY | {"after_update": False}, "2027-01-02T09:00", "2027-01-02T10:00", []),
            (OFF | {"after_update": False}, "2026-01-02T09:00", "2027-01-02T10:00", []), (DAY | {"repeat": "12h"}, "2027-01-02T13:59", None, ["02 14:02"]),
            (DAY, "2029-01-01T00:00", None, ["02 14:02"]),  # by a clock that was wrong
        ):
            with self.subTest(plan=plan, settled=settled, updated=updated):
                self.at("2026-01-01T00:00")
                self.set(plan)
                self.at("2027-01-02T14:00")
                self.note("done", settled=at(settled).timestamp())
                self.updated = updated and at(updated).timestamp()
                self.restart()
                shown = self.music.next_start()
                self.assertEqual(shown == "2027-01-02T14:02", bool(scans), shown)
                self.assertEqual(await self.pass_time(6 * HOUR), scans)

    async def test_a_schedule_that_was_set_after_the_time_of_the_day_has_missed_nothing(self):
        self.at("2027-01-02T14:00")
        self.note("done", settled=self.wall() - 20 * HOUR)
        self.set(DAY)
        self.up += HOUR
        self.restart()
        self.assertEqual(await self.pass_time(6 * HOUR), [])

    async def test_a_scan_that_ended_with_the_server_is_made_up_for(self):
        self.at("2027-01-02T14:00")
        for plan, scans in ((OFF, ["02 14:02"]), (OFF | {"after_update": False}, [])):
            self.at("2027-01-02T14:00")
            self.set(plan)
            self.note("failed", "interrupted", settled=self.wall())
            self.restart()
            self.assertEqual(await self.pass_time(6 * HOUR), scans)

    async def test_the_time_comes_right_after_the_start(self):
        self.at("2027-01-02T02:59")
        self.note("done", settled=self.wall() - 20 * HOUR)
        self.set(DAY)
        self.restart()
        self.assertEqual(await self.pass_time(12 * HOUR), ["02 03:00"])

    async def test_the_clocks_change(self):
        for day, time_of_day, scans in (("2027-03-27", "02:30", ["27 02:30", "28 03:30", "29 02:30"]), ("2027-03-27", "03:00", ["27 03:00", "28 03:00", "29 03:00"]),
                                        ("2027-10-30", "02:30", ["30 02:30", "31 02:30", "01 02:30"]), ("2027-10-30", "03:00", ["30 03:00", "31 03:00", "01 03:00"])):
            for parts in (1, 30):  # also if the server is started anew again and again
                with self.subTest(day=day, time=time_of_day, parts=parts):
                    self.at(f"{day}T00:00")
                    self.set(DAY | {"time": time_of_day})
                    self.note("done", settled=self.wall())
                    got = []
                    for _ in range(parts):
                        self.restart()
                        got += await self.pass_time(72 * HOUR / parts)
                    self.assertEqual(got, scans)

    async def test_an_hour_that_comes_twice_has_one_turn(self):
        plan, first = lufs_schedule.Schedule(repeat="day", time="02:30"), datetime(2027, 10, 31, 2, 30).timestamp()
        self.assertEqual([plan.turn_after(first - 1), plan.turn_after(first + 2400), plan.turn_after(first + HOUR)], [first, *[datetime(2027, 11, 1, 2, 30).timestamp()] * 2])

    async def test_the_clock_is_set(self):
        for shift, scans in ((-5, ["03 03:00", "04 03:00"]), (-HOUR, ["03 03:00"]), (HOUR, ["03 03:00", "04 03:00"]), (-36 * HOUR, ["01 03:00", "02 03:00"]),
                             (400 * 24 * HOUR, ["06 03:01", "07 03:00", "08 03:00"])):  # one for all the days in between
            with self.subTest(shift=shift):
                self.at("2027-01-02T00:00")
                self.set(DAY)
                self.note("done", settled=self.wall())
                self.restart()
                self.assertEqual(await self.pass_time(3 * HOUR + 40), ["02 03:00"])
                self.ahead += shift
                self.assertEqual(await self.pass_time(48 * HOUR), scans)
        # As on a small computer, whose clock stands still while it is off: it is set a minute after the start.
        self.at("2027-01-02T01:00")
        self.set(DAY)
        self.note("done", settled=self.wall())
        self.restart()
        self.assertEqual(await self.pass_time(60), [])
        self.at("2027-01-02T09:00")
        self.assertEqual(await self.pass_time(12 * HOUR), ["02 09:00"])
        # And one that was ahead has not had its turn yet.
        self.at("2027-01-03T08:00")
        self.restart()
        await self.pass_time(HOUR)
        self.at("2027-01-03T02:00")
        self.assertEqual(await self.pass_time(6 * HOUR), ["03 03:00"])

    async def test_a_leap_second_or_a_clock_that_runs_a_little_fast_does_not_scan_twice(self):
        self.at("2027-01-01T00:00")
        self.set(DAY)
        self.note("done", settled=self.wall())
        self.restart()
        self.long, got = 2, []
        for _ in range(24 * 12 * 5):  # set back by a second every five minutes
            got += await self.pass_time(300, step=5)
            self.ahead -= 1
        self.assertEqual(got, [f"0{day} 03:00" for day in range(1, 6)])

    async def test_an_update_of_the_library_counts_only_if_the_user_wants_it(self):
        self.at("2027-01-02T14:00")
        for plan, scans in ((DAY, ["02 14:10"]), (OFF, ["02 14:10"]), (DAY | {"after_update": False}, []), (DAY | {"after_update": False, "repeat": "12h"}, ["02 14:02"])):
            with self.subTest(plan):
                self.at("2027-01-02T14:00")
                self.updated = None
                self.note("done", settled=self.wall())
                self.set(plan)
                self.restart()
                got = await self.pass_time(600)
                self.updated = self.wall()
                self.assertEqual(got + await self.pass_time(6 * HOUR), scans)

    async def test_an_update_that_waits_is_dropped_with_the_wish_for_it(self):
        self.at("2027-01-02T14:00")
        self.note("done", settled=self.wall())
        self.set(DAY)
        self.restart()
        self.until, self.updated = self.up + HOUR, self.wall()
        self.assertEqual(await self.pass_time(600), [])
        self.assertEqual(self.music.next_start(), "2027-01-02T14:10")  # as soon as it can
        self.set(DAY | {"after_update": False})
        self.assertEqual(await self.pass_time(6 * HOUR), [])

    async def test_a_failure_is_tried_again_by_the_same_rule(self):
        self.at("2027-01-02T00:00")
        self.ends = "failed"
        self.note("done", settled=self.wall())
        self.set(DAY)
        self.restart()
        self.assertEqual(await self.pass_time(24 * HOUR + 600), ["02 03:00", "02 03:16", "02 03:47", "02 04:48", "02 06:49", "02 10:50", "02 18:51"])
        self.set(OFF | {"after_update": False})
        self.assertEqual(await self.pass_time(24 * HOUR), [])
        self.set(OFF)
        self.assertEqual(await self.pass_time(24 * HOUR), [])
        self.at("2027-01-06T02:50")  # a Wednesday; twice as long each time, but half a day at most
        self.set(WEEK)
        self.ends = "done"
        await self.pass_time(HOUR)
        self.ends, self.updated = "failed", self.wall()
        self.assertEqual(await self.pass_time(42 * HOUR), ["06 03:50", "06 04:06", "06 04:37", "06 05:38", "06 07:39", "06 11:40", "06 19:41", "07 07:42", "07 19:43"])

    async def test_never_means_never(self):
        self.at("2027-01-02T02:00")
        self.set(DAY | {"after_update": False, "repeat": "off"})
        self.restart()
        self.updated = self.wall()
        self.assertEqual([self.music.next_start(), await self.pass_time(48 * HOUR)], [None, []])

    async def test_after_a_stop_nothing_is_made_up_for(self):
        """Neither a retry nor what came due during the scan: only the next time, or the next update of the library."""
        self.at("2027-01-02T02:58")
        self.set(DAY)
        self.restart()
        self.note("done", settled=self.wall())
        self.until, self.updated, self.music.soon["retry"] = self.up + 2 * HOUR, self.wall(), self.up + HOUR
        await self.pass_time(HOUR)
        lufs_schedule.user_stopped()
        self.until = 0.0
        self.note("stopped", settled=self.wall())
        self.assertEqual(await self.pass_time(12 * HOUR), [])
        self.restart()
        self.assertEqual(await self.pass_time(6 * HOUR), [])
        self.updated, self.ends = self.wall(), "stopped"  # by the signal alone, without the console
        self.assertEqual(await self.pass_time(3 * HOUR), ["02 21:58"])
        self.assertEqual(await self.pass_time(24 * HOUR), ["03 03:00"])
        # The next one that fails is tried again as soon as the first.
        self.ends = "failed"
        self.updated = self.wall()
        await self.pass_time(HOUR)
        lufs_schedule.user_stopped()
        self.updated = self.wall()
        self.assertEqual(await self.pass_time(1500), ["04 01:58", "04 02:14"])
        self.ends = "done"
        await self.pass_time(HOUR)
        # Twice a day: half a day after the last one, or when that has passed, half a day from now.
        self.set(DAY | {"repeat": "12h"})
        self.ends = "done"
        await self.pass_time(HOUR)
        next_one = self.music.next_start()
        lufs_schedule.user_stopped()
        self.assertEqual(self.music.next_start(), next_one)
        self.until = self.up + 20 * HOUR
        await self.pass_time(19 * HOUR)
        lufs_schedule.user_stopped()
        self.until = 0.0
        self.assertEqual(await self.pass_time(11.9 * HOUR), [])
        self.assertEqual(len(await self.pass_time(0.2 * HOUR)), 1)

    async def test_no_scan_begins_while_one_is_being_stopped(self):
        """It has to be killed if it does not react, and only then its state says that the user stopped it."""
        self.at("2027-01-02T14:00")
        self.restart()
        async with lufs_api._get_scan_launch_lock():
            self.assertEqual(await self.pass_time(HOUR), [])
        self.assertEqual(await self.pass_time(60), ["02 15:00"])

    async def test_without_use_for_the_loudness_nothing_is_scanned_until_the_user_sets_a_schedule(self):
        self.at("2027-01-02T14:00")
        self.wanted = False
        self.restart()
        nothing, measured = ({"tracks": tracks, "missing": 0} for tracks in (0, 1))
        self.assertEqual([lufs_schedule.waits_for_use(nothing), lufs_schedule.waits_for_use(measured), lufs_schedule.waits_for_use(nothing | {"error": True})], [True, False, False])
        self.assertEqual([await self.pass_time(13 * HOUR), lufs_schedule.describe(True)["next"]], [[], None])
        self.set(DAY | {"repeat": "12h"})
        self.assertEqual([lufs_schedule.waits_for_use(nothing), await self.pass_time(12 * HOUR)], [False, ["03 15:00"]])
        self.wanted = mock.Mock(side_effect=ValueError)
        (self.box / "loudness_scan.json").unlink()
        with mock.patch.object(lufs_schedule, "_wanted", self.wanted):
            self.assertFalse(lufs_schedule.waits_for_use(nothing))  # it is tried again

    async def test_a_preset_that_puts_the_loudness_to_use_starts_the_first_scan(self):
        """And not at the next turn, which is half a day later: the page says that it waits for just that."""
        self.at("2027-01-02T14:00")
        self.wanted = False
        self.restart()
        self.assertEqual(await self.pass_time(HOUR), [])
        self.wanted = True
        self.assertIn(self.music.next_start(), ("2027-01-02T15:00", "2027-01-02T15:01"))
        self.assertEqual(await self.pass_time(60), ["02 15:00"])
        self.assertEqual([self.music.next_start(), await self.pass_time(11 * HOUR)], ["2027-01-03T03:00", []])

    async def test_a_schedule_that_is_set_just_when_a_scan_is_due_decides(self):
        """While it is found out whether the loudness is used at all, which takes a moment."""
        for plan, then in ((DAY | {"repeat": "off", "after_update": False}, []), (DAY, []), (DAY | {"repeat": "12h"}, ["02 14:02"])):
            with self.subTest(plan), mock.patch.object(lufs_schedule, "_SEEN", None):
                self.at("2027-01-02T14:00")
                (self.box / "loudness_scan.json").unlink(missing_ok=True)
                self.restart()
                with mock.patch.object(lufs_schedule, "_wanted", lambda cfg: not self.set(plan)):
                    self.assertEqual(await self.pass_time(600), then)

    async def test_a_scan_that_is_stopped_right_after_the_start_does_not_begin_again(self):
        self.at("2027-01-02T14:00")
        self.restart()
        self.assertEqual(await self.pass_time(60), [])
        lufs_schedule.user_stopped()
        self.assertEqual([self.music.next_start(), await self.pass_time(11.9 * HOUR)], ["2027-01-03T02:01", []])

    async def test_a_file_that_is_not_in_order_counts_as_none(self):
        default = lufs_schedule.Schedule()
        self.assertEqual(lufs_schedule.schedule(), default)
        for text in ("", "{", "[]", "3", '"x"', "\0", *(DAY | {key: value} for key, value in (
                ("after_update", 1), ("repeat", "6h"), ("repeat", ["day"]), ("time", "24:00"), ("time", "3:00"), ("time", "03:00\n"), ("time", "０３:00"), ("time", 3), ("weekday", 7), ("weekday", -1),
                ("weekday", True), ("weekday", 1.0), ("parallel", 3), ("parallel", True), ("parallel", "2")))):
            self.set(text)
            self.assertEqual(lufs_schedule.schedule(), default, text)
        # Of another version: what it does not know has no meaning, what is missing is as usual.
        self.set({"repeat": "week", "more": 1})
        self.assertEqual(lufs_schedule.schedule().shown(), DAY | {"repeat": "week"})
        with mock.patch.object(Path, "stat", side_effect=PermissionError):  # for once
            self.assertEqual(lufs_schedule.schedule().repeat, "week")

    async def test_an_impossible_clock_does_not_end_the_loop(self):
        self.at("2027-01-02T02:00")
        self.set(DAY)
        self.restart()
        with mock.patch.object(lufs_schedule, "_wall", side_effect=OverflowError("no")), contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(await self.pass_time(600), [])
        self.assertEqual(said.getvalue().count("\n"), 1)
        self.assertEqual(await self.pass_time(2 * HOUR), ["02 03:00"])


@unittest.skipUnless(api, "needs aiohttp")
class PageTest(unittest.IsolatedAsyncioTestCase):
    """The requests of the page, and the loop of a console that runs without the plug-in."""

    async def asyncSetUp(self):
        from tests.test_lufs_stop import set_up_console

        self.box, self.client = await set_up_console(self)

    async def post(self, body):
        reply = await self.client.post("/api/lufs/schedule", data=body if isinstance(body, str) else json.dumps(body))
        return reply.status, await reply.json()

    async def status(self):
        return await (await self.client.get("/api/lufs/status")).json()

    async def test_the_schedule_is_shown_and_saved(self):
        got = await self.status()
        default = {"after_update": True, "repeat": "12h", "time": "03:00", "weekday": 0, "parallel": 2}
        self.assertEqual([got["schedule"], got["next"], got["waiting_for_use"], got["last"], got["failures"]], [default, None, True, None, []])
        self.assertEqual([got["cache"]["median_lufs"], got["cache"]["range_lufs"]], [None, None])
        for wrong in ("", "{", "[]", {}, DAY | {"time": "3"}, DAY | {"more": 1}, {key: value for key, value in DAY.items() if key != "parallel"}, '{"repeat": "day", "repeat": "day"}'):
            self.assertEqual((await self.post(wrong))[0], 400, wrong)
        self.assertFalse((constants.CONFIG_DIR / "loudness_scan.json").exists())
        status, got = await self.post(WEEK | {"parallel": 4})
        self.assertEqual([status, got["ok"], got["schedule"], got["waiting_for_use"]], [200, True, WEEK | {"parallel": 4}, False])
        then = datetime.fromisoformat(got["next"])
        self.assertEqual([then.weekday(), then.hour, then.minute], [2, 3, 0])
        self.assertEqual(json.loads((constants.CONFIG_DIR / "loudness_scan.json").read_text()), WEEK | {"parallel": 4})
        self.assertEqual({key: (await self.status())[key] for key in ("schedule", "next", "waiting_for_use")}, {key: got[key] for key in ("schedule", "next", "waiting_for_use")})
        with mock.patch.object(lufs_schedule.storage, "atomic_write_text", side_effect=OSError("full")):
            self.assertEqual((await self.post(DAY))[0], 503)

    async def test_a_preset_that_uses_the_loudness_ends_the_wait(self):
        config = json.loads(json.dumps(presets.DEFAULT_CONFIG))
        config["presets"][config["default_preset"]]["effects"]["loudness_match"] = {"enabled": True, "track_mode": "album"}
        with mock.patch.object(lufs_schedule.storage, "ensure_config", lambda: config):
            got = await self.status()
        self.assertEqual([got["waiting_for_use"], got["next"] is None], [False, False])

    async def test_only_one_loop_looks_for_new_music(self):
        """The plug-in has its own, which ends with it."""
        for managed in (False, True):
            with mock.patch.object(constants, "MANAGED", managed), mock.patch.object(lufs_schedule, "follow", wraps=lufs_schedule.follow) as follow:
                server = TestServer(api.create_app())
                await server.start_server()
                await server.close()
            self.assertEqual(follow.call_count, 0 if managed else 1)

    async def test_as_many_tracks_at_once_as_the_user_wants_also_by_hand(self):
        (self.box / "music").mkdir(exist_ok=True)
        for parallel in (None, 1, 4):
            if parallel:
                await self.post(DAY | {"parallel": parallel})
            with mock.patch.object(lufs_api.subprocess, "Popen", side_effect=OSError("no")) as started:
                self.assertEqual((await self.client.post("/api/lufs/scan", json={"scope": "library"})).status, 503)
            command = started.call_args.args[0]
            self.assertEqual(command[command.index("--workers") + 1], str(parallel or 2))

    async def test_the_scanner_really_starts_when_the_time_comes(self):
        from tests.test_lufs_stop import write_song

        write_song(self.box / "music/a/1.wav")
        for task in self.client.app["tasks"]:  # it would take the same turn, but looks less often
            task.cancel()
        now = datetime.now()
        with mock.patch.object(lufs_schedule, "CHECK_SEC", 0.05), mock.patch.object(lufs_schedule, "_wall", lambda: time.time() + ahead):
            ahead = now.replace(hour=2, minute=59, second=59, microsecond=0).timestamp() - now.timestamp() - 1
            loop = asyncio.create_task(lufs_schedule.follow())
            self.addCleanup(loop.cancel)
            await asyncio.sleep(0.1)
            self.assertEqual((await self.post(DAY))[1]["next"][-5:], "03:00")
            for _ in range(600):
                got = await self.status()
                if got["last"] and not got["active"]:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual([got["last"][key] for key in ("state", "scope", "measured")], ["done", "missing", 1])
            self.assertEqual([got["next"][-5:], got["cache"]["median_lufs"], got["cache"]["range_lufs"]], ["03:00", *(lambda v: (v, [v, v]))(got["cache"]["median_lufs"])])
            self.assertTrue(-20 < got["cache"]["median_lufs"] < -5 and math.isfinite(got["cache"]["median_lufs"]))
            await asyncio.sleep(1)
            self.assertEqual((await self.status())["last"], got["last"])


if __name__ == "__main__":
    unittest.main()
