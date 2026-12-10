"""Exception hierarchy shared by the phone-farm automation modules."""

from __future__ import annotations

__all__ = [
    "AppiumNotInstalledError",
    "DeviceConnectionError",
    "DeviceNotConnectedError",
    "FacebookAutomationError",
    "PlatformActionNotSupported",
    "PlatformAutomationError",
    "SessionLostError",
    "SocialMediaBotError",
    "UnconfirmedActionError",
    "is_session_lost",
]


class SocialMediaBotError(Exception):
    """Base class for every error raised by the automation helpers."""


class AppiumNotInstalledError(SocialMediaBotError):
    """Raised when ``Appium-Python-Client`` is not installed in the environment."""


class DeviceConnectionError(SocialMediaBotError):
    """Raised when an Appium session cannot be created for a device."""


class DeviceNotConnectedError(SocialMediaBotError, KeyError):
    """Raised when a driver is requested for a device without an active session."""

    def __init__(self, udid: str) -> None:
        super().__init__(udid)
        self.udid = udid

    def __str__(self) -> str:
        return f"Device {self.udid!r} is not connected"


class PlatformAutomationError(SocialMediaBotError):
    """Raised when a platform UI step cannot be completed."""


class FacebookAutomationError(PlatformAutomationError):
    """Raised when a Facebook UI step cannot be completed."""


class UnconfirmedActionError(FacebookAutomationError):
    """The action was probably performed, but it could not be confirmed.

    Raised after a comment was sent but never showed up with the same text.
    Retrying would post it again, so bulk jobs never retry this error.
    """


class SessionLostError(PlatformAutomationError):
    """The phone's Appium session ended (e.g. another client took the phone).

    Nothing was done on the phone; reconnecting the device fixes it.
    """


#: Fragments of the errors Appium/Selenium raise for a session that is gone.
_SESSION_LOST_MARKERS = (
    "invalid session id",
    "session is either terminated or not started",
    "nosuchdrivererror",
)


def is_session_lost(exc: BaseException) -> bool:
    """True when *exc* says the Appium session no longer exists."""

    if type(exc).__name__ in {"InvalidSessionIdException", "NoSuchDriverException"}:
        return True
    text = str(exc).lower()
    return any(marker in text for marker in _SESSION_LOST_MARKERS)


class PlatformActionNotSupported(SocialMediaBotError):
    """Raised when a platform does not support the requested action."""
