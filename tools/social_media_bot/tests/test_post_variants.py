"""Tests for offline post-text variations."""

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import post_variants  # noqa: E402
from post_variants import PostVariator, keeps_protected, protected_tokens  # noqa: E402

PROMO = (
    "Promo kopi susu hari ini cuma Rp15.000! Jangan lupa mampir ya, terima kasih. "
    "Pesan: wa.me/628123456789 atau https://example.com/promo #kopi @warkop.id"
)


class ProtectedTokenTests(unittest.TestCase):
    def test_links_mentions_tags_and_numbers_are_protected(self):
        self.assertEqual(
            protected_tokens(PROMO),
            ["15.000", "wa.me/628123456789", "https://example.com/promo", "#kopi", "@warkop.id"],
        )

    def test_a_rewrite_that_loses_a_link_is_detected(self):
        self.assertTrue(keeps_protected("Cek bit.ly/abc ya", "Yuk cek bit.ly/abc"))
        self.assertFalse(keeps_protected("Cek bit.ly/abc ya", "Yuk cek linknya"))
        self.assertFalse(keeps_protected("Harga 25.000", "Harga 30.000"))
        self.assertTrue(keeps_protected("Tanpa apa-apa", "Beda total"))


class PostVariatorTests(unittest.TestCase):
    def test_twenty_phones_get_twenty_different_versions(self):
        versions = PostVariator(random.Random(7)).vary_many(PROMO, 20)
        self.assertEqual(len(set(versions)), 20)
        self.assertNotIn(PROMO, versions)
        for version in versions:
            self.assertTrue(keeps_protected(PROMO, version), version)

    def test_short_texts_still_differ(self):
        versions = PostVariator(random.Random(1)).vary_many("Halo", 30)
        self.assertEqual(len(set(versions)), 30)
        self.assertTrue(all("Halo" in v for v in versions))

    def test_avoided_versions_are_not_repeated(self):
        variator = PostVariator(random.Random(2))
        first = variator.vary_many("Selamat pagi semua.", 5)
        more = variator.vary_many("Selamat pagi semua.", 5, avoid=first)
        self.assertFalse(set(first) & set(more))

    def test_synonyms_keep_capitals_and_never_touch_links(self):
        variator = PostVariator(random.Random(3))
        text = "Tidak perlu ragu. Cek https://contoh.com/tidak-murah sekarang"
        for _ in range(30):
            version = variator.vary(text)
            self.assertIn("https://contoh.com/tidak-murah", version)
            self.assertFalse(version.startswith("tidak") or version.startswith("nggak"))

    def test_line_breaks_of_a_long_post_are_kept(self):
        text = "Baris satu.\n\nBaris dua."
        version = PostVariator(random.Random(4)).vary(text)
        self.assertIn("\n\n", version)

    def test_empty_text_stays_empty(self):
        self.assertEqual(PostVariator().vary("  "), "")

    def test_banks_are_not_empty(self):
        self.assertGreaterEqual(len(post_variants._OPENERS), 10)
        self.assertGreaterEqual(len(post_variants._CLOSERS), 10)


if __name__ == "__main__":
    unittest.main()
