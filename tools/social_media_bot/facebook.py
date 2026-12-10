"""Facebook actions built on top of an Appium driver.

The helpers are driver-first so they compose with the multi-device bot::

    bot.run_on_devices(lambda driver, udid: follow_user(driver, "target.account"))

Selectors target the official Facebook Android app (``com.facebook.katana``)
with English and Indonesian labels. Facebook changes its UI frequently; if a
step stops working, tune the locator lists at the bottom of this module.
"""

from __future__ import annotations

import logging
import os
import random
import re
import tempfile
import time
import xml.etree.ElementTree as ElementTree
from xml.sax.saxutils import escape as xml_escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    from . import humanize
    from .errors import (
        FacebookAutomationError,
        SessionLostError,
        UnconfirmedActionError,
        is_session_lost,
    )
    from .models import (
        STATUS_ALREADY_ACTIVE,
        STATUS_ALREADY_FOLLOWING,
        STATUS_ALREADY_REPORTED,
        STATUS_COMMENTED,
        STATUS_DRY_RUN,
        STATUS_FOLLOWED,
        STATUS_POSTED,
        STATUS_REPLIED,
        STATUS_REPORTED,
        STATUS_SWITCHED,
        AccountResult,
        CommentResult,
        EngagementResult,
        FollowResult,
        PostResult,
        SwitchResult,
    )
except ImportError:  # pragma: no cover - direct module execution
    import humanize  # type: ignore[no-redef]
    from errors import (  # type: ignore[no-redef]
        FacebookAutomationError,
        SessionLostError,
        UnconfirmedActionError,
        is_session_lost,
    )
    from models import (
        STATUS_ALREADY_ACTIVE,
        STATUS_ALREADY_FOLLOWING,
        STATUS_ALREADY_REPORTED,
        STATUS_COMMENTED,
        STATUS_DRY_RUN,
        STATUS_FOLLOWED,
        STATUS_POSTED,
        STATUS_REPLIED,
        STATUS_REPORTED,
        STATUS_SWITCHED,
        AccountResult,
        CommentResult,
        EngagementResult,
        FollowResult,
        PostResult,
        SwitchResult,
    )

__all__ = [
    "FACEBOOK_PACKAGE",
    "AccountResult",
    "CommentResult",
    "FollowResult",
    "PostResult",
    "STATUS_ALREADY_FOLLOWING",
    "STATUS_COMMENTED",
    "STATUS_FOLLOWED",
    "STATUS_POSTED",
    "SwitchResult",
    "comment_on_post",
    "create_post",
    "follow_user",
    "artifact_dir",
    "parse_account_rows",
    "read_account",
    "reply_to_post",
    "report_post",
    "switch_account",
]

FACEBOOK_PACKAGE = "com.facebook.katana"

#: Locator strategy names; identical to ``appium.webdriver.common.appiumby.AppiumBy``.
BY_ACCESSIBILITY_ID = "accessibility id"
BY_CLASS_NAME = "class name"
BY_ANDROID_UIAUTOMATOR = "-android uiautomator"
BY_XPATH = "xpath"

KEYCODE_ENTER = 66
KEYCODE_BACK = 4
#: Facebook's link handler. Opening links straight into it skips the
#: "Buka dengan" chooser (two Facebook entries) entirely.
FACEBOOK_LINK_ACTIVITY = ".IntentUriHandler"
#: Facebook's launcher activity (shows the feed when an account is signed in).
FACEBOOK_LAUNCH_ACTIVITY = ".LoginActivity"
#: KEYCODE_WAKEUP turns the screen on without toggling it off again.
KEYCODE_WAKEUP = 224
POLL_INTERVAL = 0.5
OPTIONAL_TAB_TIMEOUT = 8.0
#: Seconds to wait for the composer editor before tapping the composer again.
EDITOR_FIRST_WAIT = 8.0
#: Seconds to wait for the composer entry before recovering the feed.
COMPOSER_FIRST_WAIT = 5.0
#: Seconds to wait for the header create sheet ("Postingan", "Cerita", ...).
CREATE_MENU_WAIT = 5.0
#: Random pause inserted between steps, in seconds.
DEFAULT_DELAY_RANGE = (3.0, 7.0)

Locator = Tuple[str, str]


#: Activities that show Facebook's main screen (feed with the header).
_MAIN_SCREEN_ACTIVITIES = ("FbMainTabActivity", "LoginActivity")


def _on_main_screen(driver: Any) -> bool:
    """True on Facebook's main screen; True as well when it cannot be told."""

    activity = _current_activity(driver)
    if not activity:
        return True  # unknown (e.g. fake drivers): rely on the search button
    return activity.endswith(_MAIN_SCREEN_ACTIVITIES)


def follow_user(
    driver: Any,
    target_username: str,
    *,
    delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
    timeout: float = 20.0,
    package: str = FACEBOOK_PACKAGE,
    logger: Optional[logging.Logger] = None,
) -> FollowResult:
    """Open Facebook, search *target_username*, open the profile and follow.

    Steps: activate the app, open the search screen, type the username, submit
    the search, open the People tab when available, tap the matching profile,
    then tap **Follow** (or report that the account is already followed).

    A random pause taken from *delay_range* (default **3-7 seconds**) is applied
    after every step so the flow does not hammer the app.

    Args:
        driver: Connected Appium ``WebDriver``, e.g. ``bot.get_driver(udid)``.
        target_username: Facebook username/handle, with or without a leading @.
        delay_range: ``(min, max)`` seconds between steps.
        timeout: Seconds to wait for each UI element.
        package: Facebook package name (``com.facebook.lite`` for Lite).
        logger: Optional logger; defaults to a module-level logger.

    Returns:
        :class:`FollowResult` with status ``"followed"`` or
        ``"already_following"``.

    Raises:
        ValueError: *target_username*, *delay_range* or *timeout* is invalid.
        FacebookAutomationError: One of the UI steps could not be completed.
    """
    username = _normalize_username(target_username)
    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    low, high = _validate_delay_range(delay_range)
    log = logger or logging.getLogger(__name__)

    log.info("Facebook: following %r", username)
    try:
        log.info("Facebook: opening %s", package)
        driver.activate_app(package)
        _wait_for_foreground(driver, package, timeout, log)
        _pause(low, high, log, "opening Facebook")

        if not _on_main_screen(driver) or _find_displayed(driver, _search_entry_locators()) is None:
            # The app can resume on a reel left by a like/save/comment job. The
            # reel player has its own "Cari" button, which opens a different
            # search, so the main screen is checked, not just the button.
            log.info("Facebook: not on the feed; returning to the feed")
            try:
                _return_to_feed(driver, package, low, high, log)
            except Exception:
                log.debug("returning to the feed failed", exc_info=True)
            if _find_displayed(driver, _search_entry_locators()) is None:
                _tap_home_tab(driver, log)
                _pause(low, high, log, "opening the home feed")

        search_entry = _wait_for_any(
            driver, _search_entry_locators(), timeout, "Facebook search entry"
        )
        search_entry.click()
        _pause(low, high, log, "opening search")

        search_box = _wait_for_any(
            driver, _search_box_locators(), timeout, "Facebook search box"
        )
        _clear(search_box, log)
        humanize.human_type(search_box, username, logger=log)
        _pause(low, high, log, "typing the username")

        driver.press_keycode(KEYCODE_ENTER)
        _pause(low, high, log, "submitting the search")

        _tap_optional(
            driver,
            _people_tab_locators(),
            min(timeout, OPTIONAL_TAB_TIMEOUT),
            log,
        )
        _pause(low, high, log, "opening the People tab")

        try:
            result = _wait_for_result(driver, username, timeout)
        except FacebookAutomationError:
            # Search rows show the display name (e.g. "Wendy Kirana"), not the
            # username, so the account can be missing from the list even when
            # it exists. Open the profile URL directly instead.
            log.info("Facebook: no search row for %r; opening its profile", username)
            _open_url(driver, f"https://www.facebook.com/{username}", package, log)
            _wait_for_foreground(driver, package, timeout, log)
            _pause(low, high, log, "opening the profile")
        else:
            result.click()
            _pause(low, high, log, "opening the profile")

        button, already_following = _wait_for_follow_state(driver, username, timeout)
        button_text = _element_text(button)
        if already_following:
            log.info("Facebook: %r is already followed", username)
            return FollowResult(username, STATUS_ALREADY_FOLLOWING, button_text)

        button.click()
        _pause(low, high, log, "pressing Follow")
        log.info("Facebook: followed %r", username)
        return FollowResult(username, STATUS_FOLLOWED, button_text)
    except FacebookAutomationError:
        raise
    except Exception as exc:
        raise FacebookAutomationError(
            f"follow_user({username!r}) failed on {package}: {exc}"
        ) from exc


def read_account(
    driver: Any,
    *,
    delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
    timeout: float = 20.0,
    package: str = FACEBOOK_PACKAGE,
    logger: Optional[logging.Logger] = None,
) -> AccountResult:
    """Read which profile is signed in, without switching anything.

    Opens the same switcher sheet as :func:`switch_account`, reads the active
    profile and the other signed-in profiles, then closes the sheet.
    """

    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    low, high = _validate_delay_range(delay_range)
    log = logger or logging.getLogger(__name__)
    log.info("Facebook: checking the signed-in profile")
    try:
        driver.activate_app(package)
        _wait_for_foreground(driver, package, timeout, log)
        _pause(low, high, log, "opening Facebook")
        active = _open_account_list(driver, timeout, low, high, log, package=package)
        rows = _wait_for_account_rows(driver, timeout, log)
        names = tuple(row["name"] for row in rows)
        if not active and names:
            active = names[0]
        _close_account_sheet(driver, log)
        log.info("Facebook: active profile is %r (%d signed in)", active, len(names))
        return AccountResult(active, names)
    except FacebookAutomationError:
        raise
    except Exception as exc:
        raise FacebookAutomationError(
            f"read_account failed on {package}: {exc}"
        ) from exc


def switch_account(
    driver: Any,
    account: str = "next",
    *,
    delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
    timeout: float = 20.0,
    package: str = FACEBOOK_PACKAGE,
    logger: Optional[logging.Logger] = None,
) -> SwitchResult:
    """Switch the Facebook app to another logged-in profile.

    Walks the same path an operator uses: open the app, tap the header menu
    (hamburger) - or the profile avatar on layouts that show it instead -,
    tap the profile chevron, tap **Akun lainnya** / *Other accounts*, then tap
    the requested profile in the list.

    Args:
        driver: Connected Appium ``WebDriver``, e.g. ``bot.get_driver(udid)``.
        account: Profile name to activate (case-insensitive, exact then
            substring), or ``"next"`` to rotate to the least recently used
            profile. Facebook lists the active profile first and then the
            others by recent use, so the last row is the account that has been
            idle the longest - that is what makes ``"next"`` visit every
            signed-in profile instead of bouncing between the first two.
        delay_range: ``(min, max)`` seconds between steps.
        timeout: Seconds to wait for each UI element and for the login splash.
        package: Facebook package name (``com.facebook.lite`` for Lite).
        logger: Optional logger; defaults to a module-level logger.

    Returns:
        :class:`SwitchResult` with status ``"switched"`` (profile changed) or
        ``"already_active"`` (the requested profile was already signed in).

    Raises:
        ValueError: *account*, *delay_range* or *timeout* is invalid.
        FacebookAutomationError: A step failed, the account was not found, or
            the app switched to a different profile than requested.
    """
    target = _normalize_account(account)
    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    low, high = _validate_delay_range(delay_range)
    log = logger or logging.getLogger(__name__)

    log.info("Facebook: switching account to %r", target)
    try:
        driver.activate_app(package)
        _wait_for_foreground(driver, package, timeout, log)
        _pause(low, high, log, "opening Facebook")

        active = _open_account_list(
            driver, timeout, low, high, log, package=package
        )
        rows = _wait_for_account_rows(driver, timeout, log)
        if not active:
            active = rows[0]["name"]
        chosen = _pick_account_row(rows, target, active)

        if chosen["name"].lower() == active.lower() and target != "next":
            log.info("Facebook: %r is already the active profile", active)
            _close_account_sheet(driver, log)
            return SwitchResult(
                target, STATUS_ALREADY_ACTIVE, active, active
            )

        x = (chosen["bounds"][0] + chosen["bounds"][2]) // 2
        y = (chosen["bounds"][1] + chosen["bounds"][3]) // 2
        log.info("Facebook: tapping profile %r at (%d, %d)", chosen["name"], x, y)
        if not _tap_point(driver, x, y, log):
            raise FacebookAutomationError(
                f"could not tap the profile row for {chosen['name']!r}"
            )
        _pause(low, high, log, "switching profile")

        confirmed = _wait_for_login_banner(driver, timeout, log)
        if confirmed and confirmed.lower() != chosen["name"].lower():
            raise FacebookAutomationError(
                f"switched to {confirmed!r} but {chosen['name']!r} was requested"
            )

        _wait_for_foreground(driver, package, timeout, log)
        log.info(
            "Facebook: switched profile %r -> %r",
            active,
            confirmed or chosen["name"],
        )
        return SwitchResult(
            target,
            STATUS_SWITCHED,
            active,
            confirmed or chosen["name"],
        )
    except FacebookAutomationError:
        raise
    except Exception as exc:
        raise FacebookAutomationError(
            f"switch_account({target!r}) failed on {package}: {exc}"
        ) from exc


def create_post(
    driver: Any,
    post_text: str,
    *,
    delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
    timeout: float = 20.0,
    package: str = FACEBOOK_PACKAGE,
    logger: Optional[logging.Logger] = None,
    dry_run: bool = False,
) -> PostResult:
    """Open Facebook and publish *post_text* as a new status post.

    With ``dry_run=True`` the flow stops after the text is typed and checked:
    the field is cleared, the composer is discarded and nothing is published
    (status ``"dry_run"``).

    Steps: activate the app, tap the "What's on your mind?" composer (on builds
    without the feed pill: the header "+" button and then its "Postingan" item),
    type the text, then tap **Post**. A random pause (default **3-7 seconds**)
    separates every step.

    When the composer screen takes a while (or a previous failed run left the app
    on it), the composer is tapped again and the focused field is reused before
    the step fails. The screen is woken up first (sleeping phones on a farm have
    no visible UI) and the whole flow is retried once when it failed before the
    Post tap. A failed run also saves the Appium page source and a screenshot and
    attaches the current package/activity/lock state plus the visible labels, so
    a slot that behaves differently can be diagnosed; the dump directory can be
    redirected with ``GADS_UI_DUMP_DIR``.

    Args:
        driver: Connected Appium ``WebDriver``, e.g. ``bot.get_driver(udid)``.
        post_text: Text to publish. Must not be blank; at most 63,206 characters
            (Facebook's post limit). Newlines are preserved.
        delay_range: ``(min, max)`` seconds between steps.
        timeout: Seconds to wait for each UI element.
        package: Facebook package name (``com.facebook.lite`` for Lite).
        logger: Optional logger; defaults to a module-level logger.

    Returns:
        :class:`PostResult` with status ``"posted"``.

    Raises:
        ValueError: *post_text*, *delay_range* or *timeout* is invalid.
        FacebookAutomationError: One of the UI steps could not be completed.
    """
    text = _normalize_post_text(post_text)
    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    low, high = _validate_delay_range(delay_range)
    log = logger or logging.getLogger(__name__)

    log.info("Facebook: creating a post (%d characters)", len(text))
    last_error: Optional[BaseException] = None
    # One extra attempt is safe: a retry only happens when the flow never
    # reached the Post tap, so a published post can never be duplicated.
    for attempt in range(2):
        state: Dict[str, bool] = {"submitted": False}
        try:
            extra = {"dry_run": True} if dry_run else {}
            return _publish_post(
                driver, text, package, timeout, low, high, log, state, **extra
            )
        except FacebookAutomationError as exc:
            last_error = exc
            if state["submitted"] or attempt > 0:
                break
            log.warning(
                "Facebook: post attempt %d failed before submitting (%s); "
                "retrying once",
                attempt + 1,
                exc,
            )
            _pause(low, high, log, "retrying the post")
        except Exception as exc:  # noqa: BLE001 - wrapped for the operator
            last_error = exc
            # A stale handle means the screen changed under us; nothing was
            # published yet, so one more attempt is safe.
            if _is_stale_element(exc) and not state["submitted"] and attempt == 0:
                log.warning("Facebook: the post field went stale; retrying once")
                _pause(low, high, log, "retrying the post")
                continue
            break

    if isinstance(last_error, UnconfirmedActionError):
        # Already published (or probably so): keep the type so bulk jobs
        # never retry it.
        raise last_error
    artifacts = _capture_failure_artifacts(driver, "post", log)
    context = _session_context(driver)
    details = " ".join(part for part in (context, artifacts) if part)
    if isinstance(last_error, FacebookAutomationError):
        message = str(last_error)
    elif last_error is not None:
        message = f"create_post failed on {package}: {last_error}"
    else:  # pragma: no cover - defensive
        message = f"create_post failed on {package}"
    if details:
        message = f"{message} ({details})"
    raise FacebookAutomationError(message) from last_error


def _is_text_field(element: Any) -> bool:
    """True for a real text input (not the feed's placeholder button)."""

    try:
        class_name = (element.get_attribute("class") or "").lower()
    except Exception:
        return False
    return "edittext" in class_name or "autocompletetextview" in class_name


def _composer_field_locators() -> List[Locator]:
    """Only real text inputs; placeholder views are not accepted here."""

    return [
        (BY_CLASS_NAME, "android.widget.EditText"),
        (BY_CLASS_NAME, "android.widget.AutoCompleteTextView"),
        (BY_XPATH, "//*[contains(@class, 'EditText') or contains(@class, 'AutoCompleteTextView')]"),
    ]


