"""Human-like browsing for one Appium driver.

The dashboard's **Aktivitas manusia** fast button runs :func:`human_browse` for
a fixed number of minutes so a farm phone keeps looking used while no action is
being automated. Only "safe" interactions are used:

- scroll the feed (up, sometimes back down),
- stop and watch the content for a while,
- occasionally press Android **Back** (and reopen the app if that closed it).

No random taps are performed, because a stray tap could like, follow or open
something by accident.
"""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

__all__ = ["DEFAULT_SECONDS", "human_browse"]

KEYCODE_HOME = 3

#: Default session length: 5 minutes, as asked for by the operator.
DEFAULT_SECONDS = 300.0
#: How often :func:`human_browse` checks the cancellation callback.
POLL_INTERVAL = 0.5
#: Fallback screen size when the driver cannot report it.
DEFAULT_SIZE = (1080, 2340)

#: Weighted random steps. Scrolls dominate; watching is the second most common.
_STEPS: Tuple[Tuple[str, float], ...] = (
    ("scroll", 0.60),
    ("watch", 0.22),
    ("scroll_back", 0.08),
    ("back", 0.10),
)

#: Full-screen video apps (TikTok, Reels): one swipe = next video, and people
#: mostly watch; going back up or pressing Back is rare.
_VIDEO_STEPS: Tuple[Tuple[str, float], ...] = (
    ("scroll", 0.55),
    ("watch", 0.37),
    ("scroll_back", 0.05),
    ("back", 0.03),
)

#: Seconds spent per step, by browsing style: (after a scroll, a watch, after Back).
_PACING: Dict[str, Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float]]] = {
    "feed": ((1.5, 6.5), (6.0, 18.0), (1.0, 3.5)),
    "video": ((4.0, 14.0), (8.0, 28.0), (1.0, 3.0)),
}
STYLES = tuple(_PACING)

Cancellable = Optional[Callable[[], bool]]


def _pick_step(rng: random.Random, steps: Sequence[Tuple[str, float]] = _STEPS) -> str:
    total = sum(weight for _, weight in steps)
    point = rng.uniform(0, total)
    upto = 0.0
    for name, weight in steps:
        upto += weight
        if point <= upto:
            return name
    return steps[0][0]


def _window_size(driver: Any) -> Tuple[int, int]:
    get_size = getattr(driver, "get_window_size", None)
    if callable(get_size):
        try:
            size = get_size()
            width = int(size.get("width", 0))
            height = int(size.get("height", 0))
            if width > 0 and height > 0:
                return width, height
        except Exception:
            pass
    return DEFAULT_SIZE


def _swipe(
    driver: Any,
    width: int,
    height: int,
    *,
    upward: bool,
    rng: random.Random,
    logger: logging.Logger,
) -> bool:
    """Scroll the feed by a random amount."""

    x = int(width * rng.uniform(0.45, 0.55))
    if upward:
        start_y = int(height * rng.uniform(0.68, 0.78))
        end_y = int(height * rng.uniform(0.24, 0.38))
    else:
        start_y = int(height * rng.uniform(0.30, 0.40))
        end_y = int(height * rng.uniform(0.66, 0.76))
    duration = int(rng.uniform(220, 700))

    swipe = getattr(driver, "swipe", None)
    if callable(swipe):
        try:
            swipe(x, start_y, x, end_y, duration)
            return True
        except Exception:
            logger.debug("driver.swipe failed", exc_info=True)

    execute = getattr(driver, "execute_script", None)
    if callable(execute):
        try:
            execute(
                "mobile: swipeGesture",
                {
                    "left": int(width * 0.25),
                    "top": min(start_y, end_y),
                    "width": int(width * 0.5),
                    "height": abs(end_y - start_y),
                    "direction": "up" if upward else "down",
                    "percent": 1.0,
                },
            )
            return True
        except Exception:
            logger.debug("mobile: swipeGesture failed", exc_info=True)
    return False


def _press_back(
    driver: Any, package: str, logger: logging.Logger
) -> bool:
    """Press Android Back and reopen the app if that dropped it to the launcher."""

    pressed = False
    back = getattr(driver, "back", None)
    if callable(back):
        try:
            back()
            pressed = True
        except Exception:
            logger.debug("driver.back() failed", exc_info=True)
    if not pressed:
        press_keycode = getattr(driver, "press_keycode", None)
        if callable(press_keycode):
            try:
                press_keycode(4)  # KEYCODE_BACK
                pressed = True
            except Exception:
                logger.debug("press_keycode(BACK) failed", exc_info=True)

    if pressed and package:
        query = getattr(driver, "query_app_state", None)
        activate = getattr(driver, "activate_app", None)
        if callable(query) and callable(activate):
            try:
                if query(package) != 4:  # not RUNNING_IN_FOREGROUND
                    activate(package)
                    logger.info("human activity: Back closed the app, reopening it")
                    time.sleep(2.0)
            except Exception:
                logger.debug("could not check/reactivate the app", exc_info=True)
    return pressed


