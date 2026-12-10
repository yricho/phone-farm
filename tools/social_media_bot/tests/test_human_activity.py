"""Tests for the human-like browsing helper."""

import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import human_activity  # noqa: E402


class FakeDriver:
    """Minimal driver: records swipes/backs and imitates app state changes."""

    def __init__(self, size=(1080, 2340), app_state=4):
        self.size = size
        self.app_state = app_state
        self.swipes = []
        self.backs = 0
        self.activated = []
        self.keycodes = []

    def get_window_size(self):
        return {"width": self.size[0], "height": self.size[1]}

    def swipe(self, start_x, start_y, end_x, end_y, duration):
        self.swipes.append((start_x, start_y, end_x, end_y, duration))

    def back(self):
        self.backs += 1
        # A Back from the feed closes the app: the helper must reopen it.
        self.app_state = 1

    def query_app_state(self, package):
        return self.app_state

    def activate_app(self, package):
        self.activated.append(package)
        self.app_state = 4

    def press_keycode(self, keycode):
        self.keycodes.append(keycode)


class HumanBrowseTests(unittest.TestCase):
    def test_pick_step_reaches_every_action(self):
        rng = random.Random(1)
        seen = {human_activity._pick_step(rng) for _ in range(200)}

        self.assertEqual(
            seen, {"scroll", "watch", "scroll_back", "back"}
        )

    def test_swipe_stays_inside_the_screen(self):
        driver = FakeDriver(size=(1080, 2280))
        rng = random.Random(2)

        ok = human_activity._swipe(
            driver, 1080, 2280, upward=True, rng=rng, logger=_logger()
        )

        self.assertTrue(ok)
        x, start_y, _, end_y, duration = driver.swipes[0]
        self.assertTrue(486 <= x <= 594, "swipe happens near the centre")
        self.assertGreater(start_y, end_y, "upward swipe goes up")
        self.assertLessEqual(end_y, 2280)
        self.assertGreaterEqual(duration, 1)

    def test_back_reopens_the_app_after_it_was_closed(self):
        driver = FakeDriver(app_state=4)

        pressed = human_activity._press_back(
            driver, "com.facebook.katana", _logger()
        )

        self.assertTrue(pressed)
        self.assertEqual(driver.backs, 1)
        self.assertEqual(driver.activated, ["com.facebook.katana"])
        self.assertEqual(driver.app_state, 4)

    def test_human_browse_stops_after_the_requested_time(self):
        driver = FakeDriver()
        # Short but real: the first step's pause ends at the deadline.
        stats = human_activity.human_browse(
            driver, seconds=1.2, rng=random.Random(5), logger=_logger()
        )

        self.assertFalse(stats["cancelled"])
        self.assertGreaterEqual(stats["seconds"], 1.0)
        self.assertLess(stats["seconds"], 5.0)
        total = stats["scrolls"] + stats["watches"] + stats["backs"]
        self.assertGreaterEqual(total, 1)

    def test_human_browse_honours_the_stop_callback(self):
        driver = FakeDriver()
        calls = {"n": 0}

        def should_stop():
            calls["n"] += 1
            return calls["n"] > 1

        stats = human_activity.human_browse(
            driver,
            seconds=30.0,
            should_stop=should_stop,
            rng=random.Random(3),
            logger=_logger(),
        )

        self.assertTrue(stats["cancelled"])
        self.assertLess(stats["seconds"], 5.0)

    def test_human_browse_keeps_working_without_optional_driver_calls(self):
        class BareDriver:
            pass

        stats = human_activity.human_browse(
            BareDriver(), seconds=0.6, logger=_logger()
        )

        self.assertGreaterEqual(stats["seconds"], 0.5)

    def test_back_is_skipped_on_a_root_screen(self):
        driver = FakeDriver()
        driver.current_activity = ".activity.FbMainTabActivity"

        with mock.patch.object(
            human_activity, "_pick_step", return_value="back"
        ):
            stats = human_activity.human_browse(
                driver,
                seconds=1.2,
                package="com.facebook.katana",
                root_activities=("FbMainTabActivity", "LoginActivity"),
                rng=random.Random(4),
                logger=_logger(),
            )

        self.assertEqual(stats["backs"], 0)
        self.assertGreaterEqual(stats["scrolls"], 1)
        self.assertEqual(driver.backs, 0)

    def test_back_runs_when_not_on_a_root_screen(self):
        driver = FakeDriver()
        driver.current_activity = ".immersiveactivity.ImmersiveActivity"

        with mock.patch.object(
            human_activity, "_pick_step", return_value="back"
        ):
            stats = human_activity.human_browse(
                driver,
                seconds=0.6,
                package="com.facebook.katana",
                root_activities=("FbMainTabActivity", "LoginActivity"),
                rng=random.Random(4),
                logger=_logger(),
            )

        self.assertEqual(stats["backs"], 1)
        self.assertEqual(driver.backs, 1)

    def test_default_session_is_five_minutes(self):
        self.assertEqual(human_activity.DEFAULT_SECONDS, 300.0)


def _logger():
    import logging

    logger = logging.getLogger("test.human_activity")
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class HomeCleanupTests(unittest.TestCase):
    def test_cancelled_session_leaves_the_phone_on_home(self):
        driver = FakeDriver()

        stats = human_activity.human_browse(
            driver, seconds=30, should_stop=lambda: True,
            rng=random.Random(0),
        )

        self.assertTrue(stats["cancelled"])
        self.assertIn(human_activity.KEYCODE_HOME, driver.keycodes)

    def test_error_mid_session_still_presses_home(self):
        driver = FakeDriver()
        calls = {"n": 0}

        def stop_after_error():
            calls["n"] += 1
            if calls["n"] > 2:
                raise RuntimeError("driver dropped")
            return False

        with self.assertRaises(RuntimeError):
            human_activity.human_browse(
                driver, seconds=30, should_stop=stop_after_error,
                rng=random.Random(0),
            )

        self.assertIn(human_activity.KEYCODE_HOME, driver.keycodes)


if __name__ == "__main__":
    unittest.main()
