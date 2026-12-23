"""Resuming limit-stopped Claude sessions: needs proof, cannot loop."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from ccc_server import limit_resume as lr

T0 = 1_800_000_000.0
OPUS = "claude-opus-test"
SONNET = "claude-sonnet-test"


def _iso(at):
    return datetime.fromtimestamp(at, tz=timezone.utc).isoformat()


class _Core:
    def __init__(self, root):
        self.COMMAND_CENTER_STATE_DIR = root
        self.tracked = {}
        self.paths = {}
        self.sent = []

    def _log_activity(self, *a):
        pass

    def _load_usage_limit_resumes(self):
        return {k: dict(v) for k, v in self.tracked.items()}

    def _save_usage_limit_resume_entry(self, sid, entry):
        self.tracked[sid] = entry

    def _mark_usage_limit_resume_fired(self, sid):
        if self.tracked[sid].get("fired"):
            return False
        self.tracked[sid]["fired"] = True
        return True

    def _load_free_failovers(self):
        return {}

    def _load_archived_conversations(self, sweep=True):
        return []

    def _is_session_auto_resume_disabled(self, sid):
        return False

    def _usage_limit_claude_candidates(self, now):
        return list(self.paths.items())

    def _tail_read_lines(self, path):
        return path.read_text().splitlines()

    def _stats_parse_ts(self, raw):
        return datetime.fromisoformat(raw) if raw else None

    def _inject_text_into_session(self, sid, text, **kwargs):
        self.sent.append(sid)
        return {"ok": True}


class LimitResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.core = _Core(self.root)
        patcher = mock.patch.object(lr, "_core", self.core)
        patcher.start()
        self.addCleanup(patcher.stop)
        lr._turns_cache.clear()
        lr.set_limit_resume_enabled(True)

    def _turn(self, sid, at, model=OPUS, error=False):
        path = self.core.paths.setdefault(sid, self.root / f"{sid}.jsonl")
        event = {"type": "assistant", "timestamp": _iso(at),
                 "message": {"model": "<synthetic>" if error else model}}
        if error:
            event["isApiErrorMessage"] = True
        with path.open("a") as fh:
            fh.write(json.dumps(event) + "\n")
        os.utime(path, (at, at))

    def _stop(self, sid, at=T0, model=OPUS):
        self._turn(sid, at - 10, model)
        self._turn(sid, at, error=True)
        self.core.tracked[sid] = {
            "engine": "claude", "detected_at": at, "resume_at": at + 3 * 86400,
            "transcript_path": str(self.core.paths[sid])}

    def test_off_by_default_and_needs_proof(self):
        self._stop("a")
        self.assertEqual(lr.limit_resume_pass(T0 + 600), [])
        lr.set_limit_resume_enabled(False)
        self._turn("live", T0 + 300)
        self.assertEqual(lr.limit_resume_pass(T0 + 600), [])

    def test_same_model_success_resumes_two_per_pass(self):
        for sid in "abc":
            self._stop(sid)
        self._turn("live", T0 + 300)
        self.assertEqual(lr.limit_resume_pass(T0 + 600), ["a", "b"])
        self.assertEqual(lr.limit_resume_pass(T0 + 645), ["c"])
        self.assertEqual(lr.limit_resume_pass(T0 + 690), [])

    def test_in_flight_success_right_after_the_stop_is_not_proof(self):
        self._stop("a")
        self._turn("live", T0 + 30)
        self.assertEqual(lr.limit_resume_pass(T0 + 600), [])

    def test_other_model_success_sends_one_canary(self):
        for sid in "abc":
            self._stop(sid)
        self._turn("live", T0 + 300, SONNET)
        self.assertEqual(lr.limit_resume_pass(T0 + 600), ["a"])
        self.assertEqual(lr.limit_resume_pass(T0 + 645), [])

    def test_reset_time_sends_one_canary_and_is_held_from_the_sweep(self):
        for sid in "ab":
            self._stop(sid)
        later = T0 + 3 * 86400 + 60
        self.assertTrue(lr._pending(self.core.tracked, later))
        self.assertEqual(lr.limit_resume_pass(later), ["a"])

    def test_hitting_the_wall_again_closes_the_gate(self):
        self._stop("a")
        self._stop("b")
        self._stop("c")
        self._turn("live", T0 + 300)
        self.assertEqual(lr.limit_resume_pass(T0 + 600), ["a", "b"])
        # "a" is refused again, after the success that opened the gate.
        self._turn("a", T0 + 620, error=True)
        self.core.tracked["a"] = {**self.core.tracked["a"], "fired": False,
                                  "detected_at": T0 + 620}
        self.assertEqual(lr.limit_resume_pass(T0 + 700), [])

    def test_one_session_is_woken_at_most_twice_a_day(self):
        at = T0
        self._stop("a", at)
        for _ in range(6):
            self._turn("live", at + 300)
            lr.limit_resume_pass(at + 600)
            at += 1000
            self._turn("a", at - 500)
            self._turn("a", at, error=True)
            self.core.tracked["a"] = {
                **self.core.tracked["a"], "fired": False, "detected_at": at}
        self.assertEqual(len(self.core.sent), 2)

    def test_skips_sessions_already_continued_and_one_shots(self):
        self._stop("a")
        self._turn("a", T0 + 100)
        self._turn("oneshot", T0, error=True)
        self.core.tracked["oneshot"] = {
            "engine": "claude", "detected_at": T0, "resume_at": T0 + 86400,
            "transcript_path": str(self.core.paths["oneshot"])}
        self._turn("live", T0 + 300)
        self.assertEqual(lr.limit_resume_pass(T0 + 600), [])


if __name__ == "__main__":
    unittest.main()
