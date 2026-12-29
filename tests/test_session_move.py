"""Moving a session keeps one transcript, including while it is running."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server
from ccc_server import session_move
from ccc_server import core as _core

SID = "11111111-2222-4333-8444-555555555555"


class SessionMoveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.old, self.new = base / "old", base / "new"
        self.old.mkdir()
        self.new.mkdir()
        self.root = base / ".claude" / "projects"
        self.pins = {}
        self.live = {"live": False}
        for name, value in (
            ("PROJECTS_ROOT", self.root),
            ("_SESSION_CWD_OVERRIDE_FILE", base / "cwd.json"),
            ("_session_cwd_override", {}),
            ("_session_cwd_cache", {}),
            ("_load_repo_pins", lambda: dict(self.pins)),
            ("_save_repo_pins", lambda pins: self.pins.update(pins)),
            ("session_live_status", lambda sid, cwd: self.live),
        ):
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(session_move, "start_link_sweeper")
        patch.start()
        self.addCleanup(patch.stop)
        self.old_dir = self.root / server._encode_project_slug(self.old)
        self.new_dir = self.root / server._encode_project_slug(self.new)
        self.old_dir.mkdir(parents=True)
        self.src = self.old_dir / f"{SID}.jsonl"
        self.src.write_text(json.dumps({"type": "user", "cwd": str(self.old)}) + "\n")
        (self.old_dir / SID).mkdir()
        (self.old_dir / SID / "side.txt").write_text("x")

    def test_core_is_the_patched_module(self):
        self.assertEqual(_core.PROJECTS_ROOT, self.root)

    def test_idle_session_moves_completely(self):
        out = session_move.move_session(SID, self.new)
        self.assertTrue(out["ok"] and out["moved"], out)
        self.assertFalse(os.path.lexists(self.src))
        self.assertFalse(os.path.lexists(self.old_dir / SID))
        self.assertTrue((self.new_dir / SID / "side.txt").is_file())
        self.assertEqual(server.find_session_cwd(SID), str(self.new))
        # Rows pass the recorded cwd; the chosen folder must still win.
        self.assertEqual(server._resolve_session_cwd(SID, str(self.old)), str(self.new))
        self.assertEqual(self.pins[SID], str(self.new))

    def test_running_session_keeps_writing_to_one_transcript(self):
        self.live = {"live": True, "pid": os.getpid()}
        out = session_move.move_session(SID, self.new)
        self.assertTrue(out["live"], out)
        with open(self.src, "a") as f:
            f.write("later\n")
        dest = self.new_dir / f"{SID}.jsonl"
        self.assertFalse(dest.is_symlink())
        self.assertIn("later", dest.read_text())
        self.assertEqual(session_move.sweep_links(), 1)
        self.assertTrue(self.src.is_symlink())
        with mock.patch.object(session_move, "_pid_alive", return_value=False):
            self.assertEqual(session_move.sweep_links(), 0)
        self.assertFalse(os.path.lexists(self.src))
        self.assertFalse(os.path.lexists(self.old_dir / SID))
        self.assertTrue(dest.is_file())

    def test_list_shows_a_running_session_once_in_its_new_folder(self):
        self.src.write_text("\n".join(json.dumps(r) for r in (
            {"type": "user", "cwd": str(self.old), "gitBranch": "main",
             "timestamp": "2026-01-01T00:00:00Z", "sessionId": SID,
             "message": {"role": "user", "content": "Write the weekly report"}},
            {"type": "assistant", "cwd": str(self.old), "sessionId": SID,
             "timestamp": "2026-01-01T00:00:01Z",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "Done"}]}},
        )) + "\n")
        self.live = {"live": True, "pid": os.getpid()}
        session_move.move_session(SID, self.new)
        # Only this home's Claude history: other engines would scan the machine.
        for name in dir(server):
            if name.startswith("find_") and name.endswith("_conversations") and name != "find_all_conversations":
                patch = mock.patch.object(server, name, return_value=[])
                patch.start()
                self.addCleanup(patch.stop)
        with mock.patch.object(server.Path, "home", return_value=self.root.parents[1]):
            rows = [r for r in server.find_all_conversations(
                resolve_pr_states=False, resolve_worktree_dirty=False)
                if r.get("session_id") == SID]
        self.assertEqual([r["session_cwd"] for r in rows], [str(self.new)])

    def test_running_session_can_move_back(self):
        self.live = {"live": True, "pid": os.getpid()}
        session_move.move_session(SID, self.new)
        out = session_move.move_session(SID, self.old)
        self.assertTrue(out["ok"], out)
        self.assertTrue(self.src.is_file() and not self.src.is_symlink())
        self.assertTrue((self.old_dir / SID / "side.txt").is_file())
        with mock.patch.object(session_move, "_pid_alive", return_value=False):
            session_move.sweep_links()
        self.assertTrue(self.src.is_file())
        self.assertFalse(os.path.lexists(self.new_dir / f"{SID}.jsonl"))

    def test_never_overwrites_an_existing_transcript(self):
        self.new_dir.mkdir()
        dest = self.new_dir / f"{SID}.jsonl"
        dest.write_text("other\n")
        os.utime(dest, (1, 1))
        out = session_move.move_session(SID, self.new)
        self.assertFalse(out["ok"])
        self.assertEqual(dest.read_text(), "other\n")
        self.assertTrue(self.src.is_file())

    def test_notes_copy_matching_without_overwriting(self):
        mem, dest = self.old_dir / "memory", self.new_dir / "memory"
        mem.mkdir()
        dest.mkdir(parents=True)
        for name in ("report-a.md", "report-b.md", "other.md"):
            (mem / name).write_text("old")
        (mem / "MEMORY.md").write_text(
            "- [A](report-a.md) x\n- [B](report-b.md) x\n- [O](other.md) x\n")
        (dest / "report-b.md").write_text("mine")
        (dest / "MEMORY.md").write_text("- [B](report-b.md) mine")
        out = session_move.move_session(SID, self.new, notes="report*")
        self.assertEqual(out["notes"], {"copied": ["report-a.md"], "skipped": ["report-b.md"]})
        self.assertEqual((dest / "report-b.md").read_text(), "mine")
        self.assertEqual((dest / "MEMORY.md").read_text(),
                         "- [B](report-b.md) mine\n- [A](report-a.md) x\n")

    def test_unknown_session(self):
        out = session_move.move_session("99999999-2222-4333-8444-555555555555", self.new)
        self.assertFalse(out["ok"])


if __name__ == "__main__":
    unittest.main()
