import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import appium_manager  # noqa: E402
from appium_manager import AppiumManagerError, AppiumServerManager  # noqa: E402
from social_media_bot import _with_system_port, release_stale_forwards  # noqa: E402


class FakeProcess:
    def __init__(self, pid=4242, exit_code=None):
        self.pid = pid
        self.returncode = exit_code

    def poll(self):
        return self.returncode


class FakeHost:
    """Ports, processes and /status answers of a pretend machine."""

    def __init__(self):
        self.listening = set()
        self.ready = set()
        self.commands = {}  # pid -> command line
        self.port_pids = {}  # port -> [pid]
        self.popen_calls = []
        self.killed = []
        self.boot_ok = True

    def popen(self, command, **kwargs):
        self.popen_calls.append((command, kwargs))
        port = int(command[command.index("-p") + 1])
        process = FakeProcess(pid=5000 + port, exit_code=None if self.boot_ok else 1)
        if self.boot_ok:
            self.listening.add(port)
            self.ready.add(port)
            self.port_pids[port] = [process.pid]
            self.commands[process.pid] = "node /x/bin/appium -p %d" % port
        return process

    def run(self, command, **kwargs):
        if command[0] == "lsof":
            port = int(command[2].split(":")[1])
            out = "\n".join(str(p) for p in self.port_pids.get(port, []))
        elif command[0] == "ps":
            out = self.commands.get(int(command[2]), "")
        else:
            out = ""
        return SimpleNamespace(stdout=out, returncode=0)

    def opener(self, url, timeout=0):
        port = int(url.split(":")[2].split("/")[0])
        if port not in self.ready:
            raise OSError("refused")
        return io.BytesIO(json.dumps({"value": {"ready": True}}).encode())

    def kill(self, pid, sig):
        if sig == 0:
            if not any(pid in pids for pids in self.port_pids.values()):
                raise OSError("no such process")
            return
        self.killed.append((pid, sig))
        for port, pids in list(self.port_pids.items()):
            if pid in pids:
                self.listening.discard(port)
                self.ready.discard(port)
                del self.port_pids[port]


class AppiumServerManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.host = FakeHost()
        self.manager = AppiumServerManager(
            log_dir=Path(self.tmp.name),
            appium_bin="/x/bin/appium",
            popen=self.host.popen,
            run=self.host.run,
            opener=self.host.opener,
            sleep=lambda s: None,
            platform="darwin",
        )
        self.manager.listening = lambda port, timeout=0.3: int(port) in self.host.listening
        patcher = mock.patch.object(appium_manager.os, "kill", self.host.kill)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_start_writes_log_and_pid_and_waits_until_ready(self):
        result = self.manager.start(4725)

        self.assertEqual(result["action"], "started")
        command, kwargs = self.host.popen_calls[0]
        self.assertEqual(command, ["/x/bin/appium", "--address", "127.0.0.1", "-p", "4725"])
        self.assertTrue(kwargs["start_new_session"])  # survives a dashboard restart
        self.assertIn("/x/bin", kwargs["env"]["PATH"].split(":")[0])  # nvm node
        self.assertEqual(self.manager.pid_path(4725).read_text().strip(), "9725")
        self.assertTrue(self.manager.log_path(4725).exists())

    def test_start_is_a_no_op_when_a_server_already_listens(self):
        self.host.listening.add(4723)
        self.assertEqual(self.manager.start(4723)["action"], "already_running")
        self.assertEqual(self.host.popen_calls, [])

    def test_failed_boot_reports_the_log_reason(self):
        self.host.boot_ok = False
        self.manager.log_path(4726).write_text(
            "[Appium] Welcome\nError: Could not find a driver for automationName 'UiAutomator2'\n"
        )
        with self.assertRaisesRegex(AppiumManagerError, "Could not find a driver"):
            self.manager.start(4726)
        self.assertIn("Could not find a driver", self.manager.errors[4726])

    def test_stop_and_restart_only_touch_appium(self):
        self.manager.start(4723)
        restarted = self.manager.restart(4723)
        self.assertEqual(restarted["action"], "restarted")
        self.assertEqual(self.host.killed[0][0], 9723)

        self.assertEqual(self.manager.stop(4723)["action"], "stopped")
        self.assertFalse(self.manager.pid_path(4723).exists())
        self.assertEqual(self.manager.stop(4723)["action"], "not_running")

    def test_stop_refuses_a_port_held_by_another_program(self):
        self.host.listening.add(4730)
        self.host.port_pids[4730] = [777]
        self.host.commands[777] = "python3 -m http.server 4730"
        with self.assertRaisesRegex(AppiumManagerError, "bukan Appium"):
            self.manager.stop(4730)
        self.assertEqual(self.host.killed, [])

    def test_missing_appium_is_explained(self):
        manager = AppiumServerManager(
            log_dir=Path(self.tmp.name), which=lambda name: None, platform="darwin"
        )
        manager.listening = lambda port, timeout=0.3: False
        self.assertFalse(manager.available())
        with self.assertRaisesRegex(AppiumManagerError, "npm install -g appium"):
            manager.start(4723)


