"""The Claude weekly number survives a missing five-hour window and a failed
poll, and an ended window is not reported as current."""
import argparse
import contextlib
import functools
import importlib
import importlib.machinery
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

NOW = datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc)


def _iso(delta=timedelta()):
    return (NOW + delta).isoformat().replace("+00:00", "Z")


def _reading(age, resets_in=timedelta(days=3), five_hour=None):
    return {
        "ts": _iso(-age),
        "source": "native",
        "five_hour": {"utilization": five_hour, "resets_at": None},
        "seven_day": {"utilization": 40.0, "resets_at": _iso(resets_in)},
    }


class WeeklyUsageFallbackTests(unittest.TestCase):
    def setUp(self):
        self.server = importlib.import_module("server")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.snapshots = root / "usage-snapshots.jsonl"
        for name, value in (
            ("_USAGE_SNAPSHOTS_FILE", self.snapshots),
            ("_WEEKLY_PCT_FILE", root / "absent.json"),
            ("_RESET_EVENTS_FILE", root / "reset-events.jsonl"),
            ("_THROUGHPUT_DISK_CACHE_DIR", root),
        ):
            patcher = mock.patch.object(self.server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # The request path refreshes calibration on a daemon thread, which would
        # still be writing into the temp directory while cleanup removes it.
        recall_usage = importlib.import_module("ccc_server.recall_usage")
        patcher = mock.patch.object(
            recall_usage, "quota_cost_calibration",
            functools.partial(recall_usage.quota_cost_calibration, synchronous=True))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _payload(self, *rows):
        self.snapshots.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return self.server.usage_current_payload(now_epoch=NOW.timestamp())

    def test_normal_reading(self):
        claude = self._payload(_reading(timedelta(minutes=1), five_hour=12.0))["claude"]
        self.assertEqual(claude["seven_day"]["pct"], 40.0)
        self.assertEqual(claude["five_hour"]["pct"], 12.0)
        self.assertFalse(claude["stale"])

    def test_missing_five_hour_window_keeps_weekly(self):
        row = _reading(timedelta(minutes=1))
        del row["five_hour"]
        claude = self._payload(row)["claude"]
        self.assertIsNone(claude["five_hour"]["pct"])
        self.assertEqual(claude["seven_day"]["pct"], 40.0)
        self.assertEqual(claude["pace"]["weekly_pct"], 40.0)

    def test_failed_poll_row_does_not_hide_last_reading(self):
        failed = {"ts": _iso(), "source": "native", "codex": None, "kimi": None}
        claude = self._payload(_reading(timedelta(minutes=5)), failed)["claude"]
        self.assertEqual(claude["seven_day"]["pct"], 40.0)
        self.assertEqual(claude["pace"]["weekly_pct"], 40.0)

    def test_old_reading_is_marked_stale_then_dropped_after_reset(self):
        claude = self._payload(_reading(timedelta(hours=2)))["claude"]
        self.assertEqual(claude["seven_day"]["pct"], 40.0)
        self.assertTrue(claude["stale"])
        ended = _reading(timedelta(days=2), resets_in=-timedelta(days=1))
        claude = self._payload(ended)["claude"]
        self.assertIsNone(claude["seven_day"]["pct"])

    def _live(self, *rows):
        self._payload(*rows)
        return self.server._live_weekly_usage(now_epoch=NOW.timestamp())

    def test_long_run_of_failed_checks_keeps_weekly_figure_until_reset(self):
        failed = [{"ts": _iso(-timedelta(minutes=m)), "source": "native", "codex": None, "kimi": None}
                  for m in range(0, 180, 5)]
        row = _reading(timedelta(hours=4), five_hour=90.0)
        row["five_hour"]["resets_at"] = _iso(-timedelta(hours=1))
        live = self._live(row, *failed)
        self.assertEqual(live["weekly_pct"], 40.0)
        self.assertEqual(live["weekly_resets_at"], _iso(timedelta(days=3)))
        self.assertTrue(live["stale"])
        self.assertIsNone(live["session_pct"], "the five-hour window has ended")
        self.assertIsNone(live["session_resets_at"])
        pace = self._payload(row, *failed)["claude"]["pace"]
        self.assertEqual(pace["weekly_pct"], 40.0)
        self.assertTrue(pace["stale"])
        self.assertIsNone(self._live(_reading(timedelta(hours=4), resets_in=-timedelta(hours=1)), *failed))

    def test_fresh_reading_is_not_stale(self):
        self.assertFalse(self._live(_reading(timedelta(minutes=1)))["stale"])

    def _legacy(self, age, resets_in):
        self.server._WEEKLY_PCT_FILE.write_text(json.dumps({
            "fetched_at": _iso(-age),
            "usage": {"seven_day": {"utilization": 55.0, "resets_at": _iso(resets_in)}},
        }))

    def test_menu_bar_cache_wins_only_when_newer_and_in_the_current_week(self):
        row = _reading(timedelta(hours=4))
        self._legacy(timedelta(minutes=2), timedelta(days=3))
        live = self._live(row)
        self.assertEqual((live["weekly_pct"], live["stale"]), (55.0, False))
        self._legacy(timedelta(hours=9), timedelta(days=3))
        self.assertEqual(self._live(row)["weekly_pct"], 40.0)
        self._legacy(timedelta(minutes=2), -timedelta(hours=1))
        self.assertEqual(self._live(row)["weekly_pct"], 40.0)
        self.assertIsNone(self._live())

    def test_stale_reading_does_not_recalibrate(self):
        live = {"weekly_pct": 40.0, "weekly_resets_at": "2099-01-01T00:00:00Z", "source": "native"}
        conv = {"session_id": "s", "jsonl_path": "/x", "modified": 9e9}
        turn = {"message_id": "m", "raw_context_tokens": 1000, "tokens_out": 1}
        for stale in (True, False):
            with mock.patch.object(self.server, "_live_weekly_usage", return_value={**live, "stale": stale}), \
                    mock.patch.object(self.server, "_throughput_recent_conversations", return_value=[conv]), \
                    mock.patch.object(self.server, "_throughput_file_turns", return_value=[turn]), \
                    mock.patch.object(self.server, "_weekly_pct_calibration", return_value={"pct_per_token": 0.001}), \
                    mock.patch.object(self.server, "_usage_week_start", return_value=NOW), \
                    mock.patch.object(self.server, "_save_weekly_calibration", return_value=False) as save:
                block = self.server._weekly_usage_block()
            self.assertEqual(save.called, not stale)
            self.assertEqual(block["stale"], stale)
            self.assertEqual(block["real_pct"], 40.0)

    def test_stale_reading_does_not_turn_a_session_limit_into_a_weekly_one(self):
        limit_events = importlib.import_module("ccc_server.limit_events")
        path = self.snapshots.with_name("s.jsonl")
        path.write_text(json.dumps({
            "type": "assistant", "isApiErrorMessage": True, "timestamp": _iso(),
            "message": {"content": [{"type": "text", "text": "Claude AI usage limit reached"}]},
        }) + "\n")
        live = {"weekly_pct": 40.0, "weekly_resets_at": _iso(timedelta(days=3)), "stale": True}
        with mock.patch.object(self.server, "_live_weekly_usage", return_value=live):
            stop = limit_events.claude_stop("s", path)
        self.assertEqual(stop["limit_window"], "five_hour")


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("ccc_cli_quota", str(PROJECT_ROOT / "ccc"))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class QuotaCommandTests(unittest.TestCase):
    def test_stale_ended_window_shows_no_percentage_or_reset(self):
        cli = _load_cli()
        now = datetime.now(timezone.utc)
        payload = {
            "claude": {"seven_day": {"pct": 40.0, "resets_at": (now + timedelta(days=3)).isoformat()}},
            "kimi": {"stale": True, "weekly": {"pct": 80.0, "resets_at": (now - timedelta(days=90)).isoformat()}},
        }
        out = io.StringIO()
        with mock.patch.object(cli, "_resolve_server", return_value="http://x"), \
                mock.patch.object(cli, "_get_json", return_value=payload), \
                contextlib.redirect_stdout(out):
            cli.cmd_quota(argparse.Namespace(server=None, json=False))
        lines = {line.split()[0]: line for line in out.getvalue().splitlines()}
        self.assertIn("60% remaining", lines["claude"])
        self.assertIn("?% remaining   resets ?", lines["kimi"])
        self.assertIn("window ended", lines["kimi"])
        self.assertNotIn("overdue", lines["kimi"])


if __name__ == "__main__":
    unittest.main()