def _is_feed_prompt(element: Any) -> bool:
    """The feed's "Apa yang Anda pikirkan?" control is a button, not the editor."""

    try:
        class_name = (element.get_attribute("class") or "").lower()
    except Exception:
        return False
    return class_name.endswith(".button") or class_name == "android.widget.button"


def _live_post_editor(
    driver: Any,
    editor: Any,
    timeout: float,
    logger: logging.Logger,
) -> Any:
    """Return a live editor for the post, searching again when the handle is bad.

    The handle found earlier can be the feed's prompt button (never typeable) or
    a handle that went stale when the full-screen composer replaced the feed.
    A text field is preferred; a placeholder view is accepted as before.
    """

    stale = False
    if editor is not None:
        try:
            editor.is_displayed()
        except Exception:
            stale = True
    if not stale and editor is not None and not _is_feed_prompt(editor):
        return editor

    logger.info("Facebook: looking up the post text field again")
    deadline = time.monotonic() + min(timeout, 8.0)
    locators = _composer_field_locators() + _composer_editor_locators()
    while True:
        for by, value in locators:
            try:
                elements = driver.find_elements(by, value)
            except Exception:
                continue
            for candidate in elements:
                try:
                    if not candidate.is_displayed() or _is_feed_prompt(candidate):
                        continue
                except Exception:
                    continue
                return candidate
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL_INTERVAL)


def _rebind_typed_field(driver: Any, text: str) -> Any:
    """Find the text field that already holds the start of *text*.

    Matching on the typed words (not on the placeholder) can never pick the
    feed's "Apa yang Anda pikirkan?" field, whose content is the placeholder.
    """

    target = _normalize_typed(text)
    for by, value in _composer_field_locators():
        try:
            candidates = driver.find_elements(by, value)
        except Exception:
            continue
        for candidate in candidates:
            try:
                if not candidate.is_displayed():
                    continue
                current = _normalize_typed(candidate.get_attribute("text") or "")
            except Exception:
                continue
            if current and target.startswith(current):
                return candidate
    return None


def _is_stale_element(exc: BaseException) -> bool:
    return type(exc).__name__ == "StaleElementReferenceException"


def _current_activity(driver: Any) -> str:
    try:
        return str(getattr(driver, "current_activity", "") or "")
    except Exception:
        return ""


def _leave_composer_preview(driver: Any, logger: logging.Logger) -> bool:
    """Step back from a post preview left open by an earlier, unfinished run.

    The preview ("Postingan baru" with the Posting button) has no composer
    pill and no editor, so without this the composer search ran through every
    fallback (~1 minute). Back returns to the composer, which is then reused and
    cleared before typing. Nothing is posted or discarded here.
    """

    activity = _current_activity(driver).lower()
    if "composer" not in activity or "preview" not in activity:
        return False
    logger.info("Facebook: a post preview is open; going back to the composer")
    press = getattr(driver, "press_keycode", None)
    if callable(press):
        try:
            press(KEYCODE_BACK)
        except Exception:
            logger.debug("Facebook: back key failed", exc_info=True)
            return False
        time.sleep(1.0)
    return True


def _publish_post(
    driver: Any,
    text: str,
    package: str,
    timeout: float,
    low: float,
    high: float,
    logger: logging.Logger,
    state: Dict[str, bool],
    *,
    dry_run: bool = False,
) -> PostResult:
    """Run one end-to-end publish attempt and return its result."""

    logger.info("Facebook: opening %s", package)
    _wake_device(driver, logger)
    driver.activate_app(package)
    _wait_for_foreground(driver, package, timeout, logger)
    _pause(low, high, logger, "opening Facebook")
    _leave_composer_preview(driver, logger)

    editor = _reuse_open_composer(driver, timeout, logger)
    if editor is None:
        composer = _open_post_composer_entry(
            driver, package, timeout, low, high, logger
        )
        editor = _open_post_composer(driver, composer, timeout, low, high, logger)
    # Newer Facebook builds open a separate "Buat postingan baru" screen where
    # the field is not focused yet: tap it first, otherwise send_keys goes to
    # the page instead of the text field.
    editor = _live_post_editor(driver, editor, timeout, logger)
    if editor is None:
        raise FacebookAutomationError(
            "the post text field did not appear (is the composer open?)"
            + _visible_label_suffix(driver)
        )
    try:
        editor.click()
    except Exception:  # noqa: BLE001 - field may already be focused
        logger.debug("Facebook: could not tap the editor; typing into the focus")
    _pause(low, high, logger, "focusing the post editor")
    _clear(editor, logger)
    try:
        # One call: the post text goes in at once. Word-by-word typing made
        # ~10 round trips and the placeholder-based handle went stale after the
        # first word, which cost ~25 s per post.
        editor.send_keys(text)
    except Exception as exc:  # noqa: BLE001 - only a stale handle is recovered
        if not _is_stale_element(exc):
            raise
        # The handle was found through the placeholder text, which can vanish
        # before the text lands; re-find the field by what it holds now.
        rebound = _rebind_typed_field(driver, text) or _find_displayed(
            driver, _composer_field_locators()
        )
        if rebound is None:
            raise
        logger.info("Facebook: the post field was re-rendered while typing; continuing")
        _clear(rebound, logger)
        rebound.send_keys(text)
        editor = rebound
    _pause(low, high, logger, "typing the post")

    if dry_run:
        _check_typed_post(driver, editor, text)
        logger.info("Facebook: dry run - the post text is ready; not publishing")
        _discard_post_draft(driver, editor, logger)
        return PostResult(text, STATUS_DRY_RUN, "")

    # Some Facebook builds open a dedicated text screen: the top-right
    # "Selesai"/"Done" button must be tapped to commit the text before the
    # audience/Next screen (and the Post button) becomes available. Hiding the
    # keyboard first could dismiss that screen, so check for it before.
    done_button = _find_button(driver, _done_button_locators())
    if done_button is not None:
        _tap_element(driver, done_button, logger)
        _pause(low, high, logger, "finishing the post text")
    else:
        _hide_keyboard(driver, logger)

    # Facebook 588+ uses a two step composer: "Postingan baru" -> Berikutnya
    # -> audience screen -> final Posting/Post. Older builds publish straight
    # from the composer, so check for the final button first.
    post_button = _find_button(driver, _post_button_locators())
    if post_button is None:
        next_button = _wait_for_button(
            driver,
            _next_button_locators(),
            min(timeout, 10.0),
            "the Next button",
            required=False,
        )
        if next_button is not None:
            _tap_element(driver, next_button, logger)
            _pause(low, high, logger, "pressing Next")
        post_button = _wait_for_post_button(driver, timeout)

    # From here on the tap may already have published the post, so the caller
    # must not retry: a second attempt could duplicate it.
    state["submitted"] = True
    if not _tap_element(driver, post_button, logger):
        raise FacebookAutomationError(
            "the Post button was found but could not be tapped"
        )
    _pause(low, high, logger, "pressing Post")
    _verify_text_visible(
        driver, text, logger, what="post", prefix_chars=POST_MATCH_PREFIX
    )

    logger.info("Facebook: post published")
    return PostResult(text, STATUS_POSTED, _element_text(post_button))


def _check_typed_post(driver: Any, editor: Any, text: str) -> None:
    """Raise unless the post field holds exactly *text* (used by dry runs)."""

    try:
        typed = editor.get_attribute("text") or ""
    except Exception:
        rebound = _rebind_typed_field(driver, text)
        typed = (rebound.get_attribute("text") or "") if rebound is not None else ""
    if _normalize_typed(typed) != _normalize_typed(text):
        raise FacebookAutomationError(
            f"the post field holds {typed[:80]!r} instead of the text; "
            "nothing was posted"
        )


#: Buttons of the "leave the post?" dialog that throw the draft away.
_DISCARD_DRAFT_LABELS = (
    "Buang postingan",
    "Buang",
    "Discard post",
    "Discard",
    "Jangan simpan",
    "Don't save",
)


def _discard_post_draft(driver: Any, editor: Any, logger: logging.Logger) -> None:
    """Empty the composer and close it without publishing or saving a draft."""

    _clear(editor, logger)
    _hide_keyboard(driver, logger)
    press = getattr(driver, "press_keycode", None)
    for _ in range(2):
        if callable(press):
            try:
                press(KEYCODE_BACK)
            except Exception:
                logger.debug("Facebook: back key failed", exc_info=True)
        time.sleep(0.6)
        discard = _find_displayed(
            driver, _exact_label_locators(_DISCARD_DRAFT_LABELS)
        )
        if discard is not None:
            logger.info("Facebook: discarding the test draft")
            _tap_element(driver, discard, logger)
            return
        if "composer" not in _current_activity(driver).lower():
            return


def _open_comment_button(
    driver: Any,
    search_timeout: float,
    timeout: float,
    low: float,
    high: float,
    log: logging.Logger,
) -> Any:
    """Tap the Comment action of a photo/feed post and open its editor."""

    button = _wait_for_any(
        driver,
        _comment_button_locators(),
        search_timeout,
        "the comment button",
        required=False,
    )
    if button is None:
        return None

    if not _tap_element(driver, button, log):
        button.click()
    _pause(low, high, log, "opening the comment box")
    editor = _wait_for_any(
        driver,
        _comment_editor_locators(),
        min(timeout, 6.0),
        "the comment editor",
        required=False,
    )
    if editor is None:
        # Facebook's accessibility click on the photo action bar can be a
        # no-op; a real coordinate tap opens the comment drawer.
        if _tap_center(driver, button, log):
            _pause(low, high, log, "opening the comment box again")
            editor = _wait_for_any(
                driver,
                _comment_editor_locators(),
                timeout,
                "the comment editor",
                required=False,
            )
    if editor is not None:
        editor = _focus_comment_editor(driver, editor, timeout, low, high, log)
    if editor is None:
        editor = _open_comment_prompt(driver, timeout, low, high, log)
    return editor


#: How long to wait for a sent comment/post to show up on screen.
VERIFY_WAIT_SECONDS = 8.0

#: Characters of a long post compared on screen; the feed shows only a prefix
#: and cuts the rest behind "Lihat selengkapnya".
POST_MATCH_PREFIX = 60


def _screen_shows_text(driver: Any, text: str, prefix_chars: Optional[int] = None) -> Optional[bool]:
    """True when a node shows *text* (or its first *prefix_chars*); None if unreadable.

    With no *prefix_chars* the whole normalized text must match exactly.
    """

    try:
        source = driver.page_source
    except Exception:
        return None
    if not source:
        return None
    try:
        root = ElementTree.fromstring(
            source.encode("utf-8") if isinstance(source, str) else source
        )
    except ElementTree.ParseError:
        return None
    target = _normalize_typed(text)
    if prefix_chars is not None:
        target = target[:prefix_chars]
    for node in root.iter():
        for attribute in ("text", "content-desc"):
            value = _normalize_typed(node.get(attribute, ""))
            if not value:
                continue
            if prefix_chars is None:
                if value == target:
                    return True
            elif target and target in value:
                return True
    return False


def _verify_text_visible(
    driver: Any,
    text: str,
    log: logging.Logger,
    *,
    what: str,
    prefix_chars: Optional[int] = None,
    timeout: Optional[float] = None,
) -> None:
    """Wait until the sent *text* is visible; raise UnconfirmedActionError if not.

    When the screen cannot be read at all, the check is skipped with a warning
    (the pre-send text check and the composer check still ran).
    """

    wait = VERIFY_WAIT_SECONDS if timeout is None else timeout
    deadline = time.monotonic() + wait
    while True:
        state = _screen_shows_text(driver, text, prefix_chars)
        if state:
            log.info("Facebook: the %s is visible on screen", what)
            return
        if state is None:
            log.warning("Facebook: could not read the screen to verify the %s", what)
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(1.0)
    raise UnconfirmedActionError(
        f"the {what} was sent but did not appear on screen with the same text; "
        "check Facebook before retrying" + _visible_label_suffix(driver)
    )


def _verify_comment_posted(driver: Any, text: str, log: logging.Logger, timeout: Optional[float] = None) -> None:
    """Wait until the sent comment is visible in the comment list."""

    _verify_text_visible(driver, text, log, what="comment", timeout=timeout)


def _submit_post_comment(
    driver: Any,
    url: str,
    text: str,
    package: str,
    timeout: float,
    low: float,
    high: float,
    log: logging.Logger,
    *,
    action: str,
    dry_run: bool = False,
) -> str:
    """Open *url*, type *text* into the comment box, and submit it.

    With *dry_run* the flow stops after the pre-send check, clears the field
    and returns ``""`` without sending anything.

    Shared by :func:`comment_on_post` and :func:`reply_to_post`: on Facebook a
    reply to a post is a comment, and photo/video/group posts use the same
    comment button/editor/send building blocks.
    """

    # Phones on the farm sleep between jobs; a black/locked screen makes the
    # deep link fail with "Could not open <url> inside <package>".
    _wake_device(driver, log)
    log.info("Facebook: opening the post URL")
    _open_url(driver, url, package, log)
    _wait_for_foreground(driver, package, timeout, log)
    _pause(low, high, log, "opening the post")
    _dismiss_reel_suggestion(driver, log)
    _pause(low, high, log, "closing the next-reel pill")
    _dismiss_comment_sort_menu(driver, log)

    editor = _find_displayed(driver, _comment_editor_locators())
    if editor is not None:
        # The feed/photo/video bar can itself be an EditText: clicking it opens
        # the full-screen composer, so the handle found here becomes stale.
        # Re-resolve the editor after the tap before typing.
        editor = _focus_comment_editor(
            driver, editor, timeout, low, high, log
        )
    if editor is None:
        # Photo/feed/reel posts have a Comment action. Check it before the
        # placeholder/bottom bar: on a photo the bottom-bar tap hides the
        # action bar, and on a reel the next-reel pill can swallow the tap.
        editor = _open_comment_button(
            driver, 1.0, timeout, low, high, log
        )
    if editor is None:
        editor = _open_comment_prompt(driver, timeout, low, high, log)
    if editor is None:
        _dismiss_reel_suggestion(driver, log)
    if editor is None:
        # Fullscreen videos/reels have no Comment button and no bottom
        # navigation; tap the comment bar early instead of waiting 20s.
        editor = _tap_bottom_comment_bar(
            driver, timeout, low, high, log
        )
    if editor is None:
        # The Comment action may render late; wait for it after the bottom bar.
        editor = _open_comment_button(
            driver, timeout, timeout, low, high, log
        )
    if editor is None:
        # A few builds keep the placeholder itself focused and editable
        # (custom Compose/React views); typing into it is the last chance.
        editor = _find_displayed(driver, _comment_prompt_locators())
    if editor is None:
        raise FacebookAutomationError(
            "the comment button/editor did not appear (is the post visible?)"
            + _visible_label_suffix(driver)
        )

    # Never send into a reply-to-someone-else composer ("Membalas <name>").
    reply_banner = _find_displayed(
        driver, _contains_label_locators(_REPLY_TARGET_BANNERS)
    )
    if reply_banner is not None:
        raise FacebookAutomationError(
            "the composer opened in reply mode (replying to another comment); "
            "nothing was sent" + _visible_label_suffix(driver)
        )

    editor.click()
    _clear(editor, log)
    humanize.human_type(editor, text, logger=log)
    _pause(low, high, log, f"typing the {action}")

    # Check the field holds exactly what we meant to send, before sending.
    try:
        typed = editor.get_attribute("text") or ""
    except Exception:
        typed = ""
    if _normalize_typed(typed) != _normalize_typed(text):
        raise FacebookAutomationError(
            f"the {action} field holds {typed[:80]!r} instead of the text; "
            "nothing was sent"
        )

    if dry_run:
        log.info("Facebook: dry run - the %s text is ready; not sending", action)
        _clear(editor, log)
        _hide_keyboard(driver, log)
        return ""

    button_text = _submit_comment(driver, editor, log, text)
    if not button_text:
        raise FacebookAutomationError(
            "the comment text was typed but not sent "
            "(Enter/IME did not clear the composer)"
            + _visible_label_suffix(driver)
        )
    _pause(low, high, log, f"sending the {action}")
    _verify_comment_posted(driver, text, log)
    return button_text


def _normalize_typed(value: str) -> str:
    """Collapse whitespace so typed text and field text compare equal."""

    return " ".join((value or "").split())


def _focus_comment_editor(
    driver: Any,
    editor: Any,
    timeout: float,
    low: float,
    high: float,
    log: logging.Logger,
) -> Any:
    """Click a composer bar and return the editor of the screen it opens."""

    if not _tap_element(driver, editor, log):
        log.info("Facebook: the comment bar could not be tapped directly")
        return None
    _pause(low, high, log, "opening the comment editor")
    refreshed = _wait_for_any(
        driver,
        _comment_editor_locators(),
        min(timeout, 6.0),
        "the comment editor",
        required=False,
    )
    if refreshed is None and _tap_center(driver, editor, log):
        _pause(low, high, log, "opening the comment editor again")
        refreshed = _wait_for_any(
            driver,
            _comment_editor_locators(),
            min(timeout, 6.0),
            "the comment editor",
            required=False,
        )
    if refreshed is not None:
        log.info("Facebook: comment editor ready")
        return refreshed

    switch_to = getattr(driver, "switch_to", None)
    if switch_to is not None:
        try:
            active = switch_to.active_element
        except Exception:
            active = None
        if active is not None:
            try:
                class_name = (active.get_attribute("class") or "").lower()
            except Exception:
                class_name = ""
            if "edittext" in class_name or "autocompletetextview" in class_name:
                return active
    return editor


