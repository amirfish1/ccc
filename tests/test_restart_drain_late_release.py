"""Dashboard boot must finish the restart-drain release when the worker is late.

Incident 2026-12-22: `ccc restart all` on a loaded host. The worker was still
booting when the dashboard made its one boot health call (1.5 s timeout), so
the "dashboard-restart:" drain was never released. The "CCC is restarting"
banner held every composer message for 11 minutes, until another restart.
"""

import unittest
from unittest import mock

import server


def _drain(reason, requested_at):
    return {"enabled": True, "reason": reason, "requested_at": requested_at}


class TestLateRestartDrainRelease(unittest.TestCase):
    def _run(self, responses, **kw):
        calls = []
        pending = list(responses)

        def fake(method, params=None, **_):
            calls.append((method, params))
            if method == "health":
                return pending.pop(0)
            return {"ok": True, "replayed": 4}

        with mock.patch.object(server, "_control_plane_request", fake), \
                mock.patch.object(server, "_log_activity"):
            result = server._retry_restart_drain_release(
                interval=0, sleep=lambda _s: None, **kw)
        return result, calls

    def test_releases_once_the_worker_answers(self):
        drain = _drain("dashboard-restart:abc", server._SERVER_START_TS - 30)
        result, calls = self._run([
            {"ok": False, "available": False},
            {"ok": False, "available": False},
            {"ok": True, "drain": drain},
        ])
        self.assertEqual(result, 4)
        self.assertEqual(
            calls[-1],
            ("drain.release", {"expected": drain, "reason": "dashboard online"}),
        )

    def test_leaves_a_drain_from_a_newer_restart(self):
        drain = _drain("dashboard-restart:new", server._SERVER_START_TS + 60)
        result, calls = self._run([{"ok": True, "drain": drain}])
        self.assertIsNone(result)
        self.assertEqual([c[0] for c in calls], ["health"])

    def test_leaves_an_operator_pause(self):
        drain = _drain("paused by owner", server._SERVER_START_TS - 30)
        result, calls = self._run([{"ok": True, "drain": drain}])
        self.assertIsNone(result)
        self.assertEqual([c[0] for c in calls], ["health"])

    def test_gives_up_after_the_window(self):
        result, calls = self._run([], window=0)
        self.assertIsNone(result)
        self.assertEqual(calls, [])

    def test_boot_starts_the_retry_when_health_fails(self):
        src = open(server.__file__, encoding="utf-8").read()
        boot = src[src.index('_boot_mark("control-plane-health")'):]
        boot = boot[:boot.index("_claude_desktop_visibility_backfill_once")]
        self.assertIn('elif not worker_health.get("ok")', boot)
        self.assertIn("target=_retry_restart_drain_release", boot)


if __name__ == "__main__":
    unittest.main()
