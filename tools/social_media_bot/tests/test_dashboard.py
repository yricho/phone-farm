"""Tests for the dashboard state, job queue and HTTP API."""

import contextlib
import io
import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dashboard  # noqa: E402
from platforms import default_platforms  # noqa: E402
from rack import DeviceSpec, Rack, load_rack  # noqa: E402
from social_media_bot import DeviceNotConnectedError, DeviceTaskResult  # noqa: E402


def make_rack(count=4, name="rack-test"):
    return Rack(
        name=name,
        host="10.0.0.5",
        devices=[
            DeviceSpec(
                f"d{index}",
                4723 + index,
                {"device_name": f"slot-{index}"},
            )
            for index in range(count)
        ],
    )


class FakeScreenDriver:
    """Minimal driver exposing Appium's screenshot + input APIs."""

    def __init__(self, frame=b"\x89PNG\r\n\x1a\nfake-frame"):
        self.frame = frame
        self.calls = 0
        self.scripts = []
        self.taps = []
        self.swipes = []
        self.keys = []

    def get_screenshot_as_png(self):
        self.calls += 1
        return self.frame

    def get_window_size(self):
        return {"width": 1080, "height": 2400}

    def execute_script(self, script, args=None):
        self.scripts.append((script, args))
        if script == "mobile: clickGesture":
            self.taps.append(args)
        return None

    def tap(self, coordinates):
        self.taps.append({"tap": coordinates})

    def swipe(self, start_x, start_y, end_x, end_y, duration):
        self.swipes.append((start_x, start_y, end_x, end_y, duration))

    def press_keycode(self, keycode):
        self.keys.append(keycode)


class FakeBot:
    """In-memory stand-in for SocialMediaBot."""

    def __init__(self, rack=None, driver_factory=None):
        self._connections = {}
        self.connect_calls = []
        self.run_calls = []
        self.disconnect_calls = 0
        self.last_connect_failures = {}
        self.driver_factory = driver_factory or (lambda udid: object())
        if rack is not None:
            self.connect_devices(rack)

    @property
    def connections(self):
        return dict(self._connections)

    @property
    def device_ids(self):
        return tuple(self._connections)

    def connect_devices(self, rack, *, continue_on_error=False, max_workers=None):
        self.connect_calls.append(rack)
        connected = {}
        self.last_connect_failures = {}
        for spec in rack.devices:
            if spec.udid == "broken":
                self.last_connect_failures[spec.udid] = "session boom"
                continue
            self._connections[spec.udid] = SimpleNamespace(
                session_id=f"session-{spec.udid}",
                server_url=f"http://{rack.host}:{spec.appium_port}",
            )
            connected[spec.udid] = SimpleNamespace(session_id=f"session-{spec.udid}")
        return connected

    def disconnect_all(self):
        self.disconnect_calls += 1
        count = len(self._connections)
        self._connections.clear()
        return count

    def run_on_devices(
        self, action, udids=None, *, max_workers=None, raise_on_error=False
    ):
        targets = list(udids if udids is not None else self._connections)
        self.run_calls.append((targets, max_workers))
        results = {}
        for udid in targets:
            try:
                results[udid] = DeviceTaskResult(
                    udid, result=action(object(), udid)
                )
            except Exception as exc:  # noqa: BLE001 - collected per device
                results[udid] = DeviceTaskResult(udid, error=exc)
        return results

    def get_driver(self, udid):
        if udid not in self._connections:
            raise DeviceNotConnectedError(udid)
        return self.driver_factory(udid)


def fake_actions():
    return {
        "follow": lambda driver, username: {
            "username": username,
            "status": "followed",
        },
        "post": lambda driver, text: {"post_text": text, "status": "posted"},
        "comment": lambda driver, url, text: {
            "target_url": url,
            "comment_text": text,
            "status": "commented",
        },
        "report": lambda driver, url, reason: {
            "target_url": url,
            "reason": reason,
            "status": "reported",
        },
    }


def wait_job(state, job_id, timeout=3.0, statuses=("succeeded", "failed")):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = state.get_job(job_id)
        if job is not None and job["status"] in statuses:
            return job
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not finish: {state.get_job(job_id)}")