def _tap_bottom_comment_bar(
    driver: Any,
    timeout: float,
    low: float,
    high: float,
    log: logging.Logger,
) -> Any:
    """Tap the composer bar at the bottom of a fullscreen media page."""

    if _find_displayed(driver, _home_tab_locators()) is not None:
        # A bottom navigation bar is visible; this tap would switch tabs.
        return None
    if _comment_sort_menu_open(driver):
        # A blind tap here would pick a sort option; close the menu first.
        _dismiss_comment_sort_menu(driver, log)
        return None
    if not _tap_ratio(driver, 0.5, 0.93, log):
        return None
    log.info("Facebook: tapped the bottom comment bar")
    _pause(low, high, log, "opening the comment bar")
    editor = _wait_for_any(
        driver,
        _comment_editor_locators(),
        min(timeout, 10.0),
        "the comment editor",
        required=False,
    )
    if editor is not None:
        return editor
    return _open_comment_prompt(driver, timeout, low, high, log)


#: Options of the comment sort menu ("Paling relevan" / "Terbaru" / ...).
_COMMENT_SORT_OPTIONS = ("Terbaru", "Semua komentar", "Paling relevan")


def _comment_sort_menu_open(driver: Any) -> bool:
    """True when the comment sort dropdown is covering the comments sheet."""

    found = [
        label
        for label in _COMMENT_SORT_OPTIONS
        if _find_displayed(driver, _exact_label_locators((label,))) is not None
    ]
    return len(found) >= 2


def _dismiss_comment_sort_menu(driver: Any, log: logging.Logger) -> bool:
    """Close the comment sort dropdown if it is open. True when it was open.

    The menu is modal: while it is shown the comment composer underneath is not
    reachable, and any later tap lands on a sort option instead of the post.
    Back closes it without leaving the reel; "Tutup" is the fallback.
    """

    if not _comment_sort_menu_open(driver):
        return False
    log.info("Facebook: closing the comment sort menu")
    press = getattr(driver, "press_keycode", None)
    if callable(press):
        try:
            press(KEYCODE_BACK)
        except Exception:
            log.debug("Facebook: back key failed", exc_info=True)
    if _comment_sort_menu_open(driver):
        close = _find_displayed(
            driver, _exact_label_locators(("Tutup", "Close"))
        )
        if close is not None:
            _tap_element(driver, close, log)
    if _comment_sort_menu_open(driver):
        log.warning("Facebook: the comment sort menu is still open")
    return True


def _dismiss_reel_suggestion(driver: Any, log: logging.Logger) -> bool:
    """Close the "SELANJUTNYA" next-reel pill that covers the comment bar.

    Tapping the pill opens the suggested reel instead of the comment box, which
    looked like the bot "clicking the next content" before commenting.
    """

    element = _find_displayed(driver, _reel_suggestion_close_locators())
    if element is None:
        return False
    log.info("Facebook: closing the suggested next reel")
    if not _tap_element(driver, element, log):
        element.click()
    try:
        still_visible = element.is_displayed()
    except Exception:
        still_visible = False
    if still_visible:
        _tap_center(driver, element, log)
    return True


def _open_comment_prompt(
    driver: Any,
    timeout: float,
    low: float,
    high: float,
    log: logging.Logger,
) -> Any:
    """Tap a "Write a comment" placeholder and return the editor it opens."""

    try:
        prompt = _wait_for_any(
            driver,
            _comment_prompt_locators(),
            min(timeout, 4.0),
            "the comment placeholder",
        )
    except FacebookAutomationError:
        return None
    log.info("Facebook: tapping the comment placeholder")
    _tap_element(driver, prompt, log)
    _pause(low, high, log, "opening the comment editor")
    editor = _wait_for_any(
        driver,
        _comment_editor_locators(),
        min(timeout, 10.0),
        "the comment editor",
        required=False,
    )
    if editor is None and _tap_center(driver, prompt, log):
        _pause(low, high, log, "opening the comment editor again")
        editor = _wait_for_any(
            driver,
            _comment_editor_locators(),
            min(timeout, 10.0),
            "the comment editor",
            required=False,
        )
    if editor is not None:
        return editor
    # The field may be focused without being reported as displayed yet.
    switch_to = getattr(driver, "switch_to", None)
    if switch_to is not None:
        try:
            active = switch_to.active_element
        except Exception:
            active = None
        if active is not None:
            try:
                class_name = (active.get_attribute("class") or "").lower()
            except Exception:
                class_name = ""
            if "edittext" in class_name:
                return active
    return None


def comment_on_post(
    driver: Any,
    target_url: str,
    comment_text: str,
    *,
    delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
    timeout: float = 20.0,
    package: str = FACEBOOK_PACKAGE,
    logger: Optional[logging.Logger] = None,
    dry_run: bool = False,
) -> CommentResult:
    """Open a Facebook post URL and submit *comment_text* as a comment.

    With ``dry_run=True`` the comment is typed and checked, then cleared;
    nothing is sent (status ``"dry_run"``).

    The URL is opened with the UiAutomator2 ``mobile: deepLink`` command (with a
    ``mobile: startActivity`` fallback) so it lands inside the Facebook app
    instead of a browser. Then the comment box is opened, the text typed and
    the comment sent (Send/Kirim button, IME "send" action, or Enter key).

    Works for regular posts, photos, videos, reels and group posts: when no
    comment editor is visible the flow taps the "Comment"/"Komentari" action or
    the "Write a comment" placeholder first.

    A random pause (default **3-7 seconds**) separates every step.

    Args:
        driver: Connected Appium ``WebDriver``, e.g. ``bot.get_driver(udid)``.
        target_url: Post URL, ``http(s)://...`` or an ``fb://`` deep link.
        comment_text: Comment body. Must not be blank; at most 8,000 characters
            (Facebook's comment limit). Newlines are preserved.
        delay_range: ``(min, max)`` seconds between steps.
        timeout: Seconds to wait for each UI element.
        package: Facebook package name (``com.facebook.lite`` for Lite).
        logger: Optional logger; defaults to a module-level logger.

    Returns:
        :class:`CommentResult` with status ``"commented"``.

    Raises:
        ValueError: *target_url*, *comment_text*, *delay_range* or *timeout* is
            invalid.
        FacebookAutomationError: The URL could not be opened in Facebook, or
            one of the UI steps could not be completed.
    """
    url = _normalize_target_url(target_url)
    text = _normalize_comment_text(comment_text)
    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    low, high = _validate_delay_range(delay_range)
    log = logger or logging.getLogger(__name__)

    log.info("Facebook: commenting on %s", url)
    try:
        button_text = _submit_post_comment(
            driver,
            url,
            text,
            package,
            timeout,
            low,
            high,
            log,
            action="comment",
            dry_run=dry_run,
        )
        if dry_run:
            return CommentResult(url, text, STATUS_DRY_RUN, "")
        log.info("Facebook: comment sent")
        return CommentResult(url, text, STATUS_COMMENTED, button_text)
    except FacebookAutomationError as exc:
        if isinstance(exc, UnconfirmedActionError):
            raise
        artifacts = _capture_failure_artifacts(driver, "comment", log)
        if artifacts:
            raise FacebookAutomationError(f"{exc} ({artifacts})") from exc
        raise
    except Exception as exc:
        raise FacebookAutomationError(
            f"comment_on_post({url!r}) failed on {package}: {exc}"
        ) from exc


def reply_to_post(
    driver: Any,
    target_url: str,
    reply_text: str,
    *,
    delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
    timeout: float = 20.0,
    package: str = FACEBOOK_PACKAGE,
    logger: Optional[logging.Logger] = None,
) -> EngagementResult:
    """Reply to a Facebook post (photo, video, reel, group post or status).

    On Facebook a reply to a post is a comment. This flow accepts the same
    content URLs as :func:`comment_on_post`, opens the post, opens the comment
    box (button or "Write a comment" placeholder), types *reply_text* and
    submits it. It is used by the dashboard's **Reply to post** action.

    A random pause (default **3-7 seconds**) separates every step.

    Args:
        driver: Connected Appium ``WebDriver``, e.g. ``bot.get_driver(udid)``.
        target_url: Post URL, ``http(s)://...`` or an ``fb://`` deep link.
            Photo (``/photo/?fbid=...``), group photo (``set=gm...``), video
            (``/<page>/videos/...``), reel and regular post URLs are accepted.
        reply_text: Reply body. Must not be blank; at most 8,000 characters.
        delay_range: ``(min, max)`` seconds between steps.
        timeout: Seconds to wait for each UI element.
        package: Facebook package name (``com.facebook.lite`` for Lite).
        logger: Optional logger; defaults to a module-level logger.

    Returns:
        :class:`EngagementResult` with status ``"replied"``.

    Raises:
        ValueError: *target_url*, *reply_text*, *delay_range* or *timeout* is
            invalid.
        FacebookAutomationError: The post/comment box could not be opened, or
            the reply could not be submitted.
    """
    url = _normalize_target_url(target_url)
    text = _normalize_comment_text(reply_text)
    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    low, high = _validate_delay_range(delay_range)
    log = logger or logging.getLogger(__name__)

    log.info("Facebook: replying to %s", url)
    try:
        button_text = _submit_post_comment(
            driver,
            url,
            text,
            package,
            timeout,
            low,
            high,
            log,
            action="reply",
        )
        log.info("Facebook: reply sent")
        return EngagementResult(url, "reply", STATUS_REPLIED, button_text)
    except FacebookAutomationError as exc:
        if isinstance(exc, UnconfirmedActionError):
            raise
        artifacts = _capture_failure_artifacts(driver, "reply", log)
        if artifacts:
            raise FacebookAutomationError(f"{exc} ({artifacts})") from exc
        raise
    except Exception as exc:
        raise FacebookAutomationError(
            f"reply_to_post({url!r}) failed on {package}: {exc}"
        ) from exc


def _swipe_up_once(driver: Any, logger: logging.Logger) -> bool:
    """Swipe up once to reveal entries below the fold in a menu."""

    try:
        size = driver.get_window_size()
        width = int(size.get("width", 0))
        height = int(size.get("height", 0))
    except Exception:
        return False
    if width <= 0 or height <= 0:
        return False
    swipe = getattr(driver, "swipe", None)
    if callable(swipe):
        try:
            swipe(
                width // 2,
                int(height * 0.75),
                width // 2,
                int(height * 0.40),
                300,
            )
            return True
        except Exception:
            logger.debug("swipe failed; trying swipeGesture", exc_info=True)
    execute = getattr(driver, "execute_script", None)
    if callable(execute):
        try:
            execute(
                "mobile: swipeGesture",
                {
                    "left": width // 4,
                    "top": int(height * 0.35),
                    "width": width // 2,
                    "height": int(height * 0.45),
                    "direction": "up",
                    "percent": 0.8,
                },
            )
            return True
        except Exception:
            logger.debug("swipeGesture failed", exc_info=True)
    return False


def report_post(
    driver: Any,
    target_url: str,
    reason: str = "i_dont_like",
    *,
    delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
    timeout: float = 20.0,
    package: str = FACEBOOK_PACKAGE,
    logger: Optional[logging.Logger] = None,
) -> EngagementResult:
    """Open a Facebook post and report it to Facebook for *reason*.

    The flow opens the post, taps its overflow menu, chooses **Report post** /
    **Laporkan postingan**, picks the reason (English and Indonesian labels are
    accepted), then presses the confirmation button until Facebook shows its
    "thanks for reporting" screen. A post that is already reported is returned
    as ``already_reported`` instead of failing.

    Reporting is a destructive, account-level action. Facebook's report dialogs
    differ between app versions and locales; verify the reason labels on the
    devices before running this at scale.

    A random pause (default **3-7 seconds**) separates every step.

    Args:
        driver: Connected Appium ``WebDriver``, e.g. ``bot.get_driver(udid)``.
        target_url: Post URL, ``http(s)://...`` or an ``fb://`` deep link.
        reason: Report reason key (``spam``, ``harassment``,
            ``false_information``, ``scam``, ``hate_speech``, ``violence``,
            ``nudity``, ``i_dont_like``, ...) or an exact on-screen label.
        delay_range: ``(min, max)`` seconds between steps.
        timeout: Seconds to wait for each UI element.
        package: Facebook package name (``com.facebook.lite`` for Lite).
        logger: Optional logger; defaults to a module-level logger.

    Returns:
        :class:`EngagementResult` with status ``"reported"`` or
        ``"already_reported"`` and the confirmation label as ``button_text``.

    Raises:
        ValueError: *target_url*, *reason*, *delay_range* or *timeout* is
            invalid.
        FacebookAutomationError: The post menu/report form/reason could not be
            opened, or Facebook never showed a confirmation.
    """
    url = _normalize_target_url(target_url)
    reason_key, reason_labels = _normalize_report_reason(reason)
    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    low, high = _validate_delay_range(delay_range)
    log = logger or logging.getLogger(__name__)

    log.info("Facebook: reporting %s (reason=%s)", url, reason_key)
    try:
        log.info("Facebook: opening the post URL")
        _open_url(driver, url, package, log)
        _wait_for_foreground(driver, package, timeout, log)
        _pause(low, high, log, "opening the post")

        already = _find_displayed(driver, _report_already_locators())
        if already is not None:
            log.info("Facebook: the post is already reported")
            return EngagementResult(
                url, "report", STATUS_ALREADY_REPORTED, _element_text(already)
            )

        menu = _wait_for_any(
            driver, _post_menu_locators(), timeout, "the post menu button"
        )
        if not _tap_element(driver, menu, log):
            raise FacebookAutomationError(
                "the post menu button was found but could not be tapped"
            )
        _pause(low, high, log, "opening the post menu")

        entry = _find_displayed(driver, _report_menu_locators())
        if entry is None:
            # The Reel sheet puts "Cari dukungan atau laporkan reel" below the
            # fold; scroll the menu instead of timing out on an invisible item.
            for _attempt in range(4):
                if not _swipe_up_once(driver, log):
                    break
                time.sleep(0.4)
                entry = _find_displayed(driver, _report_menu_locators())
                if entry is not None:
                    break
        if entry is None:
            entry = _wait_for_any(
                driver,
                _report_menu_locators(),
                timeout,
                "the Report post menu item",
            )
        if not _tap_element(driver, entry, log):
            raise FacebookAutomationError(
                "the Report post menu item could not be tapped"
            )
        _pause(low, high, log, "opening the report form")

        # Some versions already confirm (or remember a previous report) as soon
        # as the entry is tapped, before asking for a reason.
        confirmation = _find_displayed(driver, _report_confirmation_locators())
        if confirmation is not None:
            return EngagementResult(
                url, "report", STATUS_REPORTED, _element_text(confirmation)
            )
        already = _find_displayed(driver, _report_already_locators())
        if already is not None:
            return EngagementResult(
                url, "report", STATUS_ALREADY_REPORTED, _element_text(already)
            )

        scope = _tap_optional(
            driver,
            _report_scope_locators(),
            min(timeout, 5.0),
            log,
        )
        if scope is not None:
            _pause(low, high, log, "choosing where to report")

        try:
            reason_element = _wait_for_any(
                driver,
                _report_reason_locators(reason_labels),
                timeout,
                f"the report reason {reason_key!r}",
            )
        except FacebookAutomationError as exc:
            raise FacebookAutomationError(
                f"{exc}{_visible_label_suffix(driver)}"
            ) from exc
        if not _tap_element(driver, reason_element, log):
            raise FacebookAutomationError(
                f"the report reason {reason_key!r} could not be tapped"
            )
        _pause(low, high, log, "choosing the report reason")

        status = ""
        confirmation = None
        for _step in range(5):
            confirmation = _find_displayed(
                driver, _report_confirmation_locators()
            )
            if confirmation is not None:
                status = STATUS_REPORTED
                break
            already = _find_displayed(driver, _report_already_locators())
            if already is not None:
                confirmation = already
                status = STATUS_ALREADY_REPORTED
                break
            button = _find_button(driver, _report_progress_locators())
            if button is None:
                break
            if not _tap_element(driver, button, log):
                break
            _pause(low, high, log, "confirming the report")

        if not status:
            confirmation = _wait_for_any(
                driver,
                _report_confirmation_locators(),
                min(timeout, 6.0),
                "the report confirmation",
                required=False,
            )
            if confirmation is not None:
                status = STATUS_REPORTED

        if not status:
            already = _find_displayed(driver, _report_already_locators())
            if already is not None:
                confirmation = already
                status = STATUS_ALREADY_REPORTED

        if not status:
            raise FacebookAutomationError(
                "the report flow did not reach a confirmation screen"
                + _visible_label_suffix(driver)
            )

        # The Reel flow ends on a "Terima kasih sudah memberi tahu kami"
        # screen with a Done/Selesai button; close it so the next action starts
        # from the reel, not a stale report sheet.
        _tap_optional(
            driver,
            _report_done_locators(),
            min(timeout, 3.0),
            log,
        )
        log.info("Facebook: report submitted (%s)", status)
        return EngagementResult(url, "report", status, _element_text(confirmation))
    except FacebookAutomationError:
        raise
    except Exception as exc:
        raise FacebookAutomationError(
            f"report_post({url!r}) failed on {package}: {exc}"
        ) from exc


# ----------------------------------------------------------------------
# Argument and selector helpers
# ----------------------------------------------------------------------
def _normalize_username(target_username: str) -> str:
    if not isinstance(target_username, str):
        raise ValueError("target_username must be a string")
    username = target_username.strip()
    if username.startswith("@"):
        username = username[1:].strip()
    if not username:
        raise ValueError("target_username must be a non-empty username")
    if len(username) > 100:
        raise ValueError("target_username must be at most 100 characters")
    if any(ord(character) < 32 for character in username):
        raise ValueError("target_username contains control characters")
    return username


