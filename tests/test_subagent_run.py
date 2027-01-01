"""CCC-1118: a subagent in one long silent command is running, not stopped."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import server
from ccc_server import background_waits as bw
from ccc_server import subagent_run as sr

PARENT = "0aaaaaaa-1111-2222-3333-444444444444"
T0 = 1798786000.0


def iso(offset):
    return datetime.fromtimestamp(T0 + offset, timezone.utc).isoformat().replace("+00:00", "Z")


def call(tid, at, name="Bash", msg="m1", **inp):
    return {"type": "assistant", "timestamp": iso(at), "message": {
        "id": msg, "stop_reason": "tool_use", "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def result(tid, at):
    return {"type": "user", "timestamp": iso(at), "message": {
        "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}


def notice(agent, at, status="killed", kind="user"):
    row = {"type": kind, "message": {"content": (
        f"<task-notification><task-id>{agent}</task-id><status>{status}</status></task-notification>")}}
    if at is not None:
        row["timestamp"] = iso(at)
    return row


class _SubagentFixture(unittest.TestCase):
    def setUp(self):
        for cache in (sr._PATHS, sr._TAILS, bw._STATES):
            cache.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "projects" / "p"
        self.path = self.project / PARENT / "subagents" / "agent-abc123.jsonl"
        self.path.parent.mkdir(parents=True)
        self.parent = self.project / f"{PARENT}.jsonl"
        self.parent.write_text("")
        self.meta()
        self.live = {"live": True, "pid": 77}
        self.pid_started = T0 - 100
        patch = mock.patch.object(bw, "_pid_start_epoch", lambda pid: self.pid_started)
        patch.start()
        self.addCleanup(patch.stop)

    def meta(self, at=0, **fields):
        path = self.path.with_name("agent-abc123.meta.json")
        path.write_text(json.dumps({"spawnDepth": 1, "requestShape": "background", **fields}))
        os.utime(path, (T0 + at, T0 + at))

    def write(self, path, *rows):
        with open(path, "a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)

    def run_at(self, offset):
        return sr.run_state(self.path, lambda sid: self.live if sid == PARENT else {}, now=T0 + offset)


class SubagentRunTest(_SubagentFixture):
    def test_long_silent_command_is_running(self):
        self.write(self.path, call("t1", 0, msg="m0"), result("t1", 5),
                   call("t2", 10, command="npm run typecheck", description="Typecheck"))
        for age in (30, 5000):
            got = self.run_at(age)
            self.assertEqual((got["tool"], got["tool_use_id"], got["started_at"]), ("Bash", "t2", T0 + 10))
            self.assertEqual(got["input"]["command"], "npm run typecheck")

    def test_between_commands_is_running_without_a_command(self):
        self.write(self.path, call("t1", 0), result("t1", 5))
        self.assertEqual(self.run_at(200)["tool"], "")

    def test_parallel_calls_name_the_one_still_open(self):
        self.write(self.path, call("t1", 0), call("t2", 1), result("t1", 5))
        self.assertEqual(self.run_at(200)["tool_use_id"], "t2")

    def test_stops_when_the_parent_process_ends(self):
        self.write(self.path, call("t1", 0))
        self.live = {"live": False, "pid": None}
        self.assertIsNone(self.run_at(30))

    def test_does_not_survive_a_parent_restart(self):
        self.write(self.path, call("t1", 0))
        self.pid_started = T0 + 60
        self.assertIsNone(self.run_at(90))

    def test_killed_or_stopped_agent_is_not_running(self):
        self.write(self.path, call("t1", 0))
        self.assertIsNotNone(self.run_at(30))
        self.write(self.parent, notice("abc123", 20))
        self.assertIsNone(self.run_at(30))

    def test_task_stop_ends_it(self):
        self.write(self.path, call("t1", 0))
        self.write(self.parent, call("s", 20, name="TaskStop", task_id="abc123"))
        self.assertIsNone(self.run_at(30))

    def test_resumed_agent_ignores_its_earlier_end(self):
        # The notice is repeated after the resume, once dated and once not.
        self.write(self.parent, notice("abc123", -20, "completed"),
                   notice("abc123", 15, "completed", "queue-operation"), notice("abc123", None, "completed"))
        self.meta(at=-20, finished=True)
        self.write(self.path, call("t1", 10))
        self.assertIsNotNone(self.run_at(30))

    def test_finished_flag_and_final_report_end_it(self):
        self.write(self.path, call("t1", 0))
        self.meta(at=5, finished=True)
        self.assertIsNone(self.run_at(30))
        self.meta()
        self.write(self.path, result("t1", 6), {"type": "assistant", "timestamp": iso(7), "message": {
            "id": "m2", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Done"}]}})
        self.assertIsNone(self.run_at(30))

    def test_interrupted_agent_is_not_running(self):
        self.write(self.path, call("t1", 0), result("t1", 2), {"type": "user", "timestamp": iso(3), "message": {
            "content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}})
        self.assertIsNone(self.run_at(30))

    def test_nested_agent_is_believed_only_within_the_command_limit(self):
        self.meta(spawnDepth=2)
        self.write(self.path, call("t1", 0, timeout=1200000))
        self.assertIsNotNone(self.run_at(1400))
        self.assertIsNone(self.run_at(1600))

    def test_server_field_for_both_id_forms(self):
        self.write(self.path, call("t1", 0, command="npm run typecheck", description="Typecheck"))
        with mock.patch.object(server, "PROJECTS_ROOT", self.project.parent), \
             mock.patch.object(server, "session_live_status", lambda sid, cwd: self.live):
            for sid in ("agent-abc123", f"{PARENT}:agent-abc123"):
                got = server._claude_subagent_run(sid)
                self.assertEqual((got["command"], got["description"]), ("npm run typecheck", "Typecheck"))
                self.assertNotIn("input", got)
            self.assertIsNone(server._claude_subagent_run(PARENT))


class SubagentRowLivenessTest(_SubagentFixture):
    """CCC-1120: the sidebar row and lane map use the same evidence."""

    def live_at(self, offset, registry=None):
        registry = {PARENT: {"pid": 77}} if registry is None else registry
        return server._claude_task_agent_transcript_live(self.path, now=T0 + offset, registry=registry)

    def write(self, path, *rows):
        super().write(path, *rows)
        if path == self.path:
            os.utime(path, (T0 + 10, T0 + 10))

    def test_silent_running_command_stays_live_past_ten_minutes(self):
        self.write(self.path, call("t1", 10, command="npm test"))
        self.assertTrue(self.live_at(60))
        self.assertTrue(self.live_at(5000))

    def test_silent_row_ends_with_its_parent_or_its_end_notice(self):
        self.write(self.path, call("t1", 10, command="npm test"))
        self.assertFalse(self.live_at(5000, registry={}))
        self.write(self.parent, notice("abc123", 20))
        self.assertFalse(self.live_at(5000))

    def test_old_subagents_are_not_read(self):
        self.write(self.path, call("t1", 10, command="npm test"))
        with mock.patch.object(server, "_agent_transcript_active") as tail, \
             mock.patch.object(sr, "run_state") as run:
            self.assertFalse(self.live_at(5000, registry={}))  # parent not running
            self.pid_started = T0 + 100  # parent restarted since
            self.assertFalse(self.live_at(5000))
        tail.assert_not_called()
        run.assert_not_called()

    def test_killed_subagent_is_not_live(self):
        for content in ("[Request interrupted by user for tool use]",
                        [{"type": "text", "text": "[Request interrupted by user]"}]):
            self.path.write_text("")
            self.write(self.path, call("t1", 0), {"type": "user", "timestamp": iso(10), "message": {"content": content}})
            self.assertFalse(self.live_at(60))
        self.write(self.path, {"type": "user", "timestamp": iso(11), "message": {"content": "Carry on"}})
        self.assertTrue(self.live_at(60))


if __name__ == "__main__":
    unittest.main()