class WindowsNetstatTests(unittest.TestCase):
    NETSTAT = "\n".join([
        "Active Connections",
        "  Proto  Local Address          Foreign Address        State           PID",
        "  TCP    127.0.0.1:4723         0.0.0.0:0              LISTENING       5120",
        "  TCP    127.0.0.1:47230        0.0.0.0:0              LISTENING       9999",
        "  TCP    127.0.0.1:4723         127.0.0.1:51000        ESTABLISHED     5120",
        "  TCP    [::]:4724              [::]:0                 ABHOEREN        6200",
        "  TCP    127.0.0.1:51000        127.0.0.1:4723         ESTABLISHED     7000",
    ])

    def manager(self):
        return AppiumServerManager(
            run=lambda command, **kwargs: SimpleNamespace(stdout=self.NETSTAT),
            platform="win32",
        )

    def test_listening_pid_is_found_by_exact_port(self):
        self.assertEqual(self.manager()._listening_pids(4723), [5120])

    def test_translated_state_word_still_counts_as_listening(self):
        self.assertEqual(self.manager()._listening_pids(4724), [6200])

    def test_windows_uses_appium_cmd_and_a_detached_process(self):
        manager = AppiumServerManager(
            which=lambda name: r"C:\\npm\\appium.cmd" if name == "appium.cmd" else None,
            platform="win32",
        )
        self.assertTrue(manager.executable().endswith("appium.cmd"))
        self.assertIn("creationflags", manager._detach())


class SystemPortTests(unittest.TestCase):
    def test_each_appium_port_gets_its_own_system_port(self):
        self.assertEqual(_with_system_port(None, 4723, None), {"appium:systemPort": 8200})
        self.assertEqual(_with_system_port(None, 4742, None), {"appium:systemPort": 8219})

    def test_explicit_values_remote_servers_and_odd_ports_are_left_alone(self):
        chosen = {"appium:systemPort": 8250}
        self.assertIs(_with_system_port(chosen, 4723, None), chosen)
        self.assertIsNone(_with_system_port(None, 4723, "/device/abc/appium"))
        self.assertIsNone(_with_system_port(None, 5000, None))


class StaleForwardTests(unittest.TestCase):
    def test_only_this_phones_uiautomator2_forwards_are_removed(self):
        listing = "\n".join([
            "PHONE1 tcp:8200 tcp:6790",
            "PHONE1 tcp:8207 tcp:6790",
            "PHONE2 tcp:8201 tcp:6790",   # another phone
            "PHONE1 tcp:7810 tcp:7810",   # mjpeg / other tool
            "PHONE1 tcp:9000 tcp:6790",   # outside the systemPort range
        ])
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(stdout=listing if "--list" in command else "")

        removed = release_stale_forwards("PHONE1", adb="adb", run=run)

        self.assertEqual(removed, ["tcp:8200", "tcp:8207"])
        self.assertEqual(calls[1:], [
            ["adb", "-s", "PHONE1", "forward", "--remove", "tcp:8200"],
            ["adb", "-s", "PHONE1", "forward", "--remove", "tcp:8207"],
        ])

    def test_missing_adb_is_harmless(self):
        def run(command, **kwargs):
            raise FileNotFoundError("adb")

        self.assertEqual(release_stale_forwards("PHONE1", run=run), [])


if __name__ == "__main__":
    unittest.main()