def _normalize_post_text(post_text: str) -> str:
    if not isinstance(post_text, str):
        raise ValueError("post_text must be a string")
    if not post_text.strip():
        raise ValueError("post_text must not be empty")
    if len(post_text) > 63206:
        raise ValueError("post_text must be at most 63206 characters")
    if any(ord(character) < 32 and character not in "\n\r\t" for character in post_text):
        raise ValueError("post_text contains unsupported control characters")
    return post_text


def _normalize_target_url(target_url: str) -> str:
    if not isinstance(target_url, str):
        raise ValueError("target_url must be a string")
    url = target_url.strip()
    if not url:
        raise ValueError("target_url must not be empty")
    if len(url) > 2048:
        raise ValueError("target_url must be at most 2048 characters")

    parts = urlsplit(url)
    if parts.scheme not in {"http", "https", "fb"}:
        raise ValueError("target_url must start with http://, https:// or fb://")
    if parts.scheme in {"http", "https"} and not parts.netloc:
        raise ValueError(
            "target_url must include a host, e.g. https://www.facebook.com/..."
        )
    if parts.scheme == "fb" and not (parts.netloc or parts.path):
        raise ValueError("target_url must be a valid fb:// deep link")

    # Shared Facebook links often carry ``?locale=xx_YY``. Passing that to the
    # app can switch the UI to another language (or open a webview), while the
    # comment/reply locators only know English and Indonesian labels.
    if parts.scheme in {"http", "https"}:
        host = parts.netloc.lower().split(":", 1)[0]
        if host == "facebook.com" or host.endswith(".facebook.com"):
            pairs = parse_qsl(parts.query, keep_blank_values=True)
            filtered = [
                (key, value)
                for key, value in pairs
                if key.lower() != "locale"
            ]
            path = parts.path
            # Facebook app links expect /photo/ (with the slash); shared links
            # copied from the web are sometimes /photo?... and fail to open.
            if path == "/photo":
                path = "/photo/"
            if len(filtered) != len(pairs) or path != parts.path:
                url = urlunsplit(
                    (
                        parts.scheme,
                        parts.netloc,
                        path,
                        urlencode(filtered, doseq=True),
                        parts.fragment,
                    )
                )
    return url


def _normalize_comment_text(comment_text: str) -> str:
    if not isinstance(comment_text, str):
        raise ValueError("comment_text must be a string")
    if not comment_text.strip():
        raise ValueError("comment_text must not be empty")
    if len(comment_text) > 8000:
        raise ValueError("comment_text must be at most 8000 characters")
    if any(
        ord(character) < 32 and character not in "\n\r\t"
        for character in comment_text
    ):
        raise ValueError("comment_text contains unsupported control characters")
    return comment_text


#: Canonical report reasons and the labels Facebook may show for them. The
#: Indonesian variants cover the app in Bahasa Indonesia; unknown reasons can
#: still be passed as an exact on-screen label.
_REPORT_REASON_ALIASES: Dict[str, Tuple[str, ...]] = {
    # The Reel report sheet has no plain "Spam" option; "I don't want to see
    # this" is its closest safe choice and is labelled as a report.
    "spam": (
        "Spam",
        "Saya tidak ingin melihat ini",
        "I don't want to see this",
    ),
    "harassment": (
        "Harassment",
        "Pelecehan",
        "Perundungan",
        "Bullying",
        "Perundungan (bullying), pelecehan, atau kekerasan",
        "Bullying, harassment or violence",
    ),
    "false_information": (
        "False information",
        "Informasi palsu",
        "Berita palsu",
        "Penipuan, penggelapan, atau informasi palsu",
        "Penipuan, pengelupan, atau informasi palsu",
        "Scam, fraud or false information",
    ),
    "scam": (
        "Scam",
        "Penipuan",
        "Fraud",
        "Penipuan, penggelapan, atau informasi palsu",
        "Penipuan, pengelupan, atau informasi palsu",
    ),
    "hate_speech": (
        "Hate speech",
        "Ujaran kebencian",
        # The Reel report sheet has no separate "Hate speech" entry; this is
        # the corresponding option.
        "Konten kekerasan, kebencian, atau mengganggu",
        "Violent, hateful or disturbing content",
    ),
    "violence": (
        "Violence",
        "Kekerasan",
        "Konten kekerasan, kebencian, atau mengganggu",
        "Violent, hateful or disturbing content",
    ),
    "nudity": (
        "Nudity",
        "Ketelanjangan",
        "Konten seksual",
        "Konten dewasa",
        "Adult content",
    ),
    "i_dont_like": (
        "I don't like this",
        "I don't want to see this",
        "Saya tidak menyukai ini",
        "Tidak menyukai",
        "Saya tidak ingin melihat ini",
    ),
    "self_harm": (
        "Bunuh diri atau melukai diri sendiri",
        "Suicide or self-injury",
    ),
    "under_18": (
        "Masalah yang melibatkan seseorang berusia di bawah 18 tahun",
        "Someone under 18",
    ),
    "illegal_goods": (
        "Menjual atau mempromosikan barang terlarang",
        "Selling or promoting restricted items",
    ),
    "intellectual_property": (
        "Kekayaan intelektual",
        "Intellectual property",
    ),
}


def _normalize_report_reason(reason: str) -> Tuple[str, Tuple[str, ...]]:
    """Return ``(canonical_key_or_label, on-screen labels)`` for a report."""

    if not isinstance(reason, str):
        raise ValueError("reason must be a string")
    value = reason.strip()
    if not value:
        raise ValueError("reason must not be empty")
    if any(ord(character) < 32 for character in value):
        raise ValueError("reason contains unsupported control characters")
    key = value.lower().replace("-", " ").replace(" ", "_")
    if key in _REPORT_REASON_ALIASES:
        return key, _REPORT_REASON_ALIASES[key]
    if len(value) > 80:
        raise ValueError("reason must be at most 80 characters")
    # Allow an exact label for reasons missing from the alias table.
    return value, (value,)


def _validate_delay_range(delay_range: Sequence[float]) -> Tuple[float, float]:
    try:
        low, high = delay_range
        low = float(low)
        high = float(high)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "delay_range must be a (min, max) pair of seconds"
        ) from exc
    if low < 0 or high < low:
        raise ValueError("delay_range must satisfy 0 <= min <= max")
    return low, high


def _escape_uiautomator(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _xpath_literal(value: str) -> str:
    """Return an XPath 1.0 string literal that can hold both quote types."""
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"

    parts = value.split('"')
    pieces: List[str] = []
    for index, part in enumerate(parts):
        if part:
            pieces.append(f'"{part}"')
        if index != len(parts) - 1:
            pieces.append("'\"'")
    if len(pieces) < 2:
        pieces.append('""')
    return "concat(" + ", ".join(pieces) + ")"


def _pause(
    low: float,
    high: float,
    logger: logging.Logger,
    after_step: str,
) -> None:
    seconds = random.uniform(low, high)
    logger.debug("Random delay %.2fs after %s", seconds, after_step)
    time.sleep(seconds)


def _clear(element: Any, logger: logging.Logger) -> None:
    try:
        element.clear()
    except Exception:  # some Facebook fields expose an empty EditText
        logger.debug("Could not clear the search box; typing on top", exc_info=True)


def _hide_keyboard(driver: Any, logger: logging.Logger) -> None:
    hide = getattr(driver, "hide_keyboard", None)
    if not callable(hide):
        return
    try:
        hide()
    except Exception:
        logger.debug("Keyboard was not visible", exc_info=True)


def _wake_device(driver: Any, logger: logging.Logger) -> None:
    """Turn the screen on and warn when the device is still locked.

    Phones on a farm commonly fall asleep while waiting in the queue; a sleeping
    device still reports Facebook as foreground but has no visible UI, which
    used to surface as ``waiting for the post composer`` only on some slots.
    """

    unlock = getattr(driver, "unlock", None)
    if callable(unlock):
        try:
            unlock()
        except Exception:
            logger.debug("Appium unlock() failed", exc_info=True)

    press = getattr(driver, "press_keycode", None)
    if callable(press):
        try:
            press(KEYCODE_WAKEUP)
        except Exception:
            logger.debug("Could not wake the screen", exc_info=True)

    is_locked = getattr(driver, "is_locked", None)
    if not callable(is_locked):
        return
    try:
        locked = bool(is_locked())
    except Exception:
        logger.debug("Could not read the lock state", exc_info=True)
        return
    if not locked:
        return

    logger.warning("Facebook: the device is locked; trying a swipe to unlock")
    swipe = getattr(driver, "swipe", None)
    get_size = getattr(driver, "get_window_size", None)
    if callable(swipe) and callable(get_size):
        try:
            size = get_size()
            width = int(size.get("width", 0))
            height = int(size.get("height", 0))
            if width > 0 and height > 0:
                swipe(
                    width // 2,
                    int(height * 0.8),
                    width // 2,
                    int(height * 0.2),
                    200,
                )
        except Exception:
            logger.debug("Could not swipe the keyguard away", exc_info=True)

    try:
        if is_locked():
            logger.warning(
                "Facebook: the device is still locked; unlock it manually"
            )
    except Exception:
        logger.debug("Could not re-read the lock state", exc_info=True)


def _element_text(element: Any) -> str:
    try:
        text = element.get_attribute("text") or element.get_attribute("content-desc")
    except Exception:
        return ""
    return (text or "").strip()


def _wait_for_foreground(
    driver: Any, package: str, timeout: float, logger: logging.Logger
) -> None:
    query_state = getattr(driver, "query_app_state", None)
    if not callable(query_state):
        return

    deadline = time.monotonic() + timeout
    while True:
        try:
            state = query_state(package)
        except Exception:
            logger.debug("query_app_state failed; assuming the app is in front")
            return
        if state == 4:  # RUNNING_IN_FOREGROUND
            return
        if time.monotonic() >= deadline:
            raise FacebookAutomationError(
                f"{package} did not reach the foreground within {timeout:.0f}s"
            )
        time.sleep(POLL_INTERVAL)


#: FLAG_ACTIVITY_NEW_TASK | FLAG_ACTIVITY_CLEAR_TASK for link intents: a
#: feed already on screen would otherwise ignore the link.
LINK_INTENT_FLAGS = "0x10008000"

#: How long to wait for an "Open with" sheet after opening a link.
CHOOSER_WAIT_SECONDS = 1.0
#: How long the sheet may take to close after the choice was made.
CHOOSER_CLOSE_SECONDS = 3.0


def _dismiss_app_chooser(
    driver: Any,
    logger: logging.Logger,
    timeout: Optional[float] = None,
) -> bool:
    """Pick the Facebook entry of an "Buka dengan" (Open with) chooser.

    Android shows this sheet when a link resolves to more than one activity of
    the same app (on this phone the Facebook app exposes two link handlers, both
    listed as "Facebook"). Both entries open com.facebook.katana, so the first
    one is chosen. Returns True when a chooser was open.
    """

    if timeout is None:
        timeout = CHOOSER_WAIT_SECONDS
    deadline = time.monotonic() + timeout
    title = None
    while True:
        title = _find_displayed(driver, _exact_label_locators(("Buka dengan", "Open with")))
        if title is not None or time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    if title is None:
        return False

    entry = _find_displayed(driver, _exact_label_locators(("Facebook",)))
    if entry is None:
        logger.warning("Facebook: app chooser open but no Facebook entry; going back")
        press = getattr(driver, "press_keycode", None)
        if callable(press):
            press(KEYCODE_BACK)
        raise FacebookAutomationError(
            "an app chooser opened instead of Facebook; nothing was sent"
            + _visible_label_suffix(driver)
        )
    logger.info("Facebook: app chooser open; choosing Facebook")
    once = _find_displayed(driver, _exact_label_locators(("Sekali ini saja", "Just once")))
    if once is not None and not _is_enabled(once):
        # Nothing is highlighted yet (seen on a second S10): pick the Facebook
        # entry first; "Sekali ini saja" only becomes enabled after that.
        _tap_element(driver, entry, logger)
        time.sleep(0.6)
        if _find_displayed(driver, _chooser_title_locators()) is None:
            return True  # this chooser variant opens the app on the first tap
        once = _find_displayed(driver, _exact_label_locators(("Sekali ini saja", "Just once")))
    if once is not None and _is_enabled(once):
        _tap_element(driver, once, logger)
    else:
        _tap_element(driver, entry, logger)

    # The sheet animates away; give it a moment before calling it stuck.
    deadline = time.monotonic() + CHOOSER_CLOSE_SECONDS
    while _find_displayed(driver, _chooser_title_locators()) is not None:
        if time.monotonic() >= deadline:
            raise FacebookAutomationError(
                "the app chooser stayed open; nothing was sent" + _visible_label_suffix(driver)
            )
        time.sleep(0.25)
    return True


def _chooser_title_locators() -> List[Locator]:
    return _exact_label_locators(("Buka dengan", "Open with"))


def _is_enabled(element: Any) -> bool:
    """False only when the element reports ``enabled=false``."""

    try:
        value = element.get_attribute("enabled")
    except Exception:
        return True
    return str(value).lower() != "false"


def _open_in_facebook_handler(
    driver: Any,
    execute: Callable[..., Any],
    url: str,
    package: str,
    logger: logging.Logger,
) -> str:
    """Open *url* directly in Facebook's link handler; "" when that failed.

    Two problems seen on a second S10 are avoided here:

    * the generic VIEW intent shows an "Open with" chooser with two identical
      Facebook entries, and the picked one can land on the feed;
    * while Facebook already shows its feed, a new link intent is ignored and
      the feed stays on screen (even after going HOME first).

    Starting the handler explicitly with NEW_TASK|CLEAR_TASK replaces the
    Facebook screen stack, so the link is always handled; in testing it opened
    the reel every time, from the feed too. The app is not killed.
    """

    try:
        execute(
            "mobile: startActivity",
            {
                # "component" becomes "-n" after the options. "intent" would be
                # placed first, and `am` stops reading options at the first
                # bare argument, silently dropping -a/-d/-f (the feed opened).
                "component": f"{package}/{FACEBOOK_LINK_ACTIVITY}",
                "action": "android.intent.action.VIEW",
                "uri": url,
                "flags": LINK_INTENT_FLAGS,
                "wait": True,
            },
        )
    except Exception as exc:
        if is_session_lost(exc):
            raise SessionLostError(
                "the Appium session for this phone has ended "
                "(another client may have taken the phone); reconnect it"
            ) from exc
        logger.debug("Facebook link handler failed for %s", url, exc_info=True)
        return ""
    return "mobile: startActivity (IntentUriHandler)"


def _open_url(
    driver: Any,
    url: str,
    package: str,
    logger: logging.Logger,
) -> None:
    opened_with = ""
    execute = getattr(driver, "execute_script", None)
    if callable(execute) and package == FACEBOOK_PACKAGE:
        opened_with = _open_in_facebook_handler(driver, execute, url, package, logger)
    if callable(execute) and not opened_with:
        attempts = (
            (
                "mobile: deepLink",
                {"url": url, "package": package, "waitForLaunch": True},
            ),
            (
                "mobile: startActivity",
                {
                    "action": "android.intent.action.VIEW",
                    "uri": url,
                    "package": package,
                    "wait": True,
                },
            ),
        )
        for script, args in attempts:
            try:
                execute(script, args)
            except Exception as exc:
                if is_session_lost(exc):
                    # Not a URL problem: every later command would fail too.
                    raise SessionLostError(
                        "the Appium session for this phone has ended "
                        "(another client may have taken the phone); reconnect it"
                    ) from exc
                logger.debug("%s failed for %s", script, url, exc_info=True)
                continue
            opened_with = script
            logger.debug("Opened %s with %s", url, script)
            break

    if not opened_with:
        get = getattr(driver, "get", None)
        if callable(get):
            try:
                get(url)
                opened_with = "driver.get"
            except Exception:
                logger.debug("driver.get failed for %s", url, exc_info=True)

    if opened_with:
        _dismiss_app_chooser(driver, logger)

    if not opened_with:
        raise FacebookAutomationError(
            f"Could not open {url!r} inside {package}. "
            "Use a post URL with app links enabled or pass an fb:// deep link."
        )


# ----------------------------------------------------------------------
# Element lookup helpers
# ----------------------------------------------------------------------
def _find_displayed(driver: Any, locators: Sequence[Locator]) -> Any:
    for by, value in locators:
        try:
            elements = driver.find_elements(by, value)
        except Exception:
            continue
        for element in elements:
            try:
                if element.is_displayed():
                    return element
            except Exception:
                continue
    return None


def _wait_for_any(
    driver: Any,
    locators: Sequence[Locator],
    timeout: float,
    description: str,
    *,
    required: bool = True,
) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        element = _find_displayed(driver, locators)
        if element is not None:
            return element
        if time.monotonic() >= deadline:
            if not required:
                return None
            raise FacebookAutomationError(
                f"Timed out after {timeout:.0f}s waiting for {description}"
            )
        time.sleep(POLL_INTERVAL)


def _find_enabled(driver: Any, locators: Sequence[Locator]) -> Any:
    """Like :func:`_find_displayed`, but skip disabled controls."""

    for by, value in locators:
        try:
            elements = driver.find_elements(by, value)
        except Exception:
            continue
        for element in elements:
            try:
                if element.is_displayed() and element.is_enabled():
                    return element
            except Exception:
                continue
    return None


def _wait_for_enabled(
    driver: Any,
    locators: Sequence[Locator],
    timeout: float,
    description: str,
) -> Any:
    """Wait for an enabled control, e.g. the Send button after typing."""

    deadline = time.monotonic() + timeout
    while True:
        element = _find_enabled(driver, locators)
        if element is not None:
            return element
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL_INTERVAL)


def _safe_attr(element: Any, name: str) -> str:
    """Return an element attribute as text, tolerating driver errors."""

    try:
        value = element.get_attribute(name)
    except Exception:
        return ""
    return value if isinstance(value, str) else ""


