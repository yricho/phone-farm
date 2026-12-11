#!/usr/bin/env python3

"""Local web dashboard for the SocialMediaBot phone farm.

Run it from the tool folder::

    python3 dashboard.py
    python3 dashboard.py --manifest rack-lab.json

If the manifest does not exist, the dashboard starts in setup mode; open the
dashboard and use **Setup rack → Scan ADB → Simpan & terapkan** to create it.

The server binds to ``127.0.0.1:8080`` by default and exposes a small JSON API
plus a static single-page UI (``dashboard_ui/``). Jobs (connect, disconnect and
Facebook actions) run on a background worker so HTTP requests stay responsive.
"""

from __future__ import annotations

import argparse
import hmac
import io
import itertools
import json
import logging
import os
import queue
import random
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from dataclasses import asdict, is_dataclass
from datetime import datetime
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import (
    Any,
    Callable,
    Deque,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

try:  # Optional: re-encode live screen frames as small JPEGs.
    from PIL import Image as _PILImage
except Exception:  # pragma: no cover - missing, or DLL blocked by policy
    _PILImage = None

try:  # Optional: decode H.264 from `adb screenrecord` (fast live screen).
    import av as _av
except Exception:  # pragma: no cover - not installed
    _av = None

try:  # Support both package and direct-script execution.
    from .console import configure_stdio
    from .errors import PlatformActionNotSupported, UnconfirmedActionError
    from .facebook import artifact_dir, comment_on_post, create_post, follow_user
    from .generate_rack import parse_adb_devices, run_adb
    from .human_activity import DEFAULT_SECONDS as HUMAN_ACTIVITY_SECONDS
    from .human_activity import human_browse
    from .platforms import PlatformAdapter, PlatformInfo, default_platforms
    from .post_generator import MAX_BATCH as MAX_GENERATED_TEXTS
    from .post_generator import PostTextGenerator
    from .post_variants import PostVariator, keeps_protected
    from .ai_text import API_KEY_ENV as AI_KEY_ENV
    from .ai_text import AiTextError
    from .ai_text import from_env as ai_text_from_env
    from .appium_manager import AppiumManagerError, AppiumServerManager
    from .rack import Rack, DeviceSpec, load_rack
    from .social_media_bot import DeviceNotConnectedError, SocialMediaBot
except ImportError:  # pragma: no cover - direct script execution
    from console import configure_stdio
    from errors import PlatformActionNotSupported, UnconfirmedActionError
    from facebook import artifact_dir, comment_on_post, create_post, follow_user
    from generate_rack import parse_adb_devices, run_adb
    from human_activity import DEFAULT_SECONDS as HUMAN_ACTIVITY_SECONDS
    from human_activity import human_browse
    from platforms import PlatformAdapter, PlatformInfo, default_platforms
    from post_generator import MAX_BATCH as MAX_GENERATED_TEXTS
    from post_generator import PostTextGenerator
    from post_variants import PostVariator, keeps_protected
    from ai_text import API_KEY_ENV as AI_KEY_ENV
    from ai_text import AiTextError
    from ai_text import from_env as ai_text_from_env
    from appium_manager import AppiumManagerError, AppiumServerManager
    from rack import Rack, DeviceSpec, load_rack
    from social_media_bot import DeviceNotConnectedError, SocialMediaBot

__all__ = [
    "ACTIONS",
    "DashboardServer",
    "DashboardState",
    "main",
]

LOGGER_NAME = "social_media_bot.dashboard"
STATIC_DIR = Path(__file__).resolve().parent / "dashboard_ui"
MAX_BODY_BYTES = 1_000_000
MAX_JOBS = 30
MAX_LOGS = 500
MAX_BULK_ITEMS = 200
MAX_BULK_INTERVAL = 300.0
MAX_BULK_RETRIES = 5
MAX_RACK_DEVICES = 64
MAX_SCHEDULE_AHEAD = 365 * 24 * 60 * 60
AUTH_COOKIE = "gads_auth"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

#: Longest per-device error shown inside a connect job message.
CONNECT_ERROR_LIMIT = 180
#: Seconds the ADB/Appium probe shown in /api/status is reused.
DEVICE_HEALTH_TTL = 5.0
#: Failure dumps that /api/artifacts/<name> may serve.
ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9_-]+-\d{8}-\d{6}\.(png|xml)$")
#: How long a "session restored" badge stays on a tile.
RECONNECT_BADGE_SECONDS = 10 * 60
#: Human activity platform value that hops between all installed apps.
HUMAN_MIX = "mix"
#: Seconds spent in one app before a mixed session moves to another.
HUMAN_MIX_STRETCH = (60.0, 180.0)
#: Appium servers started/restarted in parallel (each is a Node process that
#: needs a few seconds of CPU to boot; 20 at once slows every one down).
APPIUM_PARALLEL = 4
#: A server the auto mode started is not started again for this long, so a
#: server that crashes on boot does not loop.
APPIUM_AUTO_COOLDOWN = 90.0
#: First Appium port, and the UiAutomator2 systemPort range (one per phone).
DEFAULT_APPIUM_PORT = 4723
SYSTEM_PORT_BASE = 8200
SYSTEM_PORT_SPAN = 100
#: Hosts whose Appium servers run on this machine (and can be managed).
LOCAL_HOSTS = {"127.0.0.1", "localhost", "0.0.0.0", "::1"}


