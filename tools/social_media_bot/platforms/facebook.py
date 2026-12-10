"""Facebook adapter (wrapper around the legacy facebook.py actions)."""

from __future__ import annotations

from typing import Any, List

try:
    from .base import (
        Locator,
        PlatformAdapter,
        PlatformInfo,
        description_all_locators,
        description_contains_locators,
        text_locators,
    )
except ImportError:  # pragma: no cover - direct module execution
    from base import (  # type: ignore[no-redef]
        Locator,
        PlatformAdapter,
        PlatformInfo,
        description_all_locators,
        description_contains_locators,
        text_locators,
    )

try:
    from .. import facebook as facebook_actions
except ImportError:  # pragma: no cover - direct module execution
    import facebook as facebook_actions  # type: ignore[no-redef]

__all__ = ["FacebookPlatform"]

#: Fragments of the Reels action-rail like button content-desc. The button is
#: icon-only, so the label is the whole sentence, e.g. Indonesian
#: "Tombol suka. Ketuk dua kali dan tahan untuk bereaksi." (observed on
#: com.facebook.katana in the ImmersiveActivity reel player).
LIKE_ICON_HINTS = ("Tombol suka", "Like button")

#: Fragments that only appear once the like is already active:
#: "Tombol Suka, ditekan. Ketuk dua kali dan tahan untuk mengubah reaksi."
LIKED_ICON_HINTS = (("ditekan", "suka"), ("pressed", "like"))


class FacebookPlatform(PlatformAdapter):
    info = PlatformInfo(
        key="facebook",
        label="Facebook",
        package="com.facebook.katana",
        actions={
            "follow": ("username",),
            "post": ("text",),
            "comment": ("url", "text"),
            "like": ("url",),
            "save": ("url",),
            "report": ("url", "reason"),
            "switch": ("account",),
        },
        notes=(
            "Teks post dan report postingan didukung. "
            "Switch akun memakai menu profil Facebook di HP."
        ),
        #: Root screens: pressing Back from here closes the app (or shows the
        #: logged-out profile picker), so the human-activity flow scrolls.
        main_activities=("FbMainTabActivity", "LoginActivity"),
    )

    #: Facebook home feed; verified with the Android app.
    home_links = ("fb://feed", "fb://home")
    #: Facebook's link handler: no "Open with" chooser, and opened from HOME
    #: so a feed already on screen cannot swallow the link.
    link_activity = ".IntentUriHandler"
    #: Facebook's launcher; started with CLEAR_TASK to get back to the feed.
    launch_activity = ".LoginActivity"
    #: Comment and post can be typed and checked without sending.
    dry_run_actions = ("comment", "post")
    can_read_account = True

    def read_account(self, driver: Any, **kwargs: Any) -> Any:
        return facebook_actions.read_account(driver, **kwargs)

    def follow_user(self, driver: Any, username: str, **kwargs: Any) -> Any:
        return facebook_actions.follow_user(driver, username, **kwargs)

    def create_post(self, driver: Any, text: str, **kwargs: Any) -> Any:
        return facebook_actions.create_post(driver, text, **kwargs)

    def comment_on_post(
        self, driver: Any, url: str, text: str, **kwargs: Any
    ) -> Any:
        return facebook_actions.comment_on_post(driver, url, text, **kwargs)

    def reply_to_post(
        self, driver: Any, url: str, text: str, **kwargs: Any
    ) -> Any:
        return facebook_actions.reply_to_post(driver, url, text, **kwargs)

    def report_post(
        self, driver: Any, url: str, reason: str = "spam", **kwargs: Any
    ) -> Any:
        return facebook_actions.report_post(driver, url, reason, **kwargs)

    def switch_account(
        self, driver: Any, account: str = "next", **kwargs: Any
    ) -> Any:
        return facebook_actions.switch_account(driver, account, **kwargs)

    def like_locators(self) -> List[Locator]:
        """Like button on feed posts *and* on the Reels action rail.

        The feed button is labelled "Like"/"Suka" (exact). In the reel player it
        is an icon whose only label is a sentence, e.g.
        "Tombol suka. Ketuk dua kali dan tahan untuk bereaksi.".
        """
        return [
            *text_locators("Like", "Suka"),
            *description_contains_locators(*LIKE_ICON_HINTS),
        ]

    def liked_locators(self) -> List[Locator]:
        """Locators for an already-liked post, in both feed and reel form."""
        return [
            *text_locators("Unlike", "Batal Suka", "Liked", "Disukai"),
            *[
                locator
                for fragments in LIKED_ICON_HINTS
                for locator in description_all_locators(*fragments)
            ],
        ]