def _element_signature(element: Any) -> Optional[Tuple[str, str]]:
    """Identify an element by ``resource-id``/``bounds`` so it can be skipped.

    Returns ``None`` when the driver exposes neither, in which case the element
    cannot be told apart from others and must not be used as an exclusion key.
    """

    resource_id = _safe_attr(element, "resource-id")
    bounds = _safe_attr(element, "bounds")
    if not resource_id and not bounds:
        return None
    return (resource_id, bounds)


def _element_key(element: Any) -> Optional[Tuple[str, ...]]:
    """Return a stable key for *element* so it can be skipped reliably.

    The Appium element id is preferred: two different nodes can share the same
    ``resource-id`` and ``bounds`` (for example the feed composer pill and the
    text field of the composer screen it opens), which made the old
    ``resource-id``/``bounds`` comparison exclude the real post editor.
    """

    element_id = getattr(element, "id", None)
    if isinstance(element_id, str) and element_id:
        return ("id", element_id)
    signature = _element_signature(element)
    if signature is None:
        return None
    return ("signature",) + signature


#: Placeholders used by the composer text field across Facebook builds/locales.
_EDITOR_PLACEHOLDERS = (
    "Apa yang Anda pikirkan",
    "Apa yang ada di pikiran",
    "What's on your mind",
    "Tulis sesuatu",
    "Tuliskan sesuatu",
    "Bagikan sesuatu",
    "Ceritakan sesuatu",
    "Tulis postingan",
    "Write something",
    "Share something",
)

#: ``resource-id`` fragments that identify a composer text field.
_EDITOR_RESOURCE_HINTS = (
    "composer",
    "post_text",
    "status_edit",
    "text_input",
)


def _is_editor_candidate(element: Any) -> bool:
    """True when *element* looks like a field the post text can be typed into."""

    try:
        if not element.is_displayed():
            return False
        class_name = (element.get_attribute("class") or "").lower()
        text = element.get_attribute("text") or ""
        description = element.get_attribute("content-desc") or ""
        resource_id = (element.get_attribute("resource-id") or "").lower()
        clickable = element.get_attribute("clickable")
        focusable = element.get_attribute("focusable")
    except Exception:
        return False

    if "edittext" in class_name or "autocompletetextview" in class_name:
        return True

    tappable = any(
        isinstance(flag, str) and flag.lower() == "true"
        for flag in (clickable, focusable)
    )
    if any(hint in resource_id for hint in _EDITOR_RESOURCE_HINTS):
        # Only an editable-looking class, never a clickable container whose
        # resource-id happens to contain "composer".
        return "edit" in class_name or "input" in class_name

    haystack = f"{text}\n{description}".lower()
    if not any(
        placeholder.lower() in haystack for placeholder in _EDITOR_PLACEHOLDERS
    ):
        return False
    # Views used as editors are tappable; plain labels (screen titles) are not.
    return tappable


def _looks_like_composer_field(element: Any) -> bool:
    """True when *element* carries a composer placeholder or resource-id."""

    try:
        class_name = (element.get_attribute("class") or "").lower()
        text = element.get_attribute("text") or ""
        description = element.get_attribute("content-desc") or ""
        resource_id = (element.get_attribute("resource-id") or "").lower()
    except Exception:
        return False
    if "edittext" not in class_name:
        return False
    haystack = f"{text}\n{description}".lower()
    if any(
        placeholder.lower() in haystack for placeholder in _EDITOR_PLACEHOLDERS
    ):
        return True
    return any(hint in resource_id for hint in _EDITOR_RESOURCE_HINTS)


def _wait_for_editor(
    driver: Any,
    locators: Sequence[Locator],
    timeout: float,
    description: str,
    *,
    exclude: Any = None,
    required: bool = True,
) -> Any:
    """Wait for a text field that is *not* the composer prompt that was tapped.

    On several Facebook builds the feed composer ("Apa yang Anda pikirkan?") is
    itself an ``EditText``. Without this check the bot could type into the feed
    instead of the "Buat postingan baru" screen and then time out waiting for
    the Post button.
    """

    excluded_key = _element_key(exclude) if exclude is not None else None
    deadline = time.monotonic() + timeout
    while True:
        for by, value in locators:
            try:
                elements = driver.find_elements(by, value)
            except Exception:
                continue
            for element in elements:
                if not _is_editor_candidate(element):
                    continue
                if excluded_key is not None and _element_key(element) == excluded_key:
                    continue
                return element
        if time.monotonic() >= deadline:
            if not required:
                return None
            raise FacebookAutomationError(
                f"Timed out after {timeout:.0f}s waiting for {description}"
            )
        time.sleep(POLL_INTERVAL)


def _open_post_composer(
    driver: Any,
    composer: Any,
    timeout: float,
    low: float,
    high: float,
    logger: logging.Logger,
) -> Any:
    """Tap the composer entry and return the field the post text goes into.

    Facebook 588+ opens a separate "Buat postingan baru" screen. A previous
    failed run can leave the app on that screen (or reopen it directly), in which
    case the element found as "composer" *is* the post editor. That case is
    recovered through the focused element, otherwise the editor would be tapped
    and then excluded from the search, ending in ``Timed out ... waiting for the
    post editor``. When the composer entry itself is missing (feed scrolled away,
    popup on screen, app on another tab) the flow returns to the feed with an
    ``fb://feed`` deep link, dismisses common popups and scrolls to the top.

    On some builds the composer entry is the header "+" button, which opens a
    create sheet ("Postingan", "Cerita", "Reel", "Siaran langsung") instead of
    the editor: its "Postingan"/"Post" item is tapped to reach the composer.
    """

    _tap_element(driver, composer, logger)
    _pause(low, high, logger, "opening the composer")

    editor = _open_post_composer_from_sheet(
        driver, composer, timeout, low, high, logger
    )
    if editor is not None:
        return editor

    editor = _wait_for_editor(
        driver,
        _composer_editor_locators(),
        min(timeout, EDITOR_FIRST_WAIT),
        "the post editor",
        exclude=composer,
        required=False,
    )
    if editor is not None:
        return editor

    # The create sheet can take longer than the first editor wait on slow
    # phones, so look for it once more before re-tapping the composer.
    editor = _open_post_composer_from_sheet(
        driver, composer, timeout, low, high, logger
    )
    if editor is not None:
        return editor

    # The tapped element may already be the editor (composer screen was still
    # open from a failed run, or the build focuses the field in place).
    editor = _active_editor(driver, composer)
    if editor is not None:
        logger.info("Facebook: using the focused field as the post editor")
        return editor

    logger.info("Facebook: post editor not visible yet; tapping the composer again")
    _tap_element(driver, composer, logger)
    _pause(low, high, logger, "reopening the composer")

    editor = _wait_for_editor(
        driver,
        _composer_editor_locators(),
        timeout,
        "the post editor",
        exclude=composer,
        required=False,
    )
    if editor is not None:
        return editor

    editor = _active_editor(driver, composer)
    if editor is None and _is_editor_candidate(composer):
        logger.warning(
            "Facebook: falling back to the tapped composer field as the post editor"
        )
        editor = composer
    if editor is None:
        raise FacebookAutomationError(
            f"Timed out after {timeout:.0f}s waiting for the post editor"
        )
    return editor


def _reuse_open_composer(
    driver: Any, timeout: float, logger: logging.Logger
) -> Any:
    """Return the editor when Facebook is already showing the composer screen."""

    if not _composer_screen_open(driver):
        return None
    editor = _wait_for_editor(
        driver,
        _composer_editor_locators(),
        0.0,
        "the post editor",
        required=False,
    )
    if editor is not None:
        logger.info(
            "Facebook: reusing the composer screen left open by an earlier run"
        )
    return editor


def _open_post_composer_entry(
    driver: Any,
    package: str,
    timeout: float,
    low: float,
    high: float,
    logger: logging.Logger,
) -> Any:
    """Return the element that opens the post composer.

    Facebook remembers the feed scroll position, can be left on the
    composer/audience screen by a previous run, or show a popup. When the entry
    is not visible the flow scrolls the feed to the very top first (tapping the
    Home tab - bottom bar, top tab bar or left rail - scrolls the feed up), then
    asks UiAutomator to scroll the composer into view, then returns to the feed
    with a deep link, dismisses common popups and scrolls again before giving
    up.

    Some builds have no feed composer pill: the header "+" button opens a create
    sheet and its "Postingan"/"Post" item leads to the composer. A sheet left
    open by an earlier run is reused directly.
    """

    entry = _find_create_menu_post(driver)
    if entry is not None:
        logger.info("Facebook: create sheet already open; using its Postingan item")
        return entry

    composer = _wait_for_composer_entry(
        driver, min(COMPOSER_FIRST_WAIT, timeout)
    )
    if composer is not None:
        return composer

    entry = _open_create_menu(driver, timeout, logger)
    if entry is not None:
        return entry

    logger.info("Facebook: composer not visible; scrolling the feed to the top")
    _scroll_to_top(driver, logger, until=_composer_visible)
    composer = _wait_for_composer_entry(
        driver, min(COMPOSER_FIRST_WAIT, timeout)
    )
    if composer is not None:
        return composer

    entry = _open_create_menu(driver, timeout, logger)
    if entry is not None:
        return entry

    # Let UiAutomator fling the feed to its beginning and search it on-device;
    # this also works when the feed was scrolled far down.
    logger.info("Facebook: composer still missing; scrolling it into view")
    composer = _scroll_composer_into_view(driver, logger)
    if composer is not None:
        return composer

    logger.info("Facebook: composer still missing; returning to the feed")
    _return_to_feed(driver, package, low, high, logger)
    _dismiss_popups(driver, logger)
    _scroll_to_top(driver, logger, until=_composer_visible)
    composer = _wait_for_composer_entry(driver, min(timeout, 10.0))
    if composer is not None:
        return composer

    entry = _open_create_menu(driver, timeout, logger)
    if entry is not None:
        return entry

    raise FacebookAutomationError(
        f"Timed out after {timeout:.0f}s waiting for the post composer"
    )


def _wait_for_composer_entry(driver: Any, max_wait: float) -> Any:
    """Poll the composer entry locators for at most *max_wait* seconds."""

    deadline = time.monotonic() + max(0.0, max_wait)
    while True:
        entry = _find_displayed(driver, _composer_prompt_locators())
        if entry is not None:
            return entry
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL_INTERVAL)


def _return_to_feed(
    driver: Any,
    package: str,
    low: float,
    high: float,
    logger: logging.Logger,
) -> None:
    """Bring Facebook back to the home feed.

    First Facebook's launcher is started with CLEAR_TASK: after a link was
    opened that way the task holds only that screen (e.g. a reel player), and
    ``fb://feed`` does not leave it. The ``fb://`` deep links stay as fallback.
    """

    execute = getattr(driver, "execute_script", None)
    if callable(execute) and package == FACEBOOK_PACKAGE:
        try:
            execute(
                "mobile: startActivity",
                {
                    "action": "android.intent.action.MAIN",
                    "categories": "android.intent.category.LAUNCHER",
                    "component": f"{package}/{FACEBOOK_LAUNCH_ACTIVITY}",
                    "flags": LINK_INTENT_FLAGS,
                    "wait": True,
                },
            )
        except Exception as exc:
            if is_session_lost(exc):
                raise SessionLostError(
                    "the Appium session for this phone has ended "
                    "(another client may have taken the phone); reconnect it"
                ) from exc
            logger.debug("Facebook launcher restart failed", exc_info=True)
        else:
            try:
                _wait_for_foreground(driver, package, 5.0, logger)
            except FacebookAutomationError:
                logger.debug("Facebook did not report the foreground state", exc_info=True)
            _pause(low, high, logger, "returning to the feed")
            return

    for url in ("fb://feed", "fb://home"):
        try:
            _open_url(driver, url, package, logger)
        except FacebookAutomationError:
            logger.debug("Could not open %s", url, exc_info=True)
            continue
        try:
            _wait_for_foreground(driver, package, 5.0, logger)
        except FacebookAutomationError:
            logger.debug("Facebook did not report the foreground state", exc_info=True)
        _pause(low, high, logger, "returning to the feed")
        return
    logger.warning("Facebook: could not return to the feed with a deep link")


#: Buttons of common Facebook popups that cover the composer.
_DISMISS_LABELS = (
    "Nanti",
    "Bukan sekarang",
    "Nanti saja",
    "Not now",
    "No thanks",
    "Tidak, terima kasih",
    "Skip",
    "Lewati",
)


def _dismiss_popups(driver: Any, logger: logging.Logger) -> None:
    """Tap away common "not now"-style popups that hide the feed composer."""

    for label in _DISMISS_LABELS:
        element = _find_displayed(
            driver,
            [
                (BY_XPATH, f'//*[@text="{label}"]'),
                (BY_ACCESSIBILITY_ID, label),
            ],
        )
        if element is not None and _tap_element(driver, element, logger):
            logger.info("Facebook: dismissed a popup (%s)", label)


#: Bottom navigation labels of the Home tab; tapping it scrolls the feed up.
_HOME_TAB_LABELS = ("Home", "Beranda")


def _home_tab_locators() -> List[Locator]:
    locators: List[Locator] = []
    for label in _HOME_TAB_LABELS:
        escaped = _escape_uiautomator(label)
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{escaped}")',
            )
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().textContains("{escaped}")',
            )
        )
    return locators


def _is_navigation_tab(element: Any, width: int, height: int) -> bool:
    """True when *element* sits where Facebook puts its navigation tabs.

    Accepted: the bottom bar (classic phones), the left rail (tablets) and the
    top tab bar right under the header (newer phone layouts). Top-bar matches
    must be icon-sized so a feed card that mentions "Home"/"Beranda" is never
    tapped.
    """

    location = element.location
    element_size = element.size
    element_width = element_size["width"]
    element_height = element_size["height"]
    center_x = location["x"] + element_width / 2
    center_y = location["y"] + element_height / 2
    if center_y >= height * 0.7 or center_x <= width * 0.2:
        return True
    return (
        center_y <= height * 0.3
        and element_height <= height * 0.12
        and element_width <= width * 0.3
    )


def _tap_home_tab(driver: Any, logger: logging.Logger) -> bool:
    """Tap the Home tab, which scrolls the feed back to the top."""

    element = _find_displayed(driver, _home_tab_locators())
    if element is None:
        return False

    get_size = getattr(driver, "get_window_size", None)
    if callable(get_size):
        try:
            size = get_size()
            width = int(size.get("width", 0))
            height = int(size.get("height", 0))
        except Exception:
            width = height = 0
        if width > 0 and height > 0:
            try:
                if not _is_navigation_tab(element, width, height):
                    return False
            except Exception:
                pass
    return _tap_element(driver, element, logger)


def _composer_visible(driver: Any) -> bool:
    return _find_displayed(driver, _composer_prompt_locators()) is not None


def _scroll_to_top(
    driver: Any,
    logger: logging.Logger,
    swipes: int = 8,
    until: Optional[Callable[[Any], bool]] = None,
) -> None:
    """Jump back to the top of the feed so the composer is on screen.

    Facebook hides the header (and the top tab bar on newer layouts) while the
    feed scrolls down, so one swipe reveals it before the Home tab is tapped.
    The remaining swipes stop as soon as *until* reports the target visible.
    """

    swipe_down = _feed_swiper(driver, logger)
    if swipe_down is not None and not swipe_down():
        swipe_down = None
    if _tap_home_tab(driver, logger):
        time.sleep(POLL_INTERVAL)
    if swipe_down is None:
        return
    for _ in range(max(0, swipes - 1)):
        if until is not None and until(driver):
            return
        if not swipe_down():
            return


def _feed_swiper(
    driver: Any, logger: logging.Logger
) -> Optional[Callable[[], bool]]:
    """Return a callable doing one top-to-bottom swipe, or ``None``."""

    get_size = getattr(driver, "get_window_size", None)
    swipe = getattr(driver, "swipe", None)
    if not callable(get_size) or not callable(swipe):
        return None
    try:
        size = get_size()
        width = int(size.get("width", 0))
        height = int(size.get("height", 0))
    except Exception:
        logger.debug("Could not read the window size", exc_info=True)
        return None
    if width <= 0 or height <= 0:
        return None
    center = width // 2
    start_y = max(1, int(height * 0.2))
    end_y = max(start_y + 1, int(height * 0.85))

    def swipe_down() -> bool:
        try:
            swipe(center, start_y, center, end_y, 300)
        except Exception:
            logger.debug("Could not scroll the feed", exc_info=True)
            return False
        return True

    return swipe_down


def _composer_scroll_locators() -> List[Locator]:
    """``UiScrollable.scrollIntoView`` selectors for the feed composer.

    ``scrollIntoView`` first flings the scrollable to its beginning and then
    scrolls forward until the child matches, all on the device - far cheaper
    than one Appium round-trip per swipe.
    """

    # Escape regex metacharacters only: re.escape() would also escape spaces,
    # and backslashes are fragile inside Appium's UiSelector string parser.
    alternatives = "|".join(
        re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", prompt)
        for prompt in _COMPOSER_PROMPTS
    )
    pattern = "(?s).*(" + alternatives + ").*"
    escaped = _escape_uiautomator(pattern)
    scrollable = (
        "new UiScrollable(new UiSelector().scrollable(true))"
        ".setAsVerticalList().setMaxSearchSwipes(25)"
    )
    return [
        (
            BY_ANDROID_UIAUTOMATOR,
            f'{scrollable}.scrollIntoView(new UiSelector().{attribute}("{escaped}"))',
        )
        for attribute in ("textMatches", "descriptionMatches")
    ]


