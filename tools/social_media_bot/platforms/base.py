"""Shared engine for Instagram, Threads, X and TikTok adapters.

Every adapter supplies package metadata, supported actions and locator lists;
this module runs the common Appium flows (search → profile → follow,
composer → post, URL → comment → send) with random 3-7 s pauses.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

try:
    from .. import humanize
    from ..errors import (
        PlatformActionNotSupported,
        PlatformAutomationError,
        SessionLostError,
        is_session_lost,
    )
    from ..models import (
        STATUS_ALREADY_FOLLOWING,
        STATUS_COMMENTED,
        STATUS_FOLLOWED,
        STATUS_LIKED,
        STATUS_POSTED,
        STATUS_REPLIED,
        STATUS_SAVED,
        CommentResult,
        EngagementResult,
        FollowResult,
        PostResult,
    )
except ImportError:  # pragma: no cover - direct module execution
    import humanize  # type: ignore[no-redef]
    from errors import (  # type: ignore[no-redef]
        PlatformActionNotSupported,
        PlatformAutomationError,
        SessionLostError,
        is_session_lost,
    )
    from models import (
        STATUS_ALREADY_FOLLOWING,
        STATUS_COMMENTED,
        STATUS_FOLLOWED,
        STATUS_LIKED,
        STATUS_POSTED,
        STATUS_REPLIED,
        STATUS_SAVED,
        CommentResult,
        EngagementResult,
        FollowResult,
        PostResult,
    )

BY_ACCESSIBILITY_ID = "accessibility id"
BY_CLASS_NAME = "class name"
BY_ANDROID_UIAUTOMATOR = "-android uiautomator"
BY_XPATH = "xpath"
BY_ID = "id"

KEYCODE_ENTER = 66
POLL_INTERVAL = 0.5
OPTIONAL_TAB_TIMEOUT = 8.0
DEFAULT_DELAY_RANGE = (3.0, 7.0)
#: Faster, still human-ish pause range - handy when a flow feels too slow.
FAST_DELAY_RANGE = (1.0, 2.5)

Locator = Tuple[str, str]


@dataclass(frozen=True)
class PlatformInfo:
    """Static description of one social platform."""

    key: str
    label: str
    package: str
    actions: Mapping[str, Sequence[str]]
    notes: str = ""
    #: Activity names that mean "the app is on its home/root screen". Used by
    #: the human-activity Back step to avoid closing the app from the feed.
    main_activities: Tuple[str, ...] = ()

    def supports(self, action: str) -> bool:
        return action in self.actions

    def required_fields(self, action: str) -> Tuple[str, ...]:
        return tuple(self.actions.get(action, ()))

    def as_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "package": self.package,
            "actions": {
                name: list(fields) for name, fields in self.actions.items()
            },
            "notes": self.notes,
        }


# ----------------------------------------------------------------------
# Validation and selector helpers
# ----------------------------------------------------------------------
def normalize_username(target_username: str) -> str:
    if not isinstance(target_username, str):
        raise ValueError("username must be a string")
    username = target_username.strip()
    if username.startswith("@"):
        username = username[1:].strip()
    if not username:
        raise ValueError("username must not be empty")
    if len(username) > 100:
        raise ValueError("username must be at most 100 characters")
    if any(ord(character) < 32 for character in username):
        raise ValueError("username contains control characters")
    return username


def normalize_text(value: str, field: str, max_chars: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not value.strip():
        raise ValueError(f"{field} must not be empty")
    if len(value) > max_chars:
        raise ValueError(f"{field} must be at most {max_chars} characters")
    if any(
        ord(character) < 32 and character not in "\n\r\t"
        for character in value
    ):
        raise ValueError(f"{field} contains unsupported control characters")
    return value


def normalize_url(target_url: str) -> str:
    if not isinstance(target_url, str):
        raise ValueError("url must be a string")
    url = target_url.strip()
    if not url:
        raise ValueError("url must not be empty")
    if len(url) > 2048:
        raise ValueError("url must be at most 2048 characters")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("url must be an http(s) URL")
    return url


def validate_delay_range(delay_range: Sequence[float]) -> Tuple[float, float]:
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


def validate_timeout(timeout: float) -> float:
    if timeout <= 0:
        raise ValueError("timeout must be > 0")
    return float(timeout)


def escape_uiautomator(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def xpath_literal(value: str) -> str:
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


def text_locators(*labels: str) -> List[Locator]:
    """Exact text/content-desc locators plus an XPath fallback."""
    locators: List[Locator] = [
        (BY_ACCESSIBILITY_ID, label) for label in labels
    ]
    conditions = []
    for label in labels:
        literal = xpath_literal(label)
        conditions.append(f"@text={literal}")
        conditions.append(f"@content-desc={literal}")
    if conditions:
        locators.append((BY_XPATH, "//*[" + " or ".join(conditions) + "]"))
    return locators


def contains_locators(*texts: str) -> List[Locator]:
    """UiAutomator contains() locators for labels with dynamic suffixes."""
    locators: List[Locator] = []
    for text in texts:
        escaped = escape_uiautomator(text)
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


def description_contains_locators(*fragments: str) -> List[Locator]:
    """UiAutomator ``descriptionContains`` locators for icon-only buttons.

    React Native screens (the Facebook Reels player, for example) render the
    like/save/comment buttons as icons: ``text`` is empty and the only label is
    a long ``content-desc`` such as
    ``"Tombol suka. Ketuk dua kali dan tahan untuk bereaksi."``. Matching text
    exactly can never find those, so match a distinctive fragment instead.

    Note that UiAutomator's ``descriptionContains`` is case-insensitive on the
    current server versions, so one fragment can cover
    ``"Tombol suka"``/``"Tombol Suka, ditekan."``.
    """
    return [
        (
            BY_ANDROID_UIAUTOMATOR,
            'new UiSelector().descriptionContains('
            f'"{escape_uiautomator(fragment)}")',
        )
        for fragment in fragments
    ]


def description_all_locators(*fragments: str) -> List[Locator]:
    """One selector whose ``content-desc`` must contain every fragment.

    Chained ``descriptionContains`` calls on a single ``UiSelector`` do *not*
    AND (the second one replaces the first), so use XPath with one ``contains``
    per fragment. ``translate`` folds the attribute to lower case first so the
    match does not depend on whether the app capitalises the state,
    e.g. ``"Tombol suka…"`` vs ``"Tombol Suka, ditekan…"``.
    """
    conditions = [
        "contains(translate(@content-desc, "
        "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
        f"{xpath_literal(fragment.lower())})"
        for fragment in fragments
    ]
    return [(BY_XPATH, "//*[" + " and ".join(conditions) + "]")]


def result_locators(username: str) -> List[Locator]:
    escaped = escape_uiautomator(username)
    literal = xpath_literal(username)
    return [
        (BY_ANDROID_UIAUTOMATOR, f'new UiSelector().textContains("{escaped}")'),
        (
            BY_ANDROID_UIAUTOMATOR,
            f'new UiSelector().descriptionContains("{escaped}")',
        ),
        (
            BY_XPATH,
            "//android.widget.TextView[contains(@text, "
            f"{literal}) or contains(@content-desc, {literal})]",
        ),
    ]


# ----------------------------------------------------------------------
# Runtime helpers
# ----------------------------------------------------------------------
def pause(
    low: float, high: float, logger: logging.Logger, after_step: str
) -> None:
    seconds = random.uniform(low, high)
    logger.debug("Random delay %.2fs after %s", seconds, after_step)
    time.sleep(seconds)


def element_text(element: Any) -> str:
    try:
        text = element.get_attribute("text") or element.get_attribute("content-desc")
    except Exception:
        return ""
    return (text or "").strip()


def _attribute(element: Any, name: str) -> str:
    """Attribute value or "" (a stale/vanished element reads as empty)."""
    try:
        return element.get_attribute(name) or ""
    except Exception:
        return ""


def clear_field(element: Any, logger: logging.Logger) -> None:
    try:
        element.clear()
    except Exception:
        logger.debug("Could not clear the field; typing on top", exc_info=True)


def hide_keyboard(driver: Any, logger: logging.Logger) -> None:
    hide = getattr(driver, "hide_keyboard", None)
    if not callable(hide):
        return
    try:
        hide()
    except Exception:
        logger.debug("Keyboard was not visible", exc_info=True)


def find_displayed(driver: Any, locators: Sequence[Locator]) -> Any:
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


def wait_for_any(
    driver: Any,
    locators: Sequence[Locator],
    timeout: float,
    description: str,
) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        element = find_displayed(driver, locators)
        if element is not None:
            return element
        if time.monotonic() >= deadline:
            raise PlatformAutomationError(
                f"Timed out after {timeout:.0f}s waiting for {description}"
            )
        time.sleep(POLL_INTERVAL)


def wait_for_foreground(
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
            raise PlatformAutomationError(
                f"{package} did not reach the foreground within {timeout:.0f}s"
            )
        time.sleep(POLL_INTERVAL)


#: Labels of the "Open with" sheet and of its one-time confirm button.
CHOOSER_TITLES = ("Buka dengan", "Open with")
CHOOSER_ONCE = ("Sekali ini saja", "Just once")
#: How long to wait for the sheet after a link was opened.
CHOOSER_WAIT_SECONDS = 1.0
#: How long the sheet may take to close after the choice was made.
CHOOSER_CLOSE_SECONDS = 3.0


def dismiss_app_chooser(
    driver: Any,
    logger: logging.Logger,
    app_label: str,
    timeout: Optional[float] = None,
) -> bool:
    """Answer an "Open with" sheet by choosing the app once. True if it was open.

    Android shows this sheet when a link matches more than one activity; the
    app's own entries carry its label. "Selalu"/"Always" is never tapped, so the
    phone's default app setting is not changed. If no safe choice exists the
    sheet is closed with Back and an error is raised.
    """

    wait = CHOOSER_WAIT_SECONDS if timeout is None else timeout
    deadline = time.monotonic() + wait
    while find_displayed(driver, text_locators(*CHOOSER_TITLES)) is None:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)

    once = find_displayed(driver, text_locators(*CHOOSER_ONCE))
    entry = find_displayed(driver, text_locators(app_label))
    if once is None and entry is None:
        press = getattr(driver, "press_keycode", None)
        if callable(press):
            press(4)  # KEYCODE_BACK
        raise PlatformAutomationError(
            f"an app chooser opened instead of {app_label}; nothing was sent"
        )
    logger.info("App chooser open; choosing %s once", app_label)
    if once is not None and not _is_enabled(once):
        if entry is None:
            press = getattr(driver, "press_keycode", None)
            if callable(press):
                press(4)  # KEYCODE_BACK
            raise PlatformAutomationError(
                f"an app chooser opened without a {app_label} entry; nothing was sent"
            )
        # Nothing is highlighted yet: pick the app first, then "Just once"
        # becomes enabled. Some variants open the app on this first tap.
        entry.click()
        time.sleep(0.6)
        if find_displayed(driver, text_locators(*CHOOSER_TITLES)) is None:
            return True
        once = find_displayed(driver, text_locators(*CHOOSER_ONCE))
    if once is not None and _is_enabled(once):
        once.click()
    elif entry is not None:
        entry.click()

    # The sheet animates away; give it a moment before calling it stuck.
    deadline = time.monotonic() + CHOOSER_CLOSE_SECONDS
    while find_displayed(driver, text_locators(*CHOOSER_TITLES)) is not None:
        if time.monotonic() >= deadline:
            raise PlatformAutomationError(
                "the app chooser stayed open; nothing was sent"
            )
        time.sleep(0.25)
    return True


def _is_enabled(element: Any) -> bool:
    """False only when the element reports ``enabled=false``."""

    try:
        value = element.get_attribute("enabled")
    except Exception:
        return True
    return str(value).lower() != "false"


#: FLAG_ACTIVITY_NEW_TASK | FLAG_ACTIVITY_CLEAR_TASK for link intents.
LINK_INTENT_FLAGS = "0x10008000"


def restart_on_launcher(
    driver: Any,
    execute: Any,
    package: str,
    launch_activity: str,
    logger: logging.Logger,
) -> bool:
    """Start the app's launcher activity with a fresh task; True on success.

    After a link was opened with CLEAR_TASK the app's task holds only that
    screen (e.g. a reel player); the launcher with CLEAR_TASK brings the home
    feed back. The app is not killed and its login stays.
    """

    try:
        execute(
            "mobile: startActivity",
            {
                "action": "android.intent.action.MAIN",
                "categories": "android.intent.category.LAUNCHER",
                "component": f"{package}/{launch_activity}",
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
        logger.debug("launcher restart failed for %s", package, exc_info=True)
        return False
    return True


def _open_in_link_activity(
    driver: Any,
    execute: Any,
    url: str,
    package: str,
    link_activity: str,
    logger: logging.Logger,
) -> bool:
    """Open *url* straight in the app's link handler (no "Open with" sheet).

    NEW_TASK|CLEAR_TASK replaces the app's screen stack, so an app already on
    its main screen cannot ignore the link (seen with Facebook's feed).
    """

    try:
        execute(
            "mobile: startActivity",
            {
                # "component" (-n) goes after the options; "intent" would be
                # first and make `am` ignore -a/-d/-f.
                "component": f"{package}/{link_activity}",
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
        logger.debug("link activity failed for %s", url, exc_info=True)
        return False
    return True


def open_url(
    driver: Any,
    url: str,
    package: str,
    logger: logging.Logger,
    app_label: str = "",
    link_activity: str = "",
) -> None:
    opened = False
    execute = getattr(driver, "execute_script", None)
    if callable(execute) and link_activity:
        opened = _open_in_link_activity(driver, execute, url, package, link_activity, logger)
    if callable(execute) and not opened:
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
                opened = True
                break
            except Exception as exc:
                if is_session_lost(exc):
                    raise SessionLostError(
                        "the Appium session for this phone has ended "
                        "(another client may have taken the phone); reconnect it"
                    ) from exc
                logger.debug("%s failed for %s", script, url, exc_info=True)

    if not opened:
        get = getattr(driver, "get", None)
        if callable(get):
            try:
                get(url)
                opened = True
            except Exception:
                logger.debug("driver.get failed for %s", url, exc_info=True)

    if not opened:
        raise PlatformAutomationError(
            f"Could not open {url!r} inside {package}. "
            "Use an app-link URL or a platform deep link."
        )
    if app_label:
        dismiss_app_chooser(driver, logger, app_label)


def is_result_candidate(element: Any) -> bool:
    try:
        if not element.is_displayed():
            return False
        class_name = (element.get_attribute("class") or "").lower()
        resource_id = (element.get_attribute("resource-id") or "").lower()
    except Exception:
        return False
    if "edittext" in class_name:
        return False
    hints = (
        "search_edit",
        "search_bar",
        "search_box",
        "search_field",
        "search_input",
    )
    return not any(hint in resource_id for hint in hints)


def wait_for_result(
    driver: Any, locators: Sequence[Locator], username: str, timeout: float
) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        for by, value in locators:
            try:
                elements = driver.find_elements(by, value)
            except Exception:
                continue
            for element in elements:
                if is_result_candidate(element):
                    return element
        if time.monotonic() >= deadline:
            raise PlatformAutomationError(
                f"Timed out after {timeout:.0f}s waiting for a search result "
                f"matching {username!r}"
            )
        time.sleep(POLL_INTERVAL)


def wait_for_follow_state(
    driver: Any,
    follow_locators: Sequence[Locator],
    following_locators: Sequence[Locator],
    username: str,
    timeout: float,
) -> Tuple[Any, bool]:
    deadline = time.monotonic() + timeout
    while True:
        following = find_displayed(driver, following_locators)
        if following is not None:
            return following, True
        follow = find_displayed(driver, follow_locators)
        if follow is not None:
            return follow, False
        if time.monotonic() >= deadline:
            raise PlatformAutomationError(
                f"Timed out after {timeout:.0f}s waiting for the Follow button "
                f"on {username!r}"
            )
        time.sleep(POLL_INTERVAL)


def tap_optional(
    driver: Any,
    locators: Sequence[Locator],
    timeout: float,
    logger: logging.Logger,
) -> Any:
    try:
        element = wait_for_any(driver, locators, timeout, "optional tab")
    except PlatformAutomationError:
        logger.debug("Optional element not found; continuing")
        return None
    try:
        element.click()
    except Exception:
        logger.debug("Optional element could not be tapped", exc_info=True)
        return None
    return element


def submit(driver: Any, locators: Sequence[Locator], logger: logging.Logger) -> str:
    button = find_displayed(driver, locators)
    if button is not None:
        button.click()
        return element_text(button)

    execute = getattr(driver, "execute_script", None)
    if callable(execute):
        try:
            execute("mobile: performEditorAction", {"action": "send"})
            return "IME_SEND"
        except Exception:
            logger.debug(
                "mobile: performEditorAction failed; pressing Enter",
                exc_info=True,
            )
    driver.press_keycode(KEYCODE_ENTER)
    return "ENTER"


class PlatformAdapter:
    """Default Appium flows driven by per-platform locator lists."""

    info = PlatformInfo("base", "Base", "", {})
    search_submit_with_enter = True
    post_max_chars = 5000
    comment_max_chars = 8000
    #: Deep links that open the platform's home feed, most reliable first.
    #: Used by :meth:`go_home` after an action so the phone is left on the
    #: home screen. Verified for Facebook (``fb://feed``); the other adapters
    #: fall back to simply activating the app when a link is not handled.
    home_links: Tuple[str, ...] = ()
    #: App activity that handles shared links (e.g. ".IntentUriHandler");
    #: when set, links open straight in it instead of a generic VIEW intent.
    link_activity: str = ""
    #: Launcher activity (e.g. ".LoginActivity"). When set, "go home" starts it
    #: with CLEAR_TASK, so a task left holding only a post/reel is replaced by
    #: the home feed (the home deep link does not leave a reel player).
    launch_activity: str = ""
    #: Actions that accept ``dry_run=True`` (type and check, never send).
    dry_run_actions: Tuple[str, ...] = ()
    #: True when :meth:`read_account` can report the signed-in profile.
    can_read_account: bool = False
    #: Other package names of the same app (regional builds), used to open
    #: and close it on phones that do not have ``info.package``.
    alt_packages: Tuple[str, ...] = ()
    #: How :func:`human_activity.human_browse` moves through the app:
    #: ``"feed"`` (scroll and read) or ``"video"`` (one video per swipe).
    browse_style: str = "feed"
    #: Re-check the screen after comment/like/save and fail when the action
    #: did not register. Only enable it once the platform's "done" labels
    #: (liked_locators, saved_locators, comment list) are verified on a phone.
    verify_actions: bool = False
    #: Longest wait for that confirmation (capped by the action timeout).
    verify_timeout: float = 8.0

    def read_account(self, driver: Any, **kwargs: Any) -> Any:
        """Return the signed-in profile (read-only); unsupported by default."""

        raise NotImplementedError(f"{self.label} cannot read the signed-in account")

    # -- metadata ------------------------------------------------------
    @property
    def key(self) -> str:
        return self.info.key

    @property
    def label(self) -> str:
        return self.info.label

    def supports(self, action: str) -> bool:
        return self.info.supports(action)

    def required_fields(self, action: str) -> Tuple[str, ...]:
        return self.info.required_fields(action)

    def go_home(
        self,
        driver: Any,
        *,
        timeout: float = 10.0,
        logger: Optional[logging.Logger] = None,
    ) -> bool:
        """Bring the app back to its home feed; best effort, never raises.

        Called by the dashboard after every action (follow/post/comment/like/
        save/report/switch) so the phone is left on the home screen instead of
        a post, comment box or profile. Returns ``True`` when the deep link or
        the app activation worked.
        """

        log = logger or logging.getLogger(f"{self.key}.actions")
        opened = False
        execute = getattr(driver, "execute_script", None)
        if callable(execute) and self.launch_activity:
            opened = restart_on_launcher(
                driver, execute, self.info.package, self.launch_activity, log
            )
        if callable(execute) and not opened:
            for link in self.home_links:
                try:
                    execute(
                        "mobile: deepLink",
                        {
                            "url": link,
                            "package": self.info.package,
                            "waitForLaunch": True,
                        },
                    )
                except Exception:
                    log.debug("Deep link %s failed", link, exc_info=True)
                    continue
                opened = True
                break

        if not opened:
            activate = getattr(driver, "activate_app", None)
            if not callable(activate):
                return False
            try:
                activate(self.info.package)
            except Exception:
                log.debug("activate_app(%s) failed", self.info.package, exc_info=True)
                return False

        try:
            wait_for_foreground(
                driver, self.info.package, min(timeout, 10.0), log
            )
        except Exception:
            log.debug("App did not confirm the foreground state", exc_info=True)
        return True

    def _require(self, action: str) -> None:
        if not self.supports(action):
            supported = ", ".join(sorted(self.info.actions))
            raise PlatformActionNotSupported(
                f"{self.label} does not support {action!r}. "
                f"Supported actions: {supported or 'none'}."
            )

    # -- actions -------------------------------------------------------
    def follow_user(
        self,
        driver: Any,
        username: str,
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> FollowResult:
        self._require("follow")
        target = normalize_username(username)
        timeout = validate_timeout(timeout)
        low, high = validate_delay_range(delay_range)
        log = logger or logging.getLogger(f"{self.key}.actions")

        try:
            self._activate(driver, timeout, log)
            pause(low, high, log, "opening the app")

            entry = wait_for_any(
                driver,
                self.search_entry_locators(),
                timeout,
                f"{self.label} search",
            )
            entry.click()
            pause(low, high, log, "opening search")

            box = wait_for_any(
                driver,
                self.search_box_locators(),
                timeout,
                f"{self.label} search box",
            )
            box.click()
            clear_field(box, log)
            humanize.human_type(box, target, logger=log)
            pause(low, high, log, "typing the username")

            if self.search_submit_with_enter:
                driver.press_keycode(KEYCODE_ENTER)
                pause(low, high, log, "submitting the search")

            tap_optional(
                driver,
                self.search_scope_locators(),
                min(timeout, OPTIONAL_TAB_TIMEOUT),
                log,
            )
            pause(low, high, log, "selecting the People tab")

            result = wait_for_result(
                driver,
                self.result_locators(target),
                target,
                timeout,
            )
            result.click()
            pause(low, high, log, "opening the profile")

            button, already_following = wait_for_follow_state(
                driver,
                self.follow_locators(),
                self.following_locators(),
                target,
                timeout,
            )
            button_text = element_text(button)
            if already_following:
                return FollowResult(
                    target, STATUS_ALREADY_FOLLOWING, button_text
                )

            button.click()
            pause(low, high, log, "pressing Follow")
            return FollowResult(target, STATUS_FOLLOWED, button_text)
        except (PlatformActionNotSupported, PlatformAutomationError):
            raise
        except Exception as exc:
            raise PlatformAutomationError(
                f"{self.label} follow_user({target!r}) failed: {exc}"
            ) from exc

    def create_post(
        self,
        driver: Any,
        text: str,
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> PostResult:
        self._require("post")
        post_text = normalize_text(text, "post_text", self.post_max_chars)
        timeout = validate_timeout(timeout)
        low, high = validate_delay_range(delay_range)
        log = logger or logging.getLogger(f"{self.key}.actions")

        try:
            self._activate(driver, timeout, log)
            pause(low, high, log, "opening the app")

            composer = wait_for_any(
                driver,
                self.composer_locators(),
                timeout,
                f"{self.label} composer",
            )
            composer.click()
            pause(low, high, log, "opening the composer")

            editor = wait_for_any(
                driver,
                self.post_editor_locators(),
                timeout,
                f"{self.label} post editor",
            )
            editor.click()
            clear_field(editor, log)
            humanize.human_type(editor, post_text, logger=log)
            pause(low, high, log, "typing the post")

            hide_keyboard(driver, log)
            button_text = submit(driver, self.post_submit_locators(), log)
            pause(low, high, log, "pressing Post")
            return PostResult(post_text, STATUS_POSTED, button_text)
        except (PlatformActionNotSupported, PlatformAutomationError):
            raise
        except Exception as exc:
            raise PlatformAutomationError(
                f"{self.label} create_post failed: {exc}"
            ) from exc

    def comment_on_post(
        self,
        driver: Any,
        url: str,
        text: str,
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> CommentResult:
        self._require("comment")
        target_url = normalize_url(url)
        comment_text = normalize_text(
            text, "comment_text", self.comment_max_chars
        )
        timeout = validate_timeout(timeout)
        low, high = validate_delay_range(delay_range)
        log = logger or logging.getLogger(f"{self.key}.actions")

        try:
            open_url(driver, target_url, self.info.package, log, self.info.label, self.link_activity)
            wait_for_foreground(driver, self.info.package, timeout, log)
            pause(low, high, log, "opening the post")
            self.ensure_post_opened(driver, log)

            editor = find_displayed(driver, self.comment_editor_locators())
            if editor is None:
                button = wait_for_any(
                    driver,
                    self.comment_button_locators(),
                    timeout,
                    f"{self.label} comment button",
                )
                button.click()
                pause(low, high, log, "opening the comment box")
                editor = wait_for_any(
                    driver,
                    self.comment_editor_locators(),
                    timeout,
                    f"{self.label} comment editor",
                )

            editor.click()
            clear_field(editor, log)
            humanize.human_type(editor, comment_text, logger=log)
            pause(low, high, log, "typing the comment")

            button_text = submit(
                driver, self.comment_submit_locators(), log
            )
            if self.verify_actions:
                self._confirm_comment(driver, editor, comment_text, timeout, log)
            pause(low, high, log, "sending the comment")
            return CommentResult(
                target_url, comment_text, STATUS_COMMENTED, button_text
            )
        except (PlatformActionNotSupported, PlatformAutomationError):
            raise
        except Exception as exc:
            raise PlatformAutomationError(
                f"{self.label} comment_on_post({target_url!r}) failed: {exc}"
            ) from exc

    def like_post(
        self,
        driver: Any,
        url: str,
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> EngagementResult:
        self._require("like")
        target_url = normalize_url(url)
        timeout = validate_timeout(timeout)
        low, high = validate_delay_range(delay_range)
        log = logger or logging.getLogger(f"{self.key}.actions")
        try:
            open_url(driver, target_url, self.info.package, log, self.info.label, self.link_activity)
            wait_for_foreground(driver, self.info.package, timeout, log)
            pause(low, high, log, "opening the post")
            self.ensure_post_opened(driver, log)
            # Checked before the like button: a pressed button keeps the same
            # label ("Tombol Suka, ditekan…" vs "Tombol suka…"), so clicking it
            # again would silently *un*like the post while reporting success.
            # Polled so a slow reel player still gets the chance to render the
            # action rail before the action is declared failed.
            deadline = time.monotonic() + timeout
            while True:
                already = find_displayed(driver, self.liked_locators())
                if already is not None:
                    return EngagementResult(
                        target_url, "like", "already_liked", element_text(already)
                    )
                button = find_displayed(driver, self.like_locators())
                if button is not None:
                    if self.liked_by_look(driver, button):
                        # Same label in both states (Instagram Reels): only
                        # the icon tells, and a tap would unlike the post
                        return EngagementResult(
                            target_url, "like", "already_liked",
                            element_text(button),
                        )
                    break
                if time.monotonic() >= deadline:
                    raise PlatformAutomationError("Like button not found")
                time.sleep(POLL_INTERVAL)
            button.click()
            if self.verify_actions:
                self._confirm_liked(driver, timeout)
            pause(low, high, log, "liking the post")
            return EngagementResult(
                target_url, "like", STATUS_LIKED, element_text(button)
            )
        except (PlatformActionNotSupported, PlatformAutomationError):
            raise
        except Exception as exc:
            raise PlatformAutomationError(
                f"{self.label} like_post({target_url!r}) failed: {exc}"
            ) from exc

    def save_post(
        self,
        driver: Any,
        url: str,
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> EngagementResult:
        self._require("save")
        target_url = normalize_url(url)
        timeout = validate_timeout(timeout)
        low, high = validate_delay_range(delay_range)
        log = logger or logging.getLogger(f"{self.key}.actions")
        try:
            open_url(driver, target_url, self.info.package, log, self.info.label, self.link_activity)
            wait_for_foreground(driver, self.info.package, timeout, log)
            pause(low, high, log, "opening the post")
            self.ensure_post_opened(driver, log)
            button = find_displayed(driver, self.save_locators())
            if button is None:
                already = find_displayed(driver, self.saved_locators())
                if already is not None:
                    return EngagementResult(
                        target_url, "save", "already_saved", element_text(already)
                    )
                raise PlatformAutomationError("Save button not found")
            button.click()
            if self.verify_actions:
                self._confirm_state(
                    driver, self.saved_locators(), timeout,
                    "the save did not register (the button still shows "
                    "the post as not saved)",
                )
            pause(low, high, log, "saving the post")
            return EngagementResult(
                target_url, "save", STATUS_SAVED, element_text(button)
            )
        except (PlatformActionNotSupported, PlatformAutomationError):
            raise
        except Exception as exc:
            raise PlatformAutomationError(
                f"{self.label} save_post({target_url!r}) failed: {exc}"
            ) from exc

    def reply_to_post(
        self,
        driver: Any,
        url: str,
        text: str,
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> EngagementResult:
        """Deprecated alias for :meth:`comment_on_post`.

        Semua adapter mengirim balasan lewat kotak komentar yang sama, jadi
        "reply" tidak lagi ditawarkan sebagai aksi terpisah di dashboard.
        Metode ini dipertahankan supaya skrip lama tetap berjalan.
        """

        result = self.comment_on_post(
            driver,
            url,
            text,
            delay_range=delay_range,
            timeout=timeout,
            logger=logger,
        )
        return EngagementResult(
            result.target_url, "reply", STATUS_REPLIED, result.button_text
        )

    def report_post(
        self,
        driver: Any,
        url: str,
        reason: str = "spam",
        *,
        delay_range: Sequence[float] = DEFAULT_DELAY_RANGE,
        timeout: float = 20.0,
        logger: Optional[logging.Logger] = None,
    ) -> EngagementResult:
        """Report a post. Only platforms with a dedicated flow implement this."""

        raise PlatformActionNotSupported(
            f"{self.label} does not support 'report'"
        )

    # -- helpers -------------------------------------------------------
    def _activate(
        self, driver: Any, timeout: float, logger: logging.Logger
    ) -> None:
        driver.activate_app(self.info.package)
        wait_for_foreground(driver, self.info.package, timeout, logger)

    def _confirm_state(
        self,
        driver: Any,
        locators: Sequence[Locator],
        timeout: float,
        problem: str,
    ) -> None:
        """Wait until *locators* show the "done" state, else fail."""
        try:
            wait_for_any(
                driver, locators, min(timeout, self.verify_timeout), problem
            )
        except PlatformAutomationError:
            raise PlatformAutomationError(f"{self.label}: {problem}") from None

    def _confirm_liked(self, driver: Any, timeout: float) -> None:
        """Wait for a "liked" label or, failing that, a liked-looking icon."""
        deadline = time.monotonic() + min(timeout, self.verify_timeout)
        while True:
            if find_displayed(driver, self.liked_locators()) is not None:
                return
            button = find_displayed(driver, self.like_locators())
            if button is not None and self.liked_by_look(driver, button):
                return
            if time.monotonic() >= deadline:
                raise PlatformAutomationError(
                    f"{self.label}: the like did not register (the button "
                    "still shows the post as not liked)"
                )
            time.sleep(POLL_INTERVAL)

    def liked_by_look(self, driver: Any, button: Any) -> Optional[bool]:
        """Whether *button* looks pressed when its label cannot tell.

        ``None`` means unknown (the default); platforms whose like button
        keeps one label in both states override this.
        """
        return None

    def _confirm_comment(
        self,
        driver: Any,
        editor: Any,
        text: str,
        timeout: float,
        logger: logging.Logger,
    ) -> None:
        """Wait until the composer is emptied and the comment is listed.

        Long comments are shortened in the list ("... more"), so only the
        start of the first line is matched. The composer itself is skipped,
        otherwise unsent text would count as posted.
        """
        snippet = text.strip().splitlines()[0][:30].strip()
        editor_id = _attribute(editor, "resource-id")
        deadline = time.monotonic() + min(timeout, self.verify_timeout)
        in_box = True
        while True:
            in_box = snippet in _attribute(editor, "text")
            if not in_box and self._comment_listed(driver, snippet, editor_id):
                logger.info("%s: comment is visible on the post", self.label)
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(POLL_INTERVAL)
        if in_box:
            problem = "the comment was not sent (the text is still in the comment box)"
        else:
            problem = "the comment does not appear on the post after sending"
        raise PlatformAutomationError(f"{self.label}: {problem}")

    @staticmethod
    def _comment_listed(driver: Any, snippet: str, editor_id: str) -> bool:
        for by, value in contains_locators(snippet):
            try:
                elements = driver.find_elements(by, value)
            except Exception:
                continue
            for element in elements:
                if editor_id and _attribute(element, "resource-id") == editor_id:
                    continue
                try:
                    if element.is_displayed():
                        return True
                except Exception:
                    continue
        return False

    def ensure_post_opened(self, driver: Any, logger: logging.Logger) -> None:
        """Fail when the link landed somewhere other than the post.

        Without this check a link the app does not understand leaves the
        home feed on screen, and the comment/like/save buttons found there
        belong to a random feed post. Platforms override it; the default
        trusts the link.
        """

    # -- locator defaults (override per platform) ----------------------
    def search_entry_locators(self) -> List[Locator]:
        return text_locators("Search", "Cari") + contains_locators(
            "Search", "Cari"
        )

    def search_box_locators(self) -> List[Locator]:
        return [
            (BY_CLASS_NAME, "android.widget.EditText"),
            (BY_XPATH, "//android.widget.EditText"),
        ]

    def search_scope_locators(self) -> List[Locator]:
        return []

    def result_locators(self, username: str) -> List[Locator]:
        return result_locators(username)

    def follow_locators(self) -> List[Locator]:
        return text_locators("Follow", "Ikuti")

    def following_locators(self) -> List[Locator]:
        return text_locators("Following", "Mengikuti")

    def composer_locators(self) -> List[Locator]:
        return text_locators(
            "Create", "Buat", "Compose", "Tulis", "Post", "Posting"
        )

    def post_editor_locators(self) -> List[Locator]:
        return self.search_box_locators()

    def post_submit_locators(self) -> List[Locator]:
        return text_locators("Post", "Posting")

    def comment_button_locators(self) -> List[Locator]:
        return text_locators("Comment", "Komentari", "Reply", "Balas")

    def comment_editor_locators(self) -> List[Locator]:
        return self.search_box_locators()

    def comment_submit_locators(self) -> List[Locator]:
        return text_locators("Post", "Posting", "Send", "Kirim")

    def like_locators(self) -> List[Locator]:
        return text_locators("Like", "Suka")

    def liked_locators(self) -> List[Locator]:
        return text_locators("Unlike", "Batal Suka", "Liked", "Disukai")

    def save_locators(self) -> List[Locator]:
        return text_locators("Save", "Simpan", "Bookmark", "Tandai")

    def saved_locators(self) -> List[Locator]:
        return text_locators("Saved", "Tersimpan", "Disimpan")
