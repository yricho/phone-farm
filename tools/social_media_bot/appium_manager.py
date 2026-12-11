"""Start, stop and restart local Appium servers (one per phone).

The dashboard uses this to run the servers itself instead of
``start-appium.sh``: every server writes ``appium-<port>.log`` and
``appium-<port>.pid`` in the same folder, exactly like the script, so both
ways can be mixed.

Servers are started in their own process session, so they keep running when
the dashboard restarts. A server is only ever stopped when the process that
listens on its port really is Appium; anything else on the port is reported
and left alone.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

LOGGER = logging.getLogger("social_media_bot.appium")

#: Seconds to wait for ``/status`` to report ready after a start.
READY_TIMEOUT = 60.0
#: Seconds to wait for a stopped server to release its port.
STOP_TIMEOUT = 10.0
#: Environment variable with an explicit Appium executable.
APPIUM_BIN_ENV = "GADS_APPIUM_BIN"
#: Typical Android SDK folders, used when ANDROID_HOME is not set (the
#: dashboard is often started from an IDE or launcher without the shell rc).
SDK_CANDIDATES = (
    "~/Library/Android/sdk",
    "~/Android/Sdk",
    "~/AppData/Local/Android/Sdk",
)
#: Lines of the log scanned for the reason a server did not come up.
ERROR_HINTS = ("Error", "error:", "Cannot", "cannot", "not found", "EACCES", "EADDRINUSE")


class AppiumManagerError(RuntimeError):
    """A server could not be started, stopped or found."""


class AppiumServerManager:
    """Own the lifecycle of the Appium servers on this machine."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        log_dir: Optional[Path] = None,
        *,
        appium_bin: Optional[str] = None,
        popen: Callable[..., Any] = subprocess.Popen,
        run: Callable[..., Any] = subprocess.run,
        which: Callable[[str], Optional[str]] = shutil.which,
        opener: Callable[..., Any] = urllib.request.urlopen,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        platform: str = sys.platform,
    ) -> None:
        self.host = host or "127.0.0.1"
        self.log_dir = Path(log_dir or Path(__file__).resolve().parent)
        self._appium_bin = appium_bin or os.environ.get(APPIUM_BIN_ENV) or None
        self._popen = popen
        self._run = run
        self._which = which
        self._opener = opener
        self._clock = clock
        self._sleep = sleep
        self._windows = platform.startswith("win")
        self._locks: Dict[int, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        #: Last start/stop failure per port, shown in the dashboard.
        self.errors: Dict[int, str] = {}

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    def executable(self) -> Optional[str]:
        """Path of the ``appium`` command, or ``None`` when not installed."""
        if self._appium_bin:
            return self._appium_bin
        return self._which("appium.cmd" if self._windows else "appium") or self._which(
            "appium"
        )

    def available(self) -> bool:
        return self.executable() is not None

    def log_path(self, port: int) -> Path:
        return self.log_dir / f"appium-{int(port)}.log"

    def pid_path(self, port: int) -> Path:
        return self.log_dir / f"appium-{int(port)}.pid"

    def listening(self, port: int, timeout: float = 0.3) -> bool:
        """True when something accepts TCP connections on *port*."""
        try:
            with socket.create_connection((self.host, int(port)), timeout=timeout):
                return True
        except OSError:
            return False

    def ready(self, port: int, timeout: float = 2.0) -> bool:
        """True when ``/status`` answers ``ready: true``."""
        try:
            with self._opener(
                f"http://{self.host}:{int(port)}/status", timeout=timeout
            ) as response:
                body = json.loads(response.read().decode("utf-8", "replace") or "{}")
        except Exception:
            return False
        value = body.get("value") if isinstance(body, dict) else None
        if isinstance(value, dict) and "ready" in value:
            return bool(value["ready"])
        return isinstance(value, dict)  # Appium 1.x has no "ready" flag

    def status(self, port: int) -> Dict[str, Any]:
        port = int(port)
        return {
            "port": port,
            "running": self.listening(port),
            "pid": self._read_pid(port),
            "log": str(self.log_path(port)),
            "error": self.errors.get(port),
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self, port: int, *, wait: bool = True, timeout: float = READY_TIMEOUT) -> Dict[str, Any]:
        """Start a server on *port* unless one already listens there."""
        port = _valid_port(port)
        with self._lock(port):
            if self.listening(port):
                self.errors.pop(port, None)
                return {**self.status(port), "action": "already_running"}
            command = self._command(port)
            log = self.log_path(port)
            log.parent.mkdir(parents=True, exist_ok=True)
            handle = open(log, "ab")
            try:
                process = self._popen(
                    command,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    env=self._environment(command[0]),
                    cwd=str(self.log_dir),
                    **self._detach(),
                )
            except OSError as exc:
                self.errors[port] = f"Appium tidak bisa dijalankan: {exc}"
                raise AppiumManagerError(self.errors[port]) from exc
            finally:
                handle.close()
            self._write_pid(port, process.pid)
            LOGGER.info("Started Appium on port %s (pid %s)", port, process.pid)
            if not wait:
                return {**self.status(port), "action": "starting"}
            self._wait_ready(port, process, timeout)
            self.errors.pop(port, None)
            return {**self.status(port), "action": "started"}

    def stop(self, port: int, *, timeout: float = STOP_TIMEOUT) -> Dict[str, Any]:
        """Stop the Appium server on *port* (only if it really is Appium)."""
        port = _valid_port(port)
        with self._lock(port):
            pids = self._listening_pids(port) or [
                pid for pid in [self._read_pid(port)] if pid and self._alive(pid)
            ]
            if not pids and not self.listening(port):
                self._clear_pid(port)
                return {**self.status(port), "action": "not_running"}
            if not pids:
                raise AppiumManagerError(
                    f"Port {port} dipakai, tetapi prosesnya tidak bisa dikenali"
                )
            foreign = [pid for pid in pids if not self._is_appium(pid)]
            if foreign:
                raise AppiumManagerError(
                    f"Port {port} dipakai proses lain (pid {', '.join(map(str, foreign))}), "
                    "bukan Appium; tidak dihentikan"
                )
            for pid in pids:
                self._terminate(pid)
            deadline = self._clock() + timeout
            while self.listening(port) and self._clock() < deadline:
                self._sleep(0.25)
            if self.listening(port):
                for pid in pids:
                    self._terminate(pid, force=True)
                deadline = self._clock() + 3.0
                while self.listening(port) and self._clock() < deadline:
                    self._sleep(0.25)
            if self.listening(port):
                self.errors[port] = f"Appium di port {port} tidak mau berhenti"
                raise AppiumManagerError(self.errors[port])
            self._clear_pid(port)
            LOGGER.info("Stopped Appium on port %s (pid %s)", port, ", ".join(map(str, pids)))
            return {**self.status(port), "action": "stopped"}

    def restart(self, port: int, *, timeout: float = READY_TIMEOUT) -> Dict[str, Any]:
        self.stop(port)
        result = self.start(port, timeout=timeout)
        result["action"] = "restarted"
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _lock(self, port: int) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(port, threading.Lock())

    def _command(self, port: int) -> List[str]:
        binary = self.executable()
        if binary is None:
            self.errors[port] = (
                "appium tidak ditemukan. Install Node.js lalu: npm install -g appium "
                f"(atau isi {APPIUM_BIN_ENV})"
            )
            raise AppiumManagerError(self.errors[port])
        return [binary, "--address", self.host, "-p", str(port)]

    def _environment(self, binary: str) -> Dict[str, str]:
        env = dict(os.environ)
        # appium is a node script ("#!/usr/bin/env node"): with nvm, node only
        # lives next to it, and a dashboard started outside a login shell does
        # not have that folder on PATH.
        folder = str(Path(binary).resolve().parent) if os.path.isabs(binary) else ""
        path = env.get("PATH", "")
        if folder and folder not in path.split(os.pathsep):
            env["PATH"] = folder + (os.pathsep + path if path else "")
        if not env.get("ANDROID_HOME") and not env.get("ANDROID_SDK_ROOT"):
            for candidate in SDK_CANDIDATES:
                sdk = Path(candidate).expanduser()
                if (sdk / "platform-tools").is_dir():
                    env["ANDROID_HOME"] = str(sdk)
                    break
        return env

    def _detach(self) -> Dict[str, Any]:
        # Own session/process group: the server outlives the dashboard and a
        # Ctrl+C in the dashboard terminal does not reach it.
        if self._windows:
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            )
            return {"creationflags": flags}
        return {"start_new_session": True}

    def _wait_ready(self, port: int, process: Any, timeout: float) -> None:
        deadline = self._clock() + timeout
        while self._clock() < deadline:
            if self.ready(port):
                return
            if process.poll() is not None:
                reason = self._log_reason(port) or f"exit code {process.returncode}"
                self.errors[port] = f"Appium port {port} berhenti: {reason}"
                self._clear_pid(port)
                raise AppiumManagerError(self.errors[port])
            self._sleep(0.5)
        self.errors[port] = f"Appium port {port} belum siap setelah {timeout:.0f} dtk"
        raise AppiumManagerError(self.errors[port])

    def _log_reason(self, port: int) -> str:
        try:
            lines = self.log_path(port).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        for line in lines[-200:]:
            if any(hint in line for hint in ERROR_HINTS):
                return line.strip()[:300]
        return lines[-1].strip()[:300] if lines else ""

    def _listening_pids(self, port: int) -> List[int]:
        if self._windows:
            command = ["netstat", "-ano", "-p", "TCP"]
        else:
            command = ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"]
        try:
            output = self._run(command, capture_output=True, text=True, timeout=5).stdout or ""
        except (OSError, subprocess.SubprocessError):
            return []
        pids: List[int] = []
        for line in output.splitlines():
            if self._windows:
                # "TCP  127.0.0.1:4723  0.0.0.0:0  LISTENING  1234". The state
                # word is translated on some Windows languages, so a listening
                # socket is also recognised by its empty remote address.
                parts = line.split()
                if len(parts) < 5 or parts[0].upper() != "TCP" or not parts[1].endswith(f":{port}"):
                    continue
                if parts[3].upper() != "LISTENING" and parts[2] not in {"0.0.0.0:0", "[::]:0"}:
                    continue
                value = parts[-1]
            else:
                value = line.strip()
            if value.isdigit() and int(value) not in pids:
                pids.append(int(value))
        return pids

    def _is_appium(self, pid: int) -> bool:
        if self._windows:
            command = ["wmic", "process", "where", f"ProcessId={pid}", "get", "CommandLine"]
        else:
            command = ["ps", "-p", str(pid), "-o", "command="]
        try:
            output = self._run(command, capture_output=True, text=True, timeout=5).stdout or ""
        except (OSError, subprocess.SubprocessError):
            output = ""
        if "appium" in output.lower():
            return True
        if self._windows and not output.strip():  # pragma: no cover - Windows
            # wmic is gone on recent Windows: Appium runs as node.exe
            try:
                listing = self._run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, timeout=5,
                ).stdout or ""
            except (OSError, subprocess.SubprocessError):
                return False
            return "node.exe" in listing.lower()
        return False

    def _alive(self, pid: int) -> bool:
        if self._windows:
            return bool(self._listening_pids_for_pid(pid))
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def _listening_pids_for_pid(self, pid: int) -> bool:  # pragma: no cover - Windows
        try:
            output = self._run(
                ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, timeout=5
            ).stdout or ""
        except (OSError, subprocess.SubprocessError):
            return False
        return str(pid) in output

    def _terminate(self, pid: int, force: bool = False) -> None:
        if self._windows:  # pragma: no cover - Windows
            args = ["taskkill", "/PID", str(pid), "/T"] + (["/F"] if force else [])
            try:
                self._run(args, capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
            return
        try:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        except OSError:
            pass

    def _read_pid(self, port: int) -> Optional[int]:
        try:
            value = self.pid_path(port).read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return int(value) if value.isdigit() else None

    def _write_pid(self, port: int, pid: int) -> None:
        try:
            self.pid_path(port).write_text(f"{pid}\n", encoding="utf-8")
        except OSError:
            LOGGER.debug("Could not write the pid file for %s", port, exc_info=True)

    def _clear_pid(self, port: int) -> None:
        try:
            self.pid_path(port).unlink()
        except OSError:
            pass


def _valid_port(port: Any) -> int:
    try:
        value = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid Appium port {port!r}") from exc
    if isinstance(port, bool) or not 1 <= value <= 65535:
        raise ValueError(f"invalid Appium port {port!r}")
    return value