def _scroll_composer_into_view(driver: Any, logger: logging.Logger) -> Any:
    """Return the composer entry after an on-device scroll, else ``None``."""

    for by, value in _composer_scroll_locators():
        try:
            driver.find_elements(by, value)
        except Exception:  # no scrollable on screen, old UiAutomator, ...
            logger.debug("UiScrollable search failed", exc_info=True)
            continue
        # Re-resolve with the regular locators: they check visibility and
        # return the clickable composer rather than a nested label.
        entry = _find_displayed(driver, _composer_prompt_locators())
        if entry is not None:
            return entry
    return None


def _active_editor(driver: Any, expected: Any = None) -> Any:
    """Return the focused text field when it belongs to the composer.

    The focused element is only trusted when it is the composer element that was
    just tapped or when it carries a composer placeholder/resource-id; otherwise
    a previously focused field (a comment box, the search bar) could receive the
    post text.
    """

    switch_to = getattr(driver, "switch_to", None)
    if switch_to is None:
        return None
    try:
        element = switch_to.active_element
    except Exception:
        return None
    if element is None or not _is_editor_candidate(element):
        return None
    if expected is not None and _element_key(element) == _element_key(expected):
        return element
    if _looks_like_composer_field(element):
        return element
    return None


def _tap_point(
    driver: Any, x: int, y: int, logger: logging.Logger
) -> bool:
    """Tap an absolute window point; last resort for unlabelled bars."""

    execute = getattr(driver, "execute_script", None)
    if callable(execute):
        try:
            execute("mobile: clickGesture", {"x": x, "y": y})
            return True
        except Exception:
            logger.debug("mobile: clickGesture failed", exc_info=True)
    tap = getattr(driver, "tap", None)
    if callable(tap):
        try:
            tap([(x, y)])
            return True
        except Exception:
            logger.debug("driver.tap failed", exc_info=True)
    return False


def _tap_ratio(
    driver: Any, x_ratio: float, y_ratio: float, logger: logging.Logger
) -> bool:
    """Tap a window-relative point; used when a bar is not in the hierarchy."""

    get_size = getattr(driver, "get_window_size", None)
    if not callable(get_size):
        return False
    try:
        size = get_size()
        width = int(size.get("width", 0))
        height = int(size.get("height", 0))
    except Exception:
        return False
    if width <= 0 or height <= 0:
        return False
    x = int(width * max(0.0, min(1.0, x_ratio)))
    y = int(height * max(0.0, min(1.0, y_ratio)))
    return _tap_point(driver, x, y, logger)


def _tap_center(driver: Any, element: Any, logger: logging.Logger) -> bool:
    """Tap an element's centre with a real touch gesture (not click())."""

    try:
        location = element.location
        size = element.size
        x = int(location["x"] + size["width"] / 2)
        y = int(location["y"] + size["height"] / 2)
    except Exception:
        return False
    if x <= 0 or y <= 0:
        return False
    return _tap_point(driver, x, y, logger)


def _tap_element(driver: Any, element: Any, logger: logging.Logger) -> bool:
    """Tap *element*, falling back to a centre-of-bounds gesture."""

    try:
        element.click()
        return True
    except Exception:
        logger.debug("element.click() failed; trying a coordinate tap", exc_info=True)

    try:
        location = element.location
        size = element.size
        x = int(location["x"] + size["width"] / 2)
        y = int(location["y"] + size["height"] / 2)
    except Exception:
        return False

    execute = getattr(driver, "execute_script", None)
    if callable(execute):
        try:
            execute("mobile: clickGesture", {"x": x, "y": y})
            return True
        except Exception:
            logger.debug("mobile: clickGesture failed", exc_info=True)

    tap = getattr(driver, "tap", None)
    if callable(tap):
        try:
            tap([(x, y)])
            return True
        except Exception:
            logger.debug("driver.tap failed", exc_info=True)
    return False


def _visible_label_suffix(driver: Any, limit: int = 8) -> str:
    """Short " (visible: ...)" suffix for timeout errors."""

    labels = _visible_texts(driver, limit)
    return f" (visible: {' | '.join(labels)})" if labels else ""


def _visible_texts(driver: Any, limit: int = 8) -> List[str]:
    """Return the first labelled nodes of the current page source.

    The short list is appended to the raised error so an operator can tell a
    login/checkpoint screen or dialog apart from a plain feed without opening
    the XML dump.
    """

    try:
        source = driver.page_source
    except Exception:
        return []
    if not isinstance(source, str) or not source:
        return []
    try:
        root = ElementTree.fromstring(source)
    except ElementTree.ParseError:
        return []

    seen = set()
    texts: List[str] = []
    for node in root.iter("node"):
        for attr in ("text", "content-desc"):
            value = " ".join((node.get(attr) or "").split())
            if not value or value in seen:
                continue
            seen.add(value)
            texts.append(value if len(value) <= 32 else value[:31] + "…")
            break
        if len(texts) >= limit:
            break
    return texts


def _session_context(driver: Any) -> str:
    """Summarise the device state for a failed action (package/activity/lock)."""

    parts: List[str] = []
    for attr in ("current_package", "current_activity"):
        try:
            value = getattr(driver, attr, None)
        except Exception:
            value = None
        if isinstance(value, str) and value:
            parts.append(f"{attr}={value}")

    is_locked = getattr(driver, "is_locked", None)
    if callable(is_locked):
        try:
            parts.append(f"locked={bool(is_locked())}")
        except Exception:
            pass

    texts = _visible_texts(driver)
    if texts:
        parts.append("visible=" + " | ".join(texts))
    return "; ".join(parts)


def artifact_dir() -> Path:
    """Directory of failure dumps (``GADS_UI_DUMP_DIR`` or a temp folder)."""

    configured = os.environ.get("GADS_UI_DUMP_DIR")
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / "gads-social-media-bot"


def _capture_failure_artifacts(
    driver: Any, action: str, logger: logging.Logger
) -> str:
    """Save the page source and screenshot of a failed step.

    Returns a short ``UI dump: <paths>`` note to append to the raised error so the
    operator can send the files without re-running the flow. The target directory
    can be overridden with ``GADS_UI_DUMP_DIR``; it defaults to
    ``<tempdir>/gads-social-media-bot``.
    """

    try:
        directory = artifact_dir()
        directory.mkdir(parents=True, exist_ok=True)
    except Exception:
        logger.debug("Could not prepare the artifact directory", exc_info=True)
        return ""

    stamp = time.strftime("%Y%m%d-%H%M%S")
    saved: List[str] = []

    source = None
    try:
        source = driver.page_source
    except Exception:
        # A dead Appium session must not hide the original failure.
        logger.debug("Could not read the page source", exc_info=True)
    if isinstance(source, str) and source:
        path = directory / f"facebook-{action}-{stamp}.xml"
        try:
            path.write_text(source, encoding="utf-8")
            saved.append(str(path))
        except Exception:
            logger.debug("Could not save the page source", exc_info=True)

    screenshot = getattr(driver, "get_screenshot_as_png", None)
    if callable(screenshot):
        path = directory / f"facebook-{action}-{stamp}.png"
        try:
            path.write_bytes(screenshot())
            saved.append(str(path))
        except Exception:
            logger.debug("Could not save the screenshot", exc_info=True)

    if not saved:
        return ""
    return "UI dump: " + ", ".join(saved)


def _wait_for_result(driver: Any, username: str, timeout: float) -> Any:
    deadline = time.monotonic() + timeout
    locators = _result_locators(username)
    while True:
        for by, value in locators:
            try:
                elements = driver.find_elements(by, value)
            except Exception:
                continue
            for element in elements:
                if _is_profile_result(element):
                    return element
        if time.monotonic() >= deadline:
            raise FacebookAutomationError(
                f"Timed out after {timeout:.0f}s waiting for a search result "
                f"matching {username!r}"
            )
        time.sleep(POLL_INTERVAL)


def _is_profile_result(element: Any) -> bool:
    try:
        if not element.is_displayed():
            return False
        class_name = (element.get_attribute("class") or "").lower()
        resource_id = (element.get_attribute("resource-id") or "").lower()
    except Exception:
        return False

    if "edittext" in class_name:
        return False
    # Exclude the search field itself, which also contains the typed username.
    search_field_hints = (
        "search_edit",
        "search_bar",
        "search_box",
        "search_field",
        "search_input",
    )
    return not any(hint in resource_id for hint in search_field_hints)


def _wait_for_follow_state(
    driver: Any, username: str, timeout: float
) -> Tuple[Any, bool]:
    deadline = time.monotonic() + timeout
    while True:
        following = _find_displayed(driver, _following_locators())
        if following is not None:
            return following, True

        follow = _find_displayed(driver, _follow_locators())
        if follow is not None:
            return follow, False

        if time.monotonic() >= deadline:
            raise FacebookAutomationError(
                f"Timed out after {timeout:.0f}s waiting for the Follow button "
                f"on {username!r}"
            )
        time.sleep(POLL_INTERVAL)


def _matches_button(element: Any, *, strict: bool = True) -> bool:
    """True when *element* is a visible, enabled, non-EditText button."""

    try:
        if not element.is_displayed():
            return False
        class_name = (element.get_attribute("class") or "").lower()
        clickable = element.get_attribute("clickable")
        enabled = element.get_attribute("enabled")
        text = element.get_attribute("text") or ""
        description = element.get_attribute("content-desc") or ""
    except Exception:
        return False
    # Never mistake the composer EditText for a button, even when the post text
    # itself is "Post".
    if "edittext" in class_name:
        return False
    # "Postingan baru" is the composer screen title, never the submit button.
    if f"{text} {description}".strip().lower().startswith("postingan"):
        return False
    if isinstance(enabled, str) and enabled.lower() == "false":
        return False
    # Many Facebook toolbars wrap the label in a non-clickable TextView whose
    # parent handles the tap. The relaxed pass accepts those and `_tap_element`
    # taps their centre, so the flow does not time out on such builds.
    if strict and isinstance(clickable, str) and clickable.lower() == "false":
        return False
    return True


_UISELECTOR_RULE = re.compile(
    r'^new UiSelector\(\)\.(text|description)(StartsWith|Contains)?\("((?:[^"\\]|\\.)*)"\)$'
)
_XPATH_RULE = re.compile(
    r'(contains\()?@(text|content-desc)\s*(?:=|,)\s*("[^"]*"|\'[^\']*\')'
)


def _locator_rules(by: str, value: str) -> Optional[List[Tuple[str, str, str]]]:
    """Translate a plain label locator into ``(attribute, mode, label)`` rules.

    Returns ``None`` for any locator shape this cannot evaluate exactly, so the
    caller falls back to asking the phone.
    """

    if by == BY_ACCESSIBILITY_ID:
        return [("content-desc", "exact", value)]
    if by == BY_ANDROID_UIAUTOMATOR:
        match = _UISELECTOR_RULE.match(value)
        if not match:
            return None
        field, mode, label = match.groups()
        attribute = "text" if field == "text" else "content-desc"
        mode = {"StartsWith": "prefix", "Contains": "contains"}.get(mode or "", "exact")
        return [(attribute, mode, label.replace('\\"', '"'))]
    if by == BY_XPATH:
        if not value.startswith("//*[") or not value.endswith("]"):
            return None
        rules = []
        for contains, attribute, literal in _XPATH_RULE.findall(value):
            rules.append((attribute, "contains" if contains else "exact", literal[1:-1]))
        # Every clause must have been understood; otherwise ask the phone.
        clauses = value[4:-1].split(" or ")
        return rules if rules and len(rules) == len(clauses) else None
    return None


def _locally_matching_locators(
    driver: Any, locators: Sequence[Locator]
) -> Optional[List[Locator]]:
    """Return the locators that can match the current screen, from one read.

    Each element query is a round trip to the phone; when the button is not on
    screen a 24-locator list cost several seconds. The page source is read once
    and every locator is evaluated locally with its own rule (exact, prefix or
    contains on text/content-desc). ``None`` means "cannot tell" and the full
    list must be queried.
    """

    plans = []
    for by, value in locators:
        rules = _locator_rules(by, value)
        if rules is None:
            return None
        plans.append(((by, value), rules))
    try:
        source = driver.page_source
    except Exception:
        return None
    if not isinstance(source, str) or not source:
        return None
    try:
        root = ElementTree.fromstring(source.encode("utf-8"))
    except ElementTree.ParseError:
        return None
    nodes = [
        {"text": node.get("text") or "", "content-desc": node.get("content-desc") or ""}
        for node in root.iter()
    ]

    def matches(attribute: str, mode: str, label: str) -> bool:
        for node in nodes:
            value = node[attribute]
            if mode == "exact" and value == label:
                return True
            if mode == "prefix" and value.startswith(label):
                return True
            if mode == "contains" and label in value:
                return True
        return False

    return [
        locator
        for locator, rules in plans
        if any(matches(*rule) for rule in rules)
    ]


def _find_button(driver: Any, locators: Sequence[Locator]) -> Any:
    candidates = _locally_matching_locators(driver, locators)
    if candidates is not None:
        if not candidates:
            return None
        locators = candidates
    # Each locator is queried once: every query is a round trip to the phone,
    # and running the whole list twice (strict, then lenient) cost ~10 s per
    # post when the button was not on screen. A strict match still wins over a
    # lenient one found earlier in the list.
    lenient: Any = None
    for by, value in locators:
        try:
            elements = driver.find_elements(by, value)
        except Exception:
            continue
        for element in elements:
            if _matches_button(element, strict=True):
                return element
            if lenient is None and _matches_button(element, strict=False):
                lenient = element
    return lenient


def _wait_for_button(
    driver: Any,
    locators: Sequence[Locator],
    timeout: float,
    description: str,
    *,
    required: bool = True,
) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        element = _find_button(driver, locators)
        if element is not None:
            return element
        if time.monotonic() >= deadline:
            if not required:
                return None
            raise FacebookAutomationError(
                f"Timed out after {timeout:.0f}s waiting for {description}"
            )
        time.sleep(POLL_INTERVAL)


def _wait_for_post_button(
    driver: Any, timeout: float, *, required: bool = True
) -> Any:
    return _wait_for_button(
        driver,
        _post_button_locators(),
        timeout,
        "the Post button",
        required=required,
    )


def _editor_has_text(element: Any) -> bool:
    try:
        return bool((element.get_attribute("text") or "").strip())
    except Exception:
        return False


#: How long to wait for Facebook to clear the comment field after a send.
SEND_SETTLE_SECONDS = 3.0


def _is_comment_placeholder(value: str) -> bool:
    """True for the hint an empty comment field reports as its text."""

    normalized = _normalize_typed(value).lower()
    return any(normalized.startswith(prompt.lower()) for prompt in _COMMENT_PROMPTS)


def _field_holds_comment(element: Any, text: Optional[str]) -> Optional[bool]:
    """Does *element* still hold the comment? ``None`` when it cannot be read.

    An empty field reports its placeholder ("Tulis komentar...") as text; that
    counts as empty. With *text* given, only that comment counts as "still
    there", so an unrelated value never blocks the decision.
    """

    try:
        value = _normalize_typed(element.get_attribute("text") or "")
    except Exception:
        return None
    if not value or _is_comment_placeholder(value):
        return False
    if text is None:
        return True
    wanted = _normalize_typed(text)
    return value == wanted or wanted.startswith(value) or wanted in value


def _comment_cleared_once(driver: Any, editor: Any, text: Optional[str], logger: logging.Logger) -> bool:
    try:
        if editor.is_displayed():
            holds = _field_holds_comment(editor, text)
            if holds is not None:
                return not holds
    except Exception:
        # Stale element: the composer was re-rendered; judge the live screen.
        logger.debug("Facebook: editor handle is stale", exc_info=True)

    current = _find_displayed(driver, _comment_editor_locators())
    if current is None:
        return True
    return _field_holds_comment(current, text) is not True


def _comment_sent(
    driver: Any,
    editor: Any,
    logger: logging.Logger,
    text: Optional[str] = None,
) -> bool:
    """True once the composer closed or no longer holds the comment.

    Polled for up to :data:`SEND_SETTLE_SECONDS`: a single 0.5 s look was often
    too early, and the empty field's placeholder ("Tulis komentar...") was read
    as text, so a successful tap on Kirim was followed by a second tap and an
    Enter press. On a slow phone that second tap could post the comment twice.
    """

    deadline = time.monotonic() + SEND_SETTLE_SECONDS
    while True:
        try:
            time.sleep(0.5)
        except Exception:
            pass
        if _comment_cleared_once(driver, editor, text, logger):
            return True
        if time.monotonic() >= deadline:
            return False


def _submit_comment(
    driver: Any,
    editor: Any,
    logger: logging.Logger,
    text: Optional[str] = None,
) -> str:
    """Send the typed comment and verify that it left the composer.

    Returns the method used, or ``""`` when the text is still sitting in the
    editor. The caller then raises instead of reporting a false success.
    """

    button = _wait_for_enabled(
        driver,
        _send_button_locators(),
        3.0,
        "the send button",
    )
    if button is not None:
        label = _element_text(button)
        if _tap_element(driver, button, logger):
            logger.info("Facebook: tapped the send button (%s)", label)
        if _comment_sent(driver, editor, logger, text):
            return label
        # The accessibility click can be ignored by Facebook's custom button;
        # a real coordinate tap is the reliable send.
        if _tap_center(driver, button, logger):
            logger.info("Facebook: tapped the send button by coordinates")
            if _comment_sent(driver, editor, logger, text):
                return label

    # On the inline video/photo comment bar the keyboard's enter key sends the
    # comment; the right side of that bar is the reaction/smiley area, so a
    # blind tap there must be avoided.
    driver.press_keycode(KEYCODE_ENTER)
    if _comment_sent(driver, editor, logger, text):
        logger.info("Facebook: comment sent with Enter")
        return "ENTER"

    execute = getattr(driver, "execute_script", None)
    if callable(execute):
        try:
            execute("mobile: performEditorAction", {"action": "send"})
        except Exception:
            logger.debug(
                "mobile: performEditorAction failed", exc_info=True
            )
        else:
            if _comment_sent(driver, editor, logger, text):
                logger.info("Facebook: comment sent with the IME action")
                return "IME_SEND"

    logger.warning("Facebook: the comment text is still in the editor")
    return ""


