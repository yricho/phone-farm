"""Instagram adapter: follow and comment (text-only posts are not supported)."""

from __future__ import annotations

import io
import logging
import time
from typing import Any, Callable, List, Optional, Sequence

try:
    from .base import (
        BY_CLASS_NAME,
        BY_ID,
        DEFAULT_DELAY_RANGE,
        POLL_INTERVAL,
        STATUS_ALREADY_FOLLOWING,
        STATUS_FOLLOWED,
        FollowResult,
        Locator,
        PlatformActionNotSupported,
        PlatformAdapter,
        PlatformAutomationError,
        PlatformInfo,
        clear_field,
        contains_locators,
        element_text,
        find_displayed,
        humanize,
        normalize_username,
        pause,
        text_locators,
        validate_delay_range,
        validate_timeout,
        wait_for_any,
    )
except ImportError:  # pragma: no cover - direct module execution
    from base import (  # type: ignore[no-redef]
        BY_CLASS_NAME,
        BY_ID,
        DEFAULT_DELAY_RANGE,
        POLL_INTERVAL,
        STATUS_ALREADY_FOLLOWING,
        STATUS_FOLLOWED,
        FollowResult,
        Locator,
        PlatformActionNotSupported,
        PlatformAdapter,
        PlatformAutomationError,
        PlatformInfo,
        clear_field,
        contains_locators,
        element_text,
        find_displayed,
        humanize,
        normalize_username,
        pause,
        text_locators,
        validate_delay_range,
        validate_timeout,
        wait_for_any,
    )

try:
    from ..models import STATUS_ALREADY_ACTIVE, STATUS_SWITCHED, SwitchResult
except ImportError:  # pragma: no cover - direct module execution
    from models import (  # type: ignore[no-redef]
        STATUS_ALREADY_ACTIVE,
        STATUS_SWITCHED,
        SwitchResult,
    )

