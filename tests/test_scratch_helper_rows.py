"""CCC-989: another CCC install's title helpers must not show up as sessions."""
import importlib

import pytest

from ccc_server import session_graph

SID = "00000000-0000-4000-8000-000000000989"


@pytest.fixture
def server():
    return importlib.import_module("server")


def _row(server, cwd):
    return server._live_registry_conversation_row(
        SID, {"cwd": str(cwd), "name": "scratch-0f", "status": "busy"},
        resolve_worktree_dirty=False)


def test_helper_of_another_ccc_install_gets_no_row(server, monkeypatch, tmp_path):
    other = tmp_path / "other-state" / "scratch"
    with monkeypatch.context() as m:
        m.setattr(server, "_SCRATCH_DIR", other)
        server._prepare_scratch_dir()  # what that install does at boot
    assert not server._path_is_within(str(other), server._SCRATCH_DIR)
    assert _row(server, other) is None


def test_users_own_scratch_folder_keeps_its_row(server, tmp_path):
    mine = tmp_path / "dev" / "scratch"
    mine.mkdir(parents=True)
    assert _row(server, mine)["session_id"] == SID


def test_ephemeral_server_never_auto_titles(monkeypatch):
    monkeypatch.delenv("CCC_AUTO_TITLE", raising=False)
    monkeypatch.delenv("CCC_EPHEMERAL", raising=False)
    assert session_graph._auto_title_enabled()
    monkeypatch.setenv("CCC_EPHEMERAL", "1")
    assert not session_graph._auto_title_enabled()
    assert session_graph.request_auto_title(SID)["reason"] == "disabled"