def _tap_optional(
    driver: Any,
    locators: Sequence[Locator],
    timeout: float,
    logger: logging.Logger,
) -> Any:
    try:
        element = _wait_for_any(driver, locators, timeout, "optional tab")
    except FacebookAutomationError:
        logger.debug("Optional element not found; continuing")
        return None
    try:
        element.click()
    except Exception:
        logger.debug("Optional element could not be tapped", exc_info=True)
        return None
    return element


# ----------------------------------------------------------------------
# Locators (tune these when Facebook changes its UI)
# ----------------------------------------------------------------------
def _search_entry_locators() -> List[Locator]:
    return [
        (BY_ACCESSIBILITY_ID, "Search"),
        (BY_ACCESSIBILITY_ID, "Cari"),
        (BY_ANDROID_UIAUTOMATOR, 'new UiSelector().descriptionContains("Search")'),
        (BY_ANDROID_UIAUTOMATOR, 'new UiSelector().descriptionContains("Cari")'),
        (
            BY_XPATH,
            '//*[@content-desc="Search" or @text="Search" '
            'or @content-desc="Cari" or @text="Cari"]',
        ),
    ]


def _search_box_locators() -> List[Locator]:
    return [
        (BY_CLASS_NAME, "android.widget.EditText"),
        (BY_XPATH, "//android.widget.EditText"),
    ]


def _people_tab_locators() -> List[Locator]:
    return [
        (BY_ANDROID_UIAUTOMATOR, 'new UiSelector().text("People")'),
        (BY_ANDROID_UIAUTOMATOR, 'new UiSelector().text("Orang")'),
        (BY_XPATH, '//*[@text="People" or @text="Orang"]'),
    ]


def _result_locators(username: str) -> List[Locator]:
    escaped = _escape_uiautomator(username)
    literal = _xpath_literal(username)
    return [
        (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().textContains("{escaped}")'),
        (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().descriptionContains("{escaped}")'),
        (
            BY_XPATH,
            "//android.widget.TextView[contains(@text, "
            f"{literal}) or contains(@content-desc, {literal})]",
        ),
    ]


def _follow_locators() -> List[Locator]:
    return [
        (BY_XPATH, '//*[@text="Follow" or @text="Ikuti"]'),
        (BY_ACCESSIBILITY_ID, "Follow"),
        (BY_ACCESSIBILITY_ID, "Ikuti"),
    ]


def _following_locators() -> List[Locator]:
    return [
        (BY_XPATH, '//*[@text="Following" or @text="Mengikuti"]'),
        (BY_ACCESSIBILITY_ID, "Following"),
        (BY_ACCESSIBILITY_ID, "Mengikuti"),
    ]


_COMPOSER_PROMPTS = (
    "What's on your mind",
    "Apa yang Anda pikirkan",
    "Apa yang ada di pikiran",
    "Bagikan sesuatu",
    "Tulis sesuatu",
    "Tulis postingan",
    "Share something",
    "Write something",
    "Buat postingan",
    "Create post",
)

#: Titles of the full-screen composer ("Postingan baru" / "Buat postingan baru").
_COMPOSER_SCREEN_MARKERS = (
    "Buat postingan baru",
    "Postingan baru",
    "Create post",
    "New post",
)


def _composer_screen_locators() -> List[Locator]:
    locators: List[Locator] = []
    for marker in _COMPOSER_SCREEN_MARKERS:
        escaped = _escape_uiautomator(marker)
        locators.append(
            (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().textContains("{escaped}")')
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{escaped}")',
            )
        )
    return locators


def _composer_screen_open(driver: Any) -> bool:
    """True when Facebook already shows the full-screen post composer."""

    return _find_displayed(driver, _composer_screen_locators()) is not None


#: Items of the header create sheet that open a text post. The same sheet also
#: offers "Cerita"/"Story", "Reel" and "Siaran langsung"/"Live"; those must
#: never be tapped.
_CREATE_MENU_POST_LABELS = ("Postingan", "Post")

#: Other tiles of the create sheet. At least two must be visible before the
#: "Postingan" item is trusted, so a feed card labelled "Postingan" is ignored.
_CREATE_MENU_MARKER_LABELS = ("Cerita", "Story", "Reel", "Siaran langsung", "Live")

#: Labels of the header "+" button that opens the create sheet. Builds that
#: expose "Buat postingan"/"Create post" already match the composer prompts;
#: the shorter labels cover builds whose content-desc is only "Buat"/"Create".
_CREATE_MENU_ENTRY_LABELS = (
    "Buat postingan",
    "Create post",
    "Create a post",
    "Buat konten",
    "Create content",
    "Buat",
    "Create",
)


def _exact_label_locators(labels: Sequence[str]) -> List[Locator]:
    """Locators that match *labels* exactly instead of as a substring."""

    locators: List[Locator] = []
    for label in labels:
        escaped = _escape_uiautomator(label)
        locators.append(
            (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().text("{escaped}")')
        )
        locators.append(
            (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().description("{escaped}")')
        )
        locators.append((BY_ACCESSIBILITY_ID, label))
    conditions: List[str] = []
    for label in labels:
        literal = _xpath_literal(label)
        conditions.append(f"@text={literal}")
        conditions.append(f"@content-desc={literal}")
    locators.append((BY_XPATH, "//*[" + " or ".join(conditions) + "]"))
    return locators


def _contains_label_locators(labels: Sequence[str]) -> List[Locator]:
    """Locators that match *labels* as a substring (notifications/statuses)."""

    locators: List[Locator] = []
    conditions: List[str] = []
    for label in labels:
        escaped = _escape_uiautomator(label)
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().textContains("{escaped}")',
            )
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{escaped}")',
            )
        )
        literal = _xpath_literal(label)
        conditions.append(f"contains(@text, {literal})")
        conditions.append(f"contains(@content-desc, {literal})")
    locators.append((BY_XPATH, "//*[" + " or ".join(conditions) + "]"))
    return locators


def _is_header_action(driver: Any, element: Any) -> bool:
    """True when *element* is an icon-sized control of the top app bar.

    A feed card can legitimately contain the text "Buat"/"Create"; only the
    header may be tapped to open the create sheet. When the driver exposes no
    geometry the label is trusted.
    """

    get_size = getattr(driver, "get_window_size", None)
    if not callable(get_size):
        return True
    try:
        size = get_size()
        width = int(size.get("width", 0))
        height = int(size.get("height", 0))
        location = element.location
        element_size = element.size
        element_width = int(element_size.get("width", 0))
        element_height = int(element_size.get("height", 0))
    except Exception:
        return True
    if width <= 0 or height <= 0 or element_width <= 0 or element_height <= 0:
        return True
    center_x = location["x"] + element_width / 2
    center_y = location["y"] + element_height / 2
    return (
        center_y <= height * 0.2
        and center_x >= width * 0.5
        and element_width <= width * 0.3
        and element_height <= height * 0.12
    )


def _find_create_menu_entry(driver: Any) -> Any:
    """Return the header "+" button that opens the create sheet."""

    for by, value in _exact_label_locators(_CREATE_MENU_ENTRY_LABELS):
        try:
            elements = driver.find_elements(by, value)
        except Exception:
            continue
        for element in elements:
            try:
                if not element.is_displayed():
                    continue
            except Exception:
                continue
            if _is_header_action(driver, element):
                return element
    return None


def _create_menu_markers_visible(driver: Any, minimum: int = 2) -> bool:
    """True when at least *minimum* non-post tiles of the create sheet show."""

    seen = 0
    for label in _CREATE_MENU_MARKER_LABELS:
        if _find_displayed(driver, _exact_label_locators((label,))) is not None:
            seen += 1
            if seen >= minimum:
                return True
    return False


def _find_create_menu_post(driver: Any) -> Any:
    """Return the sheet's "Postingan"/"Post" item when the sheet is open.

    The item is only trusted when other sheet tiles are visible as well, so a
    feed card that happens to say "Postingan" is never tapped.
    """

    item = _find_displayed(driver, _exact_label_locators(_CREATE_MENU_POST_LABELS))
    if item is None:
        return None
    if not _create_menu_markers_visible(driver):
        return None
    return item


def _wait_for_create_menu_post(driver: Any, timeout: float) -> Any:
    """Poll for the create sheet's "Postingan" item for at most *timeout*."""

    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        item = _find_create_menu_post(driver)
        if item is not None:
            return item
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL_INTERVAL)


def _open_create_menu(driver: Any, timeout: float, logger: logging.Logger) -> Any:
    """Open the header create sheet and return its "Postingan" item, if any."""

    item = _find_create_menu_post(driver)
    if item is not None:
        return item

    entry = _find_create_menu_entry(driver)
    if entry is None:
        return None
    if not _tap_element(driver, entry, logger):
        return None
    logger.info("Facebook: opened the create sheet from the header button")
    return _wait_for_create_menu_post(driver, min(timeout, CREATE_MENU_WAIT))


def _open_post_composer_from_sheet(
    driver: Any,
    composer: Any,
    timeout: float,
    low: float,
    high: float,
    logger: logging.Logger,
) -> Any:
    """Tap "Postingan" when the composer entry opened the create sheet."""

    item = _find_create_menu_post(driver)
    if item is None or item is composer:
        return None

    logger.info("Facebook: composer entry opened the create sheet; tapping Postingan")
    if not _tap_element(driver, item, logger):
        raise FacebookAutomationError(
            "the Postingan item of the create sheet could not be tapped"
        )
    _pause(low, high, logger, "opening the post composer from the create sheet")

    editor = _wait_for_editor(
        driver,
        _composer_editor_locators(),
        timeout,
        "the post editor",
        exclude=composer,
        required=False,
    )
    if editor is None:
        editor = _active_editor(driver, composer)
    if editor is None:
        raise FacebookAutomationError(
            "Postingan was tapped but the post editor did not appear"
        )
    return editor


def _composer_prompt_locators() -> List[Locator]:
    locators: List[Locator] = []
    for prompt in _COMPOSER_PROMPTS:
        escaped = _escape_uiautomator(prompt)
        locators.append(
            (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().textContains("{escaped}")')
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{escaped}")',
            )
        )

    # Resource ids used by the feed composer pill on several builds.
    for hint in ("feed_composer", "composer_pill"):
        escaped = _escape_uiautomator(hint)
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().resourceIdMatches(".*{escaped}.*")',
            )
        )

    conditions: List[str] = []
    for prompt in _COMPOSER_PROMPTS:
        literal = _xpath_literal(prompt)
        conditions.append(f"contains(@text, {literal})")
        conditions.append(f"contains(@content-desc, {literal})")
    locators.append((BY_XPATH, "//*[" + " or ".join(conditions) + "]"))
    return locators


def _composer_editor_locators() -> List[Locator]:
    locators: List[Locator] = [
        (BY_CLASS_NAME, "android.widget.EditText"),
        # Facebook 2026 builds render the post field as an AutoCompleteTextView
        # (mention suggestions). Once it holds text there is no placeholder to
        # match, so without this an open composer was never reused.
        (BY_CLASS_NAME, "android.widget.AutoCompleteTextView"),
        (BY_XPATH, "//android.widget.EditText"),
        # Newer composers may expose the field as a view whose text/content-desc
        # is the placeholder, so try those as last-resort fallbacks.
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().textContains("Apa yang Anda pikirkan")',
        ),
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().descriptionContains("Apa yang Anda pikirkan")',
        ),
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().textContains("What\'s on your mind")',
        ),
    ]
    # Extra placeholders and resource-ids used by newer composer builds.
    for placeholder in _EDITOR_PLACEHOLDERS:
        escaped = _escape_uiautomator(placeholder)
        locators.append(
            (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().textContains("{escaped}")')
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{escaped}")',
            )
        )
    for hint in _EDITOR_RESOURCE_HINTS:
        escaped = _escape_uiautomator(hint)
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().resourceIdMatches(".*{escaped}.*")',
            )
        )
    return locators


#: Labels used by the final submit button across Facebook builds/locales.
_POST_BUTTON_LABELS = ("Post", "Posting", "Bagikan", "Kirim", "Share")


def _post_button_locators() -> List[Locator]:
    locators: List[Locator] = []
    for label in _POST_BUTTON_LABELS:
        locators.append((BY_XPATH, f'//*[@text="{label}"]'))
        locators.append((BY_ACCESSIBILITY_ID, label))
    # Wrapped labels such as "Bagikan sekarang" / "Posting sebagai …".
    for label in ("Posting", "Bagikan", "Kirim", "Share"):
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().textStartsWith("{label}")',
            )
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionStartsWith("{label}")',
            )
        )
    for label in ("Bagikan", "Kirim", "Share"):
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().textContains("{label}")',
            )
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{label}")',
            )
        )
    return locators


#: First-step labels of the two-step composer (Facebook 588+): type the text,
#: tap Next, then tap the final Post button on the audience screen.
_NEXT_BUTTON_LABELS = ("Berikutnya", "Next", "Lanjut", "Selanjutnya")


def _next_button_locators() -> List[Locator]:
    locators: List[Locator] = []
    for label in _NEXT_BUTTON_LABELS:
        locators.append((BY_XPATH, f'//*[@text="{label}"]'))
        locators.append((BY_ACCESSIBILITY_ID, label))
    for label in ("Berikutnya", "Selanjutnya"):
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().textContains("{label}")',
            )
        )
    return locators


#: Top-right button of the dedicated text screen; the text is only committed
#: after tapping it, before the audience/Next screen becomes available.
_DONE_BUTTON_LABELS = ("Selesai", "Done")


def _done_button_locators() -> List[Locator]:
    locators: List[Locator] = []
    for label in _DONE_BUTTON_LABELS:
        escaped = _escape_uiautomator(label)
        locators.append((BY_XPATH, f'//*[@text="{label}"]'))
        locators.append((BY_ACCESSIBILITY_ID, label))
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().textStartsWith("{escaped}")',
            )
        )
        locators.append(
            (
                BY_ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionStartsWith("{escaped}")',
            )
        )
    return locators


#: Comment-composer placeholders used by feed, photo, video and group posts.
_COMMENT_PROMPTS = (
    "Write a comment",
    "Tulis komentar",
    "Add a comment",
    "Tambahkan komentar",
    "Comment as",
    "Komentari sebagai",
    "Write a reply",
    "Tulis balasan",
    "Reply as",
    "Balas sebagai",
)


#: Header shown above the composer when it replies to a specific comment.
_REPLY_TARGET_BANNERS = ("Membalas ", "Replying to ")


def _comment_button_locators() -> List[Locator]:
    """Comment/reply actions of a post across feed, photo and video pages."""

    # "Reply"/"Balas" are deliberately absent: with the comments sheet open,
    # they match the per-comment reply button of *someone else's* comment and
    # the action would reply to that comment instead of the post.
    return _exact_label_locators(
        (
            "Comment",
            "Comments",
            "Komentari",
            "Komentar",
            "View comments",
            "Lihat komentar",
            "View all comments",
            "Lihat semua komentar",
        )
    ) + _contains_label_locators(
        (
            "View comments",
            "Lihat komentar",
            "Lihat semua komentar",
            # Facebook labels the action with its count, e.g.
            # "Komentar, 4 komentar" / "Comment, 4 comments".
            "Komentar",
            "Comment",
            # Reels label the action with a lowercase count: "382 komentar".
            "komentar",
            "comment",
        )
    )


def _reel_suggestion_close_locators() -> List[Locator]:
    """The X on the "SELANJUTNYA" (next reel) suggestion pill."""

    return _exact_label_locators(
        ("Tutup pill", "Close pill", "Tutup saran", "Close suggestion")
    ) + _contains_label_locators(
        ("Tutup pill", "Close pill")
    )


def _comment_prompt_locators() -> List[Locator]:
    """The "Write a comment" placeholder that opens the composer."""

    return _exact_label_locators(_COMMENT_PROMPTS) + _contains_label_locators(
        _COMMENT_PROMPTS
    )


def _comment_editor_locators() -> List[Locator]:
    return [
        (BY_CLASS_NAME, "android.widget.EditText"),
        (BY_CLASS_NAME, "androidx.appcompat.widget.AppCompatEditText"),
        # The reel comments sheet ("Tulis komentar...") is an
        # AutoCompleteTextView (mention suggestions), not an EditText.
        (BY_CLASS_NAME, "android.widget.AutoCompleteTextView"),
        (BY_XPATH, "//android.widget.EditText"),
        # Facebook 500+ uses AppCompat/custom EditText subclasses whose class
        # name is not exactly android.widget.EditText (e.g. FbEditText).
        (BY_XPATH, "//*[contains(@class, 'EditText')]"),
        (BY_XPATH, "//*[contains(@class, 'AutoCompleteTextView')]"),
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().classNameMatches(".*(EditText|AutoCompleteTextView).*")',
        ),
    ]


def _send_button_locators() -> List[Locator]:
    return _exact_label_locators(("Send", "Kirim")) + [
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().descriptionContains("Send")',
        ),
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().descriptionContains("Kirim")',
        ),
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().resourceIdMatches(".*(send|kirim).*")',
        ),
        (
            BY_XPATH,
            '//*[contains(@content-desc, "Send") or contains(@content-desc, "Kirim")]',
        ),
    ]


def _post_menu_locators() -> List[Locator]:
    """Overflow (three-dot) button of the opened post."""

    return _exact_label_locators(
        ("More options", "Opsi lainnya", "Lainnya", "More")
    ) + _contains_label_locators(("More options", "Opsi lainnya"))


