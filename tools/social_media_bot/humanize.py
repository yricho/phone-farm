"""Small "looks human" behaviours shared by the platform adapters.

The farm's weakest signal is text entry: typing a whole comment in one
``send_keys`` call is instant and perfectly regular. :func:`human_type` sends
the text in small word chunks with randomised pauses (longer after punctuation),
which is much closer to a person thumb-typing on a phone.

Delays are configurable so tests can run instantly and operators can disable
the behaviour when debugging::

    GADS_HUMAN_TYPING=off python dashboard.py
"""

from __future__ import annotations

import logging
import os
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Optional, Tuple

__all__ = ["PROFILE", "TypingProfile", "human_type", "set_profile"]

#: Pause between word chunks, in seconds.
DEFAULT_KEY_DELAY: Tuple[float, float] = (0.04, 0.16)
#: Extra pause after a chunk that ends a sentence/clause.
DEFAULT_PUNCTUATION_PAUSE: Tuple[float, float] = (0.15, 0.5)

_TOKEN = re.compile(r"\S+\s*")


@dataclass(frozen=True)
class TypingProfile:
    """Timing profile for :func:`human_type`."""

    key_delay: Tuple[float, float] = DEFAULT_KEY_DELAY
    punctuation_pause: Tuple[float, float] = DEFAULT_PUNCTUATION_PAUSE
    punctuation: str = ".,!?;:…"

    @property
    def is_instant(self) -> bool:
        return self.key_delay == (0.0, 0.0) and (
            self.punctuation_pause == (0.0, 0.0)
        )


def _profile_from_env() -> TypingProfile:
    value = os.environ.get("GADS_HUMAN_TYPING", "").strip().lower()
    if value in {"0", "off", "false", "no", "instant"}:
        return TypingProfile(
            key_delay=(0.0, 0.0), punctuation_pause=(0.0, 0.0)
        )
    return TypingProfile()


#: Active profile; tests replace it with the instant one.
PROFILE = _profile_from_env()


def set_profile(profile: TypingProfile) -> None:
    """Replace the module-wide typing profile (used by tests/embedders)."""

    global PROFILE
    PROFILE = profile


def _sleep_range(
    bounds: Tuple[float, float], rng: random.Random
) -> None:
    low, high = bounds
    if high <= 0:
        return
    time.sleep(rng.uniform(low, high))


def _read_text(element: Any) -> Optional[str]:
    try:
        value = element.get_attribute("text")
    except Exception:
        return None
    return None if value is None else str(value)


def human_type(
    element: Any,
    text: str,
    *,
    profile: Optional[TypingProfile] = None,
    rng: Optional[random.Random] = None,
    logger: Optional[logging.Logger] = None,
) -> int:
    """Type *text* into *element* in human-like word chunks.

    Some fields (e.g. Facebook's reel comment box, an AutoCompleteTextView)
    *replace* their content on every ``send_keys`` call instead of appending.
    Sending bare word chunks to such a field keeps only the last word. So after
    the first chunk the field is read back:

    * replaced -> each step sends the growing prefix (``"Ketawa "``,
      ``"Ketawa karena "``, ...), which types the same way and ends with the
      full text;
    * appended -> chunks are sent as-is;
    * unreadable -> typing stops with an error rather than guessing.

    A failed step is retried once with the same value (the prefix form is
    idempotent, so a retry cannot duplicate text) and then the error is raised.

    Returns the number of ``send_keys`` calls made (0 for empty text).
    """

    profile = profile or PROFILE
    rng = rng or random.Random()
    log = logger or logging.getLogger(__name__)
    if not text:
        return 0

    tokens = _TOKEN.findall(text) or [text]
    if profile.is_instant:
        element.send_keys(text)
        return 1

    def send(value: str) -> None:
        try:
            element.send_keys(value)
        except Exception:
            log.debug("human_type: send_keys(%r) failed; retrying once", value, exc_info=True)
            time.sleep(0.3)
            element.send_keys(value)

    def pause_after(token: str) -> None:
        stripped = token.rstrip()
        if stripped and stripped[-1] in profile.punctuation:
            _sleep_range(profile.punctuation_pause, rng)

    _sleep_range(profile.key_delay, rng)
    first = tokens[0]
    send(first)
    pause_after(first)
    calls = 1
    if len(tokens) == 1:
        return calls

    # Second chunk is sent as-is to tell the two field behaviours apart:
    # a replacing field keeps only it, an appending field keeps both.
    second = tokens[1]
    _sleep_range(profile.key_delay, rng)
    send(second)
    pause_after(second)
    calls += 1
    readback = _read_text(element)
    if readback is None:
        # Cannot tell whether the field replaces or appends: stop instead of
        # guessing, so a wrong or duplicated comment is never sent.
        raise RuntimeError("cannot read back the text field; typing stopped")
    if readback.rstrip() == second.rstrip():
        mode = "replace"
    elif readback.rstrip() == (first + second).rstrip():
        mode = "append"
    else:
        raise RuntimeError(f"unexpected field text {readback!r}; typing stopped")

    typed = first + second
    if mode == "replace":
        # Field holds only the last chunk: re-send the full prefix so it is
        # complete, then continue with growing prefixes.
        send(typed)
        calls += 1
    for token in tokens[2:]:
        _sleep_range(profile.key_delay, rng)
        if mode == "replace":
            typed += token
            send(typed)
        else:
            send(token)
        calls += 1
        pause_after(token)
    return calls
