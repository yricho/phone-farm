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


def human_type(
    element: Any,
    text: str,
    *,
    profile: Optional[TypingProfile] = None,
    rng: Optional[random.Random] = None,
    logger: Optional[logging.Logger] = None,
) -> int:
    """Type *text* into *element* in human-like word chunks.

    The text is sent as tokens (a word plus its trailing space) so emoji and
    long words are not split mid-codepoint, with a randomised pause before each
    token and a longer one after punctuation.

    Returns the number of chunks sent (0 for empty text).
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

    sent = 0
    for token in tokens:
        _sleep_range(profile.key_delay, rng)
        try:
            element.send_keys(token)
        except Exception:
            log.debug(
                "human_type: send_keys(%r) failed; sending the rest at once",
                token,
                exc_info=True,
            )
            element.send_keys(text)
            return sent + 1
        sent += 1
        stripped = token.rstrip()
        if stripped and stripped[-1] in profile.punctuation:
            _sleep_range(profile.punctuation_pause, rng)
    return sent
