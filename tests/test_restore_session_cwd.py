"""A session whose folder was deleted can be given an empty one (CCC-1047)."""

import server


def _fake_context(path):
    def resolve(_sid):
        if not path.is_dir():
            raise server.RepoContextError("invalid_cwd", "gone", path=str(path))
        return {"repo_path": str(path), "cwd": str(path)}
    return resolve


def test_recreates_the_recorded_folder(monkeypatch, tmp_path):
    gone = tmp_path / "wtpub" / "patches"
    monkeypatch.setattr(server, "repo_from_session", _fake_context(gone))
    assert server.restore_session_cwd("s") == {"ok": True, "created": True, "path": str(gone)}
    assert gone.is_dir() and not list(gone.iterdir())
    assert server.restore_session_cwd("s") == {"ok": True, "created": False}


def test_leaves_a_file_at_that_path_alone(monkeypatch, tmp_path):
    taken = tmp_path / "taken"
    taken.write_text("keep")
    monkeypatch.setattr(server, "repo_from_session", _fake_context(taken))
    assert server.restore_session_cwd("s")["ok"] is False
    assert taken.read_text() == "keep"