def _report_menu_locators() -> List[Locator]:
    """The "Report post"/"Laporkan postingan" entry in the overflow menu."""

    return _exact_label_locators(
        (
            "Report post",
            "Laporkan postingan",
            "Report post to Facebook",
            "Cari dukungan atau laporkan reel",
            "Find support or report reel",
            "Report reel",
            "Laporkan reel",
        )
    ) + _contains_label_locators(
        (
            "laporkan reel",
            "report reel",
            "dukungan atau laporkan",
            "report post",
        )
    )


def _report_scope_locators() -> List[Locator]:
    """Intermediate "Report to Facebook"/"Report to admin" choice."""

    return _exact_label_locators(
        (
            "Report to Facebook",
            "Laporkan ke Facebook",
            "Report to admin",
            "Laporkan ke admin",
        )
    )


def _report_reason_locators(labels: Sequence[str]) -> List[Locator]:
    """Reason options on the "Why are you reporting this post?" screen."""

    return _exact_label_locators(labels) + _contains_label_locators(labels)


def _report_progress_locators() -> List[Locator]:
    """Buttons that advance/submit the report flow after a reason is picked."""

    return _exact_label_locators(
        (
            "Submit",
            "Kirim",
            "Send",
            "Done",
            "Selesai",
            "Next",
            "Berikutnya",
            "Continue",
            "Lanjutkan",
        )
    )


def _report_confirmation_locators() -> List[Locator]:
    """Facebook's "thanks for reporting" confirmation."""

    return _contains_label_locators(
        (
            "Thanks for reporting",
            "Thank you for reporting",
            "We've received your report",
            "Report sent",
            "Terima kasih telah melaporkan",
            "Terima kasih sudah memberi tahu kami",
            "Thanks for letting us know",
            "Laporan terkirim",
            "Laporan Anda telah dikirim",
        )
    )


def _report_done_locators() -> List[Locator]:
    """The Done/Selesai button that closes the report confirmation."""

    return _exact_label_locators(
        ("Done", "Selesai", "Close", "Tutup")
    ) + _contains_label_locators(
        ("Selesai, tutup laporan", "Done, close report", "Close report")
    )


def _report_already_locators() -> List[Locator]:
    """Marks shown when the account already reported this post."""

    return _contains_label_locators(
        (
            "You reported this post",
            "You've reported this post",
            "Anda telah melaporkan postingan ini",
            "Anda sudah melaporkan",
        )
    )


# ----------------------------------------------------------------------
# Profile switcher ("Akun lainnya" / "Other accounts")
# ----------------------------------------------------------------------
#: Header button that opens the navigation drawer on layouts with a hamburger.
_MENU_BUTTON_LABELS = ("Menu", "Navigasi", "Navigation")
#: Top-left entry on layouts that show the avatar instead of the hamburger.
_PROFILE_AVATAR_LABELS = ("Buka profil", "Buka Profil", "Open profile")
#: Chevron next to the profile name ("Buka pengalih profil, 6 notifikasi").
_SWITCHER_CHEVRON_HINTS = ("Buka pengalih profil", "Switch profile")
#: Row that opens the account list from the switcher sheet.
_OTHER_ACCOUNTS_HINTS = (
    "Akun lainnya",
    "Other accounts",
    "See all profiles",
    "Lihat semua profil",
)
#: Splash shown while the app logs into the selected profile.
_LOGIN_BANNER_HINTS = ("Login sebagai", "Logging in as")
#: Row that adds/logs into another profile; its presence proves the account
#: list sheet is open, and its top edge bounds the profile rows.
_ACCOUNT_ADD_HINTS = (
    "login ke akun lain",
    "log in to another account",
    "tambahkan akun",
    "add account",
    "add another account",
)
#: Title of the account list sheet (used by the fallback geometry check).
_ACCOUNT_LIST_TITLE_HINTS = ("akun lainnya", "other accounts")

#: Labels of non-profile rows in the account list (buttons, not accounts).
_ACCOUNT_ROW_SKIP = (
    "tutup",
    "close",
    "kembali",
    "back",
    "login",
    "log in",
    "masuk",
    "keluar",
    "log out",
    "tambahkan",
    "add account",
    "buat halaman",
    "create page",
    "buka pengaturan",
    "manage accounts",
    "kelola akun",
)
#: ", 3 notifikasi" / ", 3 notifications" badge appended to a row label.
_ACCOUNT_BADGE_SUFFIX = re.compile(r",\s*\d+\s+\S.*$")
_BOUNDS_PATTERN = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def _normalize_account(account: str) -> str:
    """Validate the profile name requested by the caller."""

    if not isinstance(account, str):
        raise ValueError("account must be a string")
    value = " ".join(account.split())
    if len(value) > 120:
        raise ValueError("account must be at most 120 characters")
    return value or "next"


def _parse_bounds(value: str) -> Optional[Tuple[int, int, int, int]]:
    match = _BOUNDS_PATTERN.search(value or "")
    if match is None:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _node_label(node: Any) -> str:
    return (
        (node.get("content-desc") or "").strip()
        or (node.get("text") or "").strip()
    )


def _account_list_anchor(root: Any) -> Optional[Tuple[int, int]]:
    """Return ``(top, bottom)`` of the row that proves the account list is open.

    Prefers the "Login ke akun lain" / "Add another account" row. When the
    phone has no free account slot that row is missing, so fall back to the
    sheet header: a non-clickable "Akun lainnya" title plus the back arrow.
    Returns ``None`` when the current screen is not the account list - this is
    what keeps the feed/drawer from being parsed as a list of profiles.
    """

    add_row = None
    title = None
    back = None
    for node in root.iter():
        label = _node_label(node).lower()
        if not label:
            continue
        bounds = _parse_bounds(node.get("bounds") or "")
        if bounds is None:
            continue
        if add_row is None and any(
            label.startswith(hint) for hint in _ACCOUNT_ADD_HINTS
        ):
            add_row = bounds
        elif (
            title is None
            and node.get("clickable") != "true"
            and any(label.startswith(hint) for hint in _ACCOUNT_LIST_TITLE_HINTS)
        ):
            title = bounds
        elif (
            back is None
            and node.get("clickable") == "true"
            and label in {"kembali", "back"}
        ):
            back = bounds

    if add_row is not None:
        # Profile rows sit above the "add account" row.
        return (0, add_row[1])
    if (
        title is not None
        and back is not None
        and back[0] < title[0]
        and abs(back[1] - title[1]) <= 200
    ):
        # No free account slot: the rows start below the sheet title.
        return (title[3], 10**6)
    return None


def parse_account_rows(source: str) -> List[Dict[str, Any]]:
    """Return the profile rows of the "Akun lainnya" screen, in visual order.

    Each row is a clickable ``ViewGroup`` labelled ``"<Name>, 3 notifikasi"``
    (the badge suffix is optional), with the profile name also present as a
    child text node. The page source is parsed instead of querying elements so
    the caller keeps the row order and can tap the exact coordinates.

    The screen is validated first (see :func:`_account_list_anchor`): on the
    feed, the drawer or the switcher sheet the function returns an empty list
    instead of mistaking buttons for profiles.

    Args:
        source: XML page source from ``driver.page_source``.

    Returns:
        A list of ``{"name": str, "desc": str, "bounds": (x1, y1, x2, y2)}``.

    Raises:
        FacebookAutomationError: *source* is not a valid page source.
    """

    try:
        root = ElementTree.fromstring(source)
    except ElementTree.ParseError as exc:
        raise FacebookAutomationError(
            f"invalid page source while reading accounts: {exc}"
        ) from exc

    anchor = _account_list_anchor(root)
    if anchor is None:
        return []
    top_limit, bottom_limit = anchor  # rows must sit inside this y-range

    rows: List[Dict[str, Any]] = []
    for node in root.iter():
        if node.get("clickable") != "true":
            continue
        desc = (node.get("content-desc") or "").strip()
        if not desc:
            continue
        name = _ACCOUNT_BADGE_SUFFIX.sub("", desc).strip()
        if not name:
            continue
        lowered = name.lower()
        if any(
            lowered.startswith(prefix) or prefix in lowered
            for prefix in _ACCOUNT_ROW_SKIP
        ):
            continue
        bounds = _parse_bounds(node.get("bounds") or "")
        if bounds is None:
            continue
        if not (top_limit <= bounds[1] and bounds[3] <= bottom_limit):
            continue
        rows.append({"name": name, "desc": desc, "bounds": bounds})
    rows.sort(key=lambda row: (row["bounds"][1], row["bounds"][0]))
    return rows


def _description_prefix_locators(prefixes: Sequence[str]) -> List[Locator]:
    return [
        (
            BY_ANDROID_UIAUTOMATOR,
            "new UiSelector().descriptionStartsWith("
            f'"{_escape_uiautomator(prefix)}")',
        )
        for prefix in prefixes
    ]


def _read_active_profile(driver: Any) -> str:
    """Read the signed-in profile name from the switcher sheet.

    The first profile row of that sheet is the account Facebook is logged in
    as; the row is used only to know where the rotation for ``"next"`` starts,
    so an empty result is fine (the caller falls back to the first list row).
    """

    try:
        source = driver.page_source
        root = ElementTree.fromstring(source)
    except Exception:
        return ""

    labels = [
        _node_label(node).lower()
        for node in root.iter()
        if _node_label(node)
    ]
    if not any(
        label.startswith(hint.lower())
        for label in labels
        for hint in _OTHER_ACCOUNTS_HINTS
    ):
        return ""  # not the switcher sheet

    for node in root.iter():
        if node.get("clickable") != "true":
            continue
        desc = (node.get("content-desc") or "").strip()
        if not desc:
            continue
        name = _ACCOUNT_BADGE_SUFFIX.sub("", desc).strip()
        if not name:
            continue
        lowered = name.lower()
        if any(
            lowered.startswith(prefix) or prefix in lowered
            for prefix in _ACCOUNT_ROW_SKIP
        ):
            continue
        # The profile card exposes the name as a child text node; the header
        # buttons ("Menu", "Buka profil") have no such child.
        children = {
            (child.get("text") or "").strip()
            for child in node.iter()
            if child is not node
        }
        if name in children:
            return name
    return ""


#: Header entries that expose the navigation drawer / profile chevron.
_DRAWER_ENTRY_LABELS = _MENU_BUTTON_LABELS + _PROFILE_AVATAR_LABELS


def _is_foreground(driver: Any, package: str) -> bool:
    """Best-effort foreground check (True when the state cannot be read)."""

    query = getattr(driver, "query_app_state", None)
    if not callable(query):
        return True
    try:
        return query(package) == 4  # RUNNING_IN_FOREGROUND
    except Exception:
        return True


def _find_drawer_entry(driver: Any) -> Any:
    """Return the hamburger or the profile avatar, whichever is on screen."""

    return _find_displayed(
        driver, _exact_label_locators(_DRAWER_ENTRY_LABELS)
    )


def _open_account_list(
    driver: Any,
    timeout: float,
    low: float,
    high: float,
    logger: logging.Logger,
    package: str = FACEBOOK_PACKAGE,
) -> str:
    """Open the account list sheet and return the active profile name.

    The sheet is opened through the switcher (menu/avatar -> chevron -> "Akun
    lainnya"); the name of the signed-in profile is read on the way so
    ``"next"`` can rotate from the right starting point.

    Facebook sometimes lands on a full-screen Reel/video player, which has
    neither the hamburger nor the avatar. The flow then reopens the feed with
    an ``fb://feed`` deep link, falls back to the Home tab, and finally to one
    Back press before giving up with an actionable error.
    """

    if parse_account_rows(driver.page_source):
        logger.debug("Facebook: the account list is already open")
        return ""

    activity = getattr(driver, "current_activity", "") or ""
    if "loggedout" in activity.lower():
        raise FacebookAutomationError(
            "Facebook is showing the logged-out profile picker; open the app "
            "and tap a profile to sign in, then retry"
        )

    entry = _find_drawer_entry(driver)
    if entry is None and not _is_foreground(driver, package):
        # The app may have been closed (e.g. by the dashboard's "Close apps").
        logger.info("Facebook: app is not in front; bringing it back")
        try:
            driver.activate_app(package)
            _wait_for_foreground(driver, package, min(timeout, 10.0), logger)
        except Exception:
            logger.debug("could not activate Facebook", exc_info=True)
        _pause(low, high, logger, "reopening Facebook")
        entry = _find_drawer_entry(driver)

    if entry is None:
        # Full-screen Reels/videos have no header. A deep link to the feed is
        # the most reliable way back and, unlike Back, it never leaves the app
        # (Back would close Facebook and a cold start can show the logged-out
        # profile picker).
        logger.info("Facebook: no header on screen; reopening the feed")
        try:
            _return_to_feed(driver, package, low, high, logger)
        except Exception:
            logger.debug("fb://feed deep link failed", exc_info=True)
        entry = _wait_for_any(
            driver,
            _exact_label_locators(_DRAWER_ENTRY_LABELS),
            min(timeout, 15.0),
            "Facebook menu/avatar",
            required=False,
        )

    if entry is None and _tap_home_tab(driver, logger):
        _pause(low, high, logger, "opening the home feed")
        entry = _wait_for_any(
            driver,
            _exact_label_locators(_DRAWER_ENTRY_LABELS),
            min(timeout, 10.0),
            "Facebook menu/avatar",
            required=False,
        )

    if entry is None:
        raise FacebookAutomationError(
            "could not find the Facebook menu/avatar; open the Facebook app on "
            "the feed (and make sure a profile is signed in) then retry"
        )

    entry.click()
    _pause(low, high, logger, "opening the menu")

    chevron = _wait_for_any(
        driver,
        _description_prefix_locators(_SWITCHER_CHEVRON_HINTS),
        timeout,
        "profile switcher chevron",
    )
    chevron.click()
    _pause(low, high, logger, "opening the profile switcher")

    active = _read_active_profile(driver)
    if active:
        logger.info("Facebook: active profile is %r", active)

    other = _wait_for_any(
        driver,
        _description_prefix_locators(_OTHER_ACCOUNTS_HINTS),
        timeout,
        "'Akun lainnya' entry",
    )
    other.click()
    _pause(low, high, logger, "opening the account list")
    return active


def _wait_for_account_rows(
    driver: Any, timeout: float, logger: logging.Logger
) -> List[Dict[str, Any]]:
    """Wait until the "Akun lainnya" sheet lists at least one profile."""

    deadline = time.monotonic() + timeout
    while True:
        try:
            rows = parse_account_rows(driver.page_source)
        except Exception:
            rows = []
            logger.debug("Could not read the account list", exc_info=True)
        if rows:
            return rows
        if time.monotonic() >= deadline:
            raise FacebookAutomationError(
                "the 'Akun lainnya' list stayed empty"
            )
        time.sleep(POLL_INTERVAL)


def _pick_account_row(
    rows: Sequence[Dict[str, Any]], target: str, active: str = ""
) -> Dict[str, Any]:
    """Choose the row to tap: the profile after *active*, or *target* by name.

    ``"next"`` rotates through every signed-in profile: it looks the active
    profile up in the list and takes the following row (wrapping to the first).
    Taking a fixed row 2 would bounce between the first two accounts forever.
    """

    if target == "next":
        if len(rows) < 2:
            raise FacebookAutomationError(
                "only one profile is signed in; nothing to switch to"
            )
        lowered = [row["name"].lower() for row in rows]
        try:
            index = lowered.index(active.lower()) if active else 0
        except ValueError:
            index = 0
        if index == 0:
            # Facebook sorts this sheet as [active profile, then the others by
            # most recent use], so the row right below the active one is the
            # account used last: taking it would bounce between two profiles
            # forever. The last row is the least recently used account, which
            # makes "next" rotate through every signed-in profile.
            return rows[-1]
        return rows[(index + 1) % len(rows)]

    wanted = target.lower()
    for row in rows:
        if row["name"].lower() == wanted:
            return row
    for row in rows:
        if wanted in row["name"].lower():
            return row
    available = ", ".join(row["name"] for row in rows) or "none"
    raise FacebookAutomationError(
        f"profile {target!r} is not signed in on this phone; available: {available}"
    )


def _close_account_sheet(driver: Any, logger: logging.Logger) -> None:
    """Close the switcher sheet (best effort) without leaving the app."""

    close = _find_displayed(
        driver, _exact_label_locators(("Tutup", "Close"))
    )
    if close is not None and _tap_element(driver, close, logger):
        return
    try:
        driver.back()
    except Exception:
        logger.debug("Could not close the account sheet", exc_info=True)


def _login_banner_name(driver: Any) -> str:
    """Read the profile name from the "Login sebagai <Name>..." splash."""

    for hint in _LOGIN_BANNER_HINTS:
        locator = (
            BY_ANDROID_UIAUTOMATOR,
            "new UiSelector().textContains("
            f'"{_escape_uiautomator(hint)}")',
        )
        try:
            elements = driver.find_elements(*locator)
        except Exception:
            continue
        for element in elements:
            text = _element_text(element)
            if not text:
                continue
            name = text[len(hint):].strip(" .…")
            if name:
                return name
    return ""


def _wait_for_login_banner(
    driver: Any, timeout: float, logger: logging.Logger
) -> str:
    """Wait for the splash that names the profile being activated.

    Returns the confirmed profile name, or an empty string when the app does
    not show the splash (fast switches on warm sessions).
    """

    deadline = time.monotonic() + timeout
    confirmed = ""
    while True:
        try:
            name = _login_banner_name(driver)
        except Exception:
            name = ""
            logger.debug("Could not read the login splash", exc_info=True)
        if name:
            confirmed = name
            break
        if time.monotonic() >= deadline:
            logger.debug("Facebook: login splash not seen; assuming the switch worked")
            break
        time.sleep(POLL_INTERVAL)
    return confirmed