class DashboardStateTests(unittest.TestCase):
    def setUp(self):
        self.rack = make_rack()
        self.bot = FakeBot()
        self.state = dashboard.DashboardState(
            self.bot, self.rack, max_workers=2, actions=fake_actions()
        )
        self.addCleanup(self.state.shutdown)

    def test_status_reports_devices_and_summary(self):
        snapshot = self.state.status()

        self.assertEqual(snapshot["rack"]["name"], "rack-test")
        self.assertEqual(snapshot["summary"]["total"], 4)
        self.assertEqual(snapshot["summary"]["connected"], 0)
        self.assertEqual(snapshot["devices"][0]["slot"], "slot-0")
        self.assertFalse(snapshot["devices"][0]["connected"])

        self.bot.connect_devices(self.rack)
        snapshot = self.state.status()

        self.assertEqual(snapshot["summary"]["connected"], 4)
        self.assertTrue(snapshot["devices"][0]["connected"])
        self.assertEqual(snapshot["devices"][0]["session_id"], "session-d0")

    def test_mute_state_survives_a_dashboard_restart(self):
        bot = FakeBot(
            rack=self.rack, driver_factory=lambda udid: FakeScreenDriver()
        )
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "rack.json"
            state = dashboard.DashboardState(
                bot,
                self.rack,
                actions=fake_actions(),
                manifest_path=manifest,
            )
            try:
                with mock.patch.object(
                    dashboard, "_adb_shell", return_value=None
                ):
                    result = state.set_device_muted("d0", True)
                self.assertTrue(result["muted"])

                reloaded = dashboard.DashboardState(
                    bot,
                    self.rack,
                    actions=fake_actions(),
                    manifest_path=manifest,
                )
                try:
                    devices = {
                        device["udid"]: device
                        for device in reloaded.status()["devices"]
                    }
                    self.assertTrue(devices["d0"]["muted"])
                    self.assertFalse(devices["d1"]["muted"])
                finally:
                    reloaded.shutdown()
            finally:
                state.shutdown()

    def test_close_apps_job_terminates_platform_packages(self):
        driver = FakeScreenDriver()
        bot = FakeBot(rack=self.rack, driver_factory=lambda udid: driver)
        state = dashboard.DashboardState(
            bot,
            self.rack,
            platforms=default_platforms(),
            max_workers=2,
        )
        self.addCleanup(state.shutdown)

        job = state.submit_close_apps()
        done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 4)
        device = done["result"]["devices"]["d0"]
        self.assertTrue(device["ok"])
        self.assertIn("com.facebook.katana", device["closed"])
        self.assertIn("com.instagram.android", device["closed"])
        self.assertIn("com.zhiliaoapp.musically", device["closed"])
        self.assertIn(
            ("mobile: terminateApp", {"appId": "com.facebook.katana"}),
            driver.scripts,
        )
        self.assertEqual(driver.keys[-1], dashboard.KEYCODE_HOME)

        single = state.submit_close_apps(target="d1")
        single_done = wait_job(state, single["id"])
        self.assertEqual(single_done["status"], "succeeded")
        self.assertEqual(list(single_done["result"]["devices"]), ["d1"])

        for kwargs in ({"target": "nope"}, {"platforms": ["nope"]}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    state.submit_close_apps(**kwargs)

    def test_close_apps_skips_missing_packages(self):
        class MissingDriver(FakeScreenDriver):
            def execute_script(self, script, args=None):
                super().execute_script(script, args)
                if (
                    script == "mobile: terminateApp"
                    and (args or {}).get("appId") == "com.instagram.barcelona"
                ):
                    raise RuntimeError("App is not installed")
                return True

        outcome = dashboard.close_apps(
            MissingDriver(),
            ["com.facebook.katana", "com.instagram.barcelona"],
        )

        self.assertEqual(outcome["closed"], ["com.facebook.katana"])
        self.assertEqual(outcome["skipped"], ["com.instagram.barcelona"])
        self.assertEqual(outcome["failed"], {})

    def test_close_apps_reports_driver_errors(self):
        class BrokenDriver(FakeScreenDriver):
            def execute_script(self, script, args=None):
                raise RuntimeError("driver is gone")

        outcome = dashboard.close_apps(BrokenDriver(), ["com.facebook.katana"])

        self.assertEqual(outcome["closed"], [])
        self.assertIn("com.facebook.katana", outcome["failed"])
        self.assertIn("driver is gone", outcome["failed"]["com.facebook.katana"])

    def test_reset_daily_usage_clears_today_counters(self):
        self.state._consume_limit("facebook", "follow", "d0")
        self.state._consume_limit("facebook", "follow", "d0")
        self.state._consume_limit("facebook", "follow", "d1")
        self.assertEqual(
            self.state.automation_snapshot()["usage"],
            {"facebook|follow|d0": 2, "facebook|follow|d1": 1},
        )

        snapshot = self.state.reset_daily_usage()

        self.assertEqual(snapshot["usage"], {})
        self.assertEqual(snapshot["reset"], {"device": "all", "counters": 2})
        self.assertEqual(
            snapshot["limits"]["follow"],
            dashboard.DEFAULT_DAILY_LIMITS["follow"],
        )

    def test_reset_daily_usage_can_target_one_device(self):
        self.state._consume_limit("facebook", "follow", "d0")
        self.state._consume_limit("facebook", "follow", "d1")

        snapshot = self.state.reset_daily_usage("d0")

        self.assertEqual(set(snapshot["usage"]), {"facebook|follow|d1"})
        self.assertEqual(snapshot["reset"], {"device": "d0", "counters": 1})

        with self.assertRaises(ValueError):
            self.state.reset_daily_usage("nope")
        with self.assertRaises(ValueError):
            self.state.reset_daily_usage(123)

    def test_connect_job_connects_the_rack(self):
        job = self.state.submit_connect()
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["connected"], ["d0", "d1", "d2", "d3"])
        self.assertEqual(done["result"]["failed"], [])
        self.assertEqual(len(self.bot.connect_calls), 1)
        self.assertEqual(self.state.status()["summary"]["connected"], 4)

    def test_connect_job_reports_failure_reasons(self):
        rack = Rack(
            name="rack-test",
            host="10.0.0.5",
            devices=[DeviceSpec("broken", 4725, {"device_name": "slot-x"})],
        )
        state = dashboard.DashboardState(
            self.bot, rack, max_workers=2, actions=fake_actions()
        )
        self.addCleanup(state.shutdown)

        job = state.submit_connect()
        done = wait_job(state, job["id"])

        self.assertEqual(done["result"]["failed"], ["broken"])
        self.assertEqual(done["result"]["errors"], {"broken": "session boom"})
        self.assertIn("broken (session boom)", done["message"])
        self.assertEqual(done["status"], "failed")

    def test_connect_job_can_target_a_subset(self):
        job = self.state.submit_connect(["d1", "d3"])
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["result"]["connected"], ["d1", "d3"])
        self.assertEqual(len(self.bot.connect_calls[0]), 2)
        self.assertEqual(self.state.status()["summary"]["connected"], 2)

    def test_connect_job_rejects_unknown_device(self):
        with self.assertRaises(ValueError):
            self.state.submit_connect(["ghost"])

    def test_disconnect_job(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_disconnect()
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["closed"], 4)
        self.assertEqual(self.state.status()["summary"]["connected"], 0)

    def test_follow_action_on_all_devices(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_action(
            "follow", "all", {"username": "target.account"}
        )
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 4)
        self.assertEqual(done["result"]["failed"], 0)
        self.assertIn("Follow @target.account", done["label"])
        self.assertEqual(self.bot.run_calls[0][0], ["d0", "d1", "d2", "d3"])

    def test_post_action_on_one_device(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_action("post", "d1", {"text": "Halo"})
        done = wait_job(self.state, job["id"])

        self.assertEqual(list(done["result"]["devices"]), ["d1"])
        self.assertEqual(
            done["result"]["devices"]["d1"]["result"]["post_text"], "Halo"
        )
        self.assertEqual(self.bot.run_calls, [])

    def test_comment_action_on_one_device(self):
        self.bot.connect_devices(self.rack)
        url = "https://www.facebook.com/photo/?fbid=123"

        job = self.state.submit_action(
            "comment", "d1", {"url": url, "text": "Halo"}
        )
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertIn("Comment", done["label"])
        self.assertEqual(
            done["result"]["devices"]["d1"]["result"],
            {"target_url": url, "comment_text": "Halo", "status": "commented"},
        )

    def test_reply_is_no_longer_an_action(self):
        """A reply to a post is a comment, so the option was removed."""

        self.bot.connect_devices(self.rack)
        with self.assertRaises(ValueError):
            self.state.submit_action(
                "reply",
                "d1",
                {"url": "https://www.facebook.com/photo/?fbid=1", "text": "Halo"},
            )

    def test_action_error_includes_the_ui_dump_in_the_job_message(self):
        actions = fake_actions()

        def fail(driver, url, text):
            raise RuntimeError(
                "the comment text was typed but not sent "
                "(visible: Write a comment) (UI dump: /tmp/reply.xml, /tmp/reply.png)"
            )

        actions["comment"] = fail
        state = dashboard.DashboardState(
            self.bot, self.rack, max_workers=2, actions=actions
        )
        self.addCleanup(state.shutdown)
        self.bot.connect_devices(self.rack)

        job = state.submit_action(
            "comment",
            "all",
            {"url": "https://www.facebook.com/photo/?fbid=1", "text": "Halo"},
        )
        done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "failed")
        self.assertIn("UI dump: /tmp/reply.xml", done["message"])
        self.assertIn("d0", done["message"])

    def test_job_error_note_keeps_the_dump_tail(self):
        note = dashboard._job_error_note(
            "x" * 800 + " UI dump: C:\\Temp\\reply.xml, C:\\Temp\\reply.png"
        )

        self.assertIn("UI dump: C:\\Temp\\reply.xml", note)
        self.assertLessEqual(len(note), 500)

    def test_action_returns_the_phone_to_the_home_feed(self):
        self.bot.connect_devices(self.rack)
        with mock.patch.object(
            dashboard.PlatformAdapter, "go_home", autospec=True
        ) as go_home:
            state = dashboard.DashboardState(
                self.bot, self.rack, max_workers=1, actions=fake_actions()
            )
            self.addCleanup(state.shutdown)

            job = state.submit_action(
                "comment",
                "d1",
                {
                    "url": "https://www.facebook.com/example/posts/1",
                    "text": "Halo",
                },
            )
            done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(go_home.call_count, 1)

    def test_failed_action_still_returns_the_phone_home(self):
        actions = fake_actions()
        actions["comment"] = mock.Mock(side_effect=RuntimeError("boom"))
        self.bot.connect_devices(self.rack)
        with mock.patch.object(
            dashboard.PlatformAdapter, "go_home", autospec=True
        ) as go_home:
            state = dashboard.DashboardState(
                self.bot, self.rack, max_workers=1, actions=actions
            )
            self.addCleanup(state.shutdown)

            job = state.submit_action(
                "comment",
                "d1",
                {"url": "https://www.facebook.com/example/posts/1", "text": "Halo"},
            )
            done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "failed")
        self.assertEqual(go_home.call_count, 1)

    def test_bulk_action_returns_home_after_every_item(self):
        self.bot.connect_devices(self.rack)
        items = [
            "https://www.facebook.com/example/posts/1 | Satu",
            "https://www.facebook.com/example/posts/2 | Dua",
        ]
        with mock.patch.object(
            dashboard.PlatformAdapter, "go_home", autospec=True
        ) as go_home:
            state = dashboard.DashboardState(
                self.bot, self.rack, max_workers=1, actions=fake_actions()
            )
            self.addCleanup(state.shutdown)

            job = state.submit_bulk("comment", items, "d1")
            done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(go_home.call_count, 2)

    def test_human_activity_job_reports_its_stats(self):
        self.bot.connect_devices(self.rack)
        stats = {
            "seconds": 300.0,
            "scrolls": 41,
            "watches": 9,
            "backs": 4,
            "cancelled": False,
        }
        with mock.patch.object(
            dashboard, "human_browse", return_value=stats
        ) as browse, mock.patch.object(
            dashboard.DashboardState, "_open_platform_app",
            return_value=("com.facebook.katana", True),
        ):
            state = dashboard.DashboardState(
                self.bot, self.rack, max_workers=1
            )
            self.addCleanup(state.shutdown)

            job = state.submit_human("all", 5)
            self.assertIn("Aktivitas manusia 5 menit", job["label"])
            done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertIn("41 scroll", done["message"])
        self.assertIn("9 tonton", done["message"])
        self.assertIn("4 back", done["message"])
        self.assertEqual(browse.call_args.kwargs["seconds"], 300.0)
        self.assertEqual(
            browse.call_args.kwargs["package"], "com.facebook.katana"
        )

    def test_human_activity_is_cancellable(self):
        self.bot.connect_devices(self.rack)
        with mock.patch.object(
            dashboard,
            "human_browse",
            return_value={"seconds": 4.0, "cancelled": True},
        ):
            state = dashboard.DashboardState(
                self.bot, self.rack, max_workers=1
            )
            self.addCleanup(state.shutdown)
            job = state.submit_human("d1", 5)
            state.cancel_job(job["id"])
            done = wait_job(
                state,
                job["id"],
                statuses=("succeeded", "failed", "cancelled"),
            )

        self.assertEqual(done["status"], "cancelled")

    def test_human_activity_validation(self):
        with self.assertRaises(ValueError):
            self.state.submit_human("ghost", 5)
        with self.assertRaises(ValueError):
            self.state.submit_human("all", 0)
        with self.assertRaises(ValueError):
            self.state.submit_human("all", 61)
        with self.assertRaises(ValueError):
            self.state.submit_human("all", "lima")

    def test_switch_action_reports_the_active_account(self):
        self.bot.connect_devices(self.rack)
        actions = fake_actions()
        actions["switch"] = lambda driver, account: {
            "account": account,
            "status": "switched",
            "from_account": "Jerry Atma",
            "to_account": "Mira Angelitha",
        }
        state = dashboard.DashboardState(
            self.bot, self.rack, max_workers=2, actions=actions
        )
        self.addCleanup(state.shutdown)

        job = state.submit_action("switch", "d1", {"account": "next"})
        done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertIn("Switch akun (next)", done["label"])
        self.assertIn("aktif: Mira Angelitha", done["message"])

    def test_report_action_on_one_device(self):
        self.bot.connect_devices(self.rack)
        url = "https://www.facebook.com/example/posts/1"

        job = self.state.submit_action(
            "report", "d1", {"url": url, "reason": "spam"}
        )
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertIn("Report (spam)", done["label"])
        self.assertEqual(
            done["result"]["devices"]["d1"]["result"],
            {"target_url": url, "reason": "spam", "status": "reported"},
        )
        self.assertEqual(self.bot.run_calls, [])

    def test_report_action_validates_url_and_reason(self):
        url = "https://www.facebook.com/example/posts/1"
        with self.assertRaises(ValueError):
            self.state.submit_action("report", "all", {"url": url})
        with self.assertRaises(ValueError):
            self.state.submit_action(
                "report", "all", {"url": url, "reason": "  "}
            )
        with self.assertRaises(ValueError):
            self.state.submit_action(
                "report", "all", {"url": url, "reason": "spam", "text": "x"}
            )

    def test_bulk_report_defaults_the_reason(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_bulk(
            "report",
            [
                "https://www.facebook.com/example/posts/1 | spam",
                "https://www.facebook.com/example/posts/2",
            ],
            target="d0",
        )
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        items = done["result"]["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["params"]["reason"], "spam")
        self.assertEqual(items[1]["params"]["reason"], "i_dont_like")

    def test_random_text_posts_a_different_text_per_device(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_action(
            "post", "all", {"text": "ignored"}, text_mode="random"
        )
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertIn("teks acak per HP", done["label"])
        texts = [
            device["result"]["post_text"]
            for device in done["result"]["devices"].values()
        ]
        self.assertEqual(len(texts), 4)
        self.assertEqual(len(set(texts)), 4)
        self.assertNotIn("ignored", texts)
        self.assertTrue(all(text.strip() for text in texts))

    def test_random_text_needs_no_text_and_works_on_one_device(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_action("post", "d2", {}, text_mode="random")
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertTrue(done["result"]["devices"]["d2"]["result"]["post_text"])

    def test_random_text_is_regenerated_on_retry(self):
        self.bot.connect_devices(self.rack)
        job = self.state.submit_action("post", "d0", {}, text_mode="random")
        first = wait_job(self.state, job["id"])

        payload = self.state._jobs[job["id"]]["payload"]
        self.assertEqual(payload["text_mode"], "random")
        self.assertEqual(payload["params"], {})
        again = self.state.submit_action("post", "d0", {}, text_mode="random")
        second = wait_job(self.state, again["id"])
        self.assertNotEqual(
            first["result"]["devices"]["d0"]["result"]["post_text"],
            second["result"]["devices"]["d0"]["result"]["post_text"],
        )

    def test_random_text_mode_is_validated(self):
        with self.assertRaises(ValueError):
            self.state.submit_action(
                "follow", "all", {"username": "x"}, text_mode="random"
            )
        with self.assertRaises(ValueError):
            self.state.submit_action(
                "post", "all", {"text": "x"}, text_mode="shuffle"
            )
        with self.assertRaises(ValueError):
            # Same-text mode still needs the text
            self.state.submit_action("post", "all", {})

    def test_action_requires_connected_devices(self):
        job = self.state.submit_action("follow", "all", {"username": "x"})
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "failed")
        self.assertIn("No connected devices", done["message"])

    def test_status_exposes_platform_catalog(self):
        state = dashboard.DashboardState(self.bot, self.rack)
        self.addCleanup(state.shutdown)

        snapshot = state.status()
        keys = [platform["key"] for platform in snapshot["platforms"]]

        self.assertEqual(
            keys, ["facebook", "instagram", "threads", "x", "tiktok"]
        )
        self.assertEqual(snapshot["default_platform"], "facebook")
        instagram = next(
            platform
            for platform in snapshot["platforms"]
            if platform["key"] == "instagram"
        )
        self.assertNotIn("post", instagram["actions"])
        self.assertTrue(instagram["notes"])

    def test_action_dispatch_uses_the_selected_platform(self):
        calls = []
        facebook = dashboard._LegacyPlatform(fake_actions())
        instagram = dashboard._LegacyPlatform(
            {
                "follow": lambda driver, username: calls.append(username)
                or {"username": username}
            },
            key="instagram",
            label="Instagram",
        )
        state = dashboard.DashboardState(
            self.bot,
            self.rack,
            platforms={"facebook": facebook, "instagram": instagram},
        )
        self.addCleanup(state.shutdown)
        self.bot.connect_devices(self.rack)

        job = state.submit_action(
            "follow", "all", {"username": "target"}, platform="instagram"
        )
        done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(calls, ["target"] * 4)
        self.assertIn("Instagram", done["label"])

        with self.assertRaises(ValueError):
            state.submit_action(
                "post", "all", {"text": "x"}, platform="instagram"
            )
        with self.assertRaises(ValueError):
            state.submit_action(
                "follow", "all", {"username": "x"}, platform="ghost"
            )

    def test_bulk_follow_runs_every_item(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_bulk("follow", ["a", "b", "c"])
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["progress"]["done"], 3)
        self.assertEqual(done["result"]["ok"], 12)
        self.assertEqual(done["result"]["failed"], 0)
        self.assertEqual(len(done["result"]["items"]), 3)
        self.assertIn("3/3 item(s)", done["message"])
        self.assertEqual(len(self.bot.run_calls), 3)

    def test_bulk_strips_utf8_bom_from_first_item(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_bulk("follow", ["\ufeffalpha", "beta"])
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        usernames = [
            item["params"]["username"] for item in done["result"]["items"]
        ]
        self.assertEqual(usernames, ["alpha", "beta"])

    def test_bulk_comment_parses_url_and_text(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_bulk(
            "comment",
            ["https://x.test/p/1 | Halo", "https://x.test/p/2 | Hai"],
        )
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["result"]["ok"], 8)
        self.assertEqual(
            done["result"]["items"][0]["params"],
            {"url": "https://x.test/p/1", "text": "Halo"},
        )

    def test_bulk_validation(self):
        cases = [
            ("follow", []),
            ("comment", ["no pipe"]),
        ]
        for action, items in cases:
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    self.state.submit_bulk(action, items)

        for kwargs in (
            {"interval": -1},
            {"retries": 99},
            {"target": "ghost"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    self.state.submit_bulk("follow", ["a"], **kwargs)

        state = dashboard.DashboardState(self.bot, self.rack)
        self.addCleanup(state.shutdown)
        with self.assertRaises(ValueError):
            state.submit_bulk("post", ["Hello"], platform="instagram")

    def test_bulk_requires_connected_devices(self):
        job = self.state.submit_bulk("follow", ["a"])
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "failed")
        self.assertIn("No connected devices", done["message"])

    def _safety_state(self, **kwargs):
        calls = []

        def comment(driver, url, text="", **_):
            calls.append((url, text))
            return {"url": url}

        platforms = {
            "facebook": dashboard._LegacyPlatform(
                {"comment": comment, "like": comment}, key="facebook", label="Facebook"
            )
        }
        state = dashboard.DashboardState(self.bot, self.rack, platforms=platforms, **kwargs)
        self.addCleanup(state.shutdown)
        self.bot.connect_devices(self.rack)
        return state, calls

    def test_session_is_checked_before_every_action(self):
        state, calls = self._safety_state()
        checked = []
        real_get = self.bot.get_driver
        self.bot.ensure_session = lambda udid: (checked.append(udid), real_get(udid))[1]

        wait_job(state, state.submit_action(
            "comment", "d0", {"url": "https://www.facebook.com/reel/444/", "text": "Halo"})["id"])

        self.assertEqual(checked, ["d0"])
        self.assertEqual(len(calls), 1)

    def test_allowlist_blocks_targets_that_are_not_listed(self):
        state, calls = self._safety_state(
            allowed_targets=["https://www.facebook.com/reel/111/"]
        )
        job = state.submit_action(
            "comment", "d0", {"url": "https://www.facebook.com/reel/999/?s=x", "text": "Halo"}
        )
        done = wait_job(state, job["id"])

        self.assertEqual(calls, [])
        self.assertNotEqual(done["status"], "succeeded")

    def test_allowlist_accepts_the_same_post_with_other_query_or_case(self):
        state, calls = self._safety_state(
            allowed_targets=["https://www.facebook.com/reel/111/"]
        )
        job = state.submit_action(
            "comment", "d0", {"url": "HTTPS://www.facebook.com/reel/111?s=single_unit", "text": "Halo"}
        )
        wait_job(state, job["id"])

        self.assertEqual(len(calls), 1)

    def test_same_target_is_not_done_twice_on_the_same_device_today(self):
        state, calls = self._safety_state()
        url = "https://www.facebook.com/reel/222/"
        first = wait_job(state, state.submit_action("comment", "d0", {"url": url, "text": "Halo"})["id"])
        second = wait_job(state, state.submit_action("comment", "d0", {"url": url, "text": "Halo"})["id"])

        self.assertEqual(first["status"], "succeeded")
        self.assertNotEqual(second["status"], "succeeded")
        self.assertEqual(len(calls), 1)

    def test_audit_log_records_each_action_as_json_lines(self):
        import json as _json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.jsonl"
            state, _calls = self._safety_state(audit_log=audit)
            wait_job(state, state.submit_action(
                "comment", "d0", {"url": "https://www.facebook.com/reel/333/", "text": "Halo"})["id"])

            lines = [_json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]

        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["action"], "comment")
        self.assertEqual(lines[0]["device"], "d0")
        self.assertTrue(lines[0]["ok"])
        self.assertEqual(lines[0]["target"], "www.facebook.com/reel/333")

    def test_target_key_normalizes_urls_and_usernames(self):
        key = dashboard._target_key_for
        self.assertEqual(key("https://www.facebook.com/reel/1/?s=x"), key("HTTPS://WWW.facebook.com/reel/1"))
        self.assertEqual(key("@Akun.Uji"), "akun.uji")


    def test_unconfirmed_send_is_never_retried(self):
        import errors

        calls = []

        def sent_but_unseen(driver, username):
            calls.append(username)
            raise errors.UnconfirmedActionError("sent but not visible")

        platforms = {
            "facebook": dashboard._LegacyPlatform(
                {"follow": sent_but_unseen}, key="facebook", label="Facebook"
            )
        }
        state = dashboard.DashboardState(
            self.bot, self.rack, platforms=platforms
        )
        self.addCleanup(state.shutdown)
        self.bot.connect_devices(self.rack)

        job = state.submit_bulk("follow", ["x"])  # retries=0 baseline
        wait_job(state, job["id"])
        baseline = len(calls)
        calls.clear()

        job = state.submit_bulk("follow", ["x"], retries=2)
        wait_job(state, job["id"])

        self.assertGreater(baseline, 0)
        self.assertEqual(len(calls), baseline)

    def test_ordinary_failure_is_still_retried(self):
        calls = []

        def flaky(driver, username):
            calls.append(username)
            raise RuntimeError("boom")

        platforms = {
            "facebook": dashboard._LegacyPlatform(
                {"follow": flaky}, key="facebook", label="Facebook"
            )
        }
        state = dashboard.DashboardState(
            self.bot, self.rack, platforms=platforms
        )
        self.addCleanup(state.shutdown)
        self.bot.connect_devices(self.rack)

        job = state.submit_bulk("follow", ["x"], retries=2)
        wait_job(state, job["id"])

        self.assertGreater(len(calls), 1)


    def test_bulk_retry_requeues_only_failed_items(self):
        def flaky(driver, username):
            if username == "bad":
                raise RuntimeError("boom")
            return {"username": username}

        platforms = {
            "facebook": dashboard._LegacyPlatform(
                {"follow": flaky}, key="facebook", label="Facebook"
            )
        }
        state = dashboard.DashboardState(
            self.bot, self.rack, platforms=platforms
        )
        self.addCleanup(state.shutdown)
        self.bot.connect_devices(self.rack)

        job = state.submit_bulk("follow", ["good", "bad"])
        done = wait_job(state, job["id"])
        self.assertEqual(done["result"]["ok"], 4)
        self.assertEqual(done["result"]["failed"], 4)

        retry = state.retry_job(job["id"])
        self.assertEqual(
            [item["username"] for item in retry["payload"]["items"]], ["bad"]
        )

        retried = wait_job(state, retry["id"])
        self.assertEqual(retried["progress"]["total"], 1)
        self.assertEqual(len(retried["result"]["items"]), 1)

    def test_cancel_bulk_job(self):
        self.bot.connect_devices(self.rack)

        job = self.state.submit_bulk("follow", ["a", "b", "c"], interval=2.0)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            current = self.state.get_job(job["id"])
            progress = current["progress"] if current else None
            if progress and progress["done"] >= 1:
                break
            time.sleep(0.01)

        self.assertTrue(self.state.cancel_job(job["id"]))
        done = wait_job(
            self.state, job["id"], statuses=("cancelled",), timeout=3.0
        )

        self.assertEqual(done["status"], "cancelled")
        self.assertIn("Cancelled", done["message"])
        self.assertLess(done["progress"]["done"], 3)

    def test_cancel_rejects_non_bulk_and_unknown_jobs(self):
        job = self.state.submit_action("follow", "all", {"username": "a"})

        with self.assertRaises(ValueError):
            self.state.cancel_job(job["id"])
        with self.assertRaises(ValueError):
            self.state.cancel_job("ghost")

    def test_action_reports_per_device_failures(self):
        self.bot.connect_devices(self.rack)
        calls = {"count": 0}

        def flaky(driver, username):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("boom")
            return {"username": username}

        actions = dict(fake_actions(), follow=flaky)
        state = dashboard.DashboardState(self.bot, self.rack, actions=actions)
        self.addCleanup(state.shutdown)

        job = state.submit_action("follow", "all", {"username": "x"})
        done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 3)
        self.assertEqual(done["result"]["failed"], 1)
        failures = [
            udid for udid, value in done["result"]["devices"].items() if not value["ok"]
        ]
        self.assertEqual(len(failures), 1)
        self.assertIn("boom", done["result"]["devices"][failures[0]]["error"])

    def test_action_validation(self):
        cases = [
            ("nope", "all", {"username": "x"}),
            ("follow", "all", {}),
            ("follow", "all", {"username": "  "}),
            ("follow", "all", {"username": "x", "text": "y"}),
            ("follow", "ghost", {"username": "x"}),
        ]
        for action, target, params in cases:
            with self.subTest(action=action, target=target, params=params):
                with self.assertRaises(ValueError):
                    self.state.submit_action(action, target, params)

        with self.assertRaises(ValueError):
            self.state.submit_action("follow", "all", None)

    def test_logs_are_captured_and_filterable(self):
        logging.getLogger(dashboard.LOGGER_NAME).info("hello dashboard")

        payload = self.state.logs()

        self.assertTrue(
            any("hello dashboard" in entry["message"] for entry in payload["logs"])
        )
        self.assertEqual(self.state.logs(since=payload["last_id"])["logs"], [])

    def test_shutdown_is_idempotent(self):
        self.state.shutdown()
        self.state.shutdown()

        self.assertFalse(self.state._worker.is_alive())


class RackConfigTests(unittest.TestCase):
    def setUp(self):
        self.rack = make_rack(2)
        self.bot = FakeBot()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest = Path(self.tmp.name) / "rack.json"
        self.manifest.write_text(
            json.dumps({"notes": "keep-me"}), encoding="utf-8"
        )
        self.state = dashboard.DashboardState(
            self.bot,
            self.rack,
            max_workers=2,
            actions=fake_actions(),
            manifest_path=self.manifest,
        )
        self.addCleanup(self.state.shutdown)

    def test_config_exposes_editable_devices(self):
        config = self.state.config()

        self.assertEqual(config["rack"]["name"], "rack-test")
        self.assertEqual(config["rack"]["host"], "10.0.0.5")
        self.assertEqual(len(config["devices"]), 2)
        self.assertEqual(config["devices"][0]["slot"], "slot-0")
        self.assertEqual(config["devices"][0]["appium_port"], 4723)
        self.assertEqual(config["devices"][0]["udid"], "d0")

    def test_empty_setup_rack_can_be_configured(self):
        empty = Rack(
            name="rack-setup", devices=[], host=None, allow_empty=True
        )
        state = dashboard.DashboardState(
            self.bot,
            empty,
            max_workers=1,
            actions=fake_actions(),
            manifest_path=self.manifest,
        )
        self.addCleanup(state.shutdown)

        self.assertEqual(state.config()["devices"], [])
        state.save_config(
            {
                "rack": "rack-setup",
                "host": "127.0.0.1",
                "devices": [
                    {
                        "udid": "FIRST",
                        "appium_port": 4723,
                        "device_name": "slot-01",
                    }
                ],
            }
        )

        self.assertEqual(state.rack.device_map, {"FIRST": 4723})
        self.assertEqual(load_rack(self.manifest).device_map, {"FIRST": 4723})

    def test_save_config_updates_rack_and_manifest(self):
        result = self.state.save_config(
            {
                "rack": "rack-new",
                "host": "10.0.0.5",
                "devices": [
                    {
                        "udid": "d0",
                        "appium_port": 4730,
                        "device_name": "slot-a",
                    },
                    {
                        "udid": "new-phone",
                        "appium_port": 4731,
                        "device_name": "slot-b",
                    },
                ],
            }
        )

        self.assertEqual(result["rack"]["name"], "rack-new")
        self.assertEqual(len(result["devices"]), 2)
        self.assertEqual(self.state.rack.name, "rack-new")
        self.assertEqual(
            self.state.rack.device_map,
            {"d0": 4730, "new-phone": 4731},
        )
        self.assertEqual(
            self.state.rack.devices[0].connect_options["device_name"],
            "slot-a",
        )

        saved = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual(saved["notes"], "keep-me")
        self.assertEqual(saved["devices"][1]["udid"], "new-phone")
        self.assertEqual(load_rack(self.manifest).name, "rack-new")

    def test_save_config_rejects_connected_devices(self):
        self.bot.connect_devices(self.rack)

        with self.assertRaises(ValueError) as ctx:
            self.state.save_config(
                {
                    "rack": "rack-test",
                    "host": "10.0.0.5",
                    "devices": [
                        {"udid": "d0", "appium_port": 4723}
                    ],
                }
            )

        self.assertIn("Disconnect all", str(ctx.exception))

    def test_save_config_can_switch_appium_host(self):
        created = []

        def factory(host):
            created.append(host)
            return FakeBot()

        state = dashboard.DashboardState(
            self.bot,
            self.rack,
            manifest_path=self.manifest,
            bot_factory=factory,
        )
        self.addCleanup(state.shutdown)

        state.save_config(
            {
                "rack": "rack-test",
                "host": "127.0.0.1",
                "devices": [{"udid": "d0", "appium_port": 4723}],
            }
        )

        self.assertEqual(created, ["127.0.0.1"])
        self.assertIsNot(state.bot, self.bot)
        self.assertEqual(state.rack.host, "127.0.0.1")

    def test_scan_adb_reports_ready_and_skipped(self):
        output = (
            "List of devices attached\n"
            "PHONE1\tdevice product:a model:b device:c\n"
            "PHONE2\tunauthorized\n"
        )
        with mock.patch.object(dashboard, "run_adb", return_value=output):
            result = self.state.scan_adb()

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["devices"], [{"udid": "PHONE1", "status": "device"}])
        self.assertEqual(
            result["skipped"], [{"udid": "PHONE2", "status": "unauthorized"}]
        )


class SchedulerCampaignTests(unittest.TestCase):
    def setUp(self):
        self.rack = make_rack(2)
        self.bot = FakeBot()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest = Path(self.tmp.name) / "rack.json"
        self.state = dashboard.DashboardState(
            self.bot,
            self.rack,
            max_workers=2,
            actions=fake_actions(),
            manifest_path=self.manifest,
        )
        self.addCleanup(self.state.shutdown)

    def test_action_can_be_scheduled(self):
        self.bot.connect_devices(self.rack)
        job = self.state.submit_action(
            "follow",
            "all",
            {"username": "scheduled"},
            schedule_at=time.time() + 2.0,
        )
        self.assertEqual(job["status"], "scheduled")
        done = wait_job(self.state, job["id"], timeout=5.0)
        self.assertEqual(done["status"], "succeeded")
        self.assertIsNotNone(done["started_at"])

    def test_scheduled_job_persists_across_state_restart(self):
        job = self.state.submit_action(
            "follow",
            "all",
            {"username": "persisted"},
            schedule_at=time.time() + 30,
        )
        self.state.shutdown()

        restored = dashboard.DashboardState(
            self.bot,
            self.rack,
            max_workers=2,
            actions=fake_actions(),
            manifest_path=self.manifest,
        )
        self.addCleanup(restored.shutdown)
        loaded = restored.get_job(job["id"])
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["status"], "scheduled")
        self.assertTrue(restored.cancel_job(job["id"]))
        self.assertEqual(
            restored.get_job(job["id"])["status"], "cancelled"
        )

    def test_scheduled_job_can_be_cancelled(self):
        job = self.state.submit_action(
            "follow",
            "all",
            {"username": "later"},
            schedule_at=time.time() + 30,
        )
        self.assertTrue(self.state.cancel_job(job["id"]))
        self.assertEqual(
            self.state.get_job(job["id"])["status"], "cancelled"
        )

    def test_daily_limits_and_analytics(self):
        self.bot.connect_devices(self.rack)
        self.state.save_limits({"follow": 1})

        first = self.state.submit_action(
            "follow", "all", {"username": "one"}
        )
        first_done = wait_job(self.state, first["id"])
        self.assertEqual(first_done["result"]["failed"], 0)
        self.assertEqual(first_done["result"]["ok"], 2)

        second = self.state.submit_action(
            "follow", "all", {"username": "two"}
        )
        second_done = wait_job(self.state, second["id"])
        self.assertEqual(second_done["result"]["ok"], 0)
        self.assertEqual(second_done["result"]["failed"], 2)

        snapshot = self.state.automation_snapshot()
        self.assertEqual(snapshot["limits"]["follow"], 1)
        self.assertEqual(snapshot["totals"]["ok"], 2)
        self.assertEqual(snapshot["totals"]["failed"], 2)

    def test_health_check_reports_connected_devices(self):
        self.bot.connect_devices(self.rack)
        job = self.state.submit_health()
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 2)
        self.assertEqual(done["result"]["failed"], 0)

    def test_campaign_posts_to_each_platform(self):
        self.bot.connect_devices(self.rack)
        job = self.state.submit_campaign("Halo campaign", ["facebook"])
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 2)
        self.assertEqual(len(done["result"]["steps"]), 1)
        self.assertEqual(done["result"]["steps"][0]["platform"], "facebook")