def _at_root(driver: Any, root_activities: Sequence[str]) -> bool:
    """True when the current activity is a home/root screen.

    Pressing Back from the feed closes Facebook (and a cold start can land on
    the logged-out profile picker), so :func:`human_browse` scrolls instead.
    """

    if not root_activities:
        return False
    try:
        activity = str(getattr(driver, "current_activity", "") or "")
    except Exception:
        return False
    return any(activity.endswith(name) for name in root_activities)


def _sleep_unless_stopped(
    seconds: float, should_stop: Cancellable
) -> bool:
    """Sleep in small slices; return ``False`` when a stop was requested."""

    end = time.monotonic() + max(0.0, seconds)
    while True:
        if should_stop is not None and should_stop():
            return False
        remaining = end - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(POLL_INTERVAL, remaining))


def _go_home(driver: Any, logger: logging.Logger) -> bool:
    """Press HOME so the phone is left on its launcher. True when pressed."""

    press = getattr(driver, "press_keycode", None)
    if not callable(press):
        return False
    try:
        press(KEYCODE_HOME)
        return True
    except Exception:
        logger.debug("human activity: HOME key failed", exc_info=True)
        return False


def human_browse(
    driver: Any,
    *,
    seconds: float = DEFAULT_SECONDS,
    package: str = "",
    root_activities: Sequence[str] = (),
    should_stop: Cancellable = None,
    rng: Optional[random.Random] = None,
    logger: Optional[logging.Logger] = None,
    style: str = "feed",
    go_home_after: bool = True,
) -> Dict[str, Any]:
    """Scroll, watch and occasionally go Back for *seconds* of wall-clock time.

    Args:
        driver: Connected Appium ``WebDriver``.
        seconds: Session length; the loop always stops after this many seconds.
        package: App package used to reopen the app after a Back that closed
            it. Empty disables that recovery.
        root_activities: Activity names that count as the home screen; Back is
            skipped there and replaced by a scroll (keeps the app open).
        should_stop: Optional callback polled while scrolling/waiting; returning
            ``True`` ends the session early (dashboard cancel button).
        rng: Optional ``random.Random`` for deterministic tests.
        logger: Optional logger.
        style: ``"feed"`` (Facebook, Instagram, Threads, X: scroll and read)
            or ``"video"`` (TikTok: swipe to the next video, watch longer).
        go_home_after: Press HOME at the end (off between the apps of a
            mixed session, which opens the next app itself).

    Returns:
        ``{"seconds", "scrolls", "watches", "backs", "cancelled"}`` describing
        what happened, so the job message can report it.
    """

    if style not in _PACING:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    steps = _VIDEO_STEPS if style == "video" else _STEPS
    after_scroll, watch_for, after_back = _PACING[style]
    rng = rng or random.Random()
    log = logger or logging.getLogger(__name__)
    total = max(1.0, float(seconds))
    started = time.monotonic()
    deadline = started + total
    width, height = _window_size(driver)
    stats: Dict[str, Any] = {
        "seconds": 0.0,
        "scrolls": 0,
        "watches": 0,
        "backs": 0,
        "cancelled": False,
    }

    def remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    log.info("human activity: browsing for %.0fs (%s)", total, style)
    try:
        while time.monotonic() < deadline:
            if should_stop is not None and should_stop():
                stats["cancelled"] = True
                break
            step = _pick_step(rng, steps)
            if step in {"scroll", "scroll_back"}:
                _swipe(
                    driver,
                    width,
                    height,
                    upward=step == "scroll",
                    rng=rng,
                    logger=log,
                )
                stats["scrolls"] += 1
                # Reading/seeing the post before scrolling again.
                if not _sleep_unless_stopped(
                    min(rng.uniform(*after_scroll), remaining()), should_stop
                ):
                    stats["cancelled"] = True
                    break
            elif step == "watch":
                stats["watches"] += 1
                if not _sleep_unless_stopped(
                    min(rng.uniform(*watch_for), remaining()), should_stop
                ):
                    stats["cancelled"] = True
                    break
            else:  # back
                if _at_root(driver, root_activities):
                    # Already on the feed: Back would close the app.
                    _swipe(
                        driver,
                        width,
                        height,
                        upward=True,
                        rng=rng,
                        logger=log,
                    )
                    stats["scrolls"] += 1
                else:
                    _press_back(driver, package, log)
                    stats["backs"] += 1
                if not _sleep_unless_stopped(
                    min(rng.uniform(*after_back), remaining()), should_stop
                ):
                    stats["cancelled"] = True
                    break

    finally:
        # Always leave the phone on its home screen, even after an error
        # or a cancel, so the next job does not start inside the app.
        if go_home_after or stats["cancelled"]:
            _go_home(driver, log)

    stats["seconds"] = round(time.monotonic() - started, 1)
    log.info(
        "human activity: %.0fs, %d scroll(s), %d watch(es), %d back(s)%s",
        stats["seconds"],
        stats["scrolls"],
        stats["watches"],
        stats["backs"],
        " (cancelled)" if stats["cancelled"] else "",
    )
    return stats
