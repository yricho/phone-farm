"""Tests for the human-like typing helper."""

import os
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import humanize  # noqa: E402


class FakeElement:
    def __init__(self):
        self.chunks = []

    def send_keys(self, value):
        self.chunks.append(value)


class HumanTypeTests(unittest.TestCase):
    def test_text_is_sent_in_word_chunks(self):
        element = FakeElement()

        with mock.patch("humanize.time.sleep") as sleep:
            sent = humanize.human_type(
                element, "Halo dunia! Apa kabar?", rng=random.Random(1)
            )

        self.assertEqual(
            element.chunks, ["Halo ", "dunia! ", "Apa ", "kabar?"]
        )
        self.assertEqual(sent, 4)
        self.assertGreater(sleep.call_count, 0)

    def test_punctuation_adds_an_extra_pause(self):
        element = FakeElement()

        with mock.patch("humanize.time.sleep") as sleep:
            humanize.human_type(element, "Halo! Oke.", rng=random.Random(2))

        # one pause per chunk + one extra after each punctuation chunk
        self.assertEqual(sleep.call_count, 4)

    def test_instant_profile_types_in_one_call(self):
        element = FakeElement()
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

    def test_failed_chunk_falls_back_to_one_send(self):
        class FlakyElement:
            def __init__(self):
                self.calls = []

            def send_keys(self, value):
                self.calls.append(value)
                if len(self.calls) == 1:
                    raise RuntimeError("composer is slow")

        element = FlakyElement()

        with mock.patch("humanize.time.sleep"):
            humanize.human_type(
                element, "satu dua tiga", rng=random.Random(0)
            )

        self.assertEqual(element.calls[0], "satu ")
        self.assertEqual(element.calls[-1], "satu dua tiga")

    def test_empty_text_is_a_no_op(self):
        element = FakeElement()

        self.assertEqual(humanize.human_type(element, ""), 0)
        self.assertEqual(element.chunks, [])

    def test_default_profile_is_not_instant(self):
        self.assertFalse(humanize.TypingProfile().is_instant)


if __name__ == "__main__":
    unittest.main()