class ScreenStreamManagerTests(unittest.TestCase):
    def setUp(self):
        self.rack = make_rack(2)
        self.driver = FakeScreenDriver()
        self.bot = FakeBot(self.rack, driver_factory=lambda udid: self.driver)

    def test_frames_are_shared_between_subscribers(self):
        manager = dashboard.ScreenStreamManager(self.bot, default_interval=0.01)
        self.addCleanup(manager.close_all)

        stream = manager.acquire("d0", 0.01)
        frames = stream.frames()
        first = next(frames)
        second = next(frames)

        self.assertTrue(first.startswith(b"\x89PNG"))
        self.assertGreaterEqual(self.driver.calls, 2)

        shared = manager.acquire("d0", 0.01)
        self.assertIs(shared, stream)
        manager.release(shared)
        manager.release(stream)

        self.assertTrue(stream.closed)

    def test_thumbnail_returns_a_small_frame(self):
        manager = dashboard.ScreenStreamManager(self.bot)
        self.addCleanup(manager.close_all)

        payload, content_type = manager.thumbnail("d0")

        self.assertTrue(payload)
        self.assertIn(content_type, {"image/png", "image/jpeg"})
        self.assertEqual(self.driver.calls, 1)

    def test_acquire_rejects_offline_device(self):
        manager = dashboard.ScreenStreamManager(self.bot)
        self.addCleanup(manager.close_all)

        with self.assertRaises(DeviceNotConnectedError):
            manager.acquire("ghost")

    def test_interval_is_clamped(self):
        manager = dashboard.ScreenStreamManager(self.bot, default_interval=1.0)

        self.assertEqual(manager.clamp_interval(None), 1.0)
        self.assertEqual(manager.clamp_interval("bad"), 1.0)
        self.assertEqual(manager.clamp_interval(0.01), 0.3)
        self.assertEqual(manager.clamp_interval(99), 10.0)

    def test_stream_closes_after_repeated_screenshot_failures(self):
        class BrokenDriver:
            def get_screenshot_as_png(self):
                raise RuntimeError("device gone")

        bot = FakeBot(self.rack, driver_factory=lambda udid: BrokenDriver())
        manager = dashboard.ScreenStreamManager(bot, default_interval=0.01)
        self.addCleanup(manager.close_all)

        stream = manager.acquire("d0", 0.01)
        deadline = time.time() + 2.0
        while not stream.closed and time.time() < deadline:
            time.sleep(0.01)

        self.assertTrue(stream.closed)
        manager.release(stream)


class AdbFrameGrabberTests(unittest.TestCase):
    """Local live-screen path: ``adb exec-out screencap -p``."""

    FRAME = b"\x89PNG\r\n\x1a\nadb-frame"

    @staticmethod
    def _probe(status="device", code=0):
        return SimpleNamespace(returncode=code, stdout=f"{status}\n", stderr="")

    def test_capture_returns_png_from_adb(self):
        results = [
            self._probe(),
            SimpleNamespace(returncode=0, stdout=self.FRAME, stderr=b""),
        ]
        with mock.patch.object(
            dashboard.subprocess, "run", side_effect=results
        ) as run:
            grabber = dashboard.AdbFrameGrabber("emulator-5554", raw=False)
            self.assertEqual(grabber.capture(), self.FRAME)

        self.assertEqual(run.call_count, 2)
        self.assertEqual(
            run.call_args_list[1].args[0],
            ["adb", "-s", "emulator-5554", "exec-out", "screencap", "-p"],
        )

    def test_unattached_device_skips_screencap(self):
        with mock.patch.object(
            dashboard.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr="unknown"),
        ) as run:
            grabber = dashboard.AdbFrameGrabber("emu_Provider_AVD")
            self.assertIsNone(grabber.capture())
            self.assertIsNone(grabber.capture())

        # Only the probe ran - remote devices never reach screencap
        self.assertEqual(run.call_count, 1)

    def test_non_png_output_disables_adb_after_repeated_failures(self):
        probe = self._probe()
        garbage = SimpleNamespace(returncode=0, stdout=b"not-a-png", stderr=b"")
        with mock.patch.object(
            dashboard.subprocess,
            "run",
            side_effect=[probe] + [garbage] * dashboard.ADB_MAX_FAILURES,
        ):
            grabber = dashboard.AdbFrameGrabber("d0", raw=False)
            for _ in range(dashboard.ADB_MAX_FAILURES):
                self.assertIsNone(grabber.capture())
            self.assertFalse(grabber.available)

    def test_missing_adb_binary_is_not_fatal(self):
        with mock.patch.object(
            dashboard.subprocess, "run", side_effect=FileNotFoundError("adb")
        ):
            grabber = dashboard.AdbFrameGrabber("d0")
            self.assertIsNone(grabber.capture())


