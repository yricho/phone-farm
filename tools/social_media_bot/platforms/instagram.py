"""Instagram adapter: follow and comment (text-only posts are not supported)."""

from __future__ import annotations

import logging
from typing import Any, List

try:
    from .base import (
        BY_CLASS_NAME,
        BY_ID,
        Locator,
        PlatformAdapter,
        PlatformAutomationError,
        PlatformInfo,
        contains_locators,
        find_displayed,
        text_locators,
    )
except ImportError:  # pragma: no cover - direct module execution
    from base import (  # type: ignore[no-redef]
        BY_CLASS_NAME,
        BY_ID,
        Locator,
        PlatformAdapter,
        PlatformAutomationError,
        PlatformInfo,
        contains_locators,
        find_displayed,
        text_locators,
    )

__all__ = ["InstagramPlatform"]


class InstagramPlatform(PlatformAdapter):
    info = PlatformInfo(
        key="instagram",
        label="Instagram",
        package="com.instagram.android",
        actions={
            "follow": ("username",),
            "comment": ("url", "text"),
            "like": ("url",),
            "save": ("url",),
        },
        notes=(
            "Instagram hanya mendukung follow & comment; posting butuh media "
            "sehingga tidak tersedia lewat teks saja."
        ),
    )

    #: Best effort: the Instagram app handles its own web home link.
    home_links = ("https://www.instagram.com/",)
    comment_max_chars = 2200
    #: Labels checked on a phone: "Disukai", "Hapus dari Tersimpan" and the
    #: "<user> mengatakan <text>" comment row.
    verify_actions = True

    def search_entry_locators(self) -> List[Locator]:
        return text_locators(
            "Search and Explore",
            "Search",
            "Cari dan jelajahi",
            "Cari",
        ) + contains_locators("Search and Explore", "Cari dan jelajahi")

    def follow_locators(self) -> List[Locator]:
        return text_locators("Follow", "Follow Back", "Ikuti", "Ikuti Balik")

    def following_locators(self) -> List[Locator]:
        return text_locators("Following", "Mengikuti")

    def ensure_post_opened(self, driver: Any, logger: logging.Logger) -> None:
        # The post page has a back arrow; the home feed shows the logo.
        if find_displayed(driver, [(BY_ID, _id("title_logo"))]) is not None:
            raise PlatformAutomationError(
                "Instagram showed the home feed instead of the post; "
                "the link did not open (check the URL)"
            )

    # The save button keeps one resource-id in both states, so only its label
    # tells "not saved" from "saved"; matching the id would toggle it back.
    def save_locators(self) -> List[Locator]:
        return text_locators(
            "Tambahkan ke Tersimpan", "Add to Saved", "Save", "Simpan"
        )

    def saved_locators(self) -> List[Locator]:
        return text_locators(
            "Hapus dari Tersimpan", "Remove from Saved", "Saved", "Tersimpan"
        )

    def comment_button_locators(self) -> List[Locator]:
        return [(BY_ID, _id("row_feed_button_comment"))] + text_locators(
            "Comment", "Komentari", "Komentar"
        )

    def comment_editor_locators(self) -> List[Locator]:
        # The composer is an AutoCompleteTextView, not a plain EditText
        return [
            (BY_ID, _id("layout_comment_thread_edittext_multiline")),
            (BY_ID, _id("layout_comment_thread_edittext")),
            (BY_CLASS_NAME, "android.widget.AutoCompleteTextView"),
        ] + super().comment_editor_locators()

    def comment_submit_locators(self) -> List[Locator]:
        return [
            (BY_ID, _id("layout_comment_thread_post_button_icon")),
            (BY_ID, _id("layout_comment_thread_post_button")),
        ] + text_locators("Post", "Posting")


def _id(name: str) -> str:
    return f"com.instagram.android:id/{name}"