def _short_error(message: Optional[str], limit: int = CONNECT_ERROR_LIMIT) -> str:
    """Collapse a multi-line Appium error into one short line for job messages."""

    if not message:
        return "unknown error"
    text = " ".join(str(message).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _text_source_note(texts: Mapping[str, Tuple[str, str]], ai_note: str) -> str:
    """``" · teks: 1 asli, 3 AI, 1 cadangan (alasan)"`` for per-phone texts."""
    if not texts:
        return ""
    original = sum(1 for _text, source in texts.values() if source == "original")
    ai = sum(1 for _text, source in texts.values() if source == "ai")
    dummy = len(texts) - ai - original
    parts = [f"{original} asli"] if original else []
    if ai:
        parts.append(f"{ai} AI")
    if dummy:
        parts.append(f"{dummy} cadangan" + (f" ({ai_note})" if ai_note else ""))
    return " · teks: " + ", ".join(parts)


def _switch_active_note(action: str, devices: Dict[str, Any]) -> str:
    """``" · aktif: <account>"`` for switch jobs, empty for other actions."""

    if action != "switch":
        return ""
    names = sorted(
        {
            str((entry.get("result") or {}).get("to_account") or "")
            for entry in devices.values()
            if entry.get("ok")
        }
        - {""}
    )
    return f" · aktif: {', '.join(names)}" if names else ""


def _job_error_note(error: Any, limit: int = 500) -> str:
    """Shorten an action error but always keep its trailing UI dump path."""

    text = " ".join(str(error).split())
    marker = "UI dump:"
    if marker in text:
        head, tail = text.split(marker, 1)
        tail = marker + tail
        room = max(0, limit - len(tail))
        head = head.strip()
        if room <= 0 or not head:
            return tail[:limit]
        return f"{head[:room].rstrip()} … {tail}"[:limit]
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


#: Magic bytes every PNG frame starts with.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

#: JPEG start/end-of-image markers (used to split upstream MJPEG streams).
JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"

#: Consecutive adb failures before a stream pauses the local path.
ADB_MAX_FAILURES = 3
#: Seconds before a paused adb path (or a failed adb probe) is tried again.
ADB_RETRY_SECONDS = 30.0

#: Live screen frames are downscaled to this width (0 = keep device size).
DEFAULT_STREAM_MAX_WIDTH = 720
#: JPEG quality of the live screen frames (needs Pillow).
DEFAULT_STREAM_QUALITY = 70

#: Android keycode for the hardware mute toggle (fallback for remote devices).
KEYCODE_VOLUME_MUTE = 164
#: KEYCODE_HOME returns to the launcher after the platform apps are closed.
KEYCODE_HOME = 3
#: AudioManager stream id used for media playback.
AUDIO_STREAM_MUSIC = 3
#: ``volume is 7 in range [0..15]`` as printed by the adb volume helpers.
VOLUME_OUTPUT_PATTERN = re.compile(
    r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", re.IGNORECASE
)


def _validate_action_delay(
    delay_range: Optional[Sequence[float]],
) -> Optional[Tuple[float, float]]:
    """Validate an ``(min, max)`` action pause range in seconds."""

    if delay_range is None:
        return None
    try:
        low, high = delay_range
    except (TypeError, ValueError):
        raise ValueError(
            "action delay must be a (min, max) pair of seconds"
        ) from None
    low_value, high_value = float(low), float(high)
    if low_value < 0 or high_value < 0 or low_value > high_value:
        raise ValueError("action delay must satisfy 0 <= min <= max")
    return (low_value, high_value)


def _adb_shell(
    adb: str, udid: str, args: Sequence[str], *, timeout: float = 5.0
) -> Optional[str]:
    """Run ``adb -s <udid> shell <args>`` and return stdout.

    ``None`` means adb is missing, the device is not attached locally or the
    command failed, so callers can fall back to Appium.
    """

    try:
        result = subprocess.run(
            [adb, "-s", udid, "shell", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout or ""


def _read_media_volume(
    adb: str, udid: str
) -> Tuple[Optional[int], Optional[int]]:
    """Return ``(volume, max_volume)`` for the media stream, else ``(None, None)``."""

    for args in (
        [
            "cmd",
            "media_session",
            "volume",
            "--stream",
            str(AUDIO_STREAM_MUSIC),
            "--get",
        ],
        ["media", "volume", "--stream", str(AUDIO_STREAM_MUSIC), "--get"],
    ):
        output = _adb_shell(adb, udid, args)
        match = VOLUME_OUTPUT_PATTERN.search(output or "")
        if match:
            return int(match.group(1)), int(match.group(3))
    return None, None


def _write_media_volume(adb: str, udid: str, level: int) -> bool:
    """Set the media stream volume through adb; ``False`` when adb is unusable."""

    for args in (
        [
            "cmd",
            "media_session",
            "volume",
            "--stream",
            str(AUDIO_STREAM_MUSIC),
            "--set",
            str(level),
        ],
        [
            "media",
            "volume",
            "--stream",
            str(AUDIO_STREAM_MUSIC),
            "--set",
            str(level),
        ],
    ):
        if _adb_shell(adb, udid, args) is not None:
            return True
    return False


#: Phone settings that get in the way of automation, fixed on every connect:
#: (namespace, key, wanted value, what the operator sees in Settings).
#: Samsung "Perlindungan dari sentuhan tidak sengaja" (screen_off_pocket)
#: blocks every touch while the proximity sensor is covered (phones stacked
#: in a rack), so posts stop at "Apa yang Anda pikirkan?".
FARM_PHONE_SETTINGS: Tuple[Tuple[str, str, str, str], ...] = (
    ("system", "screen_off_pocket", "0", "Perlindungan dari sentuhan tidak sengaja"),
)


def prepare_phone(adb: str, udid: str) -> Dict[str, List[str]]:
    """Switch off :data:`FARM_PHONE_SETTINGS` on one adb-attached phone.

    A setting the phone does not have (``null``, e.g. not a Samsung) is left
    alone instead of being created. Returns the labels changed / skipped.
    """

    changed: List[str] = []
    skipped: List[str] = []
    for namespace, key, wanted, label in FARM_PHONE_SETTINGS:
        current = _adb_shell(adb, udid, ["settings", "get", namespace, key])
        value = (current or "").strip()
        if current is None or value in {"", "null"}:
            skipped.append(label)
            continue
        if value == wanted:
            continue
        if _adb_shell(adb, udid, ["settings", "put", namespace, key, wanted]) is not None:
            changed.append(label)
    return {"changed": changed, "skipped": skipped}


def set_media_muted(
    driver: Any,
    *,
    adb: str,
    udid: str,
    muted: bool,
    saved_volume: Optional[int],
) -> Dict[str, Any]:
    """Mute or unmute the device media audio.

    Devices attached to the dashboard host are muted by setting the media
    stream volume to 0 through adb and restored to the volume they had before.
    Remote devices (e.g. GADS providers) fall back to the Android volume-mute
    keycode through the Appium session.
    """

    if muted:
        current, maximum = _read_media_volume(adb, udid)
        if _write_media_volume(adb, udid, 0):
            return {
                "method": "adb",
                "volume": 0,
                "previous_volume": current,
                "max_volume": maximum,
            }
    else:
        restore = saved_volume
        if restore is None:
            _current, maximum = _read_media_volume(adb, udid)
            restore = max(1, (maximum or 15) // 2)
        if _write_media_volume(adb, udid, restore):
            return {"method": "adb", "volume": restore}

    press = getattr(driver, "press_keycode", None)
    if not callable(press):
        raise RuntimeError("driver does not support key presses")
    press(KEYCODE_VOLUME_MUTE)
    return {"method": "appium", "keycode": KEYCODE_VOLUME_MUTE}


def close_apps(driver: Any, packages: Sequence[str]) -> Dict[str, Any]:
    """Terminate *packages* on one device and report what happened.

    Uses the Appium ``terminateApp`` command (UiAutomator2 runs
    ``am force-stop`` under the hood) so it also works for remote GADS devices.
    Apps that are not installed or were not running are reported as skipped
    instead of failing the whole job, and the phone is left on its home screen.
    """

    closed: List[str] = []
    skipped: List[str] = []
    failed: Dict[str, str] = {}

    terminate = getattr(driver, "terminate_app", None)
    execute = getattr(driver, "execute_script", None)
    for package in packages:
        try:
            if callable(terminate):
                result = terminate(package)
            elif callable(execute):
                result = execute("mobile: terminateApp", {"appId": package})
            else:
                raise RuntimeError("driver does not support terminating apps")
        except Exception as exc:
            message = " ".join(str(exc).split())
            lowered = message.lower()
            if "not installed" in lowered or "unknown package" in lowered:
                skipped.append(package)
            else:
                failed[package] = message[:CONNECT_ERROR_LIMIT] or "terminate failed"
            continue
        if result is False:
            skipped.append(package)
        else:
            closed.append(package)

    home = getattr(driver, "press_keycode", None)
    if callable(home):
        try:
            home(KEYCODE_HOME)
        except Exception:
            pass

    return {"closed": closed, "skipped": skipped, "failed": failed}


#: Never force-stopped by "close all apps": the Appium/UiAutomator2 helpers on
#: the phone (stopping them ends the session).
PROTECTED_PACKAGE_PREFIXES = ("io.appium.",)
#: ``am force-stop`` calls per ``adb shell`` (keeps the command line short).
FORCE_STOP_CHUNK = 25


def close_all_apps(
    udid: str,
    *,
    adb: str = "adb",
    also: Sequence[str] = (),
    run: Callable[..., Any] = subprocess.run,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    """Force-stop every running user-facing app on one phone over adb.

    "User-facing" = installed third-party apps, apps in Recents and *also*
    (the platform apps): Samsung ships Facebook as a *system* app, so it is
    missing from ``pm list packages -3``. One ``adb shell`` collects all of
    that plus the running processes, keyboard and launcher; a second one
    force-stops the running ones (Appium helpers, keyboard and launcher are
    kept) and the phone is left on its home screen. Apps that are not
    running are skipped, so it stays fast with many phones.
    """

    probe = (
        "echo ==PKG; pm list packages -3; "
        "echo ==PS; (ps -A -o NAME= 2>/dev/null || ps); "
        "echo ==IME; settings get secure default_input_method; "
        "echo ==HOME; cmd package resolve-activity --brief "
        "-a android.intent.action.MAIN -c android.intent.category.HOME; "
        "echo ==RECENT; dumpsys activity recents | grep -o 'realActivity=[^ }]*'"
    )
    output = _adb_run_shell(run, adb, udid, probe, timeout)
    sections: Dict[str, List[str]] = {}
    current = ""
    for raw in output.splitlines():
        line = raw.strip()
        if line.startswith("==") and line[2:] in {"PKG", "PS", "IME", "HOME", "RECENT"}:
            current = line[2:]
            sections[current] = []
        elif line and current:
            sections[current].append(line)

    installed = [
        line.split(":", 1)[1] for line in sections.get("PKG", []) if line.startswith("package:")
    ]
    # "realActivity={com.facebook.katana/com.facebook.katana.X"
    recents = [
        line.split("=", 1)[1].lstrip("{").split("/")[0]
        for line in sections.get("RECENT", []) if "=" in line
    ]
    candidates = set(installed) | set(recents) | set(also)
    # Process names are "<package>" or "<package>:<service>" (last column)
    running = {line.split()[-1].split(":")[0] for line in sections.get("PS", [])}
    kept = set()
    for key in ("IME", "HOME"):
        for line in sections.get(key, []):
            if "/" in line:
                kept.add(line.split("/")[0].strip())
    targets: List[str] = []
    protected: List[str] = []
    for package in sorted(candidates):
        if not package or package not in running:
            continue
        if package in kept or package.startswith(PROTECTED_PACKAGE_PREFIXES):
            protected.append(package)
            continue
        targets.append(package)

    for start in range(0, len(targets), FORCE_STOP_CHUNK):
        chunk = targets[start:start + FORCE_STOP_CHUNK]
        _adb_run_shell(run, adb, udid, "; ".join(f"am force-stop {p}" for p in chunk), timeout)
    _adb_run_shell(run, adb, udid, f"input keyevent {KEYCODE_HOME}", timeout)
    return {"closed": targets, "kept": protected, "method": "adb"}


def _adb_run_shell(run: Callable[..., Any], adb: str, udid: str, script: str, timeout: float) -> str:
    """Run one ``adb shell`` script; raise with adb's message on failure."""
    try:
        result = run(
            [adb, "-s", udid, "shell", script],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"adb gagal: {exc}") from exc
    if result.returncode != 0:
        detail = " ".join((result.stderr or result.stdout or "").split())[:200]
        raise RuntimeError(f"adb gagal: {detail or result.returncode}")
    return result.stdout or ""


class RawFrame:
    """Uncompressed ``adb exec-out screencap`` frame (pixels + layout)."""

    __slots__ = ("width", "height", "rawmode", "data", "offset")

    def __init__(
        self, width: int, height: int, rawmode: str, data: bytes, offset: int
    ) -> None:
        self.width = width
        self.height = height
        self.rawmode = rawmode
        self.data = data
        self.offset = offset

    #: ``screencap`` pixel format id -> Pillow raw mode decoded into ``RGB``.
    RAWMODES = {1: "RGBX", 2: "RGBX", 5: "BGRX"}

    @classmethod
    def parse(cls, data: bytes) -> Optional["RawFrame"]:
        """Parse ``screencap`` output; ``None`` when the layout is unknown.

        The header is ``width, height, format`` (12 bytes) and newer Android
        versions append a colour-space word (16 bytes). The header size is
        derived from the payload length, so both layouts are accepted.
        """
        if len(data) < 12:
            return None
        width, height, pixel_format = struct.unpack_from("<III", data, 0)
        if not (0 < width <= 10000 and 0 < height <= 10000):
            return None
        header = len(data) - width * height * 4
        rawmode = cls.RAWMODES.get(pixel_format)
        if header not in (12, 16) or rawmode is None:
            return None
        return cls(width, height, rawmode, data, header)


#: A frame produced by a frame source: PNG/JPEG bytes or raw pixels.
FrameData = Union[bytes, RawFrame]


class FrameEncoder:
    """Shrink device frames into small JPEGs for the browser.

    A full-resolution PNG is 1-3 MB, while the live panel shows the screen at
    roughly 300-400 CSS pixels wide. Downscaling and re-encoding as JPEG cuts
    every frame to a few dozen KB, which is what makes the stream feel live
    (and keeps the browser from decoding megabyte PNGs several times a second).

    Pillow is optional: without it frames pass through untouched as PNG.
    """

    def __init__(
        self,
        max_width: int = DEFAULT_STREAM_MAX_WIDTH,
        quality: int = DEFAULT_STREAM_QUALITY,
    ) -> None:
        self.max_width = max(0, int(max_width))
        self.quality = min(95, max(10, int(quality)))

    @property
    def enabled(self) -> bool:
        """``True`` when Pillow is installed and frames are re-encoded."""
        return _PILImage is not None

    def encode(self, frame: FrameData) -> Tuple[bytes, str]:
        """Return ``(payload, content_type)`` for one frame."""
        if isinstance(frame, (bytes, bytearray)) and frame.startswith(JPEG_SOI):
            # Upstream MJPEG frames are already compressed and scaled
            return bytes(frame), "image/jpeg"
        if _PILImage is None:
            if isinstance(frame, RawFrame):
                raise ValueError("raw frames need Pillow")
            return bytes(frame), "image/png"
        try:
            image = self._open(frame)
            if self.max_width and image.width > self.max_width:
                height = max(1, round(image.height * self.max_width / image.width))
                image = image.resize(
                    (self.max_width, height), _PILImage.Resampling.BILINEAR
                )
            output = io.BytesIO()
            image.save(output, "JPEG", quality=self.quality)
            return output.getvalue(), "image/jpeg"
        except Exception:
            if isinstance(frame, RawFrame):
                raise
            # Unreadable/odd PNG: still show it rather than dropping the frame
            return bytes(frame), "image/png"

    @staticmethod
    def _open(frame: FrameData) -> Any:
        if isinstance(frame, RawFrame):
            pixels = memoryview(frame.data)[
                frame.offset : frame.offset + frame.width * frame.height * 4
            ]
            return _PILImage.frombuffer(
                "RGB", (frame.width, frame.height), pixels, "raw", frame.rawmode, 0, 1
            )
        image = _PILImage.open(io.BytesIO(frame))
        return image if image.mode == "RGB" else image.convert("RGB")


class AdbFrameGrabber:
    """Grab live frames with ``adb exec-out screencap``.

    Appium screenshots go through the UiAutomator2 server, so every frame costs
    a full hierarchy round-trip *and* competes with the automation commands.
    For devices attached to the dashboard host (USB phones, emulators) adb
    screencap is several times faster and completely out of Appium's way.

    Two capture formats exist: ``screencap -p`` makes the *phone* compress a
    full-resolution PNG (hundreds of ms of phone CPU), while plain
    ``screencap`` ships raw pixels (no encoding, but ~4 bytes per pixel over
    USB). Which one is faster depends on the device and the link, so when
    Pillow can decode raw frames the grabber times one capture of each and
    keeps the faster format.

    Devices that are not attached locally - e.g. GADS remote devices - fail the
    probe and fall back to the next frame source. Failures are not permanent:
    the probe is retried every :data:`ADB_RETRY_SECONDS`.
    """

    def __init__(
        self,
        udid: str,
        *,
        adb: str = "adb",
        timeout: float = 5.0,
        raw: Optional[bool] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.udid = udid
        self._adb = adb
        self._timeout = max(0.5, float(timeout))
        self._clock = clock
        self._available: Optional[bool] = None
        self._retry_at = 0.0
        self._failures = 0
        self._lock = threading.Lock()
        # None = not decided yet (benchmark), True/False = forced/decided
        self._raw: Optional[bool] = raw if _PILImage is not None else False
        self._timings: Dict[bool, float] = {}

    @property
    def available(self) -> bool:
        """``True`` when adb reports the device as locally attached."""
        with self._lock:
            if self._available is False and self._clock() >= self._retry_at:
                self._available = None  # retry a transient failure
            if self._available is None:
                self._available = self._probe()
                self._failures = 0
                if not self._available:
                    self._retry_at = self._clock() + ADB_RETRY_SECONDS
            return self._available

    @property
    def capture_format(self) -> str:
        """``raw``, ``png`` or ``auto`` (benchmark still running)."""
        if self._raw is None:
            return "auto"
        return "raw" if self._raw else "png"

    def _probe(self) -> bool:
        try:
            result = subprocess.run(
                [self._adb, "-s", self.udid, "get-state"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 and "device" in (result.stdout or "").strip()

    def capture(self) -> Optional[FrameData]:
        """Return one frame (PNG bytes or :class:`RawFrame`), else ``None``."""
        if not self.available:
            return None
        use_raw = self._next_format()
        started = self._clock()
        output = self._screencap(raw=use_raw)
        if output is None:
            return self._failed()
        if use_raw:
            frame: Optional[FrameData] = RawFrame.parse(output)
            if frame is None:
                # Unknown pixel layout: stick to PNG for this device
                self._raw = False
                return self._failed()
        elif output.startswith(PNG_SIGNATURE):
            frame = output
        else:
            return self._failed()
        self._record_timing(use_raw, self._clock() - started)
        self._failures = 0
        return frame

    def capture_png(self) -> Optional[bytes]:
        """Return one full-resolution PNG (snapshots), else ``None``."""
        if not self.available:
            return None
        output = self._screencap(raw=False)
        if output is None or not output.startswith(PNG_SIGNATURE):
            return None
        return output

    def _next_format(self) -> bool:
        if self._raw is not None:
            return self._raw
        # Benchmark: one raw capture, then one PNG capture
        return True not in self._timings

    def _record_timing(self, raw: bool, elapsed: float) -> None:
        if self._raw is not None:
            return
        self._timings[raw] = elapsed
        if len(self._timings) == 2:
            self._raw = self._timings[True] < self._timings[False]
            logging.getLogger(LOGGER_NAME).info(
                "Live screen %s uses adb %s frames (raw %.0f ms, png %.0f ms)",
                self.udid,
                "raw" if self._raw else "png",
                self._timings[True] * 1000,
                self._timings[False] * 1000,
            )

    def _screencap(self, *, raw: bool) -> Optional[bytes]:
        command = [self._adb, "-s", self.udid, "exec-out", "screencap"]
        if not raw:
            command.append("-p")
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0:
            return None
        return result.stdout or b""

    def _failed(self) -> None:
        """Pause the adb path after repeated failures (retried later)."""
        self._failures += 1
        if self._failures >= ADB_MAX_FAILURES:
            with self._lock:
                self._available = False
                self._retry_at = self._clock() + ADB_RETRY_SECONDS
        return None


class MjpegFrameSource:
    """Follow an upstream MJPEG stream and expose its latest JPEG frame.

    Meant for devices that are not attached to the dashboard host, e.g. the
    GADS provider endpoint ``/device/<udid>/android-stream-mjpeg``. Those
    frames are produced on the phone by a screen-capture service, so they do
    not touch UiAutomator2 at all and arrive far faster than Appium
    screenshots.

    The reader runs on its own daemon thread (started lazily on the first
    :meth:`capture`) and reconnects with a back-off. Frames are split on the
    JPEG start/end markers, so upstreams that omit ``Content-Length`` (GADS)
    work as well.
    """

    #: Drop a half-received frame once the buffer grows beyond this size.
    MAX_BUFFER = 8 * 1024 * 1024

    def __init__(
        self,
        url: str,
        *,
        headers: Optional[Mapping[str, str]] = None,
        stale_after: float = 5.0,
        opener: Optional[Callable[..., Any]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.url = url
        self._headers = dict(headers or {})
        self._stale_after = float(stale_after)
        self._opener = opener or urllib.request.urlopen
        self._clock = clock
        self._lock = threading.Lock()
        self._frame: Optional[bytes] = None
        self._frame_at = 0.0
        self._closed = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._response: Any = None

    def capture(self) -> Optional[bytes]:
        """Return the latest fresh frame, or ``None`` while none is available.

        The same ``bytes`` object is returned until a new frame arrives, so the
        caller can skip duplicates with an identity check.
        """
        self._ensure_started()
        with self._lock:
            if self._frame is None:
                return None
            if self._clock() - self._frame_at > self._stale_after:
                return None
            return self._frame

    def close(self) -> None:
        self._closed.set()
        response = self._response
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    def _ensure_started(self) -> None:
        if self._thread is not None or self._closed.is_set():
            return
        self._thread = threading.Thread(
            target=self._run, name="mjpeg-upstream", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        backoff = 1.0
        while not self._closed.is_set():
            try:
                request = urllib.request.Request(self.url, headers=self._headers)
                with self._opener(request, timeout=10) as response:
                    self._response = response
                    backoff = 1.0
                    self._read_frames(response)
            except Exception as exc:  # network, auth, upstream restart
                logging.getLogger(LOGGER_NAME).debug(
                    "MJPEG upstream %s failed: %s", self.url, exc
                )
            finally:
                self._response = None
            if self._closed.wait(backoff):
                return
            backoff = min(10.0, backoff * 2)

    def _read_frames(self, response: Any) -> None:
        read = getattr(response, "read1", None) or response.read
        buffer = bytearray()
        while not self._closed.is_set():
            chunk = read(65536)
            if not chunk:
                return
            buffer += chunk
            while True:
                start = buffer.find(JPEG_SOI)
                if start < 0:
                    del buffer[:-1]  # keep a possibly split marker byte
                    break
                end = buffer.find(JPEG_EOI, start + 2)
                if end < 0:
                    if start:
                        del buffer[:start]
                    if len(buffer) > self.MAX_BUFFER:
                        buffer.clear()
                    break
                frame = bytes(buffer[start : end + 2])
                del buffer[: end + 2]
                with self._lock:
                    self._frame = frame
                    self._frame_at = self._clock()


LOGIN_PAGE = """<!doctype html>
<html lang="id">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Login · SocialMediaBot</title>
  <style>
    :root { color-scheme: dark; }
    * { box-sizing: border-box; }
    body {
      display: grid;
      place-items: center;
      min-height: 100vh;
      margin: 0;
      background: #12100e;
      color: #f3eee5;
      font: 14px/1.5 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
    }
    main {
      width: min(360px, calc(100vw - 32px));
      padding: 22px;
      border: 1px solid #352f29;
      border-radius: 8px;
      background: #1b1815;
    }
    h1 { margin: 0 0 6px; font-size: 18px; }
    p { margin: 0 0 14px; color: #a79a89; }
    label { display: grid; gap: 6px; font-weight: 600; }
    input {
      width: 100%;
      padding: 9px 11px;
      border: 1px solid #5a4938;
      border-radius: 6px;
      background: #181410;
      color: inherit;
      font: inherit;
    }
    input:focus { outline: 2px solid rgba(217, 119, 46, 0.75); outline-offset: 1px; }
    button {
      width: 100%;
      margin-top: 12px;
      padding: 9px 11px;
      border: 1px solid #d9772e;
      border-radius: 6px;
      background: #d9772e;
      color: #1a120b;
      font: inherit;
      font-weight: 700;
      cursor: pointer;
    }
    .error { min-height: 20px; margin: 10px 0 0; color: #e08b82; font-size: 12px; }
  </style>
</head>
<body>
  <main>
    <h1>SocialMediaBot</h1>
    <p>Dashboard ini dilindungi token akses.</p>
    <form method="post" action="/login">
      <label>Token akses
        <input name="token" type="password" autocomplete="current-password" autofocus required>
      </label>
      <button type="submit">Masuk</button>
    </form>
    <p class="error" role="alert">%ERROR%</p>
  </main>
</body>
</html>
"""
DEFAULT_DAILY_LIMITS = {
    "follow": 30,
    "post": 10,
    "comment": 30,
    "like": 50,
    "save": 50,
    "report": 10,
}

#: Durasi default "Aktivitas manusia" (detik) dan batas amannya.
HUMAN_ACTIVITY_DEFAULT_MINUTES = HUMAN_ACTIVITY_SECONDS / 60.0
HUMAN_ACTIVITY_MAX_MINUTES = 60.0

#: Key names exposed by the live screen controls.
KEYCODES: Dict[str, int] = {
    "back": 4,
    "home": 3,
    "enter": 66,
    "delete": 67,
}

#: ``text_mode`` values accepted by ``submit_action``.
TEXT_MODES = ("same", "random", "vary")
#: Modes that give every phone its own text (post only).
PER_PHONE_TEXT_MODES = ("random", "vary")
#: Random post texts: seconds the AI may spend on one job before the rest of
#: the phones get offline texts, and texts asked for per AI request.
AI_TEXT_BUDGET = 75.0
AI_TEXT_BATCH = 5
#: "vary" mode remembers this many versions per text (and this many texts),
#: so separate single-phone jobs do not post the same version twice.
RECENT_VARIANTS = 200
RECENT_VARIANT_BASES = 20
#: Longest optional topic for random AI texts.
MAX_TOPIC_LENGTH = 200

#: Action name -> callable(driver, **params).
ACTIONS: Dict[str, Callable[..., Any]] = {
    "follow": follow_user,
    "post": create_post,
    "comment": comment_on_post,
}

ACTION_FIELDS: Dict[str, Sequence[str]] = {
    "follow": ("username",),
    "post": ("text",),
    "comment": ("url", "text"),
    "like": ("url",),
    "save": ("url",),
    "report": ("url", "reason"),
    "switch": ("account",),
}

#: Dashboard action key -> platform adapter method name.
ACTION_METHODS: Dict[str, str] = {
    "follow": "follow_user",
    "post": "create_post",
    "comment": "comment_on_post",
    "like": "like_post",
    "save": "save_post",
    "report": "report_post",
    "switch": "switch_account",
}


class ScreenrecordFrameSource:
    """Live frames from ``adb screenrecord`` decoded in-process with PyAV.

    ``screencap`` ships ~10 MB of raw pixels per frame (about 0.9 s over USB on
    a 1080p phone), so the live panel was limited to ~1 fps. ``screenrecord``
    streams compressed H.264 (~60 KB/s) and only emits frames when the screen
    changes. A reader thread feeds the bytes into a PyAV H.264 decoder and keeps
    the newest decoded frame; JPEG encoding happens lazily in :meth:`capture`,
    so frames that nobody displays are never encoded.

    ``screenrecord`` stops after its time limit, so the reader restarts it.
    Remote devices never produce output: after a few failed starts the source
    pauses for :data:`ADB_RETRY_SECONDS` and :meth:`capture` returns ``None``,
    letting the next frame source take over.
    """

    #: Width of the emitted JPEG; the live panel never shows more than this.
    WIDTH = 540
    #: Device-side encoder bit rate (bits/s); enough for a clean small preview.
    BIT_RATE = 2_000_000
    #: screenrecord time limit per run (the device caps it at 180 s).
    TIME_LIMIT = 170
    #: Failed starts in a row before the source pauses.
    MAX_START_FAILURES = 3
    CHUNK = 65536

    def __init__(
        self,
        udid: str,
        *,
        adb: str = "adb",
        quality: int = DEFAULT_STREAM_QUALITY,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.udid = udid
        self._adb = adb
        self._quality = quality
        self._clock = clock
        self._lock = threading.Lock()
        self._latest: Any = None
        self._latest_id = 0
        self._jpeg: Optional[bytes] = None
        self._jpeg_id = -1
        self._closed = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._retry_at = 0.0

    @staticmethod
    def available() -> bool:
        """True when PyAV (decoder) and Pillow (JPEG encoder) are installed."""
        return _av is not None and _PILImage is not None

    def capture(self) -> Optional[bytes]:
        """Latest frame as JPEG bytes (same object until a new frame)."""
        self._ensure_started()
        with self._lock:
            if self._latest is None:
                return None
            if self._jpeg_id == self._latest_id:
                return self._jpeg
            frame, frame_id = self._latest, self._latest_id
        jpeg = self._encode(frame)
        with self._lock:
            self._jpeg = jpeg
            self._jpeg_id = frame_id
        return jpeg

    def close(self) -> None:
        self._closed.set()
        self._kill()

    def _ensure_started(self) -> None:
        if self._thread is not None or self._closed.is_set():
            return
        if self._clock() < self._retry_at:
            return
        self._thread = threading.Thread(
            target=self._run, name=f"screenrecord-{self.udid}", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        failures = 0
        try:
            while not self._closed.is_set():
                if self._run_once():
                    failures = 0
                else:
                    failures += 1
                    if failures >= self.MAX_START_FAILURES:
                        self._retry_at = self._clock() + ADB_RETRY_SECONDS
                        return
                time.sleep(0.5)
        finally:
            self._kill()
            self._thread = None

    def _run_once(self) -> bool:
        """One screenrecord run; True when at least one frame was decoded."""
        command = [
            self._adb, "-s", self.udid, "exec-out", "screenrecord",
            "--output-format=h264",
            "--bit-rate", str(self.BIT_RATE),
            "--time-limit", str(self.TIME_LIMIT), "-",
        ]
        try:
            proc = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except OSError:
            return False
        self._proc = proc
        codec = _av.CodecContext.create("h264", "r")
        got = False
        try:
            while not self._closed.is_set():
                chunk = proc.stdout.read1(self.CHUNK)
                if not chunk:
                    break
                try:
                    for packet in codec.parse(chunk):
                        for frame in codec.decode(packet):
                            got = True
                            with self._lock:
                                self._latest = frame
                                self._latest_id += 1
                except Exception:
                    # Corrupt bytes (e.g. mid-GOP start): reset the decoder
                    codec = _av.CodecContext.create("h264", "r")
        finally:
            self._kill()
        return got

    def _encode(self, frame: Any) -> bytes:
        width = min(self.WIDTH, frame.width)
        height = max(2, round(frame.height * width / frame.width) // 2 * 2)
        image = frame.reformat(width=width, height=height, format="rgb24").to_image()
        output = io.BytesIO()
        image.save(output, "JPEG", quality=self._quality)
        return output.getvalue()

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass
        finally:
            if proc.stdout is not None:
                proc.stdout.close()


class _LegacyPlatform(PlatformAdapter):
    """Adapter used when tests/embedders inject a plain action mapping."""

    def __init__(
        self,
        handlers: Mapping[str, Callable[..., Any]],
        key: str = "facebook",
        label: str = "Facebook",
    ) -> None:
        actions = {
            action: ACTION_FIELDS[action]
            for action in handlers
            if action in ACTION_FIELDS
        }
        self.info = PlatformInfo(key, label, "legacy", actions)
        self._handlers = dict(handlers)

    def _call(self, action: str, driver: Any, **params: Any) -> Any:
        handler = self._handlers.get(action)
        if handler is None:
            raise PlatformActionNotSupported(
                f"{self.label} does not support {action!r}"
            )
        return handler(driver, **params)

    def follow_user(self, driver: Any, username: str, **kwargs: Any) -> Any:
        return self._call("follow", driver, username=username)

    def create_post(self, driver: Any, text: str, **kwargs: Any) -> Any:
        return self._call("post", driver, text=text)

    def comment_on_post(
        self, driver: Any, url: str, text: str, **kwargs: Any
    ) -> Any:
        return self._call("comment", driver, url=url, text=text)

    def reply_to_post(
        self, driver: Any, url: str, text: str, **kwargs: Any
    ) -> Any:
        return self._call("reply", driver, url=url, text=text)

    def switch_account(
        self, driver: Any, account: str = "next", **kwargs: Any
    ) -> Any:
        return self._call("switch", driver, account=account)

    def report_post(
        self, driver: Any, url: str, reason: str = "i_dont_like", **kwargs: Any
    ) -> Any:
        return self._call("report", driver, url=url, reason=reason)


class DashboardLogHandler(logging.Handler):
    """Copy log records into the dashboard's in-memory log buffer."""

    def __init__(self, state: "DashboardState") -> None:
        super().__init__()
        self._state = state

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - bad format strings
            return
        self._state._append_log(  # noqa: SLF001 - intentional internal hook
            {
                "ts": record.created,
                "level": record.levelname,
                "logger": record.name,
                "message": message,
            }
        )


class DeviceStream:
    """One shared capture loop feeding any number of MJPEG subscribers.

    Frames come from the first frame source that delivers one (adb, then an
    upstream MJPEG stream), falling back to an Appium screenshot. Each frame is
    re-encoded once by :class:`FrameEncoder` and shared by every viewer.
    """

    #: Poll period while following an upstream MJPEG stream (frames are pushed).
    MJPEG_POLL = 0.05
    #: Interval used when no viewer/CLI value is set: fast local paths vs Appium.
    AUTO_FAST_INTERVAL = 0.3
    AUTO_APPIUM_INTERVAL = 1.0

    def __init__(
        self,
        udid: str,
        get_driver: Callable[[], Any],
        interval: Optional[float] = None,
        sources: Sequence[Tuple[str, Any]] = (),
        encoder: Optional[FrameEncoder] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.udid = udid
        self._get_driver = get_driver
        self._base_interval = (
            None if interval is None else max(0.05, float(interval))
        )
        self._sources = list(sources)
        self._encoder = encoder or FrameEncoder()
        self._clock = clock
        self._condition = threading.Condition()
        self._subscribers = 0
        self._viewer_intervals: Dict[float, int] = {}
        self._frame: Optional[Tuple[bytes, str]] = None
        self._frame_id = 0
        self._closed = False
        self._failures = 0
        self._last_raw: Any = None
        self.source: Optional[str] = None
        self._fps = 0.0
        self._last_frame_at: Optional[float] = None
        self._thread = threading.Thread(
            target=self._capture_loop, name=f"screen-{udid}", daemon=True
        )

    @property
    def closed(self) -> bool:
        with self._condition:
            return self._closed

    @property
    def interval(self) -> float:
        """Current capture interval: the fastest viewer wins."""
        with self._condition:
            if self._viewer_intervals:
                return min(self._viewer_intervals)
            if self._base_interval is not None:
                return self._base_interval
            if self.source in (None, "appium"):
                return self.AUTO_APPIUM_INTERVAL
            return self.AUTO_FAST_INTERVAL

    def add_subscriber(self, interval: Optional[float] = None) -> None:
        with self._condition:
            self._subscribers += 1
            if interval is not None:
                self._viewer_intervals[interval] = (
                    self._viewer_intervals.get(interval, 0) + 1
                )

    def remove_subscriber(self, interval: Optional[float] = None) -> None:
        with self._condition:
            self._subscribers = max(0, self._subscribers - 1)
            if interval is not None and interval in self._viewer_intervals:
                self._viewer_intervals[interval] -= 1
                if self._viewer_intervals[interval] <= 0:
                    del self._viewer_intervals[interval]
            if self._subscribers == 0:
                self._closed = True
                self._condition.notify_all()

    def start(self) -> None:
        self._thread.start()

    def info(self) -> Dict[str, Any]:
        """Live stats for the dashboard (source, fps, frame size)."""
        interval = self.interval
        with self._condition:
            frame = self._frame
            return {
                "source": self.source,
                "fps": round(self._fps, 1),
                "interval": round(interval, 2),
                "viewers": self._subscribers,
                "content_type": frame[1] if frame else None,
                "frame_bytes": len(frame[0]) if frame else 0,
            }

    def latest_frame(self) -> Optional[Tuple[bytes, str]]:
        """Most recent encoded frame, or ``None`` before the first frame."""
        with self._condition:
            return self._frame

    def frame_items(self) -> Iterable[Tuple[bytes, str]]:
        """Yield ``(payload, content_type)``; returns when the stream closes."""
        last = -1
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._frame_id != last or self._closed, timeout=2.0
                )
                if self._frame_id == last:
                    if self._closed:
                        return
                    continue
                last = self._frame_id
                frame = self._frame
            if frame is not None:
                yield frame

    def frames(self) -> Iterable[bytes]:
        """Yield frame payloads only (see :meth:`frame_items`)."""
        for payload, _content_type in self.frame_items():
            yield payload

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        if (
            self._thread.is_alive()
            and threading.current_thread() is not self._thread
        ):
            self._thread.join(timeout=1.0)
        self._close_sources()

    def _close_sources(self) -> None:
        for _name, source in self._sources:
            close = getattr(source, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def _grab(self) -> Tuple[Optional[str], Any]:
        for name, source in self._sources:
            try:
                frame = source.capture()
            except Exception:  # a broken source must not kill the stream
                logging.getLogger(LOGGER_NAME).debug(
                    "%s frame source failed for %s", name, self.udid, exc_info=True
                )
                continue
            if frame is not None:
                return name, frame
        # Remote devices, no local/upstream source, or every source failed
        return "appium", self._get_driver().get_screenshot_as_png()

    def _capture_loop(self) -> None:
        try:
            while True:
                with self._condition:
                    if self._closed:
                        return
                started = self._clock()
                name: Optional[str] = None
                raw: Any = None
                encoded: Optional[Tuple[bytes, str]] = None
                try:
                    name, raw = self._grab()
                    # Upstream MJPEG hands back the same object until a new
                    # frame arrives; skip those instead of re-sending them
                    if raw is not None and not (
                        name in ("mjpeg", "screenrecord")
                        and raw is self._last_raw
                    ):
                        encoded = self._encoder.encode(raw)
                except Exception:  # device dropped or Appium is busy
                    self._failures += 1
                else:
                    self._failures = 0

                with self._condition:
                    if self._closed:
                        return
                    if name is not None:
                        self.source = name
                    if encoded is not None:
                        self._last_raw = raw
                        self._frame = encoded
                        self._frame_id += 1
                        self._update_fps(started)
                        self._condition.notify_all()
                    elif self._failures >= 5:
                        self._closed = True
                        self._condition.notify_all()
                        return

                # Pushed sources (MJPEG, screenrecord) are polled quickly; the
                # identity check above skips frames that have not changed.
                period = (
                    self.MJPEG_POLL
                    if name in ("mjpeg", "screenrecord")
                    else self.interval
                )
                elapsed = self._clock() - started
                time.sleep(max(0.02, period - elapsed))
        finally:
            self._close_sources()

    def _update_fps(self, now: float) -> None:
        if self._last_frame_at is not None:
            delta = now - self._last_frame_at
            if delta > 0:
                current = 1.0 / delta
                self._fps = current if not self._fps else self._fps * 0.7 + current * 0.3
        self._last_frame_at = now


class ScreenStreamManager:
    """Shares one capture loop per device between all connected viewers."""

    #: Accepted values for ``screen_source``.
    SOURCES = ("auto", "appium")

    def __init__(
        self,
        bot: Any,
        *,
        default_interval: Optional[float] = None,
        min_interval: float = 0.3,
        max_interval: float = 10.0,
        screen_source: str = "auto",
        adb: str = "adb",
        max_width: int = DEFAULT_STREAM_MAX_WIDTH,
        quality: int = DEFAULT_STREAM_QUALITY,
        mjpeg_url: Optional[str] = None,
        mjpeg_token: Optional[str] = None,
    ) -> None:
        self.bot = bot
        self.default_interval = (
            None if default_interval is None else float(default_interval)
        )
        self._min = float(min_interval)
        self._max = float(max_interval)
        self.screen_source = self._validate_source(screen_source)
        self._adb = adb
        self.encoder = FrameEncoder(max_width, quality)
        self.mjpeg_url = self._validate_mjpeg_url(mjpeg_url)
        self._mjpeg_token = mjpeg_token or None
        self._streams: Dict[str, DeviceStream] = {}
        self._grabbers: Dict[str, AdbFrameGrabber] = {}
        self._grabbers_lock = threading.Lock()
        self._lock = threading.Lock()

    @classmethod
    def _validate_source(cls, screen_source: str) -> str:
        value = str(screen_source or "auto").strip().lower()
        if value not in cls.SOURCES:
            raise ValueError(
                f"screen_source must be one of {', '.join(cls.SOURCES)}, "
                f"got {screen_source!r}"
            )
        return value

    @staticmethod
    def _validate_mjpeg_url(url: Optional[str]) -> Optional[str]:
        value = (url or "").strip()
        if not value:
            return None
        if "{udid}" not in value:
            raise ValueError("mjpeg_url must contain the {udid} placeholder")
        if urlparse(value.replace("{udid}", "x")).scheme not in {"http", "https"}:
            raise ValueError("mjpeg_url must be an http(s) URL")
        return value

    @property
    def adb(self) -> str:
        """Path to the adb executable used for local device helpers."""

        return self._adb

    def clamp_interval(self, interval: Any) -> Optional[float]:
        if interval is None or interval == "":
            return self.default_interval
        try:
            value = float(interval)
        except (TypeError, ValueError):
            return self.default_interval
        if value != value:  # NaN
            return self.default_interval
        return max(self._min, min(self._max, value))

    def acquire(self, udid: str, interval: Any = None) -> DeviceStream:
        """Join (or start) the shared stream of *udid*.

        Pass the same *interval* to :meth:`release`. When viewers ask for
        different intervals the fastest one is used.
        """
        viewer_interval = self._viewer_interval(interval)
        with self._lock:
            stream = self._streams.get(udid)
            if stream is None or stream.closed:
                self.bot.get_driver(udid)  # raises when the device is offline
                base = self.default_interval
                stream = DeviceStream(
                    udid,
                    lambda: self.bot.get_driver(udid),
                    None if base is None else self.clamp_interval(base),
                    sources=self._frame_sources_for(udid),
                    encoder=self.encoder,
                )
                stream.add_subscriber(viewer_interval)
                stream.start()
                self._streams[udid] = stream
            else:
                stream.add_subscriber(viewer_interval)
            return stream

    def _viewer_interval(self, interval: Any) -> Optional[float]:
        """Clamp an explicit per-viewer interval; ``None`` keeps the default."""
        if interval is None or interval == "":
            return None
        try:
            value = float(interval)
        except (TypeError, ValueError):
            return None
        if value != value:
            return None
        return max(self._min, min(self._max, value))

    def _grabber(self, udid: str) -> AdbFrameGrabber:
        # Own lock: acquire() calls this while holding self._lock
        with self._grabbers_lock:
            grabber = self._grabbers.get(udid)
            if grabber is None:
                grabber = AdbFrameGrabber(udid, adb=self._adb)
                self._grabbers[udid] = grabber
            return grabber

    def _frame_sources_for(self, udid: str) -> List[Tuple[str, Any]]:
        """Ordered frame sources tried before falling back to Appium."""
        if self.screen_source != "auto":
            return []
        # The adb probe runs lazily inside the stream thread, so opening a live
        # view never blocks on adb (remote GADS devices are not attached).
        sources: List[Tuple[str, Any]] = []
        if ScreenrecordFrameSource.available():
            # Continuous H.264 stream: the fastest source once it has a frame
            sources.append(("screenrecord", ScreenrecordFrameSource(udid, adb=self._adb)))
        sources.append(("adb", self._grabber(udid)))
        if self.mjpeg_url:
            headers = {}
            if self._mjpeg_token:
                headers["Authorization"] = f"Bearer {self._mjpeg_token}"
            url = self.mjpeg_url.replace("{udid}", quote(udid, safe=""))
            sources.append(("mjpeg", MjpegFrameSource(url, headers=headers)))
        return sources

    def snapshot(self, udid: str) -> bytes:
        """Full-resolution PNG of *udid*: adb when attached, else Appium.

        Raises:
            DeviceNotConnectedError: If the device has no Appium session.
        """
        driver = self.bot.get_driver(udid)
        if self.screen_source == "auto":
            frame = self._grabber(udid).capture_png()
            if frame is not None:
                return frame
        return driver.get_screenshot_as_png()

    def thumbnail(self, udid: str) -> Tuple[bytes, str]:
        """Return one downscaled ``(payload, content_type)`` frame of *udid*.

        Grid views poll this instead of opening one MJPEG connection per tile:
        browsers cap HTTP/1.1 connections per host, so dozens of long-lived
        streams would queue forever. The latest frame of an active stream is
        reused, otherwise a fresh screenshot is captured and encoded.
        """
        with self._lock:
            stream = self._streams.get(udid)
        if stream is not None and not stream.closed:
            frame = stream.latest_frame()
            if frame is not None:
                return frame
        return self.encoder.encode(self.snapshot(udid))

    def stream_info(self, udid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            stream = self._streams.get(udid)
        if stream is None or stream.closed:
            return None
        return stream.info()

    def release(self, stream: DeviceStream, interval: Any = None) -> None:
        viewer_interval = self._viewer_interval(interval)
        with self._lock:
            stream.remove_subscriber(viewer_interval)
            if stream.closed and self._streams.get(stream.udid) is stream:
                self._streams.pop(stream.udid, None)

    def close_all(self) -> None:
        with self._lock:
            streams = list(self._streams.values())
            self._streams.clear()
        for stream in streams:
            stream.close()

    def close_device(self, udid: str) -> None:
        """Stop the live stream of one phone (its session is going away)."""
        with self._lock:
            stream = self._streams.pop(udid, None)
        if stream is not None:
            stream.close()

    def set_bot(self, bot: Any) -> None:
        """Point the manager at a new bot when the Appium host changes."""

        with self._lock:
            if self._streams:
                raise RuntimeError("stop live viewers before changing Appium host")
            self.bot = bot


class _JobCancelled(Exception):
    """Internal signal used by the bulk runner when a job is cancelled."""

    def __init__(self, message: str, result: Any = None) -> None:
        super().__init__(message)
        self.result = result


def _target_key_for(value: Any) -> str:
    """Normalize a URL or username so the same target always gets the same key."""

    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text or text.startswith(("fb://", "www.")):
        parts = urlsplit(text if "://" in text else "https://" + text)
        path = parts.path.rstrip("/").lower()
        return f"{parts.netloc.lower()}{path}"
    return text.lstrip("@").lower()


def _target_value(action: str, params: Mapping[str, Any]) -> str:
    """The post URL or username an action operates on ("" for text-only posts)."""

    if action == "follow":
        return str(params.get("username", ""))
    if action in {"comment", "reply", "like", "save", "report"}:
        return str(params.get("url", ""))
    return ""


class DashboardState:
    """Thread-safe state, job queue and API model for the dashboard."""

    def __init__(
        self,
        bot: Any,
        rack: Rack,
        *,
        max_workers: int = 8,
        platforms: Optional[Dict[str, PlatformAdapter]] = None,
        actions: Optional[Dict[str, Callable[..., Any]]] = None,
        max_jobs: int = MAX_JOBS,
        max_logs: int = MAX_LOGS,
        stream_interval: Optional[float] = None,
        manifest_path: Optional[Union[str, Path]] = None,
        bot_factory: Optional[Callable[[str], Any]] = None,
        action_delay_range: Optional[Sequence[float]] = None,
        allowed_targets: Optional[Iterable[str]] = None,
        audit_log: Optional[Union[str, Path]] = None,
        ai_text_generator: Any = None,
        screen_source: str = "auto",
        adb: str = "adb",
        stream_max_width: int = DEFAULT_STREAM_MAX_WIDTH,
        stream_quality: int = DEFAULT_STREAM_QUALITY,
        mjpeg_url: Optional[str] = None,
        mjpeg_token: Optional[str] = None,
        appium_manager: Any = None,
        auto_devices: bool = False,
    ) -> None:
        self.bot = bot
        self.rack = rack
        self._manifest_path = (
            Path(manifest_path) if manifest_path is not None else None
        )
        self._bot_factory = bot_factory
        self._state_path = (
            self._manifest_path.with_name(
                self._manifest_path.stem + ".state.json"
            )
            if self._manifest_path is not None
            else None
        )
        self._daily_limits = dict(DEFAULT_DAILY_LIMITS)
        self._usage: Dict[str, Dict[str, int]] = {}
        # Test allowlist (None = no restriction) and per-day target dedupe.
        self._allowed_targets: Optional[set] = (
            None
            if allowed_targets is None
            else {_target_key_for(t) for t in allowed_targets if str(t).strip()}
        )
        self._audit_path = Path(audit_log) if audit_log else None
        # OpenRouter post-text generator (None = feature off, no API key).
        self._ai_text = ai_text_generator
        self._audit_lock = threading.Lock()
        self._done_targets: Dict[str, set] = {}
        self._analytics: Dict[str, Any] = {}
        self._audio_muted: Dict[str, bool] = {}
        self._saved_volumes: Dict[str, int] = {}
        self._audio_lock = threading.Lock()
        #: Signed-in profile per phone: {"name", "accounts", "checked_at"}.
        self._accounts: Dict[str, Dict[str, Any]] = {}
        #: Active account per phone in the other apps, from switch results:
        #: {udid: {platform: {"name", "checked_at"}}}.
        self._app_accounts: Dict[str, Dict[str, Dict[str, Any]]] = {}
        #: When each phone's Appium session was last restored.
        self._reconnected_at: Dict[str, float] = {}
        self._health: Dict[str, Any] = {
            "at": -DEVICE_HEALTH_TTL, "adb": None, "appium": {}
        }
        self._health_lock = threading.Lock()
        self._health_refreshing = False
        # Local Appium servers: started/restarted from the dashboard
        host = str(getattr(bot, "host", rack.host or "127.0.0.1") or "127.0.0.1")
        if appium_manager is None and host in LOCAL_HOSTS:
            log_dir = (
                self._manifest_path.resolve().parent
                if self._manifest_path is not None
                else Path(__file__).resolve().parent
            )
            appium_manager = AppiumServerManager(
                host="127.0.0.1" if host == "0.0.0.0" else host, log_dir=log_dir
            )
        self.appium = appium_manager
        #: New USB phones are added to the rack, get an Appium server and are
        #: connected; dead servers of attached phones are started again.
        self._auto_devices = bool(auto_devices)
        self._auto_busy: set = set()  # serials/ports with an auto job queued
        self._auto_started: Dict[int, float] = {}
        #: Seconds an opened app gets to come to the foreground.
        self.open_app_wait = 8.0
        self._max_workers = max(1, int(max_workers))
        if platforms is not None:
            self._platforms = dict(platforms)
        elif actions is not None:
            self._platforms = {"facebook": _LegacyPlatform(actions)}
        else:
            self._platforms = default_platforms()
        if not self._platforms:
            raise ValueError("at least one platform adapter is required")
        self._default_platform = next(iter(self._platforms))
        # Falls back to the bot default so `SocialMediaBot(action_delay_range=)`
        # also applies to dashboard jobs.
        if action_delay_range is None:
            action_delay_range = getattr(bot, "action_delay_range", None)
        self._action_delay_range = _validate_action_delay(action_delay_range)
        self.screen_streams = ScreenStreamManager(
            bot,
            default_interval=stream_interval,
            screen_source=screen_source,
            adb=adb,
            max_width=stream_max_width,
            quality=stream_quality,
            mjpeg_url=mjpeg_url,
            mjpeg_token=mjpeg_token,
        )

        self.post_text_generator = PostTextGenerator()
        self.post_variator = PostVariator()
        #: base text -> versions already posted ("vary" mode), newest last.
        self._recent_variants: Dict[str, Deque[str]] = {}

        self._lock = threading.RLock()
        self._logs: Deque[Dict[str, Any]] = deque(maxlen=max_logs)
        self._log_ids = itertools.count(1)
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._job_order: Deque[str] = deque()
        self._job_ids = itertools.count(1)
        self._max_jobs = max_jobs
        self._load_state()

        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._closed = False
        self._worker = threading.Thread(
            target=self._worker_loop, name="dashboard-jobs", daemon=True
        )
        self._worker.start()
        self._scheduler_stop = threading.Event()
        self._scheduler = threading.Thread(
            target=self._scheduler_loop,
            name="dashboard-scheduler",
            daemon=True,
        )
        self._scheduler.start()

        self._log_handler = DashboardLogHandler(self)
        self._log_handler.setLevel(logging.INFO)
        self._log_handler.setFormatter(logging.Formatter("%(message)s"))
        self._logger_levels: Dict[str, int] = {}
        for name in self._logger_names():
            logger = logging.getLogger(name)
            self._logger_levels[name] = logger.level
            logger.addHandler(self._log_handler)
            logger.setLevel(logging.INFO)

    def _logger_names(self) -> Iterable[str]:
        names = {
            LOGGER_NAME,
            getattr(SocialMediaBot, "__module__", "social_media_bot"),
            getattr(follow_user, "__module__", "facebook"),
        }
        for adapter in self._platforms.values():
            names.add(f"{adapter.info.key}.actions")
        return sorted(names)

    def _append_log(self, entry: Dict[str, Any]) -> None:
        with self._lock:
            entry = dict(entry, id=next(self._log_ids))
            self._logs.append(entry)

    # ------------------------------------------------------------------
    # Scheduler / persistent automation state
    # ------------------------------------------------------------------
    def _load_state(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            data = json.loads(
                self._state_path.read_text(encoding="utf-8-sig")
            )
        except (OSError, json.JSONDecodeError) as exc:
            logging.getLogger(LOGGER_NAME).warning(
                "Ignoring automation state file: %s", exc
            )
            return
        if not isinstance(data, Mapping):
            return

        saved_limits = data.get("limits")
        if isinstance(saved_limits, Mapping):
            for action, value in saved_limits.items():
                if action not in DEFAULT_DAILY_LIMITS:
                    continue
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    continue
                self._daily_limits[action] = max(0, number)

        usage = data.get("usage")
        if isinstance(usage, Mapping):
            self._usage = {
                str(day): {
                    str(key): int(value)
                    for key, value in counters.items()
                    if isinstance(counters, Mapping)
                }
                for day, counters in usage.items()
                if isinstance(counters, Mapping)
            }
        analytics = data.get("analytics")
        if isinstance(analytics, Mapping):
            self._analytics = dict(analytics)

        audio = data.get("audio")
        if isinstance(audio, Mapping):
            muted = audio.get("muted")
            if isinstance(muted, Mapping):
                self._audio_muted = {
                    str(udid): value
                    for udid, value in muted.items()
                    if isinstance(value, bool)
                }
            volumes = audio.get("saved_volume")
            if isinstance(volumes, Mapping):
                saved_volumes: Dict[str, int] = {}
                for udid, value in volumes.items():
                    try:
                        saved_volumes[str(udid)] = int(value)
                    except (TypeError, ValueError):
                        continue
                self._saved_volumes = saved_volumes

        accounts = data.get("accounts")
        if isinstance(accounts, Mapping):
            self._accounts = {
                str(udid): dict(entry)
                for udid, entry in accounts.items()
                if isinstance(entry, Mapping) and entry.get("name")
            }
        # The last choice in the UI wins, unless the mode is off at start-up
        # (tests, --no-auto-devices)
        if self._auto_devices and isinstance(data.get("auto_devices"), bool):
            self._auto_devices = data["auto_devices"]
        app_accounts = data.get("app_accounts")
        if isinstance(app_accounts, Mapping):
            for udid, per_app in app_accounts.items():
                if not isinstance(per_app, Mapping):
                    continue
                kept = {
                    str(key): dict(entry)
                    for key, entry in per_app.items()
                    if isinstance(entry, Mapping) and entry.get("name")
                }
                if kept:
                    self._app_accounts[str(udid)] = kept

        max_id = 0
        for raw in data.get("scheduled", []):
            if not isinstance(raw, Mapping):
                continue
            job_id = str(raw.get("id") or "")
            if not job_id or job_id in self._jobs:
                continue
            try:
                scheduled_at = float(raw.get("scheduled_at"))
            except (TypeError, ValueError):
                continue
            payload = raw.get("payload")
            if not isinstance(payload, Mapping):
                continue
            job = {
                "id": job_id,
                "type": str(raw.get("type") or ""),
                "label": str(raw.get("label") or job_id),
                "payload": dict(payload),
                "status": "scheduled",
                "message": "Scheduled",
                "progress": raw.get("progress"),
                "cancel_requested": False,
                "created_at": float(raw.get("created_at") or time.time()),
                "scheduled_at": scheduled_at,
                "started_at": None,
                "finished_at": None,
                "result": None,
                "error": None,
            }
            self._jobs[job_id] = job
            self._job_order.append(job_id)
            try:
                max_id = max(max_id, int(job_id.rsplit("-", 1)[1]))
            except (IndexError, ValueError):
                pass
        self._job_ids = itertools.count(max_id + 1)

    def _persist_state(self) -> None:
        if self._state_path is None:
            return
        with self._lock:
            scheduled = [
                {
                    key: job.get(key)
                    for key in (
                        "id",
                        "type",
                        "label",
                        "payload",
                        "progress",
                        "created_at",
                        "scheduled_at",
                    )
                }
                for job in self._jobs.values()
                if job.get("status") == "scheduled"
            ]
            data = {
                "limits": dict(self._daily_limits),
                "usage": self._usage,
                "analytics": self._analytics,
                "audio": {
                    "muted": dict(self._audio_muted),
                    "saved_volume": dict(self._saved_volumes),
                },
                "accounts": dict(self._accounts),
                "app_accounts": {
                    udid: {key: dict(entry) for key, entry in per_app.items()}
                    for udid, per_app in self._app_accounts.items()
                },
                "auto_devices": self._auto_devices,
                "scheduled": scheduled,
            }
        temporary = self._state_path.with_name(
            self._state_path.name + ".tmp"
        )
        try:
            temporary.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, self._state_path)
        except OSError as exc:
            logging.getLogger(LOGGER_NAME).warning(
                "Could not save automation state: %s", exc
            )
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)

    def _scheduler_loop(self) -> None:
        while not self._scheduler_stop.wait(0.5):
            due: List[str] = []
            with self._lock:
                now = time.time()
                for job in self._jobs.values():
                    if job.get("status") != "scheduled":
                        continue
                    scheduled_at = job.get("scheduled_at")
                    if scheduled_at is not None and float(scheduled_at) <= now:
                        job["status"] = "queued"
                        job["message"] = "Queued"
                        due.append(job["id"])
                if due:
                    self._persist_state()
            for job_id in due:
                self._queue.put(job_id)


    # ------------------------------------------------------------------
    # Daily limits, analytics and health checks
    # ------------------------------------------------------------------
    @staticmethod
    def _today_key() -> str:
        return datetime.now().date().isoformat()

    # Safety gates: allowlist, one action per target per device per day, audit
    # ------------------------------------------------------------------
    def _live_driver(self, driver: Any, udid: str) -> Any:
        """Swap in a fresh driver when the phone's Appium session has died.

        Checked before an action starts, so a dead session (another client
        took the phone) is reconnected instead of failing every command with a
        misleading error, and the action still runs only once.
        """

        ensure = getattr(self.bot, "ensure_session", None)
        if not callable(ensure):
            return driver
        live = ensure(udid)
        if live is not driver:
            with self._lock:
                self._reconnected_at[udid] = time.time()
        return live

    def _gate(self, platform: str, action: str, udid: str, params: Mapping[str, Any]) -> str:
        """Raise before an action if it is not allowed; return its target key."""

        key = _target_key_for(_target_value(action, params))
        if self._allowed_targets is not None and key and key not in self._allowed_targets:
            raise RuntimeError(
                f"{action} target {key!r} is not in the test allowlist; nothing was sent"
            )
        if key:
            day = self._today_key()
            done_key = f"{platform}|{action}|{udid}|{key}"
            with self._lock:
                if done_key in self._done_targets.get(day, set()):
                    raise RuntimeError(
                        f"{action} on {key!r} was already done today on {udid}; skipped"
                    )
        return key

    def _check_allowlist(self, action: str, params: Mapping[str, Any]) -> str:
        """Allowlist check only (dry runs skip the per-day dedupe)."""

        key = _target_key_for(_target_value(action, params))
        if self._allowed_targets is not None and key and key not in self._allowed_targets:
            raise RuntimeError(
                f"{action} target {key!r} is not in the test allowlist; nothing was sent"
            )
        return key

    def _mark_done(self, platform: str, action: str, udid: str, key: str) -> None:
        if not key:
            return
        day = self._today_key()
        with self._lock:
            self._done_targets.setdefault(day, set()).add(
                f"{platform}|{action}|{udid}|{key}"
            )

    def _audit(
        self,
        platform: str,
        action: str,
        udid: str,
        key: str,
        ok: bool,
        error: str = "",
        *,
        dry_run: bool = False,
    ) -> None:
        if self._audit_path is None:
            return
        record: Dict[str, Any] = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "platform": platform,
            "action": action,
            "device": udid,
            "target": key,
            "ok": ok,
            "error": error[:300],
        }
        if dry_run:
            record["dry_run"] = True
        line = json.dumps(record, ensure_ascii=False)
        with self._audit_lock:
            try:
                self._audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self._audit_path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError:
                logging.getLogger(LOGGER_NAME).warning(
                    "Could not write the audit log %s", self._audit_path, exc_info=True
                )

    def _consume_limit(self, platform: str, action: str, udid: str) -> None:
        if action not in self._daily_limits:
            return
        limit = int(self._daily_limits.get(action, 0))
        if limit <= 0:
            raise RuntimeError(f"{action} is disabled by daily limit 0")
        day = self._today_key()
        key = f"{platform}|{action}|{udid}"
        with self._lock:
            counters = self._usage.setdefault(day, {})
            used = int(counters.get(key, 0))
            if used >= limit:
                raise RuntimeError(
                    f"Daily limit reached for {action} on {udid} "
                    f"({used}/{limit})"
                )
            counters[key] = used + 1

    def _record_analytics(
        self,
        platform: str,
        action: str,
        udid: str,
        ok: bool,
    ) -> None:
        day = self._today_key()
        bucket = "ok" if ok else "failed"
        with self._lock:
            day_data = self._analytics.setdefault(day, {})
            platform_data = day_data.setdefault(platform, {})
            action_data = platform_data.setdefault(
                action, {"ok": 0, "failed": 0}
            )
            action_data[bucket] = int(action_data.get(bucket, 0)) + 1

    def automation_snapshot(self) -> Dict[str, Any]:
        day = self._today_key()
        with self._lock:
            usage = dict(self._usage.get(day, {}))
            analytics = {
                platform: {
                    action: dict(counters)
                    for action, counters in actions.items()
                }
                for platform, actions in self._analytics.get(day, {}).items()
            }
            ok = sum(
                int(counters.get("ok", 0))
                for actions in analytics.values()
                for counters in actions.values()
            )
            failed = sum(
                int(counters.get("failed", 0))
                for actions in analytics.values()
                for counters in actions.values()
            )
        return {
            "date": day,
            "limits": dict(self._daily_limits),
            "usage": usage,
            "analytics": analytics,
            "totals": {"ok": ok, "failed": failed},
        }

    def save_limits(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ValueError("limits must be an object")
        updates: Dict[str, int] = {}
        for action, value in payload.items():
            if action not in DEFAULT_DAILY_LIMITS:
                raise ValueError(f"unknown limit {action!r}")
            if isinstance(value, bool):
                raise ValueError(f"limit {action} harus berupa angka")
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"limit {action} harus berupa angka"
                ) from exc
            if not 0 <= number <= 10_000:
                raise ValueError(f"limit {action} harus 0–10000")
            updates[action] = number
        with self._lock:
            self._daily_limits.update(updates)
        self._persist_state()
        return self.automation_snapshot()

    def reset_daily_usage(self, device: Optional[str] = None) -> Dict[str, Any]:
        """Reset today's consumed daily limits for all or one device.

        Only the usage counters are cleared; the configured limits and today's
        analytics stay untouched so the operator keeps the record of what ran.
        """

        if device is not None and not isinstance(device, str):
            raise ValueError("device must be a string")
        target = (device or "all").strip() or "all"
        if target != "all":
            known = {spec.udid for spec in self.rack.devices}
            if target not in known:
                raise ValueError(f"unknown target device {target!r}")

        day = self._today_key()
        removed = 0
        with self._lock:
            counters = self._usage.get(day)
            if counters:
                if target == "all":
                    removed = len(counters)
                    self._usage[day] = {}
                else:
                    suffix = f"|{target}"
                    for key in [key for key in counters if key.endswith(suffix)]:
                        counters.pop(key, None)
                        removed += 1
        self._persist_state()

        logging.getLogger(LOGGER_NAME).info(
            "Daily limits reset (%s, %d counter(s))",
            "all devices" if target == "all" else target,
            removed,
        )
        snapshot = self.automation_snapshot()
        snapshot["reset"] = {"device": target, "counters": removed}
        return snapshot

    def submit_connect(self, udids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        """Queue a connect job for the whole rack or a subset of UDIDs."""
        selected = self._select_devices(udids)
        label = f"Connect {len(selected)} device(s)"
        return self._submit(
            "connect", {"udids": [spec.udid for spec in selected]}, label
        )

    def submit_disconnect(self) -> Dict[str, Any]:
        """Queue a disconnect-all job."""
        return self._submit("disconnect", {}, "Disconnect all devices")

    def submit_close_apps(
        self,
        target: str = "all",
        platforms: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Queue a job that closes the platform apps on the devices."""

        if target != "all":
            known = {spec.udid for spec in self.rack.devices}
            if target not in known:
                raise ValueError(f"unknown target device {target!r}")

        requested = [str(key) for key in (platforms or self._platforms)]
        default_packages = {
            adapter.info.key: adapter.info.package
            for adapter in default_platforms().values()
        }
        packages: List[str] = []
        for key in requested:
            adapter = self._platforms.get(key)
            if adapter is None:
                raise ValueError(f"unknown platform {key!r}")
            package = adapter.info.package
            if "." not in package:
                # Legacy/test adapters only carry a placeholder package name.
                package = default_packages.get(key, "")
            if package and package not in packages:
                packages.append(package)
        if not packages:
            raise ValueError("no packages to close")

        label = "Close apps · " + (
            "all connected devices" if target == "all" else target
        )
        return self._submit(
            "close_apps",
            {"target": target, "packages": packages},
            label,
        )

    def _target_list(self, target: Any) -> Optional[List[str]]:
        """``None`` for every connected phone, else the validated UDIDs."""
        if target in (None, "", "all"):
            return None
        items = target if isinstance(target, list) else [target]
        known = {spec.udid for spec in self.rack.devices}
        udids = [str(item) for item in items]
        unknown = [udid for udid in udids if udid not in known]
        if unknown or not udids:
            raise ValueError(f"unknown target device {', '.join(unknown) or target!r}")
        return list(dict.fromkeys(udids))

    def _package_for(self, key: str) -> str:
        adapter = self._platforms.get(key)
        if adapter is None:
            raise ValueError(f"unknown platform {key!r}")
        package = adapter.info.package
        if "." not in package:  # legacy/test adapters carry a placeholder
            package = {
                a.info.key: a.info.package for a in default_platforms().values()
            }.get(key, "")
        if not package:
            raise ValueError(f"no app package for {key!r}")
        return package

    @staticmethod
    def _where(udids: Optional[List[str]]) -> str:
        if udids is None:
            return "semua HP"
        return udids[0] if len(udids) == 1 else f"{len(udids)} HP"

    def submit_open_app(self, platform: Any, target: Any = "all") -> Dict[str, Any]:
        """Queue a job that opens one platform's app on its home feed."""
        key = str(platform or "")
        package = self._package_for(key)
        udids = self._target_list(target)
        label = f"Buka {self._platforms[key].label} · {self._where(udids)}"
        packages = [package] + [
            p for p in getattr(self._platforms[key], "alt_packages", ()) if p != package
        ]
        return self._submit(
            "open_app",
            {"platform": key, "package": package, "packages": packages, "udids": udids},
            label,
        )

    def submit_close_all(self, target: Any = "all", scope: str = "all") -> Dict[str, Any]:
        """Queue closing every running app (``all``) or the platform apps."""
        if scope not in {"all", "social"}:
            raise ValueError("scope must be all or social")
        udids = self._target_list(target)
        packages = []
        for key in self._platforms:
            packages.append(self._package_for(key))
            packages.extend(getattr(self._platforms[key], "alt_packages", ()))
        name = "semua aplikasi" if scope == "all" else "aplikasi sosmed"
        return self._submit(
            "close_all",
            {"scope": scope, "udids": udids, "packages": list(dict.fromkeys(packages))},
            f"Tutup {name} · {self._where(udids)}",
        )

    def _collect(self, tasks: Mapping[str, Any], title: str, note: Callable[[Any], str]) -> Any:
        devices: Dict[str, Any] = {}
        notes: List[str] = []
        first_error = ""
        for udid, task in tasks.items():
            if task.ok:
                devices[udid] = {"ok": True, "result": task.result}
                extra = note(task.result)
                if extra:
                    notes.append(f"{udid}: {extra}")
            else:
                devices[udid] = {"ok": False, "error": str(task.error)}
                if not first_error:
                    first_error = f"{udid}: {_job_error_note(task.error)}"
        ok = sum(1 for entry in devices.values() if entry["ok"])
        failed = len(devices) - ok
        message = f"{title}: {ok} ok, {failed} failed"
        if notes and len(notes) <= 3:
            message += " · " + ", ".join(notes)
        if first_error:
            message += f" · {first_error}"
        return {"ok": ok, "failed": failed, "devices": devices}, message

    def _do_open_app(self, payload: Dict[str, Any]) -> Any:
        key = payload["platform"]
        adapter = self._platforms[key]
        package = payload["package"]
        if not self.bot.device_ids:
            raise RuntimeError("No connected devices. Run Connect all first.")

        def run(driver: Any, udid: str) -> Any:
            driver = self._live_driver(driver, udid)
            chosen, foreground = self._open_platform_app(driver, adapter)
            return {"package": chosen, "foreground": foreground}

        tasks = self.bot.run_on_devices(run, payload.get("udids"), max_workers=self._max_workers)
        return self._collect(tasks, f"Buka {adapter.label}", lambda result: "")

    def _installed_package(self, driver: Any, adapter: Any) -> Optional[str]:
        """The package of *adapter*'s app on this phone, ``None`` if missing."""
        package = self._package_for(adapter.info.key)
        candidates = [package] + [
            p for p in getattr(adapter, "alt_packages", ()) if p != package
        ]
        installed = getattr(driver, "is_app_installed", None)
        if not callable(installed):
            return package
        for candidate in candidates:
            try:
                present = installed(candidate)
            except Exception:
                present = None  # unknown: try it
            if present is not False:
                return candidate
        return None

    def _open_platform_app(self, driver: Any, adapter: Any) -> Tuple[str, bool]:
        """Open *adapter*'s app on its home feed; ``(package, in_front)``."""
        chosen = self._installed_package(driver, adapter)
        if chosen is None:
            raise RuntimeError(f"{adapter.label} tidak terpasang di HP ini")
        if chosen == self._package_for(adapter.info.key):
            opened = adapter.go_home(driver)
        else:
            # Regional build (e.g. TikTok "trill"): the adapter's deep links
            # target the main package, so just bring it up
            driver.activate_app(chosen)
            opened = True
        state = None
        query = getattr(driver, "query_app_state", None)
        if callable(query):
            deadline = time.monotonic() + self.open_app_wait
            while True:
                try:
                    state = int(query(chosen))
                except Exception:
                    state = None
                    break
                if state == 4 or time.monotonic() >= deadline:
                    break
                time.sleep(0.5)
        if state is not None and state != 4:
            raise RuntimeError(f"{adapter.label} tidak tampil di layar")
        if state is None and not opened:
            raise RuntimeError(f"{adapter.label} gagal dibuka")
        return chosen, state == 4

    def _do_close_all(self, payload: Dict[str, Any]) -> Any:
        scope = payload.get("scope", "all")
        packages = list(payload.get("packages") or [])
        if not self.bot.device_ids:
            raise RuntimeError("No connected devices. Run Connect all first.")
        adb_states = (self._device_health().get("adb") or {})

        def run(driver: Any, udid: str) -> Any:
            if scope == "all" and adb_states.get(udid) == "device":
                # Local phone: every running app, in one adb round trip
                return close_all_apps(udid, adb=self.screen_streams.adb, also=packages)
            # Remote phone (no adb here) or "social": the platform apps only
            outcome = close_apps(self._live_driver(driver, udid), packages)
            if outcome["failed"]:
                raise RuntimeError(
                    "; ".join(f"{p}: {e}" for p, e in outcome["failed"].items())
                )
            return {**outcome, "method": "appium"}

        def note(result: Any) -> str:
            closed = (result or {}).get("closed") or []
            return f"{len(closed)} ditutup"

        tasks = self.bot.run_on_devices(run, payload.get("udids"), max_workers=self._max_workers)
        title = "Tutup semua aplikasi" if scope == "all" else "Tutup aplikasi sosmed"
        return self._collect(tasks, title, note)

    def submit_health(
        self,
        target: str = "all",
        *,
        schedule_at: Optional[float] = None,
    ) -> Dict[str, Any]:
        if target != "all":
            known = {spec.udid for spec in self.rack.devices}
            if target not in known:
                raise ValueError(f"unknown target device {target!r}")
        label = "Health check · " + (
            "all connected devices" if target == "all" else target
        )
        return self._submit(
            "health", {"target": target}, label, schedule_at=schedule_at
        )

    def submit_campaign(
        self,
        text: str,
        platforms: Iterable[str],
        target: str = "all",
        *,
        interval: float = 0.0,
        schedule_at: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Queue a text post campaign across several platforms."""

        if not isinstance(text, str) or not text.strip():
            raise ValueError("campaign text tidak boleh kosong")
        if len(text) > 5000:
            raise ValueError("campaign text maksimal 5000 karakter")
        requested = [str(key) for key in platforms]
        if not requested:
            raise ValueError("pilih minimal satu platform")
        if len(set(requested)) != len(requested):
            raise ValueError("platform campaign tidak boleh duplikat")
        try:
            interval_value = float(interval)
        except (TypeError, ValueError) as exc:
            raise ValueError("interval campaign harus berupa angka") from exc
        if not 0 <= interval_value <= MAX_BULK_INTERVAL:
            raise ValueError("interval campaign harus 0–300 detik")
        if target != "all":
            known = {spec.udid for spec in self.rack.devices}
            if target not in known:
                raise ValueError(f"unknown target device {target!r}")

        steps = []
        labels = []
        for key in requested:
            adapter = self._platforms.get(key)
            if adapter is None:
                raise ValueError(f"unknown platform {key!r}")
            if "post" not in adapter.info.actions:
                raise ValueError(f"{adapter.label} tidak mendukung text post")
            steps.append(
                {
                    "platform": key,
                    "action": "post",
                    "params": {"text": text},
                }
            )
            labels.append(adapter.label)
        label = f"Campaign: {' + '.join(labels)}"
        return self._submit(
            "campaign",
            {
                "target": target,
                "steps": steps,
                "interval": interval_value,
            },
            label,
            progress={
                "total": len(steps),
                "done": 0,
                "ok": 0,
                "failed": 0,
                "current": "",
            },
            schedule_at=schedule_at,
        )

    def submit_action(
        self,
        action: str,
        target: str = "all",
        params: Optional[Dict[str, Any]] = None,
        *,
        platform: Optional[str] = None,
        schedule_at: Optional[float] = None,
        text_mode: str = "same",
        dry_run: Any = False,
    ) -> Dict[str, Any]:
        """Queue a follow/post/comment job for one platform.

        With ``dry_run=True`` (comment/post only) the text is typed and
        checked on the phone but never sent; daily limits and the per-day
        target dedupe are not touched.

        Args:
            action: ``follow``, ``post`` or ``comment`` (platform dependent).
            target: ``"all"`` or one rack UDID.
            params: Action arguments (username/text/url).
            platform: Platform key; defaults to the registry's first platform.
            text_mode: ``"same"`` posts ``params["text"]`` everywhere;
                ``"random"`` (post only) generates a different everyday-life
                text for every device when the job runs, so a rack does not
                publish 20 identical posts; ``"vary"`` (post only) posts
                ``params["text"]`` on one phone and a reworded version of it
                on every other phone.
        """
        platform_key = platform or self._default_platform
        adapter = self._platforms.get(platform_key)
        if adapter is None:
            raise ValueError(f"unknown platform {platform_key!r}")
        if action not in adapter.info.actions:
            supported = ", ".join(sorted(adapter.info.actions))
            raise ValueError(
                f"{adapter.label} does not support {action!r}; "
                f"supported: {supported or 'none'}"
            )
        if not isinstance(params, dict):
            raise ValueError("params must be a JSON object")
        if text_mode not in TEXT_MODES:
            raise ValueError(
                f"text_mode must be one of {', '.join(TEXT_MODES)}"
            )
        random_text = text_mode == "random"
        if text_mode in PER_PHONE_TEXT_MODES and action != "post":
            raise ValueError(f"text_mode {text_mode!r} is only supported for post")
        if not isinstance(dry_run, bool):
            raise ValueError("dry_run must be true or false")
        if dry_run and action not in getattr(adapter, "dry_run_actions", ()):
            raise ValueError(f"{adapter.label} cannot dry-run {action!r}")

        required = adapter.info.required_fields(action)
        topic = ""
        if random_text:
            # The text is generated per device at run time (AI, else offline)
            topic = params.get("topic") or ""
            if not isinstance(topic, str):
                raise ValueError("topic must be text")
            topic = " ".join(topic.split())[:MAX_TOPIC_LENGTH]
            params = {k: v for k, v in params.items() if k not in {"text", "topic"}}
            required = tuple(field for field in required if field != "text")
        missing = [
            field
            for field in required
            if not isinstance(params.get(field), str) or not params[field].strip()
        ]
        if missing:
            raise ValueError(f"missing or empty field(s): {', '.join(missing)}")
        unknown = set(params) - set(required)
        if unknown:
            raise ValueError(
                f"unknown field(s) for {action}: {', '.join(sorted(unknown))}"
            )

        if target != "all":
            known = {spec.udid for spec in self.rack.devices}
            if target not in known:
                raise ValueError(f"unknown target device {target!r}")

        clean = {field: params[field].strip() for field in required}
        label = self._action_label(
            adapter, action, target, clean, text_mode=text_mode
        )
        payload: Dict[str, Any] = {
            "platform": platform_key,
            "action": action,
            "target": target,
            "params": clean,
        }
        if text_mode in PER_PHONE_TEXT_MODES:
            payload["text_mode"] = text_mode
        if topic:
            payload["topic"] = topic
        if dry_run:
            payload["dry_run"] = True
            label = f"[Uji] {label}"
        return self._submit("action", payload, label, schedule_at=schedule_at)

    def submit_account_check(self, target: str = "all") -> Dict[str, Any]:
        """Queue a read-only check of the signed-in profile on each phone."""

        adapter = self._platforms.get(self._default_platform)
        if adapter is None or not getattr(adapter, "can_read_account", False):
            raise ValueError("this platform cannot read the signed-in account")
        if target != "all":
            known = {spec.udid for spec in self.rack.devices}
            if target not in known:
                raise ValueError(f"unknown target device {target!r}")
        label = f"{adapter.label} · Cek akun · " + (
            "all devices" if target == "all" else target
        )
        return self._submit(
            "account", {"platform": adapter.info.key, "target": target}, label
        )

    def submit_human(
        self,
        target: str = "all",
        minutes: float = HUMAN_ACTIVITY_DEFAULT_MINUTES,
        *,
        platform: Optional[str] = None,
        schedule_at: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Queue a human-like browsing session (scroll/watch/back) for a while.

        The phone scrolls the feed, watches content briefly and sometimes goes
        Back, using randomised delays so the account does not look automated.
        After *minutes* the activity stops and the phone stays idle.

        Args:
            target: ``"all"`` (every connected device) or one rack UDID.
            minutes: Session length; default 5 minutes, at most 60.
            platform: Platform key; defaults to the registry's first platform.
            schedule_at: Optional epoch/ISO time (dashboard scheduler).
        """

        platform_key = platform or self._default_platform
        adapter = self._platforms.get(platform_key)
        if adapter is None and platform_key != HUMAN_MIX:
            raise ValueError(f"unknown platform {platform_key!r}")
        try:
            length = float(minutes)
        except (TypeError, ValueError) as exc:
            raise ValueError("minutes must be a number") from exc
        if not (0 < length <= HUMAN_ACTIVITY_MAX_MINUTES):
            raise ValueError(
                f"minutes must be between 0 and {HUMAN_ACTIVITY_MAX_MINUTES:g}"
            )
        udids = self._target_list(target)
        name = adapter.label if adapter is not None else "Campuran"
        label = (
            f"{name} · Aktivitas manusia {length:g} menit · "
            f"{'all devices' if udids is None else self._where(udids)}"
        )
        payload: Dict[str, Any] = {
            "platform": platform_key,
            # one UDID stays a string (older clients/scheduled jobs)
            "target": "all" if udids is None else (udids[0] if len(udids) == 1 else udids),
            "seconds": length * 60.0,
        }
        return self._submit("human", payload, label, schedule_at=schedule_at)

    def submit_bulk(
        self,
        action: str,
        items: List[str],
        target: str = "all",
        *,
        platform: Optional[str] = None,
        interval: float = 0.0,
        retries: int = 0,
        schedule_at: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Queue one job that runs *action* over a list of targets.

        Items are plain strings:
        - follow: one username per item
        - post: one post text per item
        - comment: ``"https://post-url | komentar"`` per item
        """
        platform_key = platform or self._default_platform
        adapter = self._platforms.get(platform_key)
        if adapter is None:
            raise ValueError(f"unknown platform {platform_key!r}")
        if action not in adapter.info.actions:
            supported = ", ".join(sorted(adapter.info.actions))
            raise ValueError(
                f"{adapter.label} does not support {action!r}; "
                f"supported: {supported or 'none'}"
            )
        if not isinstance(items, list) or not items:
            raise ValueError("items must be a non-empty array")
        if len(items) > MAX_BULK_ITEMS:
            raise ValueError(f"items must be at most {MAX_BULK_ITEMS}")

        try:
            interval_value = float(interval)
            retries_value = int(retries)
        except (TypeError, ValueError) as exc:
            raise ValueError("interval/retries must be numbers") from exc
        if not 0 <= interval_value <= MAX_BULK_INTERVAL:
            raise ValueError(
                f"interval must be between 0 and {MAX_BULK_INTERVAL:.0f}s"
            )
        if not 0 <= retries_value <= MAX_BULK_RETRIES:
            raise ValueError(f"retries must be between 0 and {MAX_BULK_RETRIES}")

        if target != "all":
            known = {spec.udid for spec in self.rack.devices}
            if target not in known:
                raise ValueError(f"unknown target device {target!r}")

        parsed: List[Dict[str, str]] = []
        for index, item in enumerate(items, 1):
            if isinstance(item, str):
                item = item.lstrip("\ufeff")
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"item #{index} is empty")
            if action == "comment":
                url, separator, text = item.partition("|")
                if not separator or not url.strip() or not text.strip():
                    raise ValueError(
                        f"item #{index} must look like 'url | teks'"
                    )
                parsed.append({"url": url.strip(), "text": text.strip()})
            elif action == "report":
                url, separator, reason = item.partition("|")
                if not url.strip():
                    raise ValueError(
                        f"item #{index} must look like 'url | alasan'"
                    )
                parsed.append(
                    {
                        "url": url.strip(),
                        "reason": reason.strip() or "i_dont_like",
                    }
                )
            elif action in {"like", "save"}:
                parsed.append({"url": item.strip()})
            elif action == "follow":
                parsed.append({"username": item.strip()})
            else:
                parsed.append({"text": item})

        target_label = "all devices" if target == "all" else target
        label = (
            f"{adapter.label} bulk {action} · {len(parsed)} item(s) · "
            f"{target_label}"
        )
        payload = {
            "platform": platform_key,
            "action": action,
            "target": target,
            "items": parsed,
            "interval": interval_value,
            "retries": retries_value,
        }
        return self._submit(
            "bulk",
            payload,
            label,
            progress={
                "total": len(parsed),
                "done": 0,
                "ok": 0,
                "failed": 0,
                "current": "",
            },
            schedule_at=schedule_at,
        )

    def cancel_job(self, job_id: str) -> bool:
        """Request cancellation of a bulk job (checked between items)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise ValueError(f"unknown job {job_id!r}")
            if job["status"] == "scheduled":
                job["status"] = "cancelled"
                job["message"] = "Cancelled before schedule"
                job["finished_at"] = time.time()
                self._persist_state()
                return True
            if job["type"] not in {"bulk", "campaign", "human"}:
                raise ValueError(
                    "only bulk, campaign or human-activity jobs can be cancelled"
                )
            if job["status"] not in {"queued", "running"}:
                return False
            job["cancel_requested"] = True
            job["message"] = "Cancelling…"
            return True

    def retry_job(self, job_id: str) -> Dict[str, Any]:
        """Re-queue a failed job, or only the failed items of a bulk job."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise ValueError(f"unknown job {job_id!r}")
            payload = dict(job["payload"])
            if job["type"] == "bulk":
                result = job.get("result") or {}
                target = payload.get("target", "all")
                failed_items = [
                    dict(item["params"])
                    for item in result.get("items", [])
                    if item.get("failed")
                    and (target != "all" or not item.get("ok"))
                ]
                if not failed_items:
                    raise ValueError(
                        "no retryable failed items (partial device failures "
                        "are not retried to avoid duplicates)"
                    )
                payload["items"] = failed_items
                label = (
                    f"Retry {len(failed_items)} failed item(s) · "
                    f"{job['label']}"
                )
                return self._submit(
                    "bulk",
                    payload,
                    label,
                    progress={
                        "total": len(failed_items),
                        "done": 0,
                        "ok": 0,
                        "failed": 0,
                        "current": "",
                    },
                )
            if job["status"] not in {"failed", "cancelled"}:
                raise ValueError("only failed or cancelled jobs can be retried")
            return self._submit(job["type"], payload, f"Retry: {job['label']}")

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def _select_devices(self, udids: Optional[Iterable[str]]) -> List[Any]:
        if udids is None:
            return list(self.rack.devices)
        requested = {str(udid) for udid in udids}
        known = {spec.udid for spec in self.rack.devices}
        unknown = requested - known
        if unknown:
            raise ValueError(f"unknown device(s): {', '.join(sorted(unknown))}")
        return [spec for spec in self.rack.devices if spec.udid in requested]

    def _submit(
        self,
        job_type: str,
        payload: Dict[str, Any],
        label: str,
        progress: Optional[Dict[str, Any]] = None,
        schedule_at: Optional[float] = None,
    ) -> Dict[str, Any]:
        scheduled_at = float(schedule_at) if schedule_at is not None else None
        is_scheduled = (
            scheduled_at is not None and scheduled_at > time.time() + 0.5
        )
        with self._lock:
            job_id = f"job-{next(self._job_ids)}"
            job = {
                "id": job_id,
                "type": job_type,
                "label": label,
                "payload": payload,
                "status": "scheduled" if is_scheduled else "queued",
                "message": (
                    "Scheduled for "
                    + time.strftime(
                        "%Y-%m-%d %H:%M",
                        time.localtime(scheduled_at),
                    )
                    if is_scheduled
                    else "Queued"
                ),
                "progress": dict(progress) if progress else None,
                "cancel_requested": False,
                "created_at": time.time(),
                "scheduled_at": scheduled_at,
                "started_at": None,
                "finished_at": None,
                "result": None,
                "error": None,
            }
            self._jobs[job_id] = job
            self._job_order.append(job_id)
            while len(self._job_order) > self._max_jobs:
                expired = self._job_order.popleft()
                expired_job = self._jobs.pop(expired, None)
                if expired_job and expired_job.get("status") == "scheduled":
                    self._persist_state()
            snapshot = dict(job)
            if is_scheduled:
                self._persist_state()
        if not is_scheduled:
            self._queue.put(job_id)
        return snapshot

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------
    def _worker_loop(self) -> None:
        logger = logging.getLogger(LOGGER_NAME)
        while True:
            job_id = self._queue.get()
            try:
                if job_id is None:
                    return
                self._run_job(job_id)
            except Exception:  # pragma: no cover - defensive
                logger.exception("Dashboard job %s crashed", job_id)
            finally:
                self._queue.task_done()

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if job.get("cancel_requested"):
                job["status"] = "cancelled"
                job["message"] = "Cancelled before start"
                job["finished_at"] = time.time()
                self._persist_state()
                return
            job["status"] = "running"
            job["started_at"] = time.time()
            job["message"] = "Running"
            payload = dict(job["payload"])
            job_type = job["type"]

        try:
            if job_type == "connect":
                result, message = self._do_connect(payload)
            elif job_type == "disconnect":
                result, message = self._do_disconnect()
            elif job_type == "close_apps":
                result, message = self._do_close_apps(payload)
            elif job_type == "human":
                result, message = self._do_human(job_id, payload)
            elif job_type == "action":
                result, message = self._do_action(payload)
            elif job_type == "bulk":
                result, message = self._do_bulk(job_id, payload)
            elif job_type == "campaign":
                result, message = self._do_campaign(job_id, payload)
            elif job_type == "health":
                result, message = self._do_health(payload)
            elif job_type == "account":
                result, message = self._do_account(payload)
            elif job_type == "appium":
                result, message = self._do_appium(payload)
            elif job_type == "open_app":
                result, message = self._do_open_app(payload)
            elif job_type == "close_all":
                result, message = self._do_close_all(payload)
            elif job_type == "auto_add":
                result, message = self._do_auto_add(payload)
            elif job_type == "appium_mode":
                result, message = self._do_appium_mode(payload)
            else:  # pragma: no cover - guarded by _submit callers
                raise ValueError(f"unknown job type {job_type!r}")
        except _JobCancelled as exc:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["status"] = "cancelled"
                    job["result"] = exc.result
                    job["message"] = str(exc)
                    job["finished_at"] = time.time()
            self._persist_state()
            logging.getLogger(LOGGER_NAME).info("%s: %s", job_id, exc)
            return
        except Exception as exc:
            logging.getLogger(LOGGER_NAME).error("Job %s failed: %s", job_id, exc)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["status"] = "failed"
                    job["error"] = str(exc)
                    job["message"] = str(exc)
                    job["finished_at"] = time.time()
            self._persist_state()
            return

        status = "succeeded"
        if job_type == "connect" and isinstance(result, dict):
            failed_devices = result.get("failed") or []
            if failed_devices and not result.get("connected"):
                # Nothing came up: report the job as failed instead of
                # "succeeded" with a 0/N message, so the badge is not misleading.
                status = "failed"
        if job_type in {"action", "account", "appium", "auto_add", "open_app", "close_all", "human"} and isinstance(result, dict):
            if result.get("failed") and not result.get("ok"):
                # Every device failed: surface the error (and UI dump path).
                status = "failed"

        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["status"] = status
                job["result"] = result
                job["message"] = message
                job["finished_at"] = time.time()
                if status == "failed":
                    job["error"] = message
        self._persist_state()
        logging.getLogger(LOGGER_NAME).info("%s: %s", job_id, message)

    def _do_connect(self, payload: Dict[str, Any]) -> Any:
        selected = self._select_devices(payload.get("udids"))
        if not selected:
            return {"connected": [], "failed": []}, "No devices selected"

        subset = self._connect_rack(selected)
        connected = self.bot.connect_devices(subset, continue_on_error=True)
        failed = [spec.udid for spec in selected if spec.udid not in connected]
        reasons = dict(getattr(self.bot, "last_connect_failures", None) or {})
        message = f"{len(connected)}/{len(selected)} device(s) connected"
        if failed:
            message += "; failed: " + ", ".join(
                (
                    f"{udid} ({_short_error(reasons.get(udid))})"
                    if reasons.get(udid)
                    else udid
                )
                for udid in failed
            )
        result: Dict[str, Any] = {"connected": list(connected), "failed": failed}
        prepared = self._prepare_phones(list(connected))
        if prepared:
            result["prepared"] = prepared
            message += " · dimatikan: " + ", ".join(
                sorted({label for labels in prepared.values() for label in labels})
            )
        if reasons:
            result["errors"] = {
                udid: reasons[udid] for udid in failed if udid in reasons
            }
        return result, message

    def _do_disconnect(self) -> Any:
        self.screen_streams.close_all()
        closed = self.bot.disconnect_all()
        return {"closed": closed}, f"{closed} session(s) closed"

    def _do_close_apps(self, payload: Dict[str, Any]) -> Any:
        target = payload.get("target", "all")
        packages = list(payload.get("packages") or [])
        if not packages:
            raise ValueError("no packages to close")

        udids = list(self.bot.device_ids) if target == "all" else [target]
        if not udids:
            raise RuntimeError("No connected devices. Run Connect all first.")

        results: Dict[str, Dict[str, Any]] = {}
        ok = failed = 0
        for udid in udids:
            try:
                outcome = close_apps(self.bot.get_driver(udid), packages)
            except Exception as exc:
                results[udid] = {"ok": False, "error": str(exc)}
                failed += 1
                continue
            device_ok = not outcome["failed"]
            results[udid] = {"ok": device_ok, **outcome}
            if device_ok:
                ok += 1
            else:
                failed += 1

        return (
            {"ok": ok, "failed": failed, "devices": results},
            f"Close apps: {ok} ok, {failed} failed",
        )

    def _do_health(self, payload: Dict[str, Any]) -> Any:
        target = payload.get("target", "all")
        udids = (
            list(self.bot.device_ids)
            if target == "all"
            else [target]
        )
        if not udids:
            raise RuntimeError("No connected devices. Run Connect all first.")
        results: Dict[str, Dict[str, Any]] = {}
        ok = failed = 0
        for udid in udids:
            try:
                driver = self.bot.get_driver(udid)
                package = getattr(driver, "current_package", None)
                activity = getattr(driver, "current_activity", None)
                results[udid] = {
                    "ok": True,
                    "package": str(package) if package is not None else None,
                    "activity": str(activity) if activity is not None else None,
                }
                ok += 1
            except Exception as exc:
                results[udid] = {"ok": False, "error": str(exc)}
                failed += 1
        return (
            {"ok": ok, "failed": failed, "devices": results},
            f"Health check: {ok} ok, {failed} failed",
        )

    def _do_bulk(self, job_id: str, payload: Dict[str, Any]) -> Any:
        platform_key = payload.get("platform", self._default_platform)
        adapter = self._platforms.get(platform_key)
        if adapter is None:
            raise ValueError(f"unknown platform {platform_key!r}")
        action = payload["action"]
        target = payload["target"]
        items = list(payload["items"])
        interval = float(payload.get("interval", 0.0))
        retries = int(payload.get("retries", 0))
        method_name = ACTION_METHODS.get(action)
        handler = getattr(adapter, method_name, None) if method_name else None
        if not callable(handler):
            raise ValueError(f"{adapter.label} does not implement {action!r}")

        if target == "all" and not self.bot.device_ids:
            raise RuntimeError("No connected devices. Run Connect all first.")

        def run_item(driver: Any, udid: str) -> Any:
            driver = self._live_driver(driver, udid)
            params_now = self._action_params(action, item)
            key = ""
            try:
                key = self._gate(platform_key, action, udid, params_now)
                self._consume_limit(platform_key, action, udid)
                try:
                    value = handler(driver, **params_now)
                finally:
                    self._return_home(adapter, driver, udid)
            except Exception as exc:
                self._record_analytics(platform_key, action, udid, False)
                self._audit(platform_key, action, udid, key, False, str(exc))
                raise
            self._mark_done(platform_key, action, udid, key)
            self._record_analytics(platform_key, action, udid, True)
            self._audit(platform_key, action, udid, key, True)
            return value

        total = len(items)
        done = ok = failed = 0
        results: List[Dict[str, Any]] = []
        self._set_progress(
            job_id,
            {
                "total": total,
                "done": 0,
                "ok": 0,
                "failed": 0,
                "current": self._item_label(action, items[0]) if items else "",
            },
        )

        for item in items:
            if self._is_cancelled(job_id):
                raise _JobCancelled(
                    f"Cancelled after {done}/{total} item(s)",
                    {"ok": ok, "failed": failed, "items": results},
                )

            attempts = max(1, retries + 1)
            item_ok = item_failed = 0
            last_error = ""
            for attempt in range(1, attempts + 1):
                item_ok = item_failed = 0
                last_error = ""
                # A send that cannot be confirmed may already be posted; a retry
                # would post it again, so such an item is never repeated.
                unconfirmed = False
                try:
                    if target == "all":
                        tasks = self.bot.run_on_devices(
                            lambda driver, udid: run_item(driver, udid),
                            max_workers=self._max_workers,
                        )
                        item_ok = sum(1 for task in tasks.values() if task.ok)
                        item_failed = len(tasks) - item_ok
                        if item_failed:
                            last_error = "; ".join(
                                str(task.error)
                                for task in tasks.values()
                                if not task.ok
                            )[:500]
                            unconfirmed = any(
                                isinstance(task.error, UnconfirmedActionError)
                                for task in tasks.values()
                                if not task.ok
                            )
                    else:
                        run_item(self.bot.get_driver(target), target)
                        item_ok = 1
                except Exception as exc:
                    item_ok = 0
                    item_failed = 1
                    last_error = str(exc)
                    unconfirmed = isinstance(exc, UnconfirmedActionError)

                # Retry only when the whole item failed; never repeat devices
                # that already succeeded within the same item, and never repeat
                # an action that may already have been performed.
                if (
                    item_failed == 0
                    or item_ok > 0
                    or unconfirmed
                    or attempt >= attempts
                ):
                    break
                time.sleep(1.0)

            done += 1
            ok += item_ok
            failed += item_failed
            results.append(
                {
                    "index": done,
                    "params": item,
                    "ok": item_ok,
                    "failed": item_failed,
                    "error": last_error or None,
                }
            )
            next_label = (
                self._item_label(action, items[done])
                if done < total
                else ""
            )
            self._set_progress(
                job_id,
                {
                    "total": total,
                    "done": done,
                    "ok": ok,
                    "failed": failed,
                    "current": next_label,
                },
            )

            if interval > 0 and done < total:
                try:
                    self._sleep_cancellable(job_id, interval)
                except _JobCancelled:
                    raise _JobCancelled(
                        f"Cancelled after {done}/{total} item(s)",
                        {"ok": ok, "failed": failed, "items": results},
                    )

        message = (
            f"{adapter.label} bulk {action}: {done}/{total} item(s), "
            f"{ok} ok, {failed} failed"
        )
        return {"ok": ok, "failed": failed, "items": results}, message

    def _set_message(self, job_id: str, message: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["message"] = message

    def _set_progress(self, job_id: str, progress: Dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["progress"] = progress

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            return bool(job and job.get("cancel_requested"))

    def _sleep_cancellable(self, job_id: str, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._is_cancelled(job_id):
                raise _JobCancelled("Cancelled during interval")
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))

    @staticmethod
    def _item_label(action: str, item: Dict[str, str]) -> str:
        if action == "follow":
            return f"@{item.get('username', '')}"
        text = item.get("text", "").replace("\n", " ")
        if len(text) > 40:
            text = text[:40] + "…"
        if action == "comment":
            url = item.get("url", "")
            return f"{url} · {text}" if url else text
        if action == "report":
            url = item.get("url", "")
            reason = item.get("reason", "i_dont_like")
            return f"{url} · {reason}"
        if action in {"like", "save"}:
            return item.get("url", "")
        return text

    def _do_campaign(self, job_id: str, payload: Dict[str, Any]) -> Any:
        """Run text posts sequentially across the selected platforms."""

        target = payload.get("target", "all")
        steps = list(payload.get("steps") or [])
        interval = float(payload.get("interval", 0.0))
        results: List[Dict[str, Any]] = []
        ok = failed = 0
        for index, step in enumerate(steps, 1):
            if self._is_cancelled(job_id):
                raise _JobCancelled(
                    "Campaign cancelled",
                    {"steps": results, "ok": ok, "failed": failed},
                )
            platform_key = step["platform"]
            adapter = self._platforms.get(platform_key)
            self._set_progress(
                job_id,
                {
                    "total": len(steps),
                    "done": index - 1,
                    "ok": ok,
                    "failed": failed,
                    "current": adapter.label if adapter else platform_key,
                },
            )
            try:
                result, _message = self._do_action(
                    {
                        "platform": platform_key,
                        "action": step["action"],
                        "target": target,
                        "params": dict(step.get("params") or {}),
                    }
                )
                step_ok = int(result.get("ok", 0))
                step_failed = int(result.get("failed", 0))
                ok += step_ok
                failed += step_failed
                results.append(
                    {
                        "platform": platform_key,
                        "ok": step_ok,
                        "failed": step_failed,
                        "result": result,
                    }
                )
            except Exception as exc:  # keep remaining platforms running
                failed += 1
                results.append(
                    {
                        "platform": platform_key,
                        "ok": 0,
                        "failed": 1,
                        "error": str(exc),
                    }
                )
            self._set_progress(
                job_id,
                {
                    "total": len(steps),
                    "done": index,
                    "ok": ok,
                    "failed": failed,
                    "current": adapter.label if adapter else platform_key,
                },
            )
            if index < len(steps) and interval > 0:
                self._sleep_cancellable(job_id, interval)
        return (
            {"steps": results, "ok": ok, "failed": failed},
            f"Campaign: {len(results)} platform(s), {ok} ok, {failed} failed",
        )

    def _action_params(
        self, action: str, params: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """Copy action parameters and inject the configured pause range.

        Platform adapters accept a ``delay_range`` keyword; manifests and the
        UI do not need to know about it, so the tuning configured at startup is
        applied here instead. An explicit ``delay_range`` always wins.
        """

        values = dict(params or {})
        if (
            self._action_delay_range is not None
            and action in ACTION_FIELDS
            and "delay_range" not in values
        ):
            values["delay_range"] = self._action_delay_range
        return values

    def _return_home(
        self, adapter: PlatformAdapter, driver: Any, udid: str
    ) -> None:
        """Leave the phone on the platform home feed after an action.

        Best effort: a failure here never fails the job, because the action
        itself already finished (and its result/UI dump was captured).
        """

        go_home = getattr(adapter, "go_home", None)
        if not callable(go_home):
            return
        try:
            go_home(driver)
            logging.getLogger(LOGGER_NAME).debug(
                "Returned %s to the %s home feed", udid, adapter.label
            )
        except Exception:
            logging.getLogger(LOGGER_NAME).debug(
                "Could not return %s to the home feed", udid, exc_info=True
            )

    def _do_human(self, job_id: str, payload: Dict[str, Any]) -> Any:
        """Run a human-like browsing session on the selected device(s)."""

        platform_key = payload.get("platform", self._default_platform)
        adapter = self._platforms.get(platform_key)
        seconds = float(payload.get("seconds", HUMAN_ACTIVITY_SECONDS))
        target = payload.get("target", "all")

        if target == "all" and not self.bot.device_ids:
            raise RuntimeError("No connected devices. Run Connect all first.")
        udids = None if target == "all" else (list(target) if isinstance(target, list) else [target])

        minutes = seconds / 60.0
        self._set_message(
            job_id, f"Aktivitas manusia {minutes:g} menit berjalan…"
        )

        def stop() -> bool:
            return self._is_cancelled(job_id)

        def browse(driver: Any, app: Any, length: float, last: bool) -> Dict[str, Any]:
            package, _ = self._open_platform_app(driver, app)
            return human_browse(
                driver,
                seconds=length,
                package=package,
                root_activities=tuple(app.info.main_activities),
                should_stop=stop,
                style=getattr(app, "browse_style", "feed"),
                go_home_after=last,
            )

        def run(driver: Any, udid: str) -> Any:
            driver = self._live_driver(driver, udid)
            if adapter is not None:
                stats = browse(driver, adapter, seconds, True)
                stats["apps"] = {adapter.info.key: stats["seconds"]}
                return stats
            return self._browse_mix(driver, seconds, browse, stop)

        tasks = self.bot.run_on_devices(
            run, udids, max_workers=self._max_workers
        )
        devices: Dict[str, Any] = {}
        ok = 0
        first_error = ""
        for udid, task in tasks.items():
            if task.ok:
                ok += 1
                devices[udid] = {"ok": True, "result": task.result}
            else:
                devices[udid] = {"ok": False, "error": str(task.error)}
                if not first_error:
                    first_error = f"{udid}: {_job_error_note(task.error)}"
        failed = len(devices) - ok

        if self._is_cancelled(job_id):
            raise _JobCancelled(
                "Aktivitas manusia dibatalkan",
                {"ok": ok, "failed": failed, "devices": devices},
            )

        message = f"Aktivitas manusia {minutes:g} menit: {ok} ok, {failed} failed"
        summary = next(
            (
                entry["result"]
                for entry in devices.values()
                if entry.get("ok") and entry.get("result")
            ),
            None,
        )
        if summary:
            message += (
                f" · {summary.get('scrolls', 0)} scroll, "
                f"{summary.get('watches', 0)} tonton, "
                f"{summary.get('backs', 0)} back"
            )
            apps = summary.get("apps") or {}
            if len(apps) > 1:
                labels = {key: a.label for key, a in self._platforms.items()}
                message += " · " + ", ".join(
                    f"{labels.get(key, key)} {value / 60:.0f}m" for key, value in apps.items()
                )
        if first_error:
            message += f" · {first_error}"
        return {"ok": ok, "failed": failed, "devices": devices}, message

    def _browse_mix(
        self,
        driver: Any,
        seconds: float,
        browse: Callable[[Any, Any, float, bool], Dict[str, Any]],
        stop: Callable[[], bool],
    ) -> Dict[str, Any]:
        """Hop between the installed apps in random 1-3 minute stretches."""
        rng = random.Random()
        apps = [a for a in self._platforms.values() if self._installed_package(driver, a)]
        if not apps:
            raise RuntimeError("Tidak ada aplikasi sosmed yang terpasang di HP ini")
        totals: Dict[str, Any] = {"seconds": 0.0, "scrolls": 0, "watches": 0, "backs": 0,
                                  "cancelled": False, "apps": {}}
        started = time.monotonic()
        previous = None
        while not stop():
            # Wall clock, or the time the apps report (whichever is further)
            used = max(time.monotonic() - started, totals["seconds"])
            remaining = seconds - used
            if remaining < 15:
                break
            choices = [a for a in apps if a is not previous] or apps
            app = rng.choice(choices)
            stretch = min(remaining, rng.uniform(*HUMAN_MIX_STRETCH))
            if remaining - stretch < 30:  # do not leave a tiny tail
                stretch = remaining
            last = stretch >= remaining - 1
            try:
                stats = browse(driver, app, stretch, last)
            except RuntimeError:
                # e.g. the app would not open: try the others
                apps = [a for a in apps if a is not app]
                if not apps:
                    raise
                continue
            for key in ("seconds", "scrolls", "watches", "backs"):
                totals[key] += stats.get(key, 0)
            totals["apps"][app.info.key] = totals["apps"].get(app.info.key, 0) + stats.get("seconds", 0)
            previous = app
            if stats.get("cancelled"):
                totals["cancelled"] = True
                break
        totals["seconds"] = round(totals["seconds"], 1)
        press = getattr(driver, "press_keycode", None)
        if callable(press):
            try:
                press(KEYCODE_HOME)
            except Exception:
                pass
        return totals

    def _do_action(self, payload: Dict[str, Any]) -> Any:
        platform_key = payload.get("platform", self._default_platform)
        adapter = self._platforms.get(platform_key)
        if adapter is None:
            raise ValueError(f"unknown platform {platform_key!r}")
        action = payload["action"]
        target = payload["target"]
        params = self._action_params(action, payload["params"])
        method_name = ACTION_METHODS.get(action)
        handler = getattr(adapter, method_name, None) if method_name else None
        if not callable(handler):
            raise ValueError(
                f"{adapter.label} does not implement {action!r}"
            )

        text_mode = payload.get("text_mode")
        random_text = text_mode in PER_PHONE_TEXT_MODES
        dry_run = bool(payload.get("dry_run"))
        texts: Dict[str, Tuple[str, str]] = {}
        ai_note = ""
        if random_text:
            phones = [target] if target != "all" else list(self.bot.device_ids)
            if text_mode == "vary":
                # A job for one chosen phone (the UI sends one per phone)
                # gets a reworded version too, so a selection never repeats.
                generated, ai_note = self._varied_post_texts(
                    params["text"], len(phones), keep_original=target == "all"
                )
            else:
                generated, ai_note = self._random_post_texts(
                    len(phones), payload.get("topic", "")
                )
            texts = dict(zip(phones, generated))

        def fallback_text() -> Tuple[str, str]:
            if text_mode == "vary":
                used = [text for text, _source in texts.values()]
                return self.post_variator.vary(params["text"], used), "dummy"
            return self.post_text_generator.generate(), "dummy"

        def random_params(udid: str) -> Dict[str, Any]:
            text, source = texts.get(udid) or fallback_text()
            logging.getLogger(LOGGER_NAME).info(
                "Per-phone post text for %s (%s): %s", udid, source, text.replace("\n", " ")
            )
            return dict(params, text=text)

        def tag(udid: str, value: Any) -> Any:
            # Which source wrote this phone's text (shown in the job details)
            serialized = _serialize(value)
            if random_text and isinstance(serialized, dict):
                serialized["text_source"] = (texts.get(udid) or ("", "dummy"))[1]
            return serialized

        def run(driver: Any, udid: str) -> Any:
            driver = self._live_driver(driver, udid)
            call_params = params
            if dry_run:
                return run_dry(driver, udid)
            if random_text:
                call_params = random_params(udid)
            key = ""
            try:
                key = self._gate(platform_key, action, udid, call_params)
                self._consume_limit(platform_key, action, udid)
                try:
                    value = handler(driver, **call_params)
                finally:
                    self._return_home(adapter, driver, udid)
            except Exception as exc:
                self._record_analytics(platform_key, action, udid, False)
                self._audit(platform_key, action, udid, key, False, str(exc))
                raise
            self._mark_done(platform_key, action, udid, key)
            self._record_analytics(platform_key, action, udid, True)
            self._audit(platform_key, action, udid, key, True)
            if action == "switch":
                self._remember_switch(udid, value, adapter)
            return tag(udid, value)

        def run_dry(driver: Any, udid: str) -> Any:
            call_params = dict(params)
            if random_text:
                call_params = random_params(udid)
            key = ""
            try:
                key = self._check_allowlist(action, call_params)
                try:
                    value = handler(driver, dry_run=True, **call_params)
                finally:
                    self._return_home(adapter, driver, udid)
            except Exception as exc:
                self._audit(
                    platform_key, action, udid, key, False, str(exc), dry_run=True
                )
                raise
            self._audit(platform_key, action, udid, key, True, dry_run=True)
            return tag(udid, value)

        if target != "all":
            driver = self.bot.get_driver(target)
            value = run(driver, target)
            devices = {target: {"ok": True, "result": _serialize(value)}}
            return {
                "ok": 1,
                "failed": 0,
                "devices": devices,
            }, (
                ("Uji tanpa kirim · " if dry_run else "")
                + f"{adapter.label} {action} on {target}: ok"
                f"{_switch_active_note(action, devices)}"
                f"{_text_source_note(texts, ai_note)}"
            )

        if not self.bot.device_ids:
            raise RuntimeError("No connected devices. Run Connect all first.")

        tasks = self.bot.run_on_devices(run, max_workers=self._max_workers)
        devices: Dict[str, Any] = {}
        ok = 0
        first_error = ""
        for udid, task in tasks.items():
            if task.ok:
                ok += 1
                devices[udid] = {"ok": True, "result": _serialize(task.result)}
            else:
                devices[udid] = {"ok": False, "error": str(task.error)}
                if not first_error:
                    first_error = f"{udid}: {_job_error_note(task.error)}"
        failed = len(devices) - ok
        message = f"{adapter.label} {action}: {ok} ok, {failed} failed"
        if dry_run:
            message = f"Uji tanpa kirim · {message}"
        # Which profile became active matters, especially for "next".
        message += _switch_active_note(action, devices)
        message += _text_source_note(texts, ai_note)
        if first_error:
            message += f" · {first_error}"
        return {
            "ok": ok,
            "failed": failed,
            "devices": devices,
        }, message

    def _random_post_texts(self, count: int, topic: str = "") -> Tuple[List[Tuple[str, str]], str]:
        """*count* different post texts: AI first, offline texts for the rest.

        The AI is asked in batches (one request writes several versions) until
        every phone has a text, the AI fails, or :data:`AI_TEXT_BUDGET` runs
        out. Returns ``([(text, "ai"|"dummy"), ...], why_the_ai_stopped)``.
        """
        texts: List[Tuple[str, str]] = []
        seen: set = set()
        note = ""
        generator = self._ai_text
        if generator is not None and count > 0:
            many = getattr(generator, "generate_many", None)
            deadline = time.monotonic() + AI_TEXT_BUDGET
            attempts = 0
            while len(texts) < count and time.monotonic() < deadline:
                attempts += 1
                if attempts > count // AI_TEXT_BATCH + 3:
                    break  # the model keeps repeating itself
                need = count - len(texts)
                try:
                    batch = (
                        many(topic, min(need, AI_TEXT_BATCH))
                        if callable(many)
                        else [generator.generate(topic)]
                    )
                except Exception as exc:  # noqa: BLE001 - fall back to offline texts
                    note = _short_error(str(exc))
                    logging.getLogger(LOGGER_NAME).warning(
                        "AI post text failed, using offline texts: %s", note
                    )
                    break
                for text in batch or []:
                    text = (text or "").strip()
                    if text and text not in seen and len(texts) < count:
                        seen.add(text)
                        texts.append((text, "ai"))
            if len(texts) < count and not note:
                note = "AI tidak menulis cukup teks"
        elif generator is None:
            note = "AI tidak aktif"
        while len(texts) < count:
            text = self.post_text_generator.generate()
            for _ in range(20):  # the offline bank rarely repeats; make sure
                if text not in seen:
                    break
                text = self.post_text_generator.generate()
            seen.add(text)
            texts.append((text, "dummy"))
        return texts, note

    def _varied_post_texts(
        self, base: str, count: int, keep_original: bool = True
    ) -> Tuple[List[Tuple[str, str]], str]:
        """*count* different versions of *base*; the first is *base* itself
        when *keep_original*. Versions handed out recently (by earlier
        single-phone jobs) are not used again.

        The AI rewords the text in batches; a rewrite that lost a link, a
        mention, a hashtag or a number is dropped. Phones still without a text
        get an offline variation (:class:`PostVariator`). Returns
        ``([(text, "original"|"ai"|"dummy"), ...], why_the_ai_stopped)``.
        """
        base = base.strip()
        if count <= 0:
            return [], ""
        with self._lock:
            recent = set(self._recent_variants.get(base, ()))
        texts: List[Tuple[str, str]] = []
        if keep_original and base not in recent:
            texts.append((base, "original"))
        seen = {base} | recent
        note = ""
        generator = self._ai_text
        rewrite = getattr(generator, "rewrite_many", None) if generator else None
        if len(texts) < count and callable(rewrite):
            deadline = time.monotonic() + AI_TEXT_BUDGET
            attempts = 0
            dropped = 0
            while len(texts) < count and time.monotonic() < deadline:
                attempts += 1
                if attempts > count // AI_TEXT_BATCH + 3:
                    break  # the model keeps repeating itself
                need = count - len(texts)
                try:
                    batch = rewrite(base, min(need, AI_TEXT_BATCH))
                except Exception as exc:  # noqa: BLE001 - fall back to offline texts
                    note = _short_error(str(exc))
                    logging.getLogger(LOGGER_NAME).warning(
                        "AI rewording failed, using offline variations: %s", note
                    )
                    break
                for text in batch or []:
                    text = (text or "").strip()
                    if not text or text in seen or len(texts) >= count:
                        continue
                    if not keeps_protected(base, text):
                        dropped += 1  # a link/number/name went missing
                        continue
                    seen.add(text)
                    texts.append((text, "ai"))
            if len(texts) < count and not note:
                note = (
                    f"{dropped} versi AI mengubah tautan/angka"
                    if dropped
                    else "AI tidak menulis cukup versi"
                )
        elif len(texts) < count:
            note = "AI tidak aktif" if generator is None else "AI tidak bisa memparafrase"
        while len(texts) < count:
            text = self.post_variator.vary(base, seen)
            seen.add(text)
            texts.append((text, "dummy"))
        with self._lock:
            used = self._recent_variants.pop(base, deque(maxlen=RECENT_VARIANTS))
            used.extend(text for text, _source in texts)
            self._recent_variants[base] = used
            while len(self._recent_variants) > RECENT_VARIANT_BASES:
                self._recent_variants.pop(next(iter(self._recent_variants)))
        return texts, note

    def _remember_account(self, udid: str, name: str, accounts: Sequence[str] = ()) -> None:
        if not name:
            return
        with self._lock:
            entry: Dict[str, Any] = {"name": name, "checked_at": time.time()}
            previous = self._accounts.get(udid, {}).get("accounts") or []
            entry["accounts"] = list(accounts) or list(previous)
            self._accounts[udid] = entry
        self._persist_state()

    def _remember_switch(self, udid: str, value: Any, adapter: Any = None) -> None:
        name = getattr(value, "to_account", "") or ""
        if not name:
            return
        if adapter is None or adapter.can_read_account:
            # The platform whose profile the tile's "Cek akun" reads (Facebook)
            self._remember_account(udid, name)
            return
        with self._lock:
            self._app_accounts.setdefault(udid, {})[adapter.key] = {
                "name": name,
                "label": adapter.label,
                "checked_at": time.time(),
            }
        self._persist_state()

    def _do_account(self, payload: Dict[str, Any]) -> Any:
        platform_key = payload.get("platform", self._default_platform)
        adapter = self._platforms.get(platform_key)
        if adapter is None:
            raise ValueError(f"unknown platform {platform_key!r}")
        target = payload.get("target", "all")
        if target == "all" and not self.bot.device_ids:
            raise RuntimeError("No connected devices. Run Connect all first.")
        udids = None if target == "all" else [target]
        options = self._action_params("switch", {})

        def run(driver: Any, udid: str) -> Any:
            driver = self._live_driver(driver, udid)
            try:
                value = adapter.read_account(driver, **options)
            finally:
                self._return_home(adapter, driver, udid)
            self._remember_account(
                udid, getattr(value, "account", ""), getattr(value, "accounts", ())
            )
            return _serialize(value)

        tasks = self.bot.run_on_devices(run, udids, max_workers=self._max_workers)
        devices: Dict[str, Any] = {}
        names: List[str] = []
        first_error = ""
        for udid, task in tasks.items():
            if task.ok:
                devices[udid] = {"ok": True, "result": task.result}
                account = (task.result or {}).get("account")
                if account:
                    names.append(f"{udid}: {account}")
            else:
                devices[udid] = {"ok": False, "error": str(task.error)}
                if not first_error:
                    first_error = f"{udid}: {_job_error_note(task.error)}"
        ok = sum(1 for entry in devices.values() if entry["ok"])
        failed = len(devices) - ok
        message = f"Cek akun: {ok} ok, {failed} failed"
        if names:
            message += " · " + ", ".join(names)
        if first_error:
            message += f" · {first_error}"
        return {"ok": ok, "failed": failed, "devices": devices}, message

    def job_detail(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Full job record for the activity panel, plus its failure screenshots."""

        job = self.get_job(job_id)
        if job is None:
            return None
        detail = _serialize(
            {
                key: job.get(key)
                for key in (
                    "id",
                    "type",
                    "label",
                    "status",
                    "message",
                    "progress",
                    "payload",
                    "result",
                    "error",
                    "created_at",
                    "started_at",
                    "finished_at",
                )
            }
        )
        text = json.dumps(detail, ensure_ascii=False)
        names: List[str] = []
        for match in re.finditer(r"[A-Za-z0-9_-]+-\d{8}-\d{6}\.png", text):
            name = match.group(0)
            if name not in names and (artifact_dir() / name).is_file():
                names.append(name)
        detail["artifacts"] = names
        return detail

    # ------------------------------------------------------------------
    # Appium servers and automatic device detection
    # ------------------------------------------------------------------
    def _require_appium(self) -> Any:
        if self.appium is None:
            raise ValueError(
                "Appium berjalan di host lain; start/restart hanya bisa untuk "
                "server lokal (127.0.0.1)"
            )
        return self.appium

    def _ports_for(self, target: Any) -> List[int]:
        specs = list(self.rack.devices)
        if target in (None, "", "all"):
            ports = {int(spec.appium_port) for spec in specs}
        elif isinstance(target, int) or str(target).isdigit():
            ports = {int(target)}
            if not any(int(spec.appium_port) == int(target) for spec in specs):
                raise ValueError(f"port {target} tidak ada di rack")
        else:
            match = [spec for spec in specs if spec.udid == str(target)]
            if not match:
                raise ValueError(f"unknown device {target!r}")
            ports = {int(match[0].appium_port)}
        if not ports:
            raise ValueError("rack masih kosong")
        return sorted(ports)

    def submit_appium(self, op: str, target: Any = "all") -> Dict[str, Any]:
        """Queue a start/restart/stop of the Appium server(s) of *target*."""
        self._require_appium()
        if op not in {"start", "restart", "stop"}:
            raise ValueError("op must be start, restart or stop")
        ports = self._ports_for(target)
        names = {"start": "Start", "restart": "Restart", "stop": "Stop"}
        where = "semua" if target in (None, "", "all") else str(target)
        return self._submit(
            "appium",
            {"op": op, "ports": ports},
            f"{names[op]} Appium · {where} ({len(ports)} port)",
        )

    def _do_appium(self, payload: Dict[str, Any]) -> Any:
        manager = self._require_appium()
        op = payload.get("op")
        ports = [int(port) for port in payload.get("ports") or []]

        def one(port: int) -> Tuple[int, Dict[str, Any]]:
            udids = [
                spec.udid for spec in self.rack.devices if int(spec.appium_port) == port
            ]
            connected = [udid for udid in udids if udid in self.bot.device_ids]
            if op in {"restart", "stop"}:
                # The session dies with the server: close it cleanly first
                for udid in connected:
                    self.screen_streams.close_device(udid)
                    try:
                        self.bot.disconnect_device(udid, ignore_missing=True)
                    except Exception:
                        logging.getLogger(LOGGER_NAME).debug(
                            "disconnect before %s failed for %s", op, udid, exc_info=True
                        )
            try:
                if op == "start":
                    outcome = manager.start(port)
                elif op == "restart":
                    outcome = manager.restart(port)
                else:
                    outcome = manager.stop(port)
            except (AppiumManagerError, ValueError, OSError) as exc:
                return port, {"ok": False, "error": str(exc), "udids": udids}
            if op == "stop":
                # Stopped on purpose: the auto mode must not start it again
                self._auto_started[port] = float("inf")
            elif not payload.get("auto"):
                self._auto_started.pop(port, None)
            entry: Dict[str, Any] = {
                "ok": True,
                "action": outcome.get("action"),
                "pid": outcome.get("pid"),
                "udids": udids,
            }
            if op == "restart" and connected:
                entry["reconnected"] = self._connect_specs(
                    [spec for spec in self.rack.devices if spec.udid in connected]
                )
            return port, entry

        results = self._parallel(one, ports)
        self._expire_health()
        ok = [port for port, entry in results.items() if entry["ok"]]
        failed = {port: entry for port, entry in results.items() if not entry["ok"]}
        verb = {"start": "start", "restart": "restart", "stop": "stop"}.get(op, op)
        message = f"Appium {verb}: {len(ok)}/{len(ports)} port ok"
        if failed:
            message += " · gagal: " + "; ".join(
                f"{port} ({_short_error(entry['error'])})" for port, entry in failed.items()
            )
        return {
            "ok": len(ok),
            "failed": len(failed),
            "ports": {str(port): entry for port, entry in results.items()},
        }, message

    def _parallel(self, func: Callable[[int], Tuple[int, Dict[str, Any]]], items: Sequence[int]) -> Dict[int, Dict[str, Any]]:
        from concurrent.futures import ThreadPoolExecutor

        if not items:
            return {}
        with ThreadPoolExecutor(max_workers=min(APPIUM_PARALLEL, len(items))) as pool:
            return dict(pool.map(func, items))

    def _connect_specs(self, specs: Sequence[DeviceSpec]) -> List[str]:
        if not specs:
            return []
        subset = self._connect_rack(specs)
        try:
            connected = list(self.bot.connect_devices(subset, continue_on_error=True))
        except Exception:
            logging.getLogger(LOGGER_NAME).warning(
                "Reconnect after Appium change failed", exc_info=True
            )
            return []
        self._prepare_phones(connected)
        return connected

    def _prepare_phones(self, udids: Sequence[str]) -> Dict[str, List[str]]:
        """Fix settings that block automation; ``{udid: changed labels}``."""
        from concurrent.futures import ThreadPoolExecutor

        adb_states = self._health.get("adb") or {}
        # Only phones adb can reach from here (remote GADS phones are skipped)
        local = [u for u in udids if adb_states.get(u, "device") == "device"]
        if not local:
            return {}

        def one(udid: str) -> Tuple[str, List[str]]:
            try:
                return udid, prepare_phone(self.screen_streams.adb, udid)["changed"]
            except Exception:  # never fail a connect on housekeeping
                logging.getLogger(LOGGER_NAME).debug(
                    "Preparing %s failed", udid, exc_info=True
                )
                return udid, []

        with ThreadPoolExecutor(max_workers=min(8, len(local))) as pool:
            done = dict(pool.map(one, local))
        changed = {udid: labels for udid, labels in done.items() if labels}
        for udid, labels in changed.items():
            logging.getLogger(LOGGER_NAME).info(
                "Switched off on %s: %s", udid, ", ".join(labels)
            )
        return changed

    def _expire_health(self) -> None:
        with self._health_lock:
            self._health = dict(self._health, at=-DEVICE_HEALTH_TTL)

    def _shared_port(self) -> Optional[int]:
        """The one Appium port of a shared rack, ``None`` otherwise."""
        if not self.rack.shared_appium:
            return None
        ports = sorted({int(spec.appium_port) for spec in self.rack.devices})
        return ports[0] if ports else DEFAULT_APPIUM_PORT

    def _connect_rack(self, specs: Sequence[DeviceSpec]) -> Rack:
        """Subset rack for a connect, each phone with its own systemPort.

        UiAutomator2 forwards one host port per session. The port is taken
        from the phone's place in the rack (8200, 8201, ...), so it stays
        unique when every phone shares one Appium server. Only for Appium on
        this machine; a value set in the manifest wins.
        """
        host = str(getattr(self.bot, "host", self.rack.host or "127.0.0.1") or "")
        order = {spec.udid: index for index, spec in enumerate(self.rack.devices)}
        prepared: List[DeviceSpec] = []
        for spec in specs:
            options = dict(spec.connect_options)
            index = order.get(spec.udid)
            if host in LOCAL_HOSTS and index is not None and index < SYSTEM_PORT_SPAN:
                extra = dict(options.get("extra_capabilities") or {})
                if "appium:systemPort" not in extra and "systemPort" not in extra:
                    extra["appium:systemPort"] = SYSTEM_PORT_BASE + index
                options["extra_capabilities"] = extra
            prepared.append(
                DeviceSpec(udid=spec.udid, appium_port=spec.appium_port, connect_options=options)
            )
        return Rack(
            name=f"{self.rack.name}-subset",
            devices=prepared,
            host=self.rack.host,
            shared_appium=True,  # a subset may hold phones of one shared server
        )

    def submit_appium_mode(self, shared: Any) -> Dict[str, Any]:
        """Queue switching between one shared server and one server per phone."""
        self._require_appium()
        if not isinstance(shared, bool):
            raise ValueError("shared must be true or false")
        if self._manifest_path is None:
            raise ValueError("Manifest path tidak tersedia; jalankan dashboard dengan --manifest")
        if not self.rack.devices:
            raise ValueError("rack masih kosong")
        label = "Mode Appium: satu server untuk semua HP" if shared else "Mode Appium: satu server per HP"
        return self._submit("appium_mode", {"shared": shared}, label)

    def _do_appium_mode(self, payload: Dict[str, Any]) -> Any:
        manager = self._require_appium()
        shared = bool(payload.get("shared"))
        old_ports = sorted({int(spec.appium_port) for spec in self.rack.devices})
        if shared:
            port = old_ports[0] if old_ports else DEFAULT_APPIUM_PORT
            new_ports = {spec.udid: port for spec in self.rack.devices}
        else:
            # 4723, 4724, ... in rack order (ports held by other programs skipped)
            used: set = set()
            new_ports = {}
            for spec in self.rack.devices:
                port = self._next_free_port(used)
                used.add(port)
                new_ports[spec.udid] = port
        unchanged = shared == self.rack.shared_appium and all(
            int(spec.appium_port) == new_ports[spec.udid] for spec in self.rack.devices
        )
        if unchanged:
            return {"ok": 1, "failed": 0, "ports": old_ports}, "Mode Appium tidak berubah"

        connected = [spec.udid for spec in self.rack.devices if spec.udid in self.bot.device_ids]
        for udid in connected:
            self.screen_streams.close_device(udid)
            try:
                self.bot.disconnect_device(udid, ignore_missing=True)
            except Exception:
                logging.getLogger(LOGGER_NAME).debug("disconnect %s failed", udid, exc_info=True)

        specs = [
            DeviceSpec(udid=spec.udid, appium_port=new_ports[spec.udid],
                       connect_options=dict(spec.connect_options))
            for spec in self.rack.devices
        ]
        rack = Rack(name=self.rack.name, devices=specs, host=self.rack.host, shared_appium=shared)
        with self._lock:
            self._write_manifest(rack)
            self.rack = rack

        wanted = sorted(set(new_ports.values()))
        stopped: List[int] = []
        for port in sorted(set(old_ports) - set(wanted)):
            # Servers nobody uses any more: give their memory back
            try:
                if manager.stop(port).get("action") == "stopped":
                    stopped.append(port)
            except (AppiumManagerError, ValueError, OSError):
                logging.getLogger(LOGGER_NAME).info("Left Appium on port %s running", port)
            self._auto_started.pop(port, None)

        def start(port: int) -> Tuple[int, Dict[str, Any]]:
            try:
                return port, {"ok": True, "action": manager.start(port).get("action")}
            except (AppiumManagerError, ValueError, OSError) as exc:
                return port, {"ok": False, "error": str(exc)}

        started = self._parallel(start, wanted)
        reconnected = self._connect_specs([s for s in rack.devices if s.udid in connected])
        self._expire_health()
        failed_ports = [p for p, entry in started.items() if not entry["ok"]]
        mode = "satu server untuk semua HP" if shared else "satu server per HP"
        message = (
            f"Mode Appium: {mode} · port {', '.join(map(str, wanted))}"
            f" · {len(reconnected)}/{len(connected)} HP disambung lagi"
        )
        if stopped:
            message += f" · server dimatikan: {', '.join(map(str, stopped))}"
        if failed_ports:
            message += f" · gagal start: {', '.join(map(str, failed_ports))}"
        return {
            "ok": len(wanted) - len(failed_ports),
            "failed": len(failed_ports),
            "shared": shared,
            "ports": wanted,
            "stopped": stopped,
            "reconnected": reconnected,
        }, message

    def set_auto_devices(self, enabled: Any) -> Dict[str, Any]:
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false")
        self._auto_devices = enabled
        self._persist_state()
        logging.getLogger(LOGGER_NAME).info(
            "Automatic device detection %s", "on" if enabled else "off"
        )
        return {"auto_devices": enabled}

    def add_devices(self, serials: Iterable[str]) -> List[DeviceSpec]:
        """Append phones to the rack (next free slot and port) and save it.

        Unlike :meth:`save_config` this never touches the phones that are
        already connected: existing slots, ports and sessions stay as they are.
        """
        with self._lock:
            known = {spec.udid for spec in self.rack.devices}
            fresh = [s for s in dict.fromkeys(str(x).strip() for x in serials) if s and s not in known]
            if not fresh:
                return []
            if len(self.rack.devices) + len(fresh) > MAX_RACK_DEVICES:
                raise ValueError(f"maksimal {MAX_RACK_DEVICES} device per rack")
            ports = {int(spec.appium_port) for spec in self.rack.devices}
            slots = {
                str(spec.connect_options.get("device_name") or spec.udid)
                for spec in self.rack.devices
            }
            added: List[DeviceSpec] = []
            shared_port = self._shared_port()
            for serial in fresh:
                # Shared mode: every phone talks to the one server
                port = shared_port if shared_port else self._next_free_port(ports)
                ports.add(port)
                number = 1
                while f"slot-{number:02d}" in slots:
                    number += 1
                slot = f"slot-{number:02d}"
                slots.add(slot)
                added.append(DeviceSpec(udid=serial, appium_port=port, connect_options={"device_name": slot}))
            rack = Rack(
                name=self.rack.name,
                devices=list(self.rack.devices) + added,
                host=self.rack.host,
                shared_appium=self.rack.shared_appium,
            )
            self._write_manifest(rack)
            self.rack = rack
        logging.getLogger(LOGGER_NAME).info(
            "Added %s to the rack", ", ".join(f"{s.udid} ({s.connect_options['device_name']}, port {s.appium_port})" for s in added)
        )
        return added

    def _next_free_port(self, used: set) -> int:
        port = max(used) + 1 if used else 4723
        while port in used or (
            self.appium is not None
            and self.appium.listening(port)
            and not self.appium.ready(port)
        ):  # taken by something that is not an Appium server
            port += 1
        return port

    def _write_manifest(self, rack: Rack) -> None:
        if self._manifest_path is None:
            return
        existing: Dict[str, Any] = {}
        try:
            if self._manifest_path.exists():
                loaded = json.loads(self._manifest_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, Mapping):
                    existing = dict(loaded)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Manifest lama tidak bisa dibaca: {exc}") from exc
        devices = []
        for spec in rack.devices:
            entry: Dict[str, Any] = {
                "udid": spec.udid,
                "appium_port": spec.appium_port,
                "device_name": spec.connect_options.get("device_name") or spec.udid,
            }
            entry.update({k: v for k, v in spec.connect_options.items() if k != "device_name"})
            devices.append(entry)
        existing["rack"] = rack.name
        if rack.host:
            existing["host"] = rack.host
        if rack.shared_appium or "shared_appium" in existing:
            existing["shared_appium"] = rack.shared_appium
        existing["devices"] = devices
        path = self._manifest_path
        temporary = path.with_name(path.name + ".tmp")
        try:
            temporary.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, path)
        except OSError as exc:
            raise ValueError(f"Manifest tidak bisa disimpan: {exc}") from exc
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)

    def submit_auto_add(self, serials: Iterable[str]) -> Dict[str, Any]:
        serials = sorted({str(s) for s in serials})
        return self._submit(
            "auto_add",
            {"serials": serials},
            f"Tambah otomatis {len(serials)} HP: {', '.join(serials[:3])}"
            + ("…" if len(serials) > 3 else ""),
        )

    def _do_auto_add(self, payload: Dict[str, Any]) -> Any:
        serials = list(payload.get("serials") or [])
        try:
            added = self.add_devices(serials)
            ports: Dict[int, Dict[str, Any]] = {}
            if self.appium is not None and added:
                manager = self.appium

                def start(port: int) -> Tuple[int, Dict[str, Any]]:
                    try:
                        outcome = manager.start(port)
                    except (AppiumManagerError, ValueError, OSError) as exc:
                        return port, {"ok": False, "error": str(exc)}
                    return port, {"ok": True, "action": outcome.get("action")}

                ports = self._parallel(start, sorted({int(s.appium_port) for s in added}))
            ready = [s for s in added if ports.get(int(s.appium_port), {"ok": True})["ok"]]
            connected = self._connect_specs(ready)
        finally:
            self._auto_busy.difference_update(serials)
        self._expire_health()
        failed = [s.udid for s in added if s.udid not in connected]
        result = {
            "ok": len(connected),
            "failed": len(failed),
            "added": [
                {"udid": s.udid, "slot": s.connect_options.get("device_name"), "appium_port": s.appium_port}
                for s in added
            ],
            "connected": connected,
            "appium": {str(port): entry for port, entry in ports.items()},
        }
        message = f"{len(added)} HP ditambahkan, {len(connected)} tersambung"
        if failed:
            errors = [
                f"{port} ({_short_error(entry.get('error'))})"
                for port, entry in ports.items() if not entry["ok"]
            ]
            message += f" · belum tersambung: {', '.join(failed)}"
            if errors:
                message += " · Appium gagal: " + "; ".join(errors)
        return result, message

    def _auto_manage(self, health: Dict[str, Any]) -> None:
        """React to the latest ADB/Appium probe when the auto mode is on."""
        if not self._auto_devices or self.appium is None or self._closed:
            return
        adb_states = health.get("adb")
        if adb_states is None:
            return
        rack_udids = {spec.udid for spec in self.rack.devices}
        new = sorted(
            serial
            for serial, state in adb_states.items()
            if state == "device" and serial not in rack_udids and serial not in self._auto_busy
        )
        if new:
            self._auto_busy.update(new)
            try:
                self.submit_auto_add(new)
            except Exception:
                self._auto_busy.difference_update(new)
                raise
        now = time.monotonic()
        appium = health.get("appium") or {}
        dead = sorted(
            {
                int(spec.appium_port)
                for spec in self.rack.devices
                if adb_states.get(spec.udid) == "device"
                and appium.get(int(spec.appium_port)) is False
                and now - self._auto_started.get(int(spec.appium_port), -1e9) > APPIUM_AUTO_COOLDOWN
            }
        )
        if dead:
            for port in dead:
                self._auto_started[port] = now
            self._submit(
                "appium",
                {"op": "start", "ports": dead, "auto": True},
                f"Start Appium otomatis ({', '.join(map(str, dead))})",
            )

    def _device_health(self) -> Dict[str, Any]:
        """Last ADB/Appium probe; a stale one is refreshed in the background.

        ``/api/status`` is polled every second or two, so it never waits for
        ``adb devices`` or a TCP connect: it returns the previous result and a
        daemon thread refreshes it (at most one at a time).
        """

        with self._health_lock:
            health = self._health
            stale = time.monotonic() - health["at"] >= DEVICE_HEALTH_TTL
            if stale and not self._health_refreshing and not self._closed:
                self._health_refreshing = True
                threading.Thread(
                    target=self._refresh_health, name="dashboard-health", daemon=True
                ).start()
            return health

    def _refresh_health(self) -> Dict[str, Any]:
        """Probe ``adb devices`` and every Appium port once."""

        try:
            adb_states: Optional[Dict[str, str]] = None
            try:
                ready, skipped = parse_adb_devices(
                    run_adb(self.screen_streams.adb, timeout=3.0)
                )
                adb_states = {serial: "device" for serial in ready}
                adb_states.update({serial: status for serial, status in skipped})
            except Exception:
                logging.getLogger(LOGGER_NAME).debug("adb probe failed", exc_info=True)
            host = getattr(self.bot, "host", self.rack.host or "127.0.0.1")
            appium: Dict[int, bool] = {}
            for spec in list(self.rack.devices):
                port = int(spec.appium_port)
                if port in appium:
                    continue
                try:
                    with socket.create_connection((host, port), timeout=0.3):
                        appium[port] = True
                except OSError:
                    appium[port] = False
            health = {"at": time.monotonic(), "adb": adb_states, "appium": appium}
            with self._health_lock:
                self._health = health
            try:
                self._auto_manage(health)
            except Exception:
                logging.getLogger(LOGGER_NAME).warning(
                    "Automatic device handling failed", exc_info=True
                )
            return health
        finally:
            with self._health_lock:
                self._health_refreshing = False

    def _action_label(
        self,
        adapter: PlatformAdapter,
        action: str,
        target: str,
        params: Dict[str, str],
        *,
        text_mode: str = "same",
    ) -> str:
        target_label = "all devices" if target == "all" else target
        prefix = f"{adapter.label} · "
        if action == "follow":
            return f"{prefix}Follow @{params['username']} · {target_label}"
        if action == "post" and text_mode == "random":
            return f"{prefix}Post (teks acak per HP) · {target_label}"
        if action == "post":
            preview = params["text"].replace("\n", " ")
            if len(preview) > 32:
                preview = preview[:32] + "…"
            how = " (variasi per HP)" if text_mode == "vary" else ""
            return f'{prefix}Post{how} "{preview}" · {target_label}'
        if action == "comment":
            return f"{prefix}Comment · {target_label}"
        if action in {"like", "save"}:
            return f"{prefix}{action.title()} · {target_label}"
        if action == "report":
            reason = params.get("reason", "i_dont_like")
            return f"{prefix}Report ({reason}) · {target_label}"
        if action == "switch":
            account = params.get("account", "next")
            return f"{prefix}Switch akun ({account}) · {target_label}"
        return f"{prefix}{action} · {target_label}"  # pragma: no cover

    # ------------------------------------------------------------------
    # Live session audio
    # ------------------------------------------------------------------
    def set_device_muted(self, udid: str, muted: bool) -> Dict[str, Any]:
        """Mute or unmute the media audio of one connected device.

        Local devices are muted by setting the media stream volume to 0 through
        adb and restored to their previous level. Remote devices fall back to
        the Android volume-mute keycode through their Appium session.
        """

        if not isinstance(muted, bool):
            raise ValueError("muted must be true or false")
        # Raises DeviceNotConnectedError when the device has no Appium session.
        driver = self.bot.get_driver(udid)

        with self._audio_lock:
            result = set_media_muted(
                driver,
                adb=self.screen_streams.adb,
                udid=udid,
                muted=muted,
                saved_volume=self._saved_volumes.get(udid),
            )
            with self._lock:
                self._audio_muted[udid] = muted
                if muted:
                    previous = result.get("previous_volume")
                    if isinstance(previous, int) and previous > 0:
                        self._saved_volumes[udid] = previous
                else:
                    self._saved_volumes.pop(udid, None)
            self._persist_state()

        logging.getLogger(LOGGER_NAME).info(
            "Audio %s for %s via %s",
            "muted" if muted else "unmuted",
            udid,
            result.get("method", "unknown"),
        )
        return {"ok": True, "udid": udid, "muted": muted, **result}

    def set_devices_muted(self, muted: Any, target: Any = "all") -> Dict[str, Any]:
        """Mute/unmute every connected phone (or the listed ones) at once.

        Runs in parallel and returns right away: it is a volume change, so it
        does not wait behind long jobs in the queue.
        """
        from concurrent.futures import ThreadPoolExecutor

        if not isinstance(muted, bool):
            raise ValueError("muted must be true or false")
        udids = self._target_list(target)
        connected = set(self.bot.device_ids)
        if udids is None:
            udids = [spec.udid for spec in self.rack.devices if spec.udid in connected]
        if not udids:
            raise RuntimeError("No connected devices. Run Connect all first.")

        def one(udid: str) -> Tuple[str, Dict[str, Any]]:
            try:
                return udid, self.set_device_muted(udid, muted)
            except DeviceNotConnectedError:
                return udid, {"ok": False, "error": "device is not connected"}
            except Exception as exc:  # noqa: BLE001 - reported per phone
                return udid, {"ok": False, "error": _short_error(str(exc))}

        with ThreadPoolExecutor(max_workers=min(8, len(udids))) as pool:
            devices = dict(pool.map(one, udids))
        ok = sum(1 for entry in devices.values() if entry.get("ok"))
        return {
            "ok": ok,
            "failed": len(devices) - ok,
            "muted": muted,
            "devices": devices,
        }

    def generate_ai_post_text(self, topic: Any = "", count: Any = 1) -> Dict[str, Any]:
        """Write one post text with the configured OpenRouter model.

        Raises:
            RuntimeError: No API key was configured (the feature is off).
            ValueError: *topic* is not text.
            AiTextError: OpenRouter refused or failed; the message says why.
        """

        if self._ai_text is None:
            raise RuntimeError(
                f"AI text is off: set {AI_KEY_ENV} or create openrouter.key, "
                "then restart the dashboard"
            )
        if topic is None:
            topic = ""
        if not isinstance(topic, str):
            raise ValueError("topic must be text")
        try:
            amount = int(count)
        except (TypeError, ValueError):
            raise ValueError("count must be an integer") from None
        if not 1 <= amount <= 5:
            raise ValueError("count must be between 1 and 5")
        many = getattr(self._ai_text, "generate_many", None)
        if amount > 1 and callable(many):
            texts = list(many(topic, amount))
        else:
            texts = [self._ai_text.generate(topic)]
        used = getattr(self._ai_text, "last_model", None) or self._ai_text.model
        logging.getLogger(LOGGER_NAME).info(
            "AI post text generated with %s (%d version(s))", used, len(texts)
        )
        return {
            "text": texts[0],
            "texts": texts,
            "model": used,
            "fallback": used != self._ai_text.model,
        }

    def generate_post_texts(self, count: Any = 1) -> Dict[str, Any]:
        """Return random everyday-life post texts for the Generate button."""

        try:
            amount = int(count)
        except (TypeError, ValueError):
            raise ValueError("count must be an integer") from None
        if not 1 <= amount <= MAX_GENERATED_TEXTS:
            raise ValueError(
                f"count must be between 1 and {MAX_GENERATED_TEXTS}"
            )
        texts = self.post_text_generator.generate_many(amount)
        return {"text": texts[0], "texts": texts}

    # ------------------------------------------------------------------
    # API snapshots
    # ------------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        connections = self.bot.connections
        health = self._device_health()
        adb_states = health.get("adb")
        now = time.time()
        with self._lock:
            muted_states = dict(self._audio_muted)
            accounts = {udid: dict(entry) for udid, entry in self._accounts.items()}
            app_accounts = {
                udid: {key: dict(entry) for key, entry in per_app.items()}
                for udid, per_app in self._app_accounts.items()
            }
            reconnected = dict(self._reconnected_at)
        devices = []
        for spec in self.rack.devices:
            connection = connections.get(spec.udid)
            restored = reconnected.get(spec.udid)
            if restored is not None and now - restored > RECONNECT_BADGE_SECONDS:
                restored = None
            devices.append(
                {
                    "udid": spec.udid,
                    "slot": spec.connect_options.get("device_name") or spec.udid,
                    "appium_port": spec.appium_port,
                    "platform_version": spec.connect_options.get("platform_version"),
                    "connected": connection is not None,
                    "session_id": connection.session_id if connection else None,
                    "server_url": connection.server_url if connection else None,
                    "muted": muted_states.get(spec.udid, False),
                    "stream": self.screen_streams.stream_info(spec.udid),
                    "adb": (
                        None
                        if adb_states is None
                        else adb_states.get(spec.udid, "missing")
                    ),
                    "appium": health.get("appium", {}).get(int(spec.appium_port)),
                    "account": accounts.get(spec.udid),
                    "app_accounts": app_accounts.get(spec.udid, {}),
                    "appium_error": (
                        self.appium.errors.get(int(spec.appium_port))
                        if self.appium is not None
                        else None
                    ),
                    "reconnected_at": restored,
                }
            )
        rack_udids = {spec.udid for spec in self.rack.devices}
        new_devices = sorted(
            serial
            for serial, state in (adb_states or {}).items()
            if state == "device" and serial not in rack_udids
        )
        # Phones on USB that adb cannot use yet (e.g. "unauthorized": the
        # "Allow USB debugging?" prompt has not been accepted on the phone)
        adb_problems = [
            {"udid": serial, "state": state}
            for serial, state in sorted((adb_states or {}).items())
            if state != "device"
        ]

        with self._lock:
            recent = list(self._jobs.values())[-10:]
            jobs = []
            for job in reversed(recent):
                result = job.get("result") or {}
                cancellable = (
                    job["status"] == "scheduled"
                    or (
                        job["type"] in {"bulk", "campaign", "human"}
                        and job["status"] in {"queued", "running"}
                    )
                )
                retryable = job["status"] in {"failed", "cancelled"}
                if job["type"] == "bulk":
                    target = (job.get("payload") or {}).get("target", "all")
                    retryable = retryable or any(
                        item.get("failed")
                        and (target != "all" or not item.get("ok"))
                        for item in result.get("items", [])
                    )
                jobs.append(
                    {
                        "id": job.get("id"),
                        "type": job.get("type"),
                        "label": job.get("label"),
                        "status": job.get("status"),
                        "message": job.get("message"),
                        "progress": job.get("progress"),
                        "created_at": job.get("created_at"),
                        "scheduled_at": job.get("scheduled_at"),
                        "finished_at": job.get("finished_at"),
                        "cancellable": cancellable,
                        "retryable": retryable,
                    }
                )
            queued = sum(1 for job in self._jobs.values() if job["status"] == "queued")
            running = sum(1 for job in self._jobs.values() if job["status"] == "running")
            log_total = len(self._logs)
            # A mode switch still queued or running: the UI keeps showing the
            # chosen mode until it is done (the rack only changes at the end).
            mode_jobs = sorted(
                (
                    job
                    for job in self._jobs.values()
                    if job.get("type") == "appium_mode"
                    and job["status"] in {"queued", "running"}
                ),
                key=lambda job: job.get("created_at") or 0,
            )
            mode_pending = (
                bool((mode_jobs[-1].get("payload") or {}).get("shared"))
                if mode_jobs
                else None
            )

        connected = sum(1 for device in devices if device["connected"])
        return {
            "rack": {
                "name": self.rack.name,
                "host": self.rack.host,
                "size": len(self.rack),
            },
            "summary": {
                "connected": connected,
                "total": len(self.rack),
                "queued_jobs": queued,
                "running_jobs": running,
                "log_entries": log_total,
            },
            "platforms": [
                dict(
                    adapter.info.as_dict(),
                    dry_run=list(getattr(adapter, "dry_run_actions", ())),
                    account_check=bool(getattr(adapter, "can_read_account", False)),
                )
                for adapter in self._platforms.values()
            ],
            "new_devices": new_devices,
            "adb_problems": adb_problems,
            "appium_manager": {
                "shared": self.rack.shared_appium,
                "mode_pending": mode_pending,
                "servers": len({int(spec.appium_port) for spec in self.rack.devices}),
                "managed": self.appium is not None,
                "available": bool(self.appium is not None and self.appium.available()),
                "auto_devices": self._auto_devices,
                "adding": sorted(self._auto_busy),
            },
            "adb_ok": adb_states is not None,
            "default_platform": self._default_platform,
            "ai_text": {
                "enabled": self._ai_text is not None,
                "model": getattr(self._ai_text, "model", None),
            },
            "tuning": {
                "fast_mode": bool(getattr(self.bot, "fast_mode", False)),
                "action_delay_range": (
                    list(self._action_delay_range)
                    if self._action_delay_range
                    else None
                ),
                "screen_source": self.screen_streams.screen_source,
                "stream_interval": self.screen_streams.default_interval,
                "stream_max_width": self.screen_streams.encoder.max_width,
                "stream_quality": self.screen_streams.encoder.quality,
                "stream_jpeg": self.screen_streams.encoder.enabled,
                "stream_mjpeg": bool(self.screen_streams.mjpeg_url),
            },
            "devices": devices,
            "jobs": jobs,
            "server_time": time.time(),
        }

    # ------------------------------------------------------------------
    # Rack configuration from the dashboard UI
    # ------------------------------------------------------------------
    def config(self) -> Dict[str, Any]:
        """Return the editable rack configuration for the setup form."""

        effective_host = getattr(
            self.bot, "host", self.rack.host or "127.0.0.1"
        )
        return {
            "rack": {
                "name": self.rack.name,
                "host": effective_host,
                "manifest": (
                    str(self._manifest_path) if self._manifest_path else None
                ),
            },
            "devices": [
                {
                    "slot": spec.connect_options.get("device_name") or spec.udid,
                    "udid": spec.udid,
                    "appium_port": spec.appium_port,
                }
                for spec in self.rack.devices
            ],
        }

    def scan_adb(self) -> Dict[str, Any]:
        """Scan ``adb devices -l`` for devices that can be configured."""

        try:
            output = run_adb()
        except FileNotFoundError as exc:
            raise ValueError(
                "adb tidak ditemukan. Tambahkan Android platform-tools ke PATH."
            ) from exc
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f"Gagal scan ADB: {exc}") from exc

        ready, skipped = parse_adb_devices(output)
        return {
            "devices": [
                {"udid": serial, "status": "device"} for serial in ready
            ],
            "skipped": [
                {"udid": serial, "status": status} for serial, status in skipped
            ],
            "count": len(ready),
        }


    def save_config(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Validate, persist and apply a rack configuration from the UI.

        The rack can only be changed while no device is connected and no job is
        queued/running. Existing per-device connect options and unrelated
        top-level manifest keys are preserved.
        """

        if not isinstance(payload, Mapping):
            raise ValueError("config body must be an object")
        if tuple(self.bot.device_ids):
            raise ValueError(
                "Disconnect all devices before changing the rack configuration"
            )
        with self._lock:
            active = [
                job
                for job in self._jobs.values()
                if job.get("status") in {"queued", "running"}
            ]
        if active:
            raise ValueError(
                "Tunggu semua job selesai sebelum mengubah konfigurasi rack"
            )

        name = str(payload.get("rack") or self.rack.name).strip()
        host = str(payload.get("host") or "").strip()
        if not name:
            raise ValueError("nama rack tidak boleh kosong")
        if not host:
            raise ValueError("Appium host tidak boleh kosong")
        if host.startswith(("http://", "https://")):
            raise ValueError(
                "Isi Appium host tanpa http:// atau https:// "
                "(contoh: 127.0.0.1)"
            )

        raw_devices = payload.get("devices")
        if not isinstance(raw_devices, list) or not raw_devices:
            raise ValueError("minimal satu device harus diisi")
        if len(raw_devices) > MAX_RACK_DEVICES:
            raise ValueError(
                f"maksimal {MAX_RACK_DEVICES} device per rack"
            )

        old_options = {
            spec.udid: dict(spec.connect_options) for spec in self.rack.devices
        }
        specs: List[DeviceSpec] = []
        seen_slots = set()
        for index, item in enumerate(raw_devices, 1):
            if not isinstance(item, Mapping):
                raise ValueError(f"device #{index} harus berupa object")
            udid = str(item.get("udid") or "").strip()
            if not udid:
                raise ValueError(f"UDID device #{index} tidak boleh kosong")
            raw_port = item.get("appium_port", item.get("port"))
            try:
                port = int(raw_port)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"port device #{index} harus berupa angka"
                ) from exc

            slot = str(
                item.get("device_name")
                or item.get("slot")
                or f"slot-{index:02d}"
            ).strip()
            if not slot:
                raise ValueError(f"slot device #{index} tidak boleh kosong")
            if slot in seen_slots:
                raise ValueError(f"slot {slot!r} dipakai lebih dari sekali")
            seen_slots.add(slot)
            options = old_options.get(udid, {})
            extra = item.get("connect_options")
            if extra is not None:
                if not isinstance(extra, Mapping):
                    raise ValueError(
                        f"connect_options device #{index} harus berupa object"
                    )
                options.update(extra)
            options["device_name"] = slot
            specs.append(
                DeviceSpec(
                    udid=udid,
                    appium_port=port,
                    connect_options=options,
                )
            )

        rack = Rack(
            name=name, devices=specs, host=host, shared_appium=self.rack.shared_appium
        )
        if self._manifest_path is None:
            raise ValueError(
                "Manifest path tidak tersedia; jalankan dashboard dengan --manifest"
            )

        existing: Dict[str, Any] = {}
        try:
            if self._manifest_path.exists():
                loaded = json.loads(
                    self._manifest_path.read_text(encoding="utf-8-sig")
                )
                if isinstance(loaded, Mapping):
                    existing = dict(loaded)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Manifest lama tidak bisa dibaca: {exc}") from exc

        manifest_devices: List[Dict[str, Any]] = []
        for spec in rack.devices:
            entry: Dict[str, Any] = {
                "udid": spec.udid,
                "appium_port": spec.appium_port,
                "device_name": spec.connect_options.get("device_name")
                or spec.udid,
            }
            for key, value in spec.connect_options.items():
                if key != "device_name":
                    entry[key] = value
            manifest_devices.append(entry)

        existing["rack"] = rack.name
        existing["host"] = rack.host
        existing["devices"] = manifest_devices

        current_host = getattr(
            self.bot, "host", self.rack.host or "127.0.0.1"
        )
        new_bot = None
        if host != current_host:
            if self._bot_factory is None:
                raise ValueError(
                    "Perubahan Appium host memerlukan restart dashboard"
                )
            new_bot = self._bot_factory(host)

        path = self._manifest_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        try:
            temporary.write_text(
                json.dumps(existing, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError as exc:
            raise ValueError(f"Manifest tidak bisa disimpan: {exc}") from exc
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)

        if new_bot is not None:
            self.screen_streams.close_all()
            self.screen_streams.set_bot(new_bot)
            self.bot = new_bot
        self.rack = rack
        logging.getLogger(LOGGER_NAME).info(
            "Rack configuration saved: %s device(s), host %s",
            len(rack),
            host,
        )
        return self.config()


    def logs(self, since: int = 0, limit: int = 200) -> Dict[str, Any]:
        with self._lock:
            entries = [entry for entry in self._logs if entry["id"] > since]
            entries = entries[-max(1, min(limit, 500)):]
        return {
            "logs": entries,
            "last_id": entries[-1]["id"] if entries else since,
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._scheduler_stop.set()
        self._scheduler.join(timeout=2.0)
        self._persist_state()
        self._queue.put(None)
        self._worker.join(timeout=2.0)
        self.screen_streams.close_all()
        for name, level in self._logger_levels.items():
            logger = logging.getLogger(name)
            logger.removeHandler(self._log_handler)
            logger.setLevel(level)

    close = shutdown


def _serialize(value: Any) -> Any:
    """Turn result dataclasses into JSON-friendly dictionaries."""
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


def _schedule_timestamp(value: Any) -> Optional[float]:
    """Parse an ISO-8601 or epoch schedule value; empty means immediate."""

    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError("schedule_at must be an ISO date or epoch seconds")
    if isinstance(value, (int, float)):
        timestamp = float(value)
    else:
        try:
            timestamp = datetime.fromisoformat(
                str(value).strip().replace("Z", "+00:00")
            ).timestamp()
        except ValueError as exc:
            raise ValueError(
                "schedule_at must be an ISO date/time or epoch seconds"
            ) from exc
    now = time.time()
    if timestamp < now - 60:
        raise ValueError("schedule_at tidak boleh di masa lalu")
    if timestamp > now + MAX_SCHEDULE_AHEAD:
        raise ValueError("schedule_at terlalu jauh di masa depan")
    return timestamp


def _fraction(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number between 0 and 1") from exc
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} must be between 0 and 1")
    return number


def _normalized_point(payload: Dict[str, Any], field: str) -> Tuple[float, float]:
    point = payload.get(field)
    if not isinstance(point, dict):
        raise ValueError(f"{field} must be an object with x/y")
    return (
        _fraction(point.get("x"), f"{field}.x"),
        _fraction(point.get("y"), f"{field}.y"),
    )


def _device_size(driver: Any) -> Tuple[int, int]:
    size = driver.get_window_size()
    width = int(size["width"])
    height = int(size["height"])
    if width <= 0 or height <= 0:
        raise RuntimeError("device reported an invalid screen size")
    return width, height


class DashboardRequestHandler(BaseHTTPRequestHandler):
    """Serve the SPA and the dashboard JSON API."""

    server: "DashboardServer"
    server_version = "SocialMediaBotDashboard/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        logging.getLogger(LOGGER_NAME).debug(
            "%s - %s", self.address_string(), format % args
        )

    @staticmethod
    def _secure_equal(left: str, right: str) -> bool:
        return hmac.compare_digest(
            left.encode("utf-8"), right.encode("utf-8")
        )

    def _request_token(self) -> Optional[str]:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            pass
        else:
            morsel = cookie.get(AUTH_COOKIE)
            if morsel is not None:
                return morsel.value
        header = self.headers.get("Authorization", "")
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        return None

    def _authorized(self) -> bool:
        expected = self.server.auth_token
        if not expected:
            return True
        supplied = self._request_token()
        return bool(supplied) and self._secure_equal(supplied, expected)

    def _serve_login(
        self,
        status: int = HTTPStatus.OK,
        message: str = "",
    ) -> None:
        body = LOGIN_PAGE.replace("%ERROR%", message).encode("utf-8")
        self._send_bytes(body, "text/html; charset=utf-8", status)

    def _redirect_root(self, *, set_cookie: bool = False) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        if set_cookie and self.server.auth_token:
            cookie = SimpleCookie()
            cookie[AUTH_COOKIE] = self.server.auth_token
            morsel = cookie[AUTH_COOKIE]
            morsel["path"] = "/"
            morsel["httponly"] = True
            morsel["samesite"] = "Strict"
            self.send_header("Set-Cookie", morsel.OutputString())
        self.end_headers()

    def _read_form(self) -> Dict[str, List[str]]:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise ValueError("request body too large")
        raw = self.rfile.read(length)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("invalid form body") from exc
        return parse_qs(text, keep_blank_values=True)

    def _unauthorized(self, path: str) -> None:
        if path == "/":
            self._serve_login(
                HTTPStatus.UNAUTHORIZED,
                "Masukkan token untuk melanjutkan.",
            )
        elif path.startswith("/api/"):
            self._send_json(
                {"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED
            )
        else:
            self._send_bytes(
                b"Unauthorized",
                "text/plain; charset=utf-8",
                HTTPStatus.UNAUTHORIZED,
            )

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/login":
            if self._authorized():
                self._redirect_root()
            else:
                self._serve_login()
            return
        if not self._authorized():
            self._unauthorized(path)
            return
        if path in ("/", "/index.html"):
            self._serve_static("index.html")
        elif path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
        elif path == "/api/status":
            self._send_json(self.server.state.status())
        elif path == "/api/config":
            self._send_json(self.server.state.config())
        elif path == "/api/automation":
            self._send_json(self.server.state.automation_snapshot())
        elif path == "/api/config/scan":
            try:
                self._send_json(self.server.state.scan_adb())
            except ValueError as exc:
                self._send_json(
                    {"error": str(exc)}, HTTPStatus.BAD_REQUEST
                )
        elif path == "/api/generate/post-text":
            query = parse_qs(parsed.query)
            try:
                self._send_json(
                    self.server.state.generate_post_texts(
                        query.get("count", ["1"])[0]
                    )
                )
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        elif path == "/api/logs":
            query = parse_qs(parsed.query)
            try:
                since = int(query.get("since", ["0"])[0])
            except (TypeError, ValueError):
                since = 0
            self._send_json(self.server.state.logs(since))
        else:
            segments = [
                unquote(part) for part in path.strip("/").split("/")
            ]
            if (
                len(segments) == 4
                and segments[0] == "api"
                and segments[1] == "devices"
            ):
                udid = segments[2]
                if segments[3] == "stream":
                    self._serve_stream(udid, parsed.query)
                    return
                if segments[3] == "screenshot":
                    self._serve_screenshot(udid)
                    return
                if segments[3] == "thumbnail":
                    self._serve_thumbnail(udid)
                    return
            if len(segments) == 3 and segments[:2] == ["api", "jobs"]:
                detail = self.server.state.job_detail(segments[2])
                if detail is None:
                    self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                else:
                    self._send_json(detail)
                return
            if len(segments) == 3 and segments[:2] == ["api", "artifacts"]:
                self._serve_artifact(segments[2])
                return
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        if parsed.path == "/login":
            try:
                form = self._read_form()
            except ValueError:
                self._serve_login(
                    HTTPStatus.BAD_REQUEST, "Permintaan login tidak valid."
                )
                return
            supplied = (form.get("token") or [""])[0]
            expected = self.server.auth_token
            if (
                expected
                and supplied
                and self._secure_equal(supplied, expected)
            ):
                self._redirect_root(set_cookie=True)
            else:
                self._serve_login(
                    HTTPStatus.UNAUTHORIZED, "Token tidak valid."
                )
            return
        if not self._authorized():
            self._send_json(
                {"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED
            )
            return
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if parsed.path == "/api/ai/post-text":
            self._serve_ai_post_text(payload)
            return

        try:
            if parsed.path == "/api/config":
                self._send_json(
                    self.server.state.save_config(payload), HTTPStatus.OK
                )
                return
            elif parsed.path == "/api/automation/reset":
                device = payload.get("device", payload.get("target", "all"))
                self._send_json(
                    self.server.state.reset_daily_usage(device), HTTPStatus.OK
                )
                return
            elif parsed.path == "/api/automation":
                limits = payload.get("limits", payload)
                self._send_json(
                    self.server.state.save_limits(limits), HTTPStatus.OK
                )
                return
            elif parsed.path == "/api/health":
                job = self.server.state.submit_health(
                    target=payload.get("target", "all"),
                    schedule_at=_schedule_timestamp(
                        payload.get("schedule_at")
                    ),
                )
                self._send_json(job, HTTPStatus.ACCEPTED)
                return
            elif parsed.path == "/api/connect":
                udids = payload.get("udids")
                if udids is not None and not isinstance(udids, list):
                    raise ValueError("udids must be a list")
                job = self.server.state.submit_connect(udids)
            elif parsed.path == "/api/disconnect":
                job = self.server.state.submit_disconnect()
            elif parsed.path == "/api/audio":
                try:
                    result = self.server.state.set_devices_muted(
                        payload.get("muted"), payload.get("target", "all")
                    )
                except RuntimeError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                    return
                self._send_json(result, HTTPStatus.OK)
                return
            elif parsed.path == "/api/apps/open":
                job = self.server.state.submit_open_app(
                    payload.get("platform"), payload.get("target", "all")
                )
            elif parsed.path == "/api/apps/close-all":
                job = self.server.state.submit_close_all(
                    payload.get("target", "all"), str(payload.get("scope") or "all")
                )
            elif parsed.path == "/api/appium":
                job = self.server.state.submit_appium(
                    str(payload.get("op") or ""), payload.get("target", "all")
                )
            elif parsed.path == "/api/appium/mode":
                job = self.server.state.submit_appium_mode(payload.get("shared"))
            elif parsed.path == "/api/devices/auto":
                self._send_json(
                    self.server.state.set_auto_devices(payload.get("enabled")),
                    HTTPStatus.OK,
                )
                return
            elif parsed.path == "/api/apps/close":
                job = self.server.state.submit_close_apps(
                    target=payload.get("target", "all"),
                    platforms=payload.get("platforms"),
                )
            elif parsed.path == "/api/human":
                job = self.server.state.submit_human(
                    target=payload.get("target", "all"),
                    minutes=payload.get(
                        "minutes", HUMAN_ACTIVITY_DEFAULT_MINUTES
                    ),
                    platform=payload.get("platform"),
                    schedule_at=_schedule_timestamp(
                        payload.get("schedule_at")
                    ),
                )
            elif parsed.path == "/api/action":
                job = self.server.state.submit_action(
                    action=payload.get("action", ""),
                    target=payload.get("target", "all"),
                    params=payload.get("params"),
                    platform=payload.get("platform"),
                    schedule_at=_schedule_timestamp(
                        payload.get("schedule_at")
                    ),
                    text_mode=payload.get("text_mode", "same"),
                    dry_run=payload.get("dry_run", False),
                )
            elif parsed.path == "/api/accounts/check":
                job = self.server.state.submit_account_check(
                    target=payload.get("target", "all")
                )
            elif parsed.path == "/api/bulk":
                job = self.server.state.submit_bulk(
                    action=payload.get("action", ""),
                    items=payload.get("items"),
                    target=payload.get("target", "all"),
                    platform=payload.get("platform"),
                    interval=payload.get("interval", 0),
                    retries=payload.get("retries", 0),
                    schedule_at=_schedule_timestamp(
                        payload.get("schedule_at")
                    ),
                )
            elif parsed.path == "/api/campaign":
                job = self.server.state.submit_campaign(
                    text=payload.get("text", ""),
                    platforms=payload.get("platforms", []),
                    target=payload.get("target", "all"),
                    interval=payload.get("interval", 0),
                    schedule_at=_schedule_timestamp(
                        payload.get("schedule_at")
                    ),
                )
            elif parsed.path.startswith("/api/devices/"):
                parts = [
                    unquote(part) for part in parsed.path.strip("/").split("/")
                ]
                if (
                    len(parts) == 4
                    and parts[0] == "api"
                    and parts[1] == "devices"
                    and parts[3] in {"input", "audio"}
                ):
                    if parts[3] == "input":
                        self._serve_input(parts[2], payload)
                    else:
                        self._serve_audio(parts[2], payload)
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            elif parsed.path.startswith("/api/jobs/"):
                parts = [
                    unquote(part) for part in parsed.path.strip("/").split("/")
                ]
                if (
                    len(parts) != 4
                    or parts[0] != "api"
                    or parts[1] != "jobs"
                ):
                    self._send_json(
                        {"error": "not found"}, HTTPStatus.NOT_FOUND
                    )
                    return
                job_id, verb = parts[2], parts[3]
                if verb == "cancel":
                    cancelled = self.server.state.cancel_job(job_id)
                    self._send_json(
                        {
                            "cancelled": cancelled,
                            "job": self.server.state.get_job(job_id),
                        },
                        HTTPStatus.OK if cancelled else HTTPStatus.CONFLICT,
                    )
                    return
                if verb == "retry":
                    job = self.server.state.retry_job(job_id)
                    self._send_json(job, HTTPStatus.ACCEPTED)
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            else:
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
        except (KeyError, TypeError, ValueError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        except Exception:
            logging.getLogger(LOGGER_NAME).exception("Dashboard request failed")
            self._send_json(
                {"error": "internal server error"},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )
            return

        self._send_json(job, HTTPStatus.ACCEPTED)

    def _serve_stream(self, udid: str, query: str) -> None:
        params = parse_qs(query)
        interval = params.get("interval", [None])[0]
        try:
            stream = self.server.state.screen_streams.acquire(udid, interval)
        except DeviceNotConnectedError:
            self._send_json(
                {"error": "device is not connected"}, HTTPStatus.CONFLICT
            )
            return
        except Exception:
            logging.getLogger(LOGGER_NAME).exception(
                "Could not start the screen stream for %s", udid
            )
            self._send_json(
                {"error": "stream unavailable"}, HTTPStatus.BAD_GATEWAY
            )
            return

        try:
            self.send_response(HTTPStatus.OK)
            self.send_header(
                "Content-Type", "multipart/x-mixed-replace; boundary=frame"
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            for frame, content_type in stream.frame_items():
                # One write per part: fewer syscalls and no half-sent headers
                self.wfile.write(
                    b"--frame\r\nContent-Type: "
                    + content_type.encode("ascii")
                    + f"\r\nContent-Length: {len(frame)}\r\n\r\n".encode("ascii")
                    + frame
                    + b"\r\n"
                )
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.state.screen_streams.release(stream, interval)

    def _serve_thumbnail(self, udid: str) -> None:
        try:
            payload, content_type = self.server.state.screen_streams.thumbnail(
                udid
            )
        except DeviceNotConnectedError:
            self._send_json(
                {"error": "device is not connected"}, HTTPStatus.CONFLICT
            )
            return
        except Exception:
            logging.getLogger(LOGGER_NAME).warning(
                "Thumbnail failed for %s", udid, exc_info=True
            )
            self._send_json(
                {"error": "thumbnail unavailable"}, HTTPStatus.BAD_GATEWAY
            )
            return
        self._send_bytes(payload, content_type)

    def _serve_artifact(self, name: str) -> None:
        """Serve one failure dump (screenshot/XML) by its bare file name."""

        if not ARTIFACT_NAME.match(name or ""):
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        directory = artifact_dir().resolve()
        file_path = (directory / name).resolve()
        if file_path.parent != directory or not file_path.is_file():
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        content_type = (
            "image/png" if file_path.suffix == ".png" else "text/plain; charset=utf-8"
        )
        self._send_bytes(file_path.read_bytes(), content_type)

    def _serve_ai_post_text(self, payload: Mapping[str, Any]) -> None:
        try:
            result = self.server.state.generate_ai_post_text(
                payload.get("topic", ""), payload.get("count", 1)
            )
        except RuntimeError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.SERVICE_UNAVAILABLE)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except AiTextError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_GATEWAY)
        else:
            self._send_json(result, HTTPStatus.OK)

    def _serve_screenshot(self, udid: str) -> None:
        try:
            frame = self.server.state.screen_streams.snapshot(udid)
        except DeviceNotConnectedError:
            self._send_json(
                {"error": "device is not connected"}, HTTPStatus.CONFLICT
            )
            return
        except Exception:
            logging.getLogger(LOGGER_NAME).warning(
                "Screenshot failed for %s", udid, exc_info=True
            )
            self._send_json(
                {"error": "screenshot unavailable"}, HTTPStatus.BAD_GATEWAY
            )
            return
        self._send_bytes(frame, "image/png")

    def _serve_audio(self, udid: str, payload: Dict[str, Any]) -> None:
        muted = payload.get("muted")
        if not isinstance(muted, bool):
            self._send_json(
                {"error": "muted must be true or false"}, HTTPStatus.BAD_REQUEST
            )
            return

        try:
            result = self.server.state.set_device_muted(udid, muted)
        except DeviceNotConnectedError:
            self._send_json(
                {"error": "device is not connected"}, HTTPStatus.CONFLICT
            )
            return
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        except Exception:
            logging.getLogger(LOGGER_NAME).warning(
                "Audio control failed for %s", udid, exc_info=True
            )
            self._send_json(
                {"error": "audio control failed"}, HTTPStatus.BAD_GATEWAY
            )
            return
        self._send_json(result)

    def _serve_input(self, udid: str, payload: Dict[str, Any]) -> None:
        input_type = payload.get("type")
        try:
            driver = self.server.state.bot.get_driver(udid)
        except DeviceNotConnectedError:
            self._send_json(
                {"error": "device is not connected"}, HTTPStatus.CONFLICT
            )
            return

        try:
            if input_type == "tap":
                result = self._input_tap(driver, payload)
            elif input_type == "swipe":
                result = self._input_swipe(driver, payload)
            elif input_type == "text":
                result = self._input_text(driver, payload)
            elif input_type == "key":
                result = self._input_key(driver, payload)
            else:
                raise ValueError("type must be tap, swipe, text or key")
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        except Exception:
            logging.getLogger(LOGGER_NAME).warning(
                "Input %s failed for %s", input_type, udid, exc_info=True
            )
            self._send_json({"error": "input failed"}, HTTPStatus.BAD_GATEWAY)
            return

        self._send_json({"ok": True, "action": input_type, **result})

    @staticmethod
    def _input_tap(driver: Any, payload: Dict[str, Any]) -> Dict[str, int]:
        fraction_x = _fraction(payload.get("x"), "x")
        fraction_y = _fraction(payload.get("y"), "y")
        width, height = _device_size(driver)
        x = round((width - 1) * fraction_x)
        y = round((height - 1) * fraction_y)

        execute = getattr(driver, "execute_script", None)
        if callable(execute):
            try:
                execute("mobile: clickGesture", {"x": x, "y": y})
                return {"x": x, "y": y}
            except Exception:
                logging.getLogger(LOGGER_NAME).debug(
                    "mobile: clickGesture failed; falling back to tap",
                    exc_info=True,
                )
        tap = getattr(driver, "tap", None)
        if not callable(tap):
            raise RuntimeError("driver does not support tap")
        tap([(x, y)])
        return {"x": x, "y": y}

    @staticmethod
    def _input_swipe(driver: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        start_fx, start_fy = _normalized_point(payload, "from")
        end_fx, end_fy = _normalized_point(payload, "to")
        try:
            duration = int(payload.get("duration", 300))
        except (TypeError, ValueError) as exc:
            raise ValueError("duration must be a number") from exc
        duration = max(50, min(2000, duration))

        width, height = _device_size(driver)
        start_x = round((width - 1) * start_fx)
        start_y = round((height - 1) * start_fy)
        end_x = round((width - 1) * end_fx)
        end_y = round((height - 1) * end_fy)

        swipe = getattr(driver, "swipe", None)
        if callable(swipe):
            try:
                swipe(start_x, start_y, end_x, end_y, duration)
                return {
                    "x": start_x,
                    "y": start_y,
                    "to_x": end_x,
                    "to_y": end_y,
                    "duration": duration,
                }
            except Exception:
                logging.getLogger(LOGGER_NAME).debug(
                    "driver.swipe failed; trying mobile: swipeGesture",
                    exc_info=True,
                )

        execute = getattr(driver, "execute_script", None)
        if not callable(execute):
            raise RuntimeError("driver does not support swipe")
        horizontal = abs(end_x - start_x) >= abs(end_y - start_y)
        if horizontal:
            direction = "right" if end_x >= start_x else "left"
        else:
            direction = "down" if end_y >= start_y else "up"
        execute(
            "mobile: swipeGesture",
            {
                "left": min(start_x, end_x),
                "top": min(start_y, end_y),
                "width": max(1, abs(end_x - start_x)),
                "height": max(1, abs(end_y - start_y)),
                "direction": direction,
                "percent": 1.0,
            },
        )
        return {
            "x": start_x,
            "y": start_y,
            "to_x": end_x,
            "to_y": end_y,
            "duration": duration,
        }

    @staticmethod
    def _input_text(driver: Any, payload: Dict[str, Any]) -> Dict[str, int]:
        text = payload.get("text")
        if not isinstance(text, str) or not text:
            raise ValueError("text must be a non-empty string")
        if len(text) > 1000:
            raise ValueError("text must be at most 1000 characters")

        execute = getattr(driver, "execute_script", None)
        if callable(execute):
            try:
                execute("mobile: type", {"text": text})
                return {"text_length": len(text)}
            except Exception:
                logging.getLogger(LOGGER_NAME).debug(
                    "mobile: type failed; trying active element",
                    exc_info=True,
                )

        try:
            active = driver.switch_to.active_element
        except Exception:
            active = None
        if active is None:
            raise RuntimeError("driver cannot type text")
        active.send_keys(text)
        return {"text_length": len(text)}

    @staticmethod
    def _input_key(driver: Any, payload: Dict[str, Any]) -> Dict[str, str]:
        key = str(payload.get("key", "")).lower()
        if key not in KEYCODES:
            raise ValueError(
                f"key must be one of: {', '.join(sorted(KEYCODES))}"
            )
        press = getattr(driver, "press_keycode", None)
        if not callable(press):
            raise RuntimeError("driver does not support key presses")
        press(KEYCODES[key])
        return {"key": key}

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise ValueError("request body too large")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid JSON body") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        return payload

    def _serve_static(self, name: str) -> None:
        if not name or name != Path(name).name:
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        file_path = (STATIC_DIR / name).resolve()
        if file_path.parent != STATIC_DIR or not file_path.is_file():
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        content_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
        }
        content_type = content_types.get(
            file_path.suffix.lower(), "application/octet-stream"
        )
        self._send_bytes(file_path.read_bytes(), content_type)

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status)

    def _send_bytes(
        self, body: bytes, content_type: str, status: int = HTTPStatus.OK
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


class DashboardServer(ThreadingHTTPServer):
    """Threading HTTP server carrying the dashboard state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: Any,
        state: DashboardState,
        *,
        auth_token: Optional[str] = None,
    ) -> None:
        self.state = state
        self.auth_token = auth_token or None
        super().__init__(address, DashboardRequestHandler)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local web dashboard for the SocialMediaBot phone farm."
    )
    parser.add_argument(
        "--manifest",
        default="rack-01.json",
        help="Rack JSON manifest; dibuat lewat UI jika belum ada (default: rack-01.json)",
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)"
    )
    parser.add_argument("--port", type=int, default=8080, help="HTTP port")
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("GADS_DASHBOARD_TOKEN"),
        help=(
            "Token login dashboard; wajib jika --host bukan loopback "
            "(default: $GADS_DASHBOARD_TOKEN)"
        ),
    )
    parser.add_argument(
        "--appium-host", help="Override the Appium host defined in the manifest"
    )
    parser.add_argument(
        "--workers", type=int, default=8, help="Parallel workers for batch jobs"
    )
    parser.add_argument(
        "--no-auto-devices",
        action="store_true",
        help=(
            "Do not add new USB phones to the rack, start their Appium server "
            "and connect them automatically (can be switched in the UI)"
        ),
    )
    parser.add_argument(
        "--stream-interval",
        type=float,
        default=None,
        help=(
            "Screenshot interval (seconds) for live screen streams; 0.3 is the "
            "floor. Default: 0.3 for adb/MJPEG frames and 1.0 for Appium "
            "screenshots (which compete with the automation commands)"
        ),
    )
    parser.add_argument(
        "--stream-max-width",
        type=int,
        default=DEFAULT_STREAM_MAX_WIDTH,
        help=(
            "Downscale live screen frames to this width in pixels; 0 keeps the "
            f"device resolution (default: {DEFAULT_STREAM_MAX_WIDTH}, needs Pillow)"
        ),
    )
    parser.add_argument(
        "--stream-quality",
        type=int,
        default=DEFAULT_STREAM_QUALITY,
        help=(
            "JPEG quality 10-95 of live screen frames "
            f"(default: {DEFAULT_STREAM_QUALITY}, needs Pillow)"
        ),
    )
    parser.add_argument(
        "--mjpeg-url",
        default=os.environ.get("GADS_MJPEG_URL"),
        help=(
            "Upstream MJPEG URL template for devices not attached to this host, "
            "e.g. http://provider:10001/device/{udid}/android-stream-mjpeg "
            "(default: $GADS_MJPEG_URL)"
        ),
    )
    parser.add_argument(
        "--mjpeg-token",
        default=os.environ.get("GADS_MJPEG_TOKEN"),
        help=(
            "Bearer token sent to --mjpeg-url, e.g. for a GADS hub with auth "
            "(default: $GADS_MJPEG_TOKEN)"
        ),
    )
    parser.add_argument(
        "--allow-target",
        action="append",
        default=None,
        metavar="URL_OR_USERNAME",
        help=(
            "Test allowlist: only these post URLs/usernames may be acted on. "
            "Repeat the option for several targets. Without it, any target is allowed."
        ),
    )
    parser.add_argument(
        "--openrouter-model",
        default=None,
        metavar="MODEL",
        help=(
            "OpenRouter model for the AI post-text button (default: "
            "$OPENROUTER_MODEL or google/gemma-4-31b-it:free, falling back to "
            "openrouter/free when rate-limited). The API key is read from "
            "$OPENROUTER_API_KEY or openrouter.key."
        ),
    )
    parser.add_argument(
        "--audit-log",
        default="automation_audit.jsonl",
        metavar="PATH",
        help="Append one JSON line per action to this file (default: %(default)s; '' disables).",
    )
    parser.add_argument(
        "--screen-source",
        choices=list(ScreenStreamManager.SOURCES),
        default="auto",
        help=(
            "Live screen frame source: 'auto' uses `adb exec-out screencap` for "
            "locally attached devices and Appium for remote ones, 'appium' "
            "always uses Appium screenshots"
        ),
    )
    parser.add_argument(
        "--adb",
        default="adb",
        help="Path to the adb executable used by the live screen (default: adb)",
    )
    parser.add_argument(
        "--fast-mode",
        action="store_true",
        help=(
            "Disable UiAutomator2 idle waits and window animations. Noticeably "
            "faster actions on animated feeds (Facebook/Instagram)"
        ),
    )
    parser.add_argument(
        "--action-delay-min",
        type=float,
        default=None,
        help=(
            "Minimum pause (seconds) between action steps. Default keeps the "
            "platform value (3 s); try 1.0 with --action-delay-max 2.5"
        ),
    )
    parser.add_argument(
        "--action-delay-max",
        type=float,
        default=None,
        help="Maximum pause (seconds) between action steps (default: 7 s)",
    )
    parser.add_argument(
        "--client-secret",
        default=os.environ.get("GADS_CLIENT_SECRET"),
        help="gads:clientSecret capability (default: $GADS_CLIENT_SECRET)",
    )
    parser.add_argument(
        "--connect",
        action="store_true",
        help="Queue a connect job immediately after startup",
    )
    return parser


def _local_ipv4_addresses() -> List[str]:
    """Best-effort list of LAN IPv4 addresses for the startup message."""

    addresses = set()
    try:
        for info in socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET
        ):
            addresses.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            addresses.add(probe.getsockname()[0])
    except OSError:
        pass
    return sorted(
        address
        for address in addresses
        if address and address != "0.0.0.0" and not address.startswith("127.")
    )


def _action_delay_from_args(
    args: argparse.Namespace,
) -> Optional[Tuple[float, float]]:
    """Build the configured action pause range from CLI arguments."""

    low, high = args.action_delay_min, args.action_delay_max
    if low is None and high is None:
        return None
    if low is None or high is None:
        raise ValueError(
            "set both --action-delay-min and --action-delay-max (or neither)"
        )
    return _validate_action_delay((low, high))


def main(argv: Optional[Sequence[str]] = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    if args.host not in LOOPBACK_HOSTS and not args.auth_token:
        print(
            "ERROR: --host non-loopback memerlukan --auth-token "
            "atau env GADS_DASHBOARD_TOKEN.",
            file=sys.stderr,
        )
        return 2
    try:
        action_delay = _action_delay_from_args(args)
        ScreenStreamManager._validate_mjpeg_url(args.mjpeg_url)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if _PILImage is None:
        print(
            "Catatan: Pillow belum terpasang; live screen dikirim sebagai PNG "
            "penuh (lebih lambat). Jalankan: python -m pip install -r requirements.txt"
        )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )
    log = logging.getLogger(LOGGER_NAME)

    try:
        rack = load_rack(args.manifest)
    except FileNotFoundError:
        manifest_path = Path(args.manifest)
        print(
            f"Manifest {args.manifest} belum ada; dashboard mulai dalam mode setup. "
            "Gunakan Setup rack → Scan ADB → Simpan & terapkan."
        )
        rack = Rack(
            name=manifest_path.stem or "rack-01",
            devices=[],
            host=None,
            allow_empty=True,
        )
    except (OSError, ValueError) as exc:
        print(f"Manifest tidak valid: {exc}")
        return 2

    def make_bot(host: str) -> SocialMediaBot:
        return SocialMediaBot(
            host=host,
            client_secret=args.client_secret,
            max_workers=args.workers,
            fast_mode=args.fast_mode,
            action_delay_range=action_delay,
        )

    bot = make_bot(args.appium_host or rack.host or "127.0.0.1")
    ai_generator = ai_text_from_env(args.openrouter_model)
    if ai_generator is None:
        print(
            f"Catatan: AI teks nonaktif. Isi {AI_KEY_ENV} atau file "
            "openrouter.key untuk mengaktifkannya."
        )
    else:
        print(
            f"AI teks aktif (model {ai_generator.model}, "
            f"key dari {ai_generator.key_source})."
        )
    state = DashboardState(
        bot,
        rack,
        max_workers=args.workers,
        stream_interval=args.stream_interval,
        manifest_path=args.manifest,
        bot_factory=make_bot,
        action_delay_range=action_delay,
        allowed_targets=args.allow_target,
        ai_text_generator=ai_generator,
        audit_log=args.audit_log or None,
        screen_source=args.screen_source,
        adb=args.adb,
        stream_max_width=args.stream_max_width,
        stream_quality=args.stream_quality,
        mjpeg_url=args.mjpeg_url,
        mjpeg_token=args.mjpeg_token,
        auto_devices=not args.no_auto_devices,
    )

    try:
        server = DashboardServer(
            (args.host, args.port), state, auth_token=args.auth_token
        )
    except OSError as exc:
        print(f"Tidak bisa membuka {args.host}:{args.port} - {exc}")
        state.shutdown()
        return 2

    display_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    print(f"Dashboard ready: http://{display_host}:{args.port}")
    if args.auth_token:
        print("Auth: token login diperlukan.")
    if args.host == "0.0.0.0":
        for address in _local_ipv4_addresses():
            print(f"LAN: http://{address}:{args.port}")
    if args.host not in LOOPBACK_HOSTS:
        print(
            "PERINGATAN: dashboard terbuka ke jaringan; gunakan HTTPS/SSH "
            "tunnel karena token dikirim melalui HTTP."
        )

    if args.connect and len(rack):
        state.submit_connect()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping dashboard...")
    finally:
        server.server_close()
        state.shutdown()
        closed = state.bot.disconnect_all()
        if closed:
            print(f"{closed} session ditutup")
        log.info("Dashboard stopped")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