class ScreenSourceTests(unittest.TestCase):
    """Live screen frame source selection."""

    def setUp(self):
        self.rack = make_rack(2)
        self.driver = FakeScreenDriver()
        self.bot = FakeBot(self.rack, driver_factory=lambda udid: self.driver)

    def test_auto_source_uses_adb_without_touching_appium(self):
        frame = b"\x89PNG\r\n\x1a\nadb-frame"
        manager = dashboard.ScreenStreamManager(self.bot, default_interval=0.01)
        self.addCleanup(manager.close_all)

        with mock.patch.object(
            dashboard.AdbFrameGrabber, "capture", return_value=frame
        ):
            stream = manager.acquire("d0", 0.01)
            try:
                self.assertEqual(next(stream.frames()), frame)
            finally:
                manager.release(stream)

        self.assertEqual(self.driver.calls, 0)

    def test_auto_source_falls_back_to_appium(self):
        manager = dashboard.ScreenStreamManager(self.bot, default_interval=0.01)
        self.addCleanup(manager.close_all)

        with mock.patch.object(
            dashboard.AdbFrameGrabber, "capture", return_value=None
        ):
            stream = manager.acquire("d0", 0.01)
            try:
                frame = next(stream.frames())
            finally:
                manager.release(stream)

        self.assertTrue(frame.startswith(b"\x89PNG"))
        self.assertGreaterEqual(self.driver.calls, 1)

    def test_appium_source_ignores_adb(self):
        manager = dashboard.ScreenStreamManager(
            self.bot, default_interval=0.01, screen_source="appium"
        )
        self.addCleanup(manager.close_all)

        with mock.patch.object(dashboard.AdbFrameGrabber, "capture") as capture:
            stream = manager.acquire("d0", 0.01)
            try:
                next(stream.frames())
            finally:
                manager.release(stream)

        capture.assert_not_called()
        self.assertGreaterEqual(self.driver.calls, 1)

    def test_invalid_screen_source_is_rejected(self):
        with self.assertRaises(ValueError):
            dashboard.ScreenStreamManager(self.bot, screen_source="scrcpy")


class RecordingPlatform(dashboard.PlatformAdapter):
    """Adapter recording the options received by each action."""

    info = dashboard.PlatformInfo(
        "facebook",
        "Facebook",
        "com.facebook.katana",
        {"post": ("text",), "follow": ("username",)},
    )

    def __init__(self):
        self.calls = []

    def create_post(self, driver, text, **kwargs):
        self.calls.append(("post", text, kwargs))
        return {"post_text": text, "status": "posted"}

    def follow_user(self, driver, username, **kwargs):
        self.calls.append(("follow", username, kwargs))
        return {"username": username, "status": "followed"}


class ActionTuningTests(unittest.TestCase):
    """Startup tuning reaches dashboard jobs."""

    def setUp(self):
        self.rack = make_rack(2)
        self.bot = FakeBot(self.rack)
        self.bot.connect_devices(self.rack)
        self.platform = RecordingPlatform()
        self.state = dashboard.DashboardState(
            self.bot,
            self.rack,
            platforms={"facebook": self.platform},
            action_delay_range=(1.0, 2.5),
        )
        self.addCleanup(self.state.shutdown)

    def test_action_delay_range_is_forwarded(self):
        job = self.state.submit_action("post", "d0", {"text": "Halo"})
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(len(self.platform.calls), 1)
        _action, _value, kwargs = self.platform.calls[0]
        self.assertEqual(kwargs["delay_range"], (1.0, 2.5))

    def test_bulk_actions_receive_delay_range(self):
        job = self.state.submit_bulk("follow", ["a", "b"])
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertTrue(self.platform.calls)
        for _action, _value, kwargs in self.platform.calls:
            self.assertEqual(kwargs["delay_range"], (1.0, 2.5))

    def test_default_state_keeps_platform_delays(self):
        bot = FakeBot(self.rack)
        bot.connect_devices(self.rack)
        state = dashboard.DashboardState(
            bot, self.rack, platforms={"facebook": self.platform}
        )
        self.addCleanup(state.shutdown)

        job = state.submit_action("post", "d0", {"text": "Halo"})
        wait_job(state, job["id"])

        _action, _value, kwargs = self.platform.calls[-1]
        self.assertNotIn("delay_range", kwargs)

    def test_bot_delay_range_is_used_as_default(self):
        bot = FakeBot(self.rack)
        bot.action_delay_range = (0.5, 1.0)
        state = dashboard.DashboardState(
            bot, self.rack, platforms={"facebook": self.platform}
        )
        self.addCleanup(state.shutdown)

        self.assertEqual(
            state.status()["tuning"]["action_delay_range"], [0.5, 1.0]
        )

    def test_invalid_action_delay_range_is_rejected(self):
        with self.assertRaises(ValueError):
            dashboard.DashboardState(
                self.bot, self.rack, action_delay_range=(2.0, 1.0)
            )

    def test_status_exposes_tuning(self):
        tuning = self.state.status()["tuning"]

        self.assertEqual(tuning["action_delay_range"], [1.0, 2.5])
        self.assertEqual(tuning["screen_source"], "auto")
        self.assertFalse(tuning["fast_mode"])


class PerfFlagTests(unittest.TestCase):
    """CLI flags that drive the performance tuning."""

    def setUp(self):
        self.parser = dashboard.build_parser()

    def test_delay_flags_are_optional(self):
        args = self.parser.parse_args([])

        self.assertIsNone(dashboard._action_delay_from_args(args))

    def test_delay_flags_require_both_bounds(self):
        args = self.parser.parse_args(["--action-delay-min", "1"])

        with self.assertRaises(ValueError):
            dashboard._action_delay_from_args(args)

    def test_delay_flags_are_validated(self):
        args = self.parser.parse_args(
            ["--action-delay-min", "1", "--action-delay-max", "2.5"]
        )
        self.assertEqual(dashboard._action_delay_from_args(args), (1.0, 2.5))

        args = self.parser.parse_args(
            ["--action-delay-min", "3", "--action-delay-max", "2"]
        )
        with self.assertRaises(ValueError):
            dashboard._action_delay_from_args(args)

    def test_fast_mode_and_screen_source_flags(self):
        args = self.parser.parse_args(
            ["--fast-mode", "--screen-source", "appium", "--adb", "/opt/adb"]
        )

        self.assertTrue(args.fast_mode)
        self.assertEqual(args.screen_source, "appium")
        self.assertEqual(args.adb, "/opt/adb")

    def test_unknown_screen_source_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.parser.parse_args(["--screen-source", "scrcpy"])


