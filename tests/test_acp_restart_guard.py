import time

import ccc_worker
import server


def test_live_acp_turns_skip_finished_and_stuck(monkeypatch):
    monkeypatch.setattr(server, "_ACP_SESSION_STATE", {"devin": {
        "running": {"active_turn": {"started_at": 10_000}},
        "idle": {"active_turn": None},
        "stuck": {"active_turn": {"started_at": 1}},
    }})
    assert server._acp_live_turns(now=10_100) == ["devin:running"]


def test_worker_refuses_the_freeze_while_a_devin_turn_runs(monkeypatch):
    monkeypatch.setattr(server, "_ACP_SESSION_STATE", {"devin": {
        "sponge-paperback": {"active_turn": {"started_at": time.time()}}}})
    reply = ccc_worker.WorkerRuntime.dispatch(
        object(), "codex.restart_freeze", {"enabled": True})
    assert reply["frozen"] is False and reply["threads"] == ["devin:sponge-paperback"]

    monkeypatch.setattr(server, "_control_plane_request", lambda *a, **k: reply)
    ok, err = server._codex_restart_freeze("test")
    assert not ok and err["code"] == "acp_turns_running"
    assert server._codex_restart_freeze("test", allow_codex_interrupt=True)[0]
