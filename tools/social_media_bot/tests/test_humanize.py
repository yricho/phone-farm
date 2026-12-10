"""Tests for the human-like typing helper."""

import os
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import humanize  # noqa: E402


class AppendingElement:
    """Field that appends every send_keys value (standard Selenium behaviour)."""

    def __init__(self):
        self.chunks = []
        self.value = ""

    def send_keys(self, value):
        self.chunks.append(value)
        self.value += value

    def get_attribute(self, name):
        return self.value if name == "text" else None


class ReplacingElement:
    """Field that replaces its content on every send_keys (reel comment box)."""

    def __init__(self):
        self.calls = []
        self.value = ""

    def send_keys(self, value):
        self.calls.append(value)
        self.value = value

    def get_attribute(self, name):
        return self.value if name == "text" else None


class UnreadableElement:
    def __init__(self):
        self.calls = []

    def send_keys(self, value):
        self.calls.append(value)

    def get_attribute(self, name):
        raise RuntimeError("no attributes")


class HumanTypeTests(unittest.TestCase):
    def test_appending_field_gets_word_chunks_and_full_text(self):
        element = AppendingElement()

        with mock.patch("humanize.time.sleep") as sleep:
            sent = humanize.human_type(
                element, "Halo dunia! Apa kabar?", rng=random.Random(1)
            )

        self.assertEqual(element.chunks, ["Halo ", "dunia! ", "Apa ", "kabar?"])
        self.assertEqual(element.value, "Halo dunia! Apa kabar?")
        self.assertEqual(sent, 4)
        self.assertGreater(sleep.call_count, 0)

    def test_replacing_field_gets_growing_prefixes_and_full_text(self):
        element = ReplacingElement()

        with mock.patch("humanize.time.sleep"):
            humanize.human_type(
                element, "Ketawa karena konten lucu", rng=random.Random(4)
            )

        self.assertEqual(
            element.calls,
            ["Ketawa ", "karena ", "Ketawa karena ", "Ketawa karena konten ",
             "Ketawa karena konten lucu"],
        )
        self.assertEqual(element.value, "Ketawa karena konten lucu")

    def test_punctuation_adds_an_extra_pause(self):
        element = AppendingElement()

        with mock.patch("humanize.time.sleep") as sleep:
            humanize.human_type(element, "Halo! Oke.", rng=random.Random(2))

        # one pause per chunk + one extra after each punctuation chunk
        self.assertEqual(sleep.call_count, 4)

    def test_instant_profile_types_in_one_call(self):
        element = AppendingElement()
        profile = humanize.TypingProfile((0.0, 0.0), (0.0, 0.0))

        with mock.patch("humanize.time.sleep") as sleep:
            sent = humanize.human_type(element, "Halo dunia", profile=profile)

        self.assertEqual(element.chunks, ["Halo dunia"])
        self.assertEqual(sent, 1)
        sleep.assert_not_called()

    def test_env_off_uses_the_instant_profile(self):
        with mock.patch.dict(os.environ, {"GADS_HUMAN_TYPING": "off"}):
            profile = humanize._profile_from_env()

        self.assertTrue(profile.is_instant)

    def test_failed_chunk_is_retried_once_without_duplicating_text(self):
        class FlakyAppending(AppendingElement):
            def send_keys(self, value):
                self.chunks.append(value)
                if len(self.chunks) == 1:
                    raise RuntimeError("composer is slow")
                self.value += value

        element = FlakyAppending()

        with mock.patch("humanize.time.sleep"):
            humanize.human_type(element, "satu dua tiga", rng=random.Random(0))

        self.assertEqual(element.chunks[0], "satu ")
        self.assertEqual(element.chunks[1], "satu ")
        self.assertEqual(element.value, "satu dua tiga")

    def test_persistent_failure_raises_instead_of_resending_everything(self):
        class BrokenAfterTwo(AppendingElement):
            def send_keys(self, value):
                if len(self.chunks) >= 2:
                    self.chunks.append(value)
                    raise RuntimeError("composer gone")
                super().send_keys(value)

        element = BrokenAfterTwo()

        with mock.patch("humanize.time.sleep"):
            with self.assertRaises(RuntimeError):
                humanize.human_type(
                    element, "satu dua tiga empat", rng=random.Random(0)
                )

        self.assertEqual(element.value, "satu dua ")

    def test_unreadable_field_stops_instead_of_guessing(self):
        element = UnreadableElement()

        with mock.patch("humanize.time.sleep"):
            with self.assertRaises(RuntimeError):
                humanize.human_type(element, "Halo dunia", rng=random.Random(0))

    def test_empty_text_is_a_no_op(self):
        element = AppendingElement()

        self.assertEqual(humanize.human_type(element, ""), 0)
        self.assertEqual(element.chunks, [])

    def test_default_profile_is_not_instant(self):
        self.assertFalse(humanize.TypingProfile().is_instant)


if __name__ == "__main__":
    unittest.main()