try:  # optional: only needed to read the Reels like state
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - Pillow missing
    _PILImage = None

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
            "switch": ("account",),
        },
        notes=(
            "Instagram hanya mendukung follow & comment; posting butuh media "
            "sehingga tidak tersedia lewat teks saja."
        ),
        # ...mainactivity.InstagramMainActivity (checked on a phone)
        main_activities=("InstagramMainActivity",),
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
            "Cara dan Jelajahi",  # sic: Instagram's Indonesian label
            "Cari",
        ) + contains_locators("Search and Explore", "Cari dan jelajahi")

    def follow_locators(self) -> List[Locator]:
        return text_locators("Follow", "Follow Back", "Ikuti", "Ikuti Balik")

    #: "Add account" row that closes the Instagram part of the account sheet.
    ADD_ACCOUNT_LABELS = (
        "Tambahkan Instagram", "Tambahkan akun", "Add Instagram account",
        "Add account",
    )
    #: Handle at the top of the sheet.
    SHEET_CLOSE_LABELS = ("Tutup", "Close")

    def switch_account(
        self,
        driver: Any,
        account: str = "next",
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> SwitchResult:
        """Switch to another Instagram account signed in on this phone.

        Profile tab -> tap the username title -> the sheet lists the signed-in
        Instagram accounts above "Tambahkan Instagram"; rows below
        "Profil lainnya" are Facebook/Threads profiles (they open other apps)
        and are never tapped. *account* is a username (case-insensitive) or
        ``"next"`` for the account after the active one in the sheet's order.
        The switch only counts once the profile title shows the new account.
        """
        self._require("switch")
        wanted = (account or "next").strip().lstrip("@") or "next"
        timeout = validate_timeout(timeout)
        low, high = validate_delay_range(delay_range)
        log = logger or logging.getLogger(f"{self.key}.actions")

        try:
            self._activate(driver, timeout, log)
            pause(low, high, log, "opening the app")
            wait_for_any(
                driver, [(BY_ID, _id("profile_tab"))], timeout,
                "the Instagram profile tab",
            ).click()
            pause(low, high, log, "opening the profile")
            title = _wait_for(
                driver, "profile_title", timeout, "the Instagram profile title"
            )
            current = element_text(title)
            if wanted.lower() != "next" and _same_name(wanted)(current):
                return SwitchResult(wanted, STATUS_ALREADY_ACTIVE, current, current)

            title.click()
            pause(low, high, log, "opening the account list")
            rows = self._account_rows(driver, timeout)
            names = list(rows)
            others = [name for name in names if not _same_name(current)(name)]
            if not others:
                self._close_sheet(driver, log)
                raise PlatformAutomationError(
                    f"Only one Instagram account ({current}) is signed in on "
                    "this phone; add another account in Instagram first"
                )
            if wanted.lower() == "next":
                position = next(
                    (i for i, name in enumerate(names) if _same_name(current)(name)),
                    -1,
                )
                target = names[(position + 1) % len(names)]
                if _same_name(current)(target):  # current not listed first
                    target = others[0]
            else:
                target = next((n for n in names if _same_name(wanted)(n)), "")
                if not target:
                    self._close_sheet(driver, log)
                    raise PlatformAutomationError(
                        f"Instagram account {wanted!r} is not signed in on this "
                        f"phone (signed in: {', '.join(names)})"
                    )
                if _same_name(current)(target):
                    self._close_sheet(driver, log)
                    return SwitchResult(
                        wanted, STATUS_ALREADY_ACTIVE, current, current
                    )

            log.info("Instagram: switching %r -> %r", current, target)
            rows[target].click()
            pause(low, high, log, "switching account")
            try:
                _wait_for(
                    driver, "profile_title", timeout, "switched profile",
                    lambda e: _same_name(target)(element_text(e)),
                )
            except PlatformAutomationError:
                raise PlatformAutomationError(
                    f"Instagram did not switch to {target!r} (still "
                    f"{current!r})"
                ) from None
            return SwitchResult(wanted, STATUS_SWITCHED, current, target)
        except (PlatformActionNotSupported, PlatformAutomationError):
            raise
        except Exception as exc:
            raise PlatformAutomationError(
                f"{self.label} switch_account({wanted!r}) failed: {exc}"
            ) from exc

    def _account_rows(self, driver: Any, timeout: float) -> "dict[str, Any]":
        """``{username: row}`` of the Instagram accounts in the open sheet."""
        add = wait_for_any(
            driver, text_locators(*self.ADD_ACCOUNT_LABELS), timeout,
            "the Instagram account list",
        )
        bottom = _rect(add)["y"]
        close = find_displayed(driver, text_locators(*self.SHEET_CLOSE_LABELS))
        top = _rect(close)["y"] if close is not None else 0
        rows: "dict[str, Any]" = {}
        for element in driver.find_elements(BY_CLASS_NAME, "android.view.ViewGroup"):
            try:
                if not element.is_displayed():
                    continue
            except Exception:
                continue
            if _attr(element, "clickable").lower() == "false":
                continue  # layout containers of the sheet
            label = _attr(element, "content-desc").strip()
            if not label:
                continue
            box = _rect(element)
            middle = box["y"] + box["height"] / 2
            if not top < middle < bottom:
                continue  # profile page behind the sheet, or other apps
            # "name" or "name, 3 notifikasi"
            name = label.split(",")[0].strip()
            if name and name.lower() not in (n.lower() for n in rows):
                rows[name] = element
        return rows

    def _close_sheet(self, driver: Any, logger: logging.Logger) -> None:
        try:
            driver.press_keycode(4)  # Back
        except Exception:
            logger.debug("Could not close the account sheet", exc_info=True)

    #: Labels of the profile's follow button (one resource-id in every state).
    FOLLOW_LABELS = ("ikuti", "ikuti balik", "follow", "follow back")
    FOLLOWING_LABELS = ("mengikuti", "following", "diminta", "requested")

    def follow_user(
        self,
        driver: Any,
        username: str,
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> FollowResult:
        """Search the exact username, open that profile and follow it.

        The generic flow does not fit Instagram (checked on a phone): the
        search tab is labelled "Cara dan Jelajahi" (a translation typo), the
        search bar is a button until tapped, the first search row is a
        keyword suggestion rather than the profile, and the feed/explore
        pages are full of "Ikuti" buttons of *suggested* accounts. So every
        step is matched by resource-id plus exact text, and Follow is only
        tapped once the profile title equals the username.
        """
        self._require("follow")
        target = normalize_username(username)
        timeout = validate_timeout(timeout)
        low, high = validate_delay_range(delay_range)
        log = logger or logging.getLogger(f"{self.key}.actions")
        same = _same_name(target)

        try:
            self._activate(driver, timeout, log)
            pause(low, high, log, "opening the app")

            wait_for_any(
                driver,
                [(BY_ID, _id("search_tab"))] + self.search_entry_locators(),
                timeout,
                "Instagram search tab",
            ).click()
            pause(low, high, log, "opening search")

            # A button until tapped, then an EditText with the same id
            _wait_for(
                driver, "search_bar", timeout, "the Instagram search bar"
            ).click()
            box = _wait_for(
                driver, "search_bar", timeout, "the Instagram search box",
                lambda e: "edittext" in _attr(e, "class").lower(),
            )
            pause(low, high, log, "opening the search box")
            box.click()
            clear_field(box, log)
            humanize.human_type(box, target, logger=log)
            pause(low, high, log, "typing the username")

            # No Enter: it opens keyword results instead of accounts
            _wait_for(
                driver, "search_user", timeout,
                f"an Instagram account named {target!r} in the search results",
                lambda e: same(element_text(e)),
            ).click()
            pause(low, high, log, "opening the profile")

            try:
                _wait_for(
                    driver, "profile_title", timeout, "profile title",
                    lambda e: same(element_text(e)),
                )
            except PlatformAutomationError:
                raise PlatformAutomationError(
                    f"Instagram did not open the profile of {target!r}; "
                    "nothing was followed"
                ) from None

            button = _wait_for(
                driver, "follow_button", timeout,
                f"the Follow button on {target!r}",
                lambda e: _label(e) in self.FOLLOW_LABELS + self.FOLLOWING_LABELS,
            )
            label = element_text(button)
            if _label(button) in self.FOLLOWING_LABELS:
                return FollowResult(target, STATUS_ALREADY_FOLLOWING, label)

            button.click()
            if self.verify_actions:
                try:
                    _wait_for(
                        driver, "follow_button",
                        min(timeout, self.verify_timeout), "follow state",
                        lambda e: _label(e) in self.FOLLOWING_LABELS,
                    )
                except PlatformAutomationError:
                    raise PlatformAutomationError(
                        f"Instagram: the follow did not register (the button "
                        f"on {target!r} still shows Follow)"
                    ) from None
            pause(low, high, log, "pressing Follow")
            return FollowResult(target, STATUS_FOLLOWED, label)
        except (PlatformActionNotSupported, PlatformAutomationError):
            raise
        except Exception as exc:
            raise PlatformAutomationError(
                f"{self.label} follow_user({target!r}) failed: {exc}"
            ) from exc

    def following_locators(self) -> List[Locator]:
        return text_locators("Following", "Mengikuti")

    def ensure_post_opened(self, driver: Any, logger: logging.Logger) -> None:
        # The post page has a back arrow; the home feed shows the logo.
        if find_displayed(driver, [(BY_ID, _id("title_logo"))]) is not None:
            raise PlatformAutomationError(
                "Instagram showed the home feed instead of the post; "
                "the link did not open (check the URL)"
            )

    def like_locators(self) -> List[Locator]:
        return [
            (BY_ID, _id("like_button")),  # Reels
            (BY_ID, _id("row_feed_button_like")),  # feed post
        ] + super().like_locators()

    #: Share of red pixels above which the heart counts as filled. Measured
    #: on a reel: liked ~22 %, not liked 0 % (white or black outline).
    LIKED_RED_SHARE = 0.03

    def liked_by_look(self, driver: Any, button: Any) -> Optional[bool]:
        # On Reels the like button says "Suka" whether or not the post is
        # liked (no selected/checked state either); only the heart turns red.
        if _PILImage is None:
            return None
        try:
            rect = button.rect
            left, top = int(rect["x"]), int(rect["y"])
            right, bottom = left + int(rect["width"]), top + int(rect["height"])
            if right <= left or bottom <= top:
                return None
            shot = _PILImage.open(io.BytesIO(driver.get_screenshot_as_png()))
            icon = shot.convert("RGB").crop((left, top, right, bottom))
        except Exception:
            return None
        pixels = icon.width * icon.height
        if not pixels:
            return None
        # getdata() is deprecated from Pillow 12 (removed in 14)
        flat = getattr(icon, "get_flattened_data", None) or icon.getdata
        red = sum(1 for r, g, b in flat() if r > 180 and g < 90 and b < 110)
        return red / pixels >= self.LIKED_RED_SHARE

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


#: Resource-ids of the follow flow, as seen on a phone (Instagram, 2026).
_FOLLOW_IDS = {
    "search_bar": ("action_bar_search_edit_text",),
    "search_user": ("row_search_user_username",),
    "profile_title": ("action_bar_title", "action_bar_large_title"),
    "follow_button": ("profile_header_follow_button",),
}


def _attr(element: Any, name: str) -> str:
    """Attribute value, "" when missing (Appium reports a missing one as "null")."""
    try:
        value = element.get_attribute(name)
    except Exception:
        return ""
    value = "" if value is None else str(value)
    return "" if value == "null" else value


def _rect(element: Any) -> "dict[str, float]":
    try:
        rect = element.rect
        return {k: float(rect[k]) for k in ("x", "y", "width", "height")}
    except Exception:
        return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}


def _label(element: Any) -> str:
    return element_text(element).strip().lower()


def _same_name(target: str) -> Callable[[str], bool]:
    wanted = target.strip().lower()
    return lambda text: text.strip().lower() == wanted


def _wait_for(
    driver: Any,
    key: str,
    timeout: float,
    description: str,
    match: Optional[Callable[[Any], bool]] = None,
) -> Any:
    """First displayed element with one of *key*'s ids that passes *match*."""
    deadline = time.monotonic() + timeout
    while True:
        for name in _FOLLOW_IDS[key]:
            try:
                elements = driver.find_elements(BY_ID, _id(name))
            except Exception:
                continue
            for element in elements:
                try:
                    if not element.is_displayed():
                        continue
                except Exception:
                    continue
                if match is None or match(element):
                    return element
        if time.monotonic() >= deadline:
            raise PlatformAutomationError(
                f"Timed out after {timeout:.0f}s waiting for {description}"
            )
        time.sleep(POLL_INTERVAL)