class DashboardHttpTests(unittest.TestCase):
    def setUp(self):
        self.rack = make_rack(2)
        self.screen_driver = FakeScreenDriver()
        self.bot = FakeBot(
            driver_factory=lambda udid: self.screen_driver
        )
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest = Path(self.tmp.name) / "rack.json"
        self.state = dashboard.DashboardState(
            self.bot,
            self.rack,
            max_workers=2,
            actions=fake_actions(),
            manifest_path=self.manifest,
        )
        self.server = dashboard.DashboardServer(("127.0.0.1", 0), self.state)
        self.thread = threading.Thread(
            target=self.server.serve_forever, name="dashboard-test", daemon=True
        )
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"
        self.addCleanup(self._teardown)

    def _teardown(self):
        self.server.shutdown()
        self.server.server_close()
        self.state.shutdown()
        self.thread.join(timeout=2.0)

    def request(self, path, method="GET", payload=None, raw=None):
        if raw is not None:
            data = raw
        elif payload is not None:
            data = json.dumps(payload).encode("utf-8")
        else:
            data = None
        request = urllib.request.Request(
            self.base + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            try:
                return error.code, error.read().decode("utf-8")
            finally:
                error.close()

    def request_json(self, path, method="GET", payload=None, raw=None):
        status, body = self.request(path, method, payload, raw)
        try:
            return status, json.loads(body)
        except json.JSONDecodeError:
            return status, {"body": body}

    def test_ai_post_text_is_off_without_a_key(self):
        status = self.request_json("/api/status")[1]
        self.assertFalse(status["ai_text"]["enabled"])

        code, body = self.request("/api/ai/post-text", method="POST", payload={"topic": "kopi"})

        self.assertEqual(code, 503)
        self.assertIn("OPENROUTER_API_KEY", body)

    def test_ai_post_text_returns_the_generated_text(self):
        class FakeGenerator:
            model = "openrouter/free"

            def generate(self, topic):
                return f"Status tentang {topic}"

        self.state._ai_text = FakeGenerator()

        code, body = self.request("/api/ai/post-text", method="POST", payload={"topic": "kopi"})

        self.assertEqual(code, 200)
        self.assertEqual(
            json.loads(body),
            {
                "text": "Status tentang kopi",
                "texts": ["Status tentang kopi"],
                "model": "openrouter/free",
                "fallback": False,
            },
        )
        self.assertTrue(self.request_json("/api/status")[1]["ai_text"]["enabled"])

    def test_ai_post_text_reports_openrouter_errors(self):
        class Rejecting:
            model = "openrouter/free"

            def generate(self, topic):
                raise dashboard.AiTextError("the OpenRouter API key was rejected")

        self.state._ai_text = Rejecting()

        code, body = self.request("/api/ai/post-text", method="POST", payload={})

        self.assertEqual(code, 502)
        self.assertIn("rejected", body)

    def test_index_and_static_assets(self):
        status, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("PhoneFarm", body)
        self.assertIn("/static/app.js", body)
        self.assertIn("/static/styles.css", body)
        for element_id in (
            "grid", "search", "tile-size", "select-online", "clear-selection",
            "open-action", "drawer", "action-form", "platform", "action", "fields",
            "bulk-toggle", "bulk-items", "jobs", "log", "human-start", "limits",
            "limits-reset", "connect-all", "disconnect-all",
        ):
            self.assertIn(f'id="{element_id}"', body)

        status, script = self.request("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("/api/status", script)
        self.assertIn("/api/action", script)
        self.assertIn("/api/bulk", script)
        self.assertIn("/api/connect", script)
        self.assertIn("/api/human", script)
        self.assertIn("/api/automation", script)
        self.assertIn("/thumbnail", script)

        status, css = self.request("/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn(".tile", css)

    def test_status_endpoint(self):
        status, payload = self.request_json("/api/status")

        self.assertEqual(status, 200)
        self.assertEqual(payload["rack"]["name"], "rack-test")
        self.assertEqual(payload["summary"]["total"], 2)
        self.assertEqual(len(payload["devices"]), 2)

    def test_generate_post_text_endpoint(self):
        status, body = self.request_json("/api/generate/post-text")
        self.assertEqual(status, 200)
        self.assertTrue(body["text"])
        self.assertEqual(body["texts"], [body["text"]])

        status, body = self.request_json("/api/generate/post-text?count=5")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["texts"]), 5)
        self.assertEqual(len(set(body["texts"])), 5)

        for bad in ("0", "51", "abc"):
            status, body = self.request_json(
                f"/api/generate/post-text?count={bad}"
            )
            self.assertEqual(status, 400, bad)
            self.assertIn("count", body["error"])

    def test_screenshot_endpoint(self):
        status, body = self.request_json("/api/devices/d0/screenshot")
        self.assertEqual(status, 409)
        self.assertIn("not connected", body["error"])

        self.bot.connect_devices(self.rack)
        with urllib.request.urlopen(
            self.base + "/api/devices/d0/screenshot", timeout=3
        ) as response:
            frame = response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "image/png")
            self.assertEqual(frame, self.screen_driver.frame)

    def test_thumbnail_endpoint(self):
        status, body = self.request_json("/api/devices/d0/thumbnail")
        self.assertEqual(status, 409)
        self.assertIn("not connected", body["error"])

        self.bot.connect_devices(self.rack)
        with urllib.request.urlopen(
            self.base + "/api/devices/d0/thumbnail", timeout=3
        ) as response:
            frame = response.read()
            self.assertEqual(response.status, 200)
            self.assertIn(
                response.headers.get_content_type(),
                {"image/png", "image/jpeg"},
            )
            self.assertTrue(frame)

    def test_stream_endpoint(self):
        status, body = self.request_json("/api/devices/d0/stream")
        self.assertEqual(status, 409)
        self.assertIn("not connected", body["error"])

        self.bot.connect_devices(self.rack)
        response = urllib.request.urlopen(
            self.base + "/api/devices/d0/stream?interval=0.05", timeout=3
        )
        try:
            self.assertEqual(response.status, 200)
            self.assertEqual(
                response.headers.get_content_type(),
                "multipart/x-mixed-replace",
            )
            chunk = response.read(128)
            self.assertIn(b"--frame", chunk)
            self.assertIn(b"Content-Type: image/png", chunk)
        finally:
            response.close()

        deadline = time.time() + 2.0
        while self.state.screen_streams._streams and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.state.screen_streams._streams, {})

    def test_input_tap_swipe_text_and_key(self):
        self.bot.connect_devices(self.rack)

        status, body = self.request_json(
            "/api/devices/d0/input",
            "POST",
            {"type": "tap", "x": 0.5, "y": 0.25},
        )
        self.assertEqual(status, 200)
        self.assertEqual((body["x"], body["y"]), (540, 600))
        self.assertEqual(self.screen_driver.taps[-1], {"x": 540, "y": 600})

        status, _body = self.request_json(
            "/api/devices/d0/input",
            "POST",
            {
                "type": "swipe",
                "from": {"x": 0.5, "y": 0.8},
                "to": {"x": 0.5, "y": 0.2},
                "duration": 300,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            self.screen_driver.swipes[-1], (540, 1919, 540, 480, 300)
        )

        status, _body = self.request_json(
            "/api/devices/d0/input",
            "POST",
            {"type": "text", "text": "Halo"},
        )
        self.assertEqual(status, 200)
        self.assertIn(
            ("mobile: type", {"text": "Halo"}), self.screen_driver.scripts
        )

        status, _body = self.request_json(
            "/api/devices/d0/input",
            "POST",
            {"type": "key", "key": "back"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.screen_driver.keys[-1], 4)

    def test_input_validation_and_offline_device(self):
        status, body = self.request_json(
            "/api/devices/d0/input", "POST", {"type": "tap", "x": 0.5, "y": 0.5}
        )
        self.assertEqual(status, 409)
        self.assertIn("not connected", body["error"])

        self.bot.connect_devices(self.rack)
        invalid = [
            {"type": "nope"},
            {"type": "tap", "x": 1.5, "y": 0.5},
            {"type": "swipe", "from": {"x": 0.1, "y": 0.1}},
            {"type": "text", "text": ""},
            {"type": "key", "key": "nope"},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                status, body = self.request_json(
                    "/api/devices/d0/input", "POST", payload
                )
                self.assertEqual(status, 400)
                self.assertIn("error", body)

    def test_input_failure_returns_bad_gateway(self):
        self.bot.connect_devices(self.rack)
        self.screen_driver.execute_script = mock.Mock(
            side_effect=RuntimeError("no gesture")
        )
        self.screen_driver.tap = mock.Mock(
            side_effect=RuntimeError("no tap")
        )

        status, body = self.request_json(
            "/api/devices/d0/input",
            "POST",
            {"type": "tap", "x": 0.5, "y": 0.5},
        )
        self.assertEqual(status, 502)
        self.assertIn("input failed", body["error"])

    def _patch_adb_shell(self, get_output="volume is 7 in range [0..15]"):
        calls = []

        def fake(adb, udid, args, **kwargs):
            calls.append((adb, udid, tuple(args)))
            if "--get" in args:
                return get_output
            return ""

        patcher = mock.patch.object(dashboard, "_adb_shell", side_effect=fake)
        self.addCleanup(patcher.stop)
        patcher.start()
        return calls

    def test_mute_all_mutes_every_connected_phone_and_restores_each(self):
        self.bot.connect_devices(self.rack)
        calls = self._patch_adb_shell()

        status, body = self.request_json("/api/audio", "POST", {"muted": True})

        self.assertEqual(status, 200)
        self.assertEqual(body["ok"], len(self.rack.devices))
        self.assertEqual(body["failed"], 0)
        devices = {d["udid"]: d for d in self.request_json("/api/status")[1]["devices"]}
        self.assertTrue(all(d["muted"] for d in devices.values()))
        set_zero = {udid for _adb, udid, args in calls if args[-2:] == ("--set", "0")}
        self.assertEqual(set_zero, {spec.udid for spec in self.rack.devices})

        # Unmute only one phone; it gets its own previous volume back (7)
        status, body = self.request_json(
            "/api/audio", "POST", {"muted": False, "target": ["d1"]}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["devices"]["d1"]["volume"], 7)
        devices = {d["udid"]: d for d in self.request_json("/api/status")[1]["devices"]}
        self.assertFalse(devices["d1"]["muted"])
        self.assertTrue(devices["d0"]["muted"])

    def test_mute_all_validates_its_input(self):
        status, body = self.request_json("/api/audio", "POST", {"muted": True})
        self.assertEqual(status, 409)  # nothing connected
        self.bot.connect_devices(self.rack)
        status, _ = self.request_json("/api/audio", "POST", {"muted": "yes"})
        self.assertEqual(status, 400)
        status, _ = self.request_json("/api/audio", "POST", {"muted": True, "target": ["nope"]})
        self.assertEqual(status, 400)

    def test_audio_endpoint_mutes_and_restores_with_adb(self):
        self.bot.connect_devices(self.rack)
        calls = self._patch_adb_shell()

        status, body = self.request_json(
            "/api/devices/d0/audio", "POST", {"muted": True}
        )

        self.assertEqual(status, 200)
        self.assertTrue(body["muted"])
        self.assertEqual(body["method"], "adb")
        self.assertEqual(body["volume"], 0)
        self.assertEqual(body["previous_volume"], 7)
        self.assertEqual(self.screen_driver.keys, [])
        self.assertTrue(
            any("--set" in call and "0" in call for _adb, _udid, call in calls)
        )

        status, snapshot = self.request_json("/api/status")
        self.assertEqual(status, 200)
        device = next(row for row in snapshot["devices"] if row["udid"] == "d0")
        self.assertTrue(device["muted"])

        status, body = self.request_json(
            "/api/devices/d0/audio", "POST", {"muted": False}
        )

        self.assertEqual(status, 200)
        self.assertFalse(body["muted"])
        self.assertEqual(body["method"], "adb")
        self.assertEqual(body["volume"], 7)
        self.assertEqual(self.screen_driver.keys, [])

        state_file = self.manifest.with_name(self.manifest.stem + ".state.json")
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertFalse(saved["audio"]["muted"]["d0"])

    def test_audio_endpoint_falls_back_to_appium_keycode(self):
        self.bot.connect_devices(self.rack)

        with mock.patch.object(dashboard, "_adb_shell", return_value=None):
            status, body = self.request_json(
                "/api/devices/d0/audio", "POST", {"muted": True}
            )

        self.assertEqual(status, 200)
        self.assertEqual(body["method"], "appium")
        self.assertEqual(
            self.screen_driver.keys[-1], dashboard.KEYCODE_VOLUME_MUTE
        )

        with mock.patch.object(dashboard, "_adb_shell", return_value=None):
            status, body = self.request_json(
                "/api/devices/d0/audio", "POST", {"muted": False}
            )

        self.assertEqual(status, 200)
        self.assertFalse(body["muted"])
        self.assertEqual(len(self.screen_driver.keys), 2)

    def test_audio_endpoint_validation_and_offline_device(self):
        status, body = self.request_json(
            "/api/devices/d0/audio", "POST", {"muted": True}
        )
        self.assertEqual(status, 409)
        self.assertIn("not connected", body["error"])

        self.bot.connect_devices(self.rack)
        for payload in ({}, {"muted": "yes"}, {"muted": 1}):
            with self.subTest(payload=payload):
                status, body = self.request_json(
                    "/api/devices/d0/audio", "POST", payload
                )
                self.assertEqual(status, 400)
                self.assertIn("muted", body["error"])

    def test_audio_endpoint_returns_bad_gateway_on_driver_error(self):
        self.bot.connect_devices(self.rack)
        self.screen_driver.press_keycode = mock.Mock(
            side_effect=RuntimeError("no key presses")
        )

        with mock.patch.object(dashboard, "_adb_shell", return_value=None):
            status, body = self.request_json(
                "/api/devices/d0/audio", "POST", {"muted": True}
            )

        self.assertEqual(status, 502)
        self.assertIn("audio control failed", body["error"])

    def test_close_apps_endpoint_runs_a_job(self):
        self.bot.connect_devices(self.rack)

        status, job = self.request_json(
            "/api/apps/close", "POST", {"target": "all"}
        )

        self.assertEqual(status, 202)
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 2)
        self.assertIn(
            ("mobile: terminateApp", {"appId": "com.facebook.katana"}),
            self.screen_driver.scripts,
        )
        self.assertEqual(self.screen_driver.keys[-1], dashboard.KEYCODE_HOME)

        status, body = self.request_json(
            "/api/apps/close", "POST", {"target": "nope"}
        )
        self.assertEqual(status, 400)
        self.assertIn("unknown target", body["error"])

        status, body = self.request_json(
            "/api/apps/close", "POST", {"platforms": ["nope"]}
        )
        self.assertEqual(status, 400)
        self.assertIn("unknown platform", body["error"])

    def test_automation_reset_endpoint_clears_usage(self):
        self.bot.connect_devices(self.rack)
        self.state.save_limits({"follow": 5})
        job = self.state.submit_action("follow", "all", {"username": "one"})
        wait_job(self.state, job["id"])
        self.assertTrue(self.state.automation_snapshot()["usage"])

        status, body = self.request_json(
            "/api/automation/reset", "POST", {"device": "all"}
        )

        self.assertEqual(status, 200)
        self.assertEqual(body["usage"], {})
        self.assertEqual(body["reset"]["device"], "all")
        self.assertGreater(body["reset"]["counters"], 0)
        # Analytics stay intact so today's history is not lost.
        self.assertGreater(body["totals"]["ok"], 0)

        status, body = self.request_json(
            "/api/automation/reset", "POST", {"device": "nope"}
        )
        self.assertEqual(status, 400)
        self.assertIn("unknown target", body["error"])

    def test_connect_endpoint_runs_a_job(self):
        status, job = self.request_json("/api/connect", "POST", {})

        self.assertEqual(status, 202)
        self.assertIn("id", job)

        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")

        status, snapshot = self.request_json("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["summary"]["connected"], 2)

    def test_action_endpoint_runs_a_job(self):
        self.bot.connect_devices(self.rack)

        status, job = self.request_json(
            "/api/action",
            "POST",
            {
                "action": "comment",
                "target": "d0",
                "params": {
                    "url": "https://www.facebook.com/example/posts/1",
                    "text": "Halo",
                },
            },
        )

        self.assertEqual(status, 202)
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 1)
        self.assertEqual(
            done["result"]["devices"]["d0"]["result"]["comment_text"], "Halo"
        )

    def test_action_endpoint_accepts_random_text_mode(self):
        self.bot.connect_devices(self.rack)

        status, job = self.request_json(
            "/api/action",
            "POST",
            {"action": "post", "target": "all", "params": {}, "text_mode": "random"},
        )

        self.assertEqual(status, 202)
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")
        texts = {
            device["result"]["post_text"]
            for device in done["result"]["devices"].values()
        }
        self.assertEqual(len(texts), 2)

        status, body = self.request_json(
            "/api/action",
            "POST",
            {"action": "post", "params": {}, "text_mode": "nope"},
        )
        self.assertEqual(status, 400)
        self.assertIn("text_mode", body["error"])

    def test_bulk_endpoint_runs_and_reports_progress(self):
        self.bot.connect_devices(self.rack)

        status, job = self.request_json(
            "/api/bulk",
            "POST",
            {
                "platform": "facebook",
                "action": "follow",
                "items": ["a", "b"],
            },
        )

        self.assertEqual(status, 202)
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(done["result"]["ok"], 4)
        self.assertEqual(done["progress"]["done"], 2)

        status, snapshot = self.request_json("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["jobs"][0]["progress"]["done"], 2)

        status, body = self.request_json(
            f"/api/jobs/{job['id']}/retry", "POST", {}
        )
        self.assertEqual(status, 400)
        self.assertIn("retryable", body["error"])

    def test_human_endpoint_queues_a_job(self):
        status, body = self.request_json(
            "/api/human", "POST", {"target": "all", "minutes": 5}
        )
        self.assertEqual(status, 202)
        self.assertIn("Aktivitas manusia", body["label"])

        status, body = self.request_json(
            "/api/human", "POST", {"target": "ghost", "minutes": 5}
        )
        self.assertEqual(status, 400)
        self.assertIn("error", body)

        status, body = self.request_json(
            "/api/human", "POST", {"target": "all", "minutes": 0}
        )
        self.assertEqual(status, 400)

        status, body = self.request_json(
            "/api/human", "POST", {"target": "all", "minutes": 60}
        )
        self.assertEqual(status, 202)
        self.assertIn("60 menit", body["label"])

    def test_bulk_endpoint_validation(self):
        cases = [
            {"platform": "facebook", "action": "follow", "items": []},
            {"platform": "facebook", "action": "comment", "items": ["no pipe"]},
            {"platform": "instagram", "action": "post", "items": ["x"]},
            {
                "platform": "facebook",
                "action": "follow",
                "items": ["a"],
                "interval": -1,
            },
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                status, body = self.request_json("/api/bulk", "POST", payload)
                self.assertEqual(status, 400)
                self.assertIn("error", body)

    def test_retry_unknown_or_succeeded_job_is_rejected(self):
        job = self.state.submit_connect()
        wait_job(self.state, job["id"])

        status, body = self.request_json(
            f"/api/jobs/{job['id']}/retry", "POST", {}
        )
        self.assertEqual(status, 400)
        self.assertIn("error", body)

        status, body = self.request_json("/api/jobs/ghost/retry", "POST", {})
        self.assertEqual(status, 400)

    def test_invalid_requests_are_rejected(self):
        cases = [
            ("/api/action", {"action": "nope", "params": {"username": "x"}}),
            ("/api/action", {"action": "follow", "params": {}}),
            (
                "/api/action",
                {"action": "follow", "target": "ghost", "params": {"username": "x"}},
            ),
            (
                "/api/action",
                {
                    "platform": "ghost",
                    "action": "follow",
                    "params": {"username": "x"},
                },
            ),
            (
                "/api/action",
                {"platform": "facebook", "action": "switch", "params": {}},
            ),
            (
                "/api/action",
                {
                    "platform": "instagram",
                    "action": "switch",
                    "params": {"account": "next"},
                },
            ),
            ("/api/connect", {"udids": "not-a-list"}),
        ]
        for path, payload in cases:
            with self.subTest(path=path, payload=payload):
                status, body = self.request_json(path, "POST", payload)
                self.assertEqual(status, 400)
                self.assertIn("error", body)

        status, body = self.request_json("/api/action", "POST", raw=b"{not json")
        self.assertEqual(status, 400)
        self.assertIn("error", body)

        status, body = self.request_json("/api/nope")
        self.assertEqual(status, 404)

        status, body = self.request_json("/api/nope", "POST", {})
        self.assertEqual(status, 404)

    def test_config_endpoint_scan_and_save(self):
        status, payload = self.request_json("/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(payload["rack"]["name"], "rack-test")

        adb_output = (
            "List of devices attached\n"
            "PHONE1\tdevice\n"
            "PHONE2\tunauthorized\n"
        )
        with mock.patch.object(
            dashboard, "run_adb", return_value=adb_output
        ):
            status, payload = self.request_json("/api/config/scan")

        self.assertEqual(status, 200)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["devices"][0]["udid"], "PHONE1")

        status, payload = self.request_json(
            "/api/config",
            "POST",
            {
                "rack": "rack-ui",
                "host": "10.0.0.5",
                "devices": [
                    {
                        "udid": "PHONE1",
                        "appium_port": 4723,
                        "device_name": "slot-01",
                    }
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["rack"]["name"], "rack-ui")
        self.assertEqual(self.state.rack.device_map, {"PHONE1": 4723})
        self.assertEqual(load_rack(self.manifest).name, "rack-ui")

    def test_automation_campaign_and_health_endpoints(self):
        status, payload = self.request_json("/api/automation")
        self.assertEqual(status, 200)
        self.assertIn("follow", payload["limits"])

        status, payload = self.request_json(
            "/api/automation",
            "POST",
            {"limits": {"follow": 5}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["limits"]["follow"], 5)

        self.bot.connect_devices(self.rack)
        status, campaign = self.request_json(
            "/api/campaign",
            "POST",
            {
                "text": "Halo campaign",
                "platforms": ["facebook"],
                "target": "all",
                "interval": 0,
            },
        )
        self.assertEqual(status, 202)
        campaign_done = wait_job(self.state, campaign["id"])
        self.assertEqual(campaign_done["status"], "succeeded")
        self.assertEqual(campaign_done["result"]["ok"], 2)

        status, health = self.request_json(
            "/api/health", "POST", {"target": "all"}
        )
        self.assertEqual(status, 202)
        health_done = wait_job(self.state, health["id"])
        self.assertEqual(health_done["status"], "succeeded")
        self.assertEqual(health_done["result"]["ok"], 2)

    def test_scheduled_action_endpoint(self):
        status, job = self.request_json(
            "/api/action",
            "POST",
            {
                "platform": "facebook",
                "action": "follow",
                "target": "all",
                "params": {"username": "later"},
                "schedule_at": time.time() + 30,
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(job["status"], "scheduled")
        self.assertIsNotNone(job["scheduled_at"])

        status, payload = self.request_json(
            f"/api/jobs/{job['id']}/cancel", "POST", {}
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["cancelled"])

    def test_logs_endpoint(self):
        logging.getLogger(dashboard.LOGGER_NAME).info("api log line")

        status, payload = self.request_json("/api/logs?since=0")

        self.assertEqual(status, 200)
        self.assertTrue(
            any("api log line" in entry["message"] for entry in payload["logs"])
        )

        status, payload = self.request_json(
            f"/api/logs?since={payload['last_id']}"
        )
        self.assertEqual(payload["logs"], [])


class DryRunPlatform(dashboard.PlatformAdapter):
    """Adapter with dry-run comment/post and a readable account."""

    info = dashboard.PlatformInfo(
        "facebook",
        "Facebook",
        "com.facebook.katana",
        {
            "post": ("text",),
            "comment": ("url", "text"),
            "follow": ("username",),
            "switch": ("account",),
        },
    )
    dry_run_actions = ("comment", "post")
    can_read_account = True

    def __init__(self):
        self.calls = []
        self.account = "Ayu Lestari"

    def create_post(self, driver, text, **kwargs):
        self.calls.append(("post", text, kwargs))
        status = "dry_run" if kwargs.get("dry_run") else "posted"
        return {"post_text": text, "status": status}

    def comment_on_post(self, driver, url, text, **kwargs):
        self.calls.append(("comment", text, kwargs))
        status = "dry_run" if kwargs.get("dry_run") else "commented"
        return {"target_url": url, "comment_text": text, "status": status}

    def follow_user(self, driver, username, **kwargs):
        self.calls.append(("follow", username, kwargs))
        return {"username": username, "status": "followed"}

    def switch_account(self, driver, account="next", **kwargs):
        from models import SwitchResult

        self.account = "Budi"
        return SwitchResult(account, "switched", "Ayu Lestari", "Budi")

    def read_account(self, driver, **kwargs):
        from models import AccountResult

        return AccountResult(self.account, (self.account, "Budi"))

    def go_home(self, driver, **kwargs):
        return True


class DashboardUxFeatureTests(unittest.TestCase):
    """Dry run, account check, job detail, artifacts and device health."""

    def setUp(self):
        self.rack = make_rack(2)
        self.bot = FakeBot(self.rack)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest = Path(self.tmp.name) / "rack.json"
        self.audit = Path(self.tmp.name) / "audit.jsonl"
        self.platform = DryRunPlatform()
        self.state = self.make_state()

    def make_state(self):
        state = dashboard.DashboardState(
            self.bot,
            self.rack,
            platforms={"facebook": self.platform},
            manifest_path=self.manifest,
            audit_log=self.audit,
        )
        self.addCleanup(state.shutdown)
        return state

    def test_dry_run_comment_passes_the_flag_and_spends_nothing(self):
        params = {"url": "https://facebook.com/p/1", "text": "Mantap"}
        job = self.state.submit_action("comment", "d0", dict(params), dry_run=True)
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertTrue(done["label"].startswith("[Uji] "))
        self.assertIn("Uji tanpa kirim", done["message"])
        self.assertTrue(self.platform.calls[-1][2]["dry_run"])
        self.assertEqual(self.state.automation_snapshot()["usage"], {})
        record = json.loads(self.audit.read_text().splitlines()[-1])
        self.assertTrue(record["dry_run"])

        # The dry run did not mark the target as done: the real send still runs.
        job = self.state.submit_action("comment", "d0", dict(params))
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertNotIn("dry_run", self.platform.calls[-1][2])

    def test_dry_run_is_refused_for_actions_that_cannot_test(self):
        with self.assertRaises(ValueError):
            self.state.submit_action("follow", "d0", {"username": "x"}, dry_run=True)
        with self.assertRaises(ValueError):
            self.state.submit_action("post", "d0", {"text": "x"}, dry_run="yes")

    def test_account_check_is_stored_shown_and_persisted(self):
        job = self.state.submit_account_check("all")
        done = wait_job(self.state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertIn("Ayu Lestari", done["message"])
        device = self.state.status()["devices"][0]
        self.assertEqual(device["account"]["name"], "Ayu Lestari")
        self.assertEqual(device["account"]["accounts"], ["Ayu Lestari", "Budi"])

        restarted = self.make_state()
        self.assertEqual(
            restarted.status()["devices"][1]["account"]["name"], "Ayu Lestari"
        )

    def test_switch_updates_the_known_account(self):
        job = self.state.submit_action("switch", "d1", {"account": "next"})
        wait_job(self.state, job["id"])

        devices = {d["udid"]: d for d in self.state.status()["devices"]}
        self.assertEqual(devices["d1"]["account"]["name"], "Budi")
        self.assertIsNone(devices["d0"]["account"])

    def test_switch_on_another_app_shows_its_own_account(self):
        class InstagramLike(DryRunPlatform):
            info = dashboard.PlatformInfo(
                "instagram", "Instagram", "com.instagram.android",
                {"switch": ("account",)},
            )
            can_read_account = False

            def switch_account(self, driver, account="next", **kwargs):
                from models import SwitchResult

                return SwitchResult(account, "switched", "marthaweldan", "rete30417")

        self.state._platforms["instagram"] = InstagramLike()
        self.state._accounts["d1"] = {"name": "Ayu Lestari", "checked_at": 1.0}

        job = self.state.submit_action(
            "switch", "d1", {"account": "next"}, platform="instagram"
        )
        done = wait_job(self.state, job["id"])
        self.assertEqual(done["status"], "succeeded")

        device = {d["udid"]: d for d in self.state.status()["devices"]}["d1"]
        # The Facebook profile on the tile stays; Instagram gets its own entry
        self.assertEqual(device["account"]["name"], "Ayu Lestari")
        self.assertEqual(device["app_accounts"]["instagram"]["name"], "rete30417")
        self.assertEqual(device["app_accounts"]["instagram"]["label"], "Instagram")

        restarted = self.make_state()
        device = {d["udid"]: d for d in restarted.status()["devices"]}["d1"]
        self.assertEqual(device["app_accounts"]["instagram"]["name"], "rete30417")

    def test_account_check_rejects_unknown_devices(self):
        with self.assertRaises(ValueError):
            self.state.submit_account_check("nope")

    def test_job_detail_lists_existing_failure_screenshots(self):
        with mock.patch.dict(os.environ, {"GADS_UI_DUMP_DIR": self.tmp.name}):
            shot = Path(self.tmp.name) / "facebook-comment-20261210-101500.png"
            shot.write_bytes(b"\x89PNG fake")

            def failing(driver, url, text, **kwargs):
                raise RuntimeError(
                    f"no editor (UI dump: {shot.with_suffix('.xml')}, {shot}, "
                    "/tmp/facebook-comment-20990101-000000.png)"
                )

            self.platform.comment_on_post = failing
            job = self.state.submit_action(
                "comment", "d0", {"url": "https://facebook.com/p/1", "text": "Hai"}
            )
            wait_job(self.state, job["id"])
            detail = self.state.job_detail(job["id"])

        self.assertEqual(detail["status"], "failed")
        self.assertEqual(detail["artifacts"], [shot.name])
        self.assertIn("no editor", detail["error"])
        self.assertIsNone(self.state.job_detail("job-999"))

    def test_status_reports_adb_appium_and_new_devices(self):
        adb_output = (
            "List of devices attached\n"
            "d0 device usb:1 model:A\n"
            "d1 unauthorized usb:2\n"
            "NEW123 device usb:3 model:B\n"
        )
        with mock.patch.object(dashboard, "run_adb", return_value=adb_output), \
                mock.patch.object(dashboard.socket, "create_connection", side_effect=OSError):
            self.state._refresh_health()
        snapshot = self.state.status()

        devices = {d["udid"]: d for d in snapshot["devices"]}
        self.assertEqual(devices["d0"]["adb"], "device")
        self.assertEqual(devices["d1"]["adb"], "unauthorized")
        self.assertFalse(devices["d0"]["appium"])
        self.assertEqual(snapshot["new_devices"], ["NEW123"])
        self.assertTrue(snapshot["adb_ok"])
        platform = snapshot["platforms"][0]
        self.assertEqual(platform["dry_run"], ["comment", "post"])
        self.assertTrue(platform["account_check"])

    def test_restored_session_is_flagged_on_the_tile(self):
        replacement = object()
        self.bot.ensure_session = lambda udid: replacement
        job = self.state.submit_action("post", "d0", {"text": "Halo"})
        wait_job(self.state, job["id"])

        devices = {d["udid"]: d for d in self.state.status()["devices"]}
        self.assertIsNotNone(devices["d0"]["reconnected_at"])
        self.assertIsNone(devices["d1"]["reconnected_at"])

    def test_ai_alternatives_use_one_multi_request(self):
        class FakeGenerator:
            model = "google/gemma-4-31b-it:free"
            last_model = "openrouter/free"

            def generate(self, topic):
                raise AssertionError("generate_many should be used")

            def generate_many(self, topic, count):
                return [f"{topic} {index}" for index in range(count)]

        self.state._ai_text = FakeGenerator()
        result = self.state.generate_ai_post_text("kopi", 3)

        self.assertEqual(result["texts"], ["kopi 0", "kopi 1", "kopi 2"])
        self.assertEqual(result["text"], "kopi 0")
        self.assertTrue(result["fallback"])
        with self.assertRaises(ValueError):
            self.state.generate_ai_post_text("kopi", 9)


class ArtifactHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"GADS_UI_DUMP_DIR": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = dashboard.DashboardState(
            FakeBot(), make_rack(1), actions=fake_actions()
        )
        self.server = dashboard.DashboardServer(("127.0.0.1", 0), self.state)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

        def stop():
            self.server.shutdown()
            self.server.server_close()
            self.state.shutdown()

        self.addCleanup(stop)

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=3) as response:
                return response.status, response.headers.get("Content-Type"), response.read()
        except urllib.error.HTTPError as error:
            try:
                return error.code, None, error.read()
            finally:
                error.close()

    def test_serves_a_failure_screenshot(self):
        name = "facebook-post-20261210-090000.png"
        (Path(self.tmp.name) / name).write_bytes(b"\x89PNG data")

        status, content_type, body = self.get(f"/api/artifacts/{name}")

        self.assertEqual(status, 200)
        self.assertEqual(content_type, "image/png")
        self.assertEqual(body, b"\x89PNG data")

    def test_rejects_other_names_and_traversal(self):
        (Path(self.tmp.name) / "secret.txt").write_text("x")
        for path in (
            "/api/artifacts/secret.txt",
            "/api/artifacts/..%2Frack.json",
            "/api/artifacts/facebook-post-20261210-090001.png",
        ):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_get_job_detail_route(self):
        job = self.state.submit_disconnect()
        wait_job(self.state, job["id"])

        status, _type, body = self.get(f"/api/jobs/{job['id']}")
        self.assertEqual(status, 200)
        detail = json.loads(body)
        self.assertEqual(detail["id"], job["id"])
        self.assertEqual(detail["artifacts"], [])
        self.assertEqual(self.get("/api/jobs/job-404")[0], 404)


class DashboardAuthTests(unittest.TestCase):
    TOKEN = "test-dashboard-token"

    def setUp(self):
        self.rack = make_rack(1)
        self.bot = FakeBot()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = dashboard.DashboardState(
            self.bot,
            self.rack,
            actions=fake_actions(),
            manifest_path=Path(self.tmp.name) / "rack.json",
        )
        self.server = dashboard.DashboardServer(
            ("127.0.0.1", 0), self.state, auth_token=self.TOKEN
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="dashboard-auth-test",
            daemon=True,
        )
        self.thread.start()
        self.host, self.port = self.server.server_address[:2]
        self.addCleanup(self._teardown)

    def _teardown(self):
        self.server.shutdown()
        self.server.server_close()
        self.state.shutdown()
        self.thread.join(timeout=2.0)

    def _request(self, method, path, body=None, headers=None):
        connection = HTTPConnection(self.host, self.port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return (
                response.status,
                response.read().decode("utf-8"),
                dict(response.getheaders()),
            )
        finally:
            connection.close()

    def test_unauthenticated_requests_are_rejected(self):
        status, body, _headers = self._request("GET", "/api/status")
        self.assertEqual(status, 401)
        self.assertIn("unauthorized", body)

        status, body, _headers = self._request("GET", "/")
        self.assertEqual(status, 401)
        self.assertIn("Token akses", body)

        status, _body, _headers = self._request("GET", "/static/app.js")
        self.assertEqual(status, 401)

    def test_login_rejects_wrong_token(self):
        status, body, _headers = self._request(
            "POST",
            "/login",
            body=urlencode({"token": "wrong"}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded"
            },
        )
        self.assertEqual(status, 401)
        self.assertIn("Token tidak valid", body)

    def test_login_sets_cookie_and_allows_api(self):
        status, _body, headers = self._request(
            "POST",
            "/login",
            body=urlencode({"token": self.TOKEN}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded"
            },
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        set_cookie = headers.get("Set-Cookie", "")
        self.assertIn(f"{dashboard.AUTH_COOKIE}={self.TOKEN}", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)

        cookie = f"{dashboard.AUTH_COOKIE}={self.TOKEN}"
        status, body, _headers = self._request(
            "GET", "/api/status", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["rack"]["name"], "rack-test")

        status, body, _headers = self._request(
            "GET", "/", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertIn("PhoneFarm", body)

    def test_bearer_token_allows_api(self):
        status, body, _headers = self._request(
            "GET",
            "/api/status",
            headers={"Authorization": f"Bearer {self.TOKEN}"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["rack"]["name"], "rack-test")

    def test_main_requires_token_for_non_loopback(self):
        with mock.patch.dict(os.environ, {}, clear=True), contextlib.redirect_stderr(
            io.StringIO()
        ):
            self.assertEqual(
                dashboard.main(["--host", "0.0.0.0", "--port", "0"]),
                2,
            )


class FakeAppium:
    """Stand-in for AppiumServerManager: remembers calls, never spawns."""

    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)
        self.errors = {}
        self.busy_ports = set()  # held by something that is not Appium

    def available(self):
        return True

    def listening(self, port, timeout=0.3):
        return port in self.busy_ports

    def ready(self, port, timeout=2.0):
        return False

    def _do(self, op, port):
        self.calls.append((op, port))
        if port in self.fail:
            self.errors[port] = f"Appium port {port} berhenti: boom"
            raise dashboard.AppiumManagerError(self.errors[port])
        return {"action": {"start": "started", "restart": "restarted", "stop": "stopped"}[op], "pid": 1}

    def start(self, port, **kwargs):
        return self._do("start", port)

    def restart(self, port, **kwargs):
        return self._do("restart", port)

    def stop(self, port, **kwargs):
        return self._do("stop", port)


class DisconnectingBot(FakeBot):
    def __init__(self, rack=None):
        super().__init__(rack)
        self.disconnected = []

    def disconnect_device(self, udid, *, ignore_missing=False):
        self.disconnected.append(udid)
        return self._connections.pop(udid, None) is not None


class AppiumAndAutoDeviceTests(unittest.TestCase):
    """Start/restart Appium from the dashboard and automatic phone detection."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest = Path(self.tmp.name) / "rack.json"
        self.manifest.write_text(json.dumps({
            "rack": "rack-t", "host": "127.0.0.1", "note": "kept",
            "devices": [
                {"udid": "d0", "appium_port": 4723, "device_name": "slot-01"},
                {"udid": "d1", "appium_port": 4724, "device_name": "slot-02"},
            ],
        }))
        self.rack = load_rack(self.manifest)
        self.bot = DisconnectingBot(self.rack)
        self.appium = FakeAppium()
        # The background health probe must not see phones plugged into the
        # machine running the tests (the auto mode would add them)
        for name, value in (
            ("run_adb", "List of devices attached\n"),
            ("prepare_phone", {"changed": [], "skipped": []}),
        ):
            patcher = mock.patch.object(dashboard, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_state(self, **kwargs):
        state = dashboard.DashboardState(
            self.bot, self.rack, manifest_path=self.manifest,
            appium_manager=self.appium, **kwargs,
        )
        self.addCleanup(state.shutdown)
        return state

    def test_restart_closes_the_session_first_and_reconnects(self):
        state = self.make_state()
        job = state.submit_appium("restart", "d1")
        done = wait_job(state, job["id"])

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(self.appium.calls, [("restart", 4724)])
        self.assertEqual(self.bot.disconnected, ["d1"])
        self.assertIn("d1", self.bot.device_ids)  # connected again
        self.assertEqual(done["result"]["ports"]["4724"]["reconnected"], ["d1"])
        self.assertIn("1/1 port ok", done["message"])

    def test_start_all_reports_failing_ports(self):
        self.appium.fail = {4724}
        state = self.make_state()
        done = wait_job(state, state.submit_appium("start")["id"])

        self.assertEqual(done["status"], "succeeded")  # one of two came up
        self.assertEqual(sorted(self.appium.calls), [("start", 4723), ("start", 4724)])
        self.assertIn("gagal: 4724", done["message"])
        device = {d["udid"]: d for d in state.status()["devices"]}["d1"]
        self.assertIn("boom", device["appium_error"])

    def test_remote_hosts_cannot_be_managed(self):
        rack = make_rack(1)  # host 10.0.0.5
        state = dashboard.DashboardState(FakeBot(rack), rack)
        self.addCleanup(state.shutdown)
        self.assertIsNone(state.appium)
        with self.assertRaisesRegex(ValueError, "host lain"):
            state.submit_appium("start")
        self.assertFalse(state.status()["appium_manager"]["managed"])

    def test_new_usb_phones_are_added_started_and_connected(self):
        state = self.make_state(auto_devices=True)
        self.appium.busy_ports = {4726}  # e.g. another program: skipped
        health = {
            "at": 0, "appium": {4723: True, 4724: True},
            "adb": {"d0": "device", "d1": "device", "NEW1": "device",
                    "NEW2": "device", "BAD": "unauthorized"},
        }
        state._auto_manage(health)
        state._auto_manage(health)  # still queued: not submitted twice
        jobs = [j for j in state.status()["jobs"] if j["type"] == "auto_add"]
        self.assertEqual(len(jobs), 1)
        done = wait_job(state, jobs[0]["id"])

        self.assertEqual(done["status"], "succeeded")
        added = {d["udid"]: d for d in done["result"]["added"]}
        self.assertEqual(added["NEW1"], {"udid": "NEW1", "slot": "slot-03", "appium_port": 4725})
        self.assertEqual(added["NEW2"]["appium_port"], 4727)
        self.assertEqual(sorted(self.appium.calls), [("start", 4725), ("start", 4727)])
        self.assertIn("NEW1", self.bot.device_ids)
        self.assertNotIn("BAD", [s.udid for s in state.rack.devices])

        saved = json.loads(self.manifest.read_text())
        self.assertEqual(saved["note"], "kept")
        self.assertEqual([d["udid"] for d in saved["devices"]], ["d0", "d1", "NEW1", "NEW2"])
        self.assertEqual(saved["devices"][2]["device_name"], "slot-03")
        with state._health_lock:  # what the status page reads
            state._health = dict(health, at=time.monotonic())
        status = state.status()
        self.assertEqual(status["adb_problems"], [{"udid": "BAD", "state": "unauthorized"}])
        self.assertEqual(status["appium_manager"]["adding"], [])

    def test_dead_servers_of_attached_phones_are_started_once(self):
        state = self.make_state(auto_devices=True)
        health = {"at": 0, "adb": {"d0": "device", "d1": "device"},
                  "appium": {4723: True, 4724: False}}
        state._auto_manage(health)
        state._auto_manage(health)  # cooldown: no second start
        jobs = [j for j in state.status()["jobs"] if j["type"] == "appium"]
        self.assertEqual(len(jobs), 1)
        wait_job(state, jobs[0]["id"])
        self.assertEqual(self.appium.calls, [("start", 4724)])

    def test_a_server_stopped_on_purpose_stays_stopped(self):
        state = self.make_state(auto_devices=True)
        wait_job(state, state.submit_appium("stop", "d1")["id"])
        state._auto_manage({"at": 0, "adb": {"d1": "device"}, "appium": {4724: False}})
        self.assertFalse([j for j in state._jobs.values()
                          if j["type"] == "appium" and j["payload"].get("auto")])

        wait_job(state, state.submit_appium("start", "d1")["id"])
        self.assertNotIn(4724, state._auto_started)  # auto mode may help again

    def test_each_phone_gets_its_own_system_port_by_rack_position(self):
        state = self.make_state()
        self.rack.devices[1].connect_options["extra_capabilities"] = {"appium:systemPort": 8250}
        subset = state._connect_rack(list(self.rack.devices))
        caps = [spec.connect_options["extra_capabilities"] for spec in subset.devices]
        self.assertEqual(caps[0]["appium:systemPort"], 8200)
        self.assertEqual(caps[1]["appium:systemPort"], 8250)  # manifest wins

    def test_remote_appium_hosts_get_no_system_port(self):
        rack = make_rack(2)  # host 10.0.0.5
        state = dashboard.DashboardState(FakeBot(rack), rack)
        self.addCleanup(state.shutdown)
        subset = state._connect_rack(list(rack.devices))
        self.assertNotIn("extra_capabilities", subset.devices[0].connect_options)

    def test_switch_to_one_shared_server_and_back(self):
        state = self.make_state()
        self.assertFalse(state.status()["appium_manager"]["shared"])

        done = wait_job(state, state.submit_appium_mode(True)["id"])

        self.assertEqual(done["status"], "succeeded")
        saved = json.loads(self.manifest.read_text())
        self.assertTrue(saved["shared_appium"])
        self.assertEqual({d["appium_port"] for d in saved["devices"]}, {4723})
        self.assertEqual(saved["note"], "kept")
        self.assertIn(("stop", 4724), self.appium.calls)   # its RAM is freed
        self.assertIn(("start", 4723), self.appium.calls)
        self.assertEqual(sorted(done["result"]["reconnected"]), ["d0", "d1"])
        self.assertIn("satu server untuk semua HP", done["message"])
        info = state.status()["appium_manager"]
        self.assertEqual((info["shared"], info["servers"]), (True, 1))

        # Restarting the shared server touches every phone
        self.appium.calls.clear()
        done = wait_job(state, state.submit_appium("restart", "d1")["id"])
        self.assertEqual(self.appium.calls, [("restart", 4723)])
        self.assertEqual(sorted(done["result"]["ports"]["4723"]["udids"]), ["d0", "d1"])

        # New phones join the shared server too
        added = state.add_devices(["NEW"])
        self.assertEqual(added[0].appium_port, 4723)

        done = wait_job(state, state.submit_appium_mode(False)["id"])
        saved = json.loads(self.manifest.read_text())
        self.assertFalse(saved["shared_appium"])
        self.assertEqual([d["appium_port"] for d in saved["devices"]], [4723, 4724, 4725])
        self.assertIn("satu server per HP", done["message"])

        done = wait_job(state, state.submit_appium_mode(False)["id"])
        self.assertEqual(done["message"], "Mode Appium tidak berubah")
        with self.assertRaises(ValueError):
            state.submit_appium_mode("yes")

    def test_a_mode_switch_in_progress_is_reported_until_it_is_done(self):
        # Regression: the UI read "shared": false while the switch was still
        # running and jumped back to "one server per phone".
        state = self.make_state()
        release = threading.Event()
        started = threading.Event()
        original = self.appium.start

        def slow_start(port):
            started.set()
            release.wait(5)
            return original(port)

        self.appium.start = slow_start
        job = state.submit_appium_mode(True)
        self.assertTrue(started.wait(5))
        info = state.status()["appium_manager"]
        self.assertIs(info["mode_pending"], True)

        release.set()
        wait_job(state, job["id"])
        info = state.status()["appium_manager"]
        self.assertEqual((info["shared"], info["mode_pending"]), (True, None))

    def test_auto_mode_is_off_by_default_and_the_toggle_persists(self):
        state = self.make_state()
        state._auto_manage({"at": 0, "adb": {"NEW": "device"}, "appium": {}})
        self.assertEqual(state.status()["jobs"], [])

        self.assertEqual(state.set_auto_devices(True), {"auto_devices": True})
        with self.assertRaises(ValueError):
            state.set_auto_devices("yes")
        state.set_auto_devices(False)
        restarted = self.make_state(auto_devices=True)
        self.assertFalse(restarted.status()["appium_manager"]["auto_devices"])


class AppDriver:
    """Driver that knows which apps are installed and which one is in front."""

    def __init__(self, installed=("com.facebook.katana",), opens=True):
        self.installed = set(installed)
        self.opens = opens
        self.front = None
        self.terminated = []
        self.keys = []

    def is_app_installed(self, package):
        return package in self.installed

    def query_app_state(self, package):
        return 4 if self.front == package else 1

    def activate_app(self, package):
        if self.opens:
            self.front = package

    def execute_script(self, script, args=None):
        raise RuntimeError("no deep links in this fake")

    def terminate_app(self, package):
        self.terminated.append(package)
        return package in self.installed

    def press_keycode(self, code):
        self.keys.append(code)


class OpenAndCloseAppsTests(unittest.TestCase):
    def setUp(self):
        self.rack = make_rack(2)
        self.drivers = {"d0": AppDriver(), "d1": AppDriver(installed=())}
        self.bot = FakeBot(self.rack, driver_factory=lambda udid: self.drivers[udid])
        self.bot.run_on_devices = self._run
        self.state = dashboard.DashboardState(self.bot, self.rack)
        self.state.open_app_wait = 0.2
        self.addCleanup(self.state.shutdown)

    def _run(self, action, udids=None, *, max_workers=None, raise_on_error=False):
        results = {}
        for udid in udids or list(self.drivers):
            try:
                results[udid] = DeviceTaskResult(udid, result=action(self.drivers[udid], udid))
            except Exception as exc:  # noqa: BLE001
                results[udid] = DeviceTaskResult(udid, error=exc)
        return results

    def test_open_app_checks_install_and_foreground(self):
        done = wait_job(self.state, self.state.submit_open_app("facebook")["id"], timeout=15)

        self.assertEqual(done["result"]["devices"]["d0"]["result"]["foreground"], True)
        self.assertIn("tidak terpasang", done["result"]["devices"]["d1"]["error"])
        self.assertIn("Buka Facebook: 1 ok, 1 failed", done["message"])
        self.assertEqual(self.drivers["d0"].front, "com.facebook.katana")

    def test_open_app_reports_an_app_that_did_not_come_up(self):
        self.drivers["d0"].opens = False
        done = wait_job(
            self.state, self.state.submit_open_app("facebook", ["d0"])["id"], timeout=15
        )
        self.assertEqual(done["status"], "failed")
        self.assertIn("tidak tampil", done["result"]["devices"]["d0"]["error"])

    def test_open_app_uses_a_regional_package(self):
        self.drivers["d0"].installed = {"com.ss.android.ugc.trill"}
        done = wait_job(
            self.state, self.state.submit_open_app("tiktok", ["d0"])["id"], timeout=15
        )
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(
            done["result"]["devices"]["d0"]["result"]["package"], "com.ss.android.ugc.trill"
        )

    def test_open_app_validates_platform_and_targets(self):
        with self.assertRaises(ValueError):
            self.state.submit_open_app("myspace")
        with self.assertRaises(ValueError):
            self.state.submit_open_app("facebook", ["nope"])

    def test_close_social_apps_uses_appium_on_every_phone(self):
        done = wait_job(self.state, self.state.submit_close_all("all", "social")["id"])
        self.assertEqual(done["status"], "succeeded")
        self.assertIn("com.instagram.android", self.drivers["d0"].terminated)
        self.assertIn("com.ss.android.ugc.trill", self.drivers["d0"].terminated)
        self.assertEqual(done["result"]["devices"]["d0"]["result"]["method"], "appium")
        with self.assertRaises(ValueError):
            self.state.submit_close_all("all", "everything")

    def test_close_all_uses_adb_for_phones_on_this_machine(self):
        with self.state._health_lock:
            self.state._health = {"at": time.monotonic(), "adb": {"d0": "device"}, "appium": {}}
        with mock.patch.object(
            dashboard, "close_all_apps", return_value={"closed": ["a", "b"], "kept": [], "method": "adb"}
        ) as close_all:
            done = wait_job(self.state, self.state.submit_close_all(["d0", "d1"], "all")["id"])

        close_all.assert_called_once()
        self.assertEqual(close_all.call_args.args, ("d0",))
        self.assertIn("com.facebook.katana", close_all.call_args.kwargs["also"])
        self.assertEqual(done["result"]["devices"]["d0"]["result"]["method"], "adb")
        # d1 is not visible to adb here (remote): platform apps via Appium
        self.assertEqual(done["result"]["devices"]["d1"]["result"]["method"], "appium")


class HumanActivityPlatformTests(unittest.TestCase):
    """Aktivitas manusia on Instagram/Threads/X/TikTok and the mixed mode."""

    def setUp(self):
        self.rack = make_rack(3)
        self.drivers = {f"d{i}": AppDriver(installed=(
            "com.facebook.katana", "com.instagram.android", "com.ss.android.ugc.trill",
        )) for i in range(3)}
        self.bot = FakeBot(self.rack, driver_factory=lambda udid: self.drivers[udid])
        self.bot.run_on_devices = self._run
        self.state = dashboard.DashboardState(self.bot, self.rack)
        self.state.open_app_wait = 0.2
        self.addCleanup(self.state.shutdown)
        self.calls = []

    def _run(self, action, udids=None, *, max_workers=None, raise_on_error=False):
        results = {}
        for udid in udids or list(self.drivers):
            try:
                results[udid] = DeviceTaskResult(udid, result=action(self.drivers[udid], udid))
            except Exception as exc:  # noqa: BLE001
                results[udid] = DeviceTaskResult(udid, error=exc)
        return results

    def _browse(self, driver, **kwargs):
        self.calls.append((driver.front, kwargs))
        return {"seconds": kwargs["seconds"], "scrolls": 3, "watches": 1, "backs": 0,
                "cancelled": False}

    def test_instagram_opens_the_app_and_uses_its_home_screen(self):
        with mock.patch.object(dashboard, "human_browse", side_effect=self._browse):
            done = wait_job(self.state, self.state.submit_human("d0", 5, platform="instagram")["id"])

        self.assertEqual(done["status"], "succeeded")
        front, kwargs = self.calls[0]
        self.assertEqual(front, "com.instagram.android")  # opened before browsing
        self.assertEqual(kwargs["root_activities"], ("InstagramMainActivity",))
        self.assertEqual(kwargs["style"], "feed")
        self.assertTrue(kwargs["go_home_after"])

    def test_tiktok_watches_videos_in_the_regional_app(self):
        with mock.patch.object(dashboard, "human_browse", side_effect=self._browse):
            wait_job(self.state, self.state.submit_human("d0", 5, platform="tiktok")["id"])

        front, kwargs = self.calls[0]
        self.assertEqual(front, "com.ss.android.ugc.trill")
        self.assertEqual(kwargs["package"], "com.ss.android.ugc.trill")
        self.assertEqual(kwargs["style"], "video")

    def test_missing_app_fails_instead_of_scrolling_another_screen(self):
        with mock.patch.object(dashboard, "human_browse", side_effect=self._browse):
            done = wait_job(self.state, self.state.submit_human("d0", 5, platform="x")["id"])
        self.assertEqual(done["status"], "failed")
        self.assertIn("tidak terpasang", done["message"])
        self.assertEqual(self.calls, [])

    def test_selected_phones_only(self):
        with mock.patch.object(dashboard, "human_browse", side_effect=self._browse):
            job = self.state.submit_human(["d0", "d2"], 5, platform="facebook")
            done = wait_job(self.state, job["id"])
        self.assertEqual(sorted(done["result"]["devices"]), ["d0", "d2"])
        self.assertIn("2 HP", job["label"])

    def test_mixed_mode_hops_between_installed_apps(self):
        with mock.patch.object(dashboard, "human_browse", side_effect=self._browse), \
                mock.patch.object(dashboard, "HUMAN_MIX_STRETCH", (60.0, 60.0)):
            done = wait_job(
                self.state, self.state.submit_human("d0", 5, platform="mix")["id"], timeout=10
            )

        self.assertEqual(done["status"], "succeeded")
        opened = [front for front, _ in self.calls]
        self.assertGreaterEqual(len(opened), 2)
        self.assertTrue(set(opened) <= {
            "com.facebook.katana", "com.instagram.android", "com.ss.android.ugc.trill"})
        self.assertTrue(all(a != b for a, b in zip(opened, opened[1:])))  # never twice in a row
        self.assertEqual([kw["go_home_after"] for _, kw in self.calls][-1], True)
        apps = done["result"]["devices"]["d0"]["result"]["apps"]
        self.assertAlmostEqual(sum(apps.values()), 300.0, delta=1)
        self.assertIn("Campuran", done["label"])
        with self.assertRaises(ValueError):
            self.state.submit_human("d0", 5, platform="myspace")


class PreparePhoneTests(unittest.TestCase):
    def _fake(self, values):
        calls = []

        def fake(adb, udid, args, **kwargs):
            calls.append(tuple(args))
            if args[1] == "get":
                return values.get(args[3])
            return ""

        return calls, fake

    def test_samsung_pocket_protection_is_switched_off(self):
        calls, fake = self._fake({"screen_off_pocket": "1\n"})
        with mock.patch.object(dashboard, "_adb_shell", side_effect=fake):
            result = dashboard.prepare_phone("adb", "PHONE")
        self.assertEqual(result["changed"], ["Perlindungan dari sentuhan tidak sengaja"])
        self.assertIn(("settings", "put", "system", "screen_off_pocket", "0"), calls)

    def test_phones_without_the_setting_are_left_alone(self):
        for value in ("null\n", "0\n", None):
            calls, fake = self._fake({"screen_off_pocket": value})
            with mock.patch.object(dashboard, "_adb_shell", side_effect=fake):
                result = dashboard.prepare_phone("adb", "PHONE")
            self.assertEqual(result["changed"], [])
            self.assertFalse([c for c in calls if c[1] == "put"], value)

    def test_connect_reports_what_was_switched_off(self):
        rack = make_rack(2)
        bot = FakeBot()
        state = dashboard.DashboardState(bot, rack)
        self.addCleanup(state.shutdown)
        with mock.patch.object(
            dashboard, "prepare_phone",
            side_effect=lambda adb, udid: {"changed": ["Perlindungan dari sentuhan tidak sengaja"] if udid == "d1" else [], "skipped": []},
        ):
            done = wait_job(state, state.submit_connect()["id"])
        self.assertEqual(done["result"]["prepared"], {"d1": ["Perlindungan dari sentuhan tidak sengaja"]})
        self.assertIn("dimatikan: Perlindungan dari sentuhan tidak sengaja", done["message"])


class FakeAiText:
    """OpenRouterTextGenerator stand-in: numbered texts, or a failure."""

    model = "fake/model"

    def __init__(self, fail_after=None, repeat=False):
        self.calls = []
        self.fail_after = fail_after
        self.repeat = repeat

    def generate_many(self, topic="", count=3):
        self.calls.append((topic, count))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise dashboard.AiTextError("OpenRouter: 429 rate limited")
        if self.repeat:
            return ["Teks yang sama terus."] * count
        start = sum(c for _t, c in self.calls[:-1])
        return [f"Status AI nomor {start + i + 1} tentang {topic or 'hari ini'}." for i in range(count)]

    def generate(self, topic=""):
        return self.generate_many(topic, 1)[0]

    def rewrite_many(self, text, count=3):
        self.calls.append(("rewrite", count))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise dashboard.AiTextError("OpenRouter: 429 rate limited")
        if self.repeat:
            return [text] * count
        start = sum(c for _t, c in self.calls[:-1])
        return [f"Versi {start + i + 1}: {text}" for i in range(count)]


class RandomPostTextTests(unittest.TestCase):
    """Random post texts: AI first, offline texts when the AI cannot help."""

    def make_state(self, ai, count=7):
        rack = make_rack(count)
        self.posted = {}

        def post(driver, text):
            return {"post_text": text, "status": "posted"}

        bot = FakeBot(rack)
        original = bot.run_on_devices

        def run(action, udids=None, **kwargs):
            results = original(action, udids, **kwargs)
            for udid, task in results.items():
                if task.ok:
                    self.posted[udid] = task.result
            return results

        bot.run_on_devices = run
        state = dashboard.DashboardState(
            bot, rack, actions={"post": post}, ai_text_generator=ai
        )
        self.addCleanup(state.shutdown)
        return state

    def run_random(self, state, **params):
        job = state.submit_action("post", "all", dict(params), text_mode="random")
        return wait_job(state, job["id"])

    def test_every_phone_gets_its_own_ai_text_in_few_requests(self):
        ai = FakeAiText()
        state = self.make_state(ai, count=7)
        done = self.run_random(state, topic="  kopi   pagi ")

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(ai.calls, [("kopi pagi", 5), ("kopi pagi", 2)])  # batched
        texts = [r["post_text"] for r in self.posted.values()]
        self.assertEqual(len(set(texts)), 7)
        self.assertTrue(all("kopi pagi" in t for t in texts))
        self.assertTrue(all(r["text_source"] == "ai" for r in self.posted.values()))
        self.assertIn("teks: 7 AI", done["message"])

    def test_ai_failure_falls_back_to_offline_texts(self):
        ai = FakeAiText(fail_after=1)  # first batch ok, then rate limited
        state = self.make_state(ai, count=7)
        done = self.run_random(state)

        sources = sorted(r["text_source"] for r in self.posted.values())
        self.assertEqual(sources, ["ai"] * 5 + ["dummy"] * 2)
        texts = [r["post_text"] for r in self.posted.values()]
        self.assertEqual(len(set(texts)), 7)
        self.assertIn("teks: 5 AI, 2 cadangan (", done["message"])
        self.assertIn("429", done["message"])

    def test_without_ai_every_text_is_offline(self):
        state = self.make_state(None, count=3)
        done = self.run_random(state)
        self.assertTrue(all(r["text_source"] == "dummy" for r in self.posted.values()))
        self.assertIn("teks: 3 cadangan (AI tidak aktif)", done["message"])

    def test_a_model_that_repeats_itself_is_topped_up(self):
        ai = FakeAiText(repeat=True)
        state = self.make_state(ai, count=4)
        self.run_random(state)
        sources = sorted(r["text_source"] for r in self.posted.values())
        self.assertEqual(sources, ["ai", "dummy", "dummy", "dummy"])
        self.assertLessEqual(len(ai.calls), 4)  # gives up instead of looping

    def test_topic_is_validated(self):
        state = self.make_state(FakeAiText(), count=1)
        with self.assertRaises(ValueError):
            state.submit_action("post", "all", {"topic": 5}, text_mode="random")
        job = state.submit_action("post", "all", {"topic": "x" * 500}, text_mode="random")
        self.assertEqual(len(job["payload"]["topic"]), dashboard.MAX_TOPIC_LENGTH)


class VariedPostTextTests(RandomPostTextTests):
    """"vary": the operator's text, reworded so no two phones post the same."""

    TEXT = "Promo kopi Rp15.000 hari ini, pesan di wa.me/62812 ya."

    def run_vary(self, state, target="all", text=TEXT):
        job = state.submit_action("post", target, {"text": text}, text_mode="vary")
        return wait_job(state, job["id"])

    def test_one_phone_keeps_the_text_and_the_rest_get_ai_rewrites(self):
        ai = FakeAiText()
        state = self.make_state(ai, count=7)
        done = self.run_vary(state)

        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(ai.calls, [("rewrite", 5), ("rewrite", 1)])
        texts = [r["post_text"] for r in self.posted.values()]
        self.assertEqual(len(set(texts)), 7)
        self.assertEqual(texts.count(self.TEXT), 1)
        sources = sorted(r["text_source"] for r in self.posted.values())
        self.assertEqual(sources, ["ai"] * 6 + ["original"])
        self.assertIn("teks: 1 asli, 6 AI", done["message"])

    def test_rewrites_that_lose_the_link_or_price_are_replaced_offline(self):
        class Careless(FakeAiText):
            def rewrite_many(self, text, count=3):
                self.calls.append(("rewrite", count))
                return ["Promo kopi murah hari ini!", f"Lagi promo: {text}"][:count]

        state = self.make_state(Careless(), count=4)
        done = self.run_vary(state)

        texts = [r["post_text"] for r in self.posted.values()]
        self.assertEqual(len(set(texts)), 4)
        for text in texts:
            self.assertIn("Rp15.000", text)
            self.assertIn("wa.me/62812", text)
        self.assertIn("mengubah tautan/angka", done["message"])

    def test_without_ai_every_other_phone_gets_an_offline_variation(self):
        state = self.make_state(None, count=5)
        done = self.run_vary(state)

        texts = [r["post_text"] for r in self.posted.values()]
        self.assertEqual(len(set(texts)), 5)
        self.assertTrue(all("wa.me/62812" in t for t in texts))
        self.assertIn("teks: 1 asli, 4 cadangan (AI tidak aktif)", done["message"])

    def test_ai_failure_falls_back_to_offline_variations(self):
        state = self.make_state(FakeAiText(fail_after=0), count=3)
        done = self.run_vary(state)
        self.assertEqual(len({r["post_text"] for r in self.posted.values()}), 3)
        self.assertIn("429", done["message"])

    def test_separate_single_phone_jobs_never_repeat_a_version(self):
        state = self.make_state(None, count=4)
        texts = []
        for udid in ["d0", "d1", "d2", "d3"]:
            done = self.run_vary(state, target=udid)
            texts.append(done["result"]["devices"][udid]["result"]["post_text"])
        self.assertEqual(len(set(texts)), 4)
        self.assertNotIn(self.TEXT, texts)  # every chosen phone is reworded

    def test_vary_needs_a_text_and_is_post_only(self):
        state = self.make_state(None, count=1)
        with self.assertRaises(ValueError):
            state.submit_action("post", "all", {}, text_mode="vary")
        with self.assertRaises(ValueError):
            state.submit_action("follow", "all", {"username": "x"}, text_mode="vary")
        job = state.submit_action("post", "all", {"text": "Halo"}, text_mode="vary")
        self.assertEqual(job["payload"]["text_mode"], "vary")
        self.assertIn("variasi per HP", job["label"])

    def test_random_mode_offline_texts_never_repeat(self):
        state = self.make_state(None, count=1)
        repeating = mock.Mock()
        repeating.generate.side_effect = ["Sama.", "Sama.", "Beda."]
        state.post_text_generator = repeating
        texts, _note = state._random_post_texts(2)
        self.assertEqual([t for t, _s in texts], ["Sama.", "Beda."])


class AdbHelperNameTests(unittest.TestCase):
    def test_audio_adb_helper_keeps_its_own_signature(self):
        # Regression: a second "_adb_shell" once replaced this one and broke
        # mute over adb (TypeError instead of None)
        self.assertIsNone(dashboard._adb_shell("adb-that-does-not-exist", "X", ["true"]))


class CloseAllAppsAdbTests(unittest.TestCase):
    PROBE = "\n".join([
        "==PKG",
        "package:com.google.android.apps.photos",
        "package:com.instagram.android",
        "package:io.appium.uiautomator2.server",
        "package:com.gads.settings",
        "package:com.not.running",
        "==PS",
        "com.google.android.apps.photos",
        "com.instagram.android:mqtt",
        "io.appium.uiautomator2.server",
        "com.gads.settings",
        "com.facebook.katana",
        "com.sec.android.app.launcher",
        "==IME",
        "com.gads.settings/.GadsKeyboard",
        "==HOME",
        "priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true",
        "com.sec.android.app.launcher/.activities.LauncherActivity",
        "==RECENT",
        "realActivity={com.android.chrome/com.google.android.apps.chrome.Main",
    ])

    def test_running_user_apps_are_stopped_and_helpers_kept(self):
        commands = []

        def run(command, **kwargs):
            commands.append(command[-1])
            out = self.PROBE if command[-1].startswith("echo ==PKG") else ""
            return SimpleNamespace(returncode=0, stdout=out, stderr="")

        result = dashboard.close_all_apps(
            "PHONE", adb="adb", run=run, also=["com.facebook.katana", "com.twitter.android"]
        )

        # Facebook is a system app on Samsung: found through "also"
        self.assertEqual(
            result["closed"],
            ["com.facebook.katana", "com.google.android.apps.photos", "com.instagram.android"],
        )
        self.assertEqual(result["kept"], ["com.gads.settings", "io.appium.uiautomator2.server"])
        self.assertIn("am force-stop com.facebook.katana", commands[1])
        self.assertNotIn("uiautomator2", commands[1])
        self.assertNotIn("launcher", commands[1])
        self.assertNotIn("chrome", commands[1])  # in Recents but not running
        self.assertEqual(commands[-1], "input keyevent 3")

    def test_adb_errors_are_reported(self):
        def run(command, **kwargs):
            return SimpleNamespace(returncode=1, stdout="", stderr="error: device offline")

        with self.assertRaisesRegex(RuntimeError, "device offline"):
            dashboard.close_all_apps("PHONE", run=run)


if __name__ == "__main__":
    unittest.main()
