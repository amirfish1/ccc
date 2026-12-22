"""CCC-1000: boot neither waits out a restarting worker nor runs `ps` per agent."""

import inspect
import os
import sys
import threading
import time
import unittest
from unittest import mock

import server


class BootWorkerHealthTest(unittest.TestCase):
    def _start(self, request):
        with mock.patch.object(server, "ControlPlaneClient") as client:
            client.return_value.request.side_effect = request
            return server._start_boot_worker_health()

    def test_silent_worker_costs_nothing_once_the_wait_has_passed(self):
        release = threading.Event()
        self.addCleanup(release.set)
        with mock.patch.object(server, "_BOOT_HEALTH_WAIT_S", 0.05):
            result = self._start(lambda _m: release.wait(10))
            time.sleep(0.1)
            began = time.monotonic()
            answer = result()
        self.assertFalse(answer["ok"])
        self.assertLess(time.monotonic() - began, 0.05)

    def test_an_answer_during_the_wait_is_used(self):
        def slow(_method):
            time.sleep(0.05)
            return {"ok": True, "worker": {"pid": 7}}
        self.assertEqual(self._start(slow)()["worker"]["pid"], 7)

    def test_client_failure_reads_as_unavailable(self):
        def broken(_method):
            raise RuntimeError("boom")
        self.assertFalse(self._start(broken)()["ok"])

    def test_main_asks_before_the_loads_and_reads_after(self):
        source = inspect.getsource(server.main)
        ask = source.index("_start_boot_worker_health()")
        self.assertLess(ask, source.index("_load_boot_metadata()"))
        self.assertLess(source.index("_load_boot_metadata()"),
                        source.index("worker_health = boot_worker_health()"))
        self.assertNotIn('_control_plane_request("health")', source)


class PidCommandLineTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc only")
    def test_linux_reads_proc_without_a_subprocess(self):
        with mock.patch.object(server.subprocess, "run") as run:
            self.assertIn("python", server._pid_command_line(os.getpid()).lower())
        run.assert_not_called()

    def test_falls_back_to_ps(self):
        done = mock.Mock(returncode=0, stdout="/usr/bin/claude -p\n")
        with mock.patch.object(server, "_proc_command_line", return_value=""), \
                mock.patch.object(server.subprocess, "run", return_value=done):
            self.assertEqual(server._pid_command_line(12345), "/usr/bin/claude -p")


if __name__ == "__main__":
    unittest.main()
