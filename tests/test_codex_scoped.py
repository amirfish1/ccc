"""CCC-1004: takeover messages reach Codex threads the engine worker hosts.

The dashboard has no Codex connection on such hosts, and Codex unloads idle
threads. Fake RPC only; no agent CLI and no real session.
"""
import json
import threading
from types import SimpleNamespace

import pytest

import server
import worker_engines
from ccc_server import codex_scoped

SID = "exact-thread"
FLAGS = {"same_session": True, "no_queue": True, "skip_wt": True, "wt_origin": True}
CONTEXT = {
    "model": "own-model", "effort": "high", "cwd": "/own/workspace",
    "approval_policy": "never", "approvals_reviewer": "user",
    "sandbox_policy": {"type": "danger-full-access"},
    "collaboration_mode": {"mode": "default"},
}
LOADED = {
    "thread": {"id": SID, "status": {"type": "idle"}}, "model": "own-model",
    "approvalPolicy": "never", "sandbox": {"type": "dangerFullAccess"},
    "collaborationMode": {"mode": "default"},
}


@pytest.fixture
def worker(monkeypatch):
    """The process owning a live stdio app-server; replies are editable."""
    transport = SimpleNamespace(kind="stdio")
    fake = SimpleNamespace(calls=[], transport=transport, settled=[], replies={
        "thread/read": {"result": {"thread": {"id": SID, "status": {"type": "idle"}, "turns": []}}},
        "thread/resume": {"result": LOADED},
        "thread/unsubscribe": {"result": {"status": "unsubscribed"}},
        "turn/start": {"result": {"turn": {"id": "accepted-turn"}}},
    })
    monkeypatch.setattr(server, "_CODEX_APP_SERVER_TRANSPORT", transport)
    monkeypatch.setattr(server, "_CODEX_APP_SERVER_LOCK", threading.Condition(threading.RLock()))
    monkeypatch.setattr(server, "_CODEX_APP_SERVER_THREAD_STATE", {})
    monkeypatch.setattr(server, "_CODEX_APP_SERVER_TURN_THREAD", {})
    monkeypatch.setattr(server, "_is_codex_session", lambda sid: True)
    monkeypatch.setattr(server, "_get_session_override", lambda sid: None)
    monkeypatch.setattr(server, "_codex_app_server_is_live", lambda: True)
    monkeypatch.setattr(server, "_codex_app_server_thread_state",
                        lambda sid: dict(server._CODEX_APP_SERVER_THREAD_STATE.get(sid, {})))
    monkeypatch.setattr(server, "_codex_thread_writer_snapshot",
                        lambda sid: {"writer": None, "external_active": False})
    lock = threading.Lock()
    monkeypatch.setattr(server, "_codex_thread_turn_lock", lambda sid: lock)
    monkeypatch.setattr(codex_scoped, "recorded_settings", lambda sid: CONTEXT)
    monkeypatch.setattr(codex_scoped, "_settle_later", lambda *a: fake.settled.append(a))

    def rpc(current, method, params, **kwargs):
        assert current is transport
        fake.calls.append((method, params))
        return fake.replies[method]

    monkeypatch.setattr(server, "_codex_app_server_request_to_transport", rpc)
    fake.methods = lambda: [method for method, _ in fake.calls]
    fake.unload = lambda: fake.replies["thread/read"]["result"]["thread"].update(
        status={"type": "notLoaded"})
    return fake


# ── Dashboard: hand over to the owner ──────────────────────────────────────

@pytest.fixture
def dashboard(monkeypatch):
    sent = []
    fake = SimpleNamespace(sent=sent, reply=None)
    monkeypatch.setattr(server, "_CODEX_APP_SERVER_TRANSPORT", None)
    monkeypatch.setattr(server, "_is_codex_session", lambda sid: True)

    def call(engine, operation, args, mutate=True):
        sent.append((engine, operation, args, mutate))
        return fake.reply

    monkeypatch.setattr(server, "_control_plane_engine_call", call)
    return fake


def send():
    return server._inject_text_into_session(SID, "takeover prompt", **FLAGS)


def test_dashboard_without_connection_hands_over_to_the_worker(dashboard):
    dashboard.reply = {"ok": True, "same_session": True, "queued": False, "turn_id": "t"}
    assert send() == dashboard.reply
    (engine, operation, args, mutate), = dashboard.sent
    assert (engine, operation, mutate) == ("codex", "scoped_deliver", False)
    assert args["session_id"] == SID and args["text"] == "takeover prompt" and args["delivery_id"]


@pytest.mark.parametrize("reply", [
    {"ok": False, "available": True, "ambiguous": True, "error": "timed out"},
    {"ok": False, "ambiguous": True, "code": "worker_lost"},
    {"ok": True}, "garbage",
])
def test_unclear_worker_answer_is_uncertain_and_sent_once(dashboard, reply):
    dashboard.reply = reply
    result = send()
    assert result["code"] == "delivery_unknown" and result["uncertain"] is True
    assert not result["ok"] and not result["queued"] and not result["same_session"]
    assert len(dashboard.sent) == 1


def test_worker_refusal_is_passed_on(dashboard):
    dashboard.reply = codex_scoped.refused("session_busy", "busy")
    assert send()["code"] == "session_busy"


def test_old_worker_is_named_as_the_problem(dashboard):
    dashboard.reply = {"ok": False, "code": "invalid_request", "error": "unsupported operation"}
    result = send()
    assert result["code"] == "scoped_transport_unavailable" and "restart" in result["error"]
    assert not result.get("uncertain")


def test_no_worker_and_no_connection_refuses(dashboard):
    result = send()
    assert result["code"] == "scoped_transport_unavailable" and not result["queued"]


# ── Worker: deliver on its own stdio connection ────────────────────────────

def engine_host():
    host = worker_engines.EngineHost(SimpleNamespace(ledger=None))
    host._module = server
    return host


def test_worker_operation_delivers_on_stdio(worker, monkeypatch):
    # An account key marks this process as the thread's final owner.
    monkeypatch.setenv("CCC_CODEX_ACCOUNT_KEY", "test-account")
    result = engine_host()._call(
        "codex", "scoped_deliver", {"session_id": SID, "text": "takeover prompt", "delivery_id": "d-1"})
    assert result["ok"] and result["same_session"] is True and result["queued"] is False
    assert worker.methods() == ["thread/read", "turn/start"]
    # A loaded thread keeps its own settings: none are sent.
    assert set(worker.calls[1][1]) == {"threadId", "input"}


def test_unloaded_thread_is_loaded_with_its_recorded_settings(worker):
    worker.unload()
    result = codex_scoped.deliver_here(SID, "takeover prompt")
    assert result["ok"] and result["turn_id"] == "accepted-turn"
    assert worker.methods() == ["thread/read", "thread/resume", "turn/start"]
    resume, turn = worker.calls[1][1], worker.calls[2][1]
    assert resume["threadId"] == turn["threadId"] == SID
    assert (resume["model"], resume["approvalPolicy"], resume["sandbox"], resume["cwd"]) == (
        "own-model", "never", "danger-full-access", "/own/workspace")
    assert (turn["model"], turn["effort"], turn["approvalPolicy"], turn["sandboxPolicy"]) == (
        "own-model", "high", "never", {"type": "dangerFullAccess"})


def test_restricted_sandbox_keeps_its_details(worker, monkeypatch):
    monkeypatch.setattr(codex_scoped, "recorded_settings", lambda sid: {
        **CONTEXT, "approval_policy": "on-request", "sandbox_policy": {
            "type": "workspace-write", "network_access": False, "writable_roots": ["/own"]}})
    worker.unload()
    worker.replies["thread/resume"] = {"result": {
        **LOADED, "approvalPolicy": "on-request", "sandbox": {"type": "workspaceWrite"}}}
    assert codex_scoped.deliver_here(SID, "hi")["ok"]
    assert worker.calls[2][1]["sandboxPolicy"] == {
        "type": "workspaceWrite", "networkAccess": False, "writableRoots": ["/own"]}


@pytest.mark.parametrize("settings", [
    None, {}, {**CONTEXT, "model": ""}, {**CONTEXT, "approval_policy": None},
    {**CONTEXT, "sandbox_policy": {"type": "something-new"}},
])
def test_unrecorded_settings_never_load_the_thread(worker, monkeypatch, settings):
    monkeypatch.setattr(codex_scoped, "recorded_settings", lambda sid: settings)
    worker.unload()
    assert codex_scoped.deliver_here(SID, "hi")["code"] == "session_settings_unavailable"
    assert worker.methods() == ["thread/read"]


@pytest.mark.parametrize("change,code", [
    ({"model": "other"}, "session_settings_changed"),
    ({"approvalPolicy": "on-request"}, "session_settings_changed"),
    ({"sandbox": {"type": "workspaceWrite"}}, "session_settings_changed"),
    ({"collaborationMode": {"mode": "plan"}}, "session_settings_changed"),
    ({"thread": {"id": "replacement", "status": {"type": "idle"}}}, "session_not_idle"),
    ({"thread": {"id": SID, "status": {"type": "active"}}}, "session_not_idle"),
])
def test_loaded_thread_that_differs_gets_nothing(worker, change, code):
    worker.unload()
    worker.replies["thread/resume"] = {"result": {**LOADED, **change}}
    assert codex_scoped.deliver_here(SID, "hi")["code"] == code
    assert "turn/start" not in worker.methods()


@pytest.mark.parametrize("reply,code", [
    ({"error": {"code": -1, "message": "thread has an active writer"}}, "session_busy"),
    ({"error": {"code": -1, "message": "no rollout found"}}, "session_load_failed"),
    ({"ok": False, "error": "timeout"}, "session_load_failed"),
    ({"ok": False, "code": "codex_restart_pending", "error": "x"}, "codex_restart_pending"),
])
def test_failed_load_is_a_definite_refusal(worker, reply, code):
    worker.unload()
    worker.replies["thread/resume"] = reply
    result = codex_scoped.deliver_here(SID, "hi")
    assert result["code"] == code and not result.get("uncertain")
    assert "turn/start" not in worker.methods()


def test_stale_turn_id_on_an_unloaded_thread_does_not_block(worker):
    server._CODEX_APP_SERVER_THREAD_STATE[SID] = {"status": "notLoaded", "active_turn_id": "old"}
    worker.unload()
    # The load reports idle, as the reader thread would record it.
    assert codex_scoped.deliver_here(SID, "hi")["ok"]


def test_replayed_usage_of_a_finished_turn_does_not_block(worker, monkeypatch):
    # Real Codex sends this right after thread/resume (seen live, CCC-1004).
    monkeypatch.setattr(server, "_save_codex_app_server_state_unlocked", lambda *a, **k: None)
    worker.unload()
    worker.replies["thread/read"]["result"]["thread"]["turns"] = [
        {"id": "finished", "status": "completed"}, {"id": "cut-off", "status": "interrupted"}]
    original = server._codex_app_server_request_to_transport

    def rpc(transport, method, params, **kwargs):
        if method == "thread/resume":
            server._codex_app_server_handle_notification("thread/tokenUsage/updated", {
                "threadId": SID, "turnId": "finished", "tokenUsage": {}})
            assert server._CODEX_APP_SERVER_THREAD_STATE[SID]["active_turn_id"] == "finished"
        return original(transport, method, params, **kwargs)

    monkeypatch.setattr(server, "_codex_app_server_request_to_transport", rpc)
    assert codex_scoped.deliver_here(SID, "hi")["ok"]


def test_a_new_turn_during_the_load_still_blocks(worker, monkeypatch):
    server._CODEX_APP_SERVER_THREAD_STATE[SID] = {"status": "notLoaded", "active_turn_id": "old"}
    worker.unload()
    original = server._codex_app_server_request_to_transport

    def rpc(transport, method, params, **kwargs):
        if method == "thread/resume":
            server._CODEX_APP_SERVER_THREAD_STATE[SID] = {"status": "idle", "active_turn_id": "new"}
        return original(transport, method, params, **kwargs)

    monkeypatch.setattr(server, "_codex_app_server_request_to_transport", rpc)
    assert codex_scoped.deliver_here(SID, "hi")["code"] == "session_busy"
    assert "turn/start" not in worker.methods()


def test_restart_gate_refusal_is_definite_and_leaves_no_marker(worker):
    worker.replies["turn/start"] = {"ok": False, "code": "codex_restart_pending", "error": "x"}
    result = codex_scoped.deliver_here(SID, "hi")
    assert result["code"] == "codex_restart_pending" and not result.get("uncertain")
    assert not server._CODEX_APP_SERVER_THREAD_STATE[SID].get("ccc_turn_start_pending")
    assert worker.settled == []


def test_lost_reply_is_uncertain_and_settled_later(worker):
    worker.replies["turn/start"] = {"ok": False, "error": "timeout"}
    result = codex_scoped.deliver_here(SID, "hi")
    assert result["code"] == "delivery_unknown" and result["uncertain"] is True
    assert server._CODEX_APP_SERVER_THREAD_STATE[SID]["ccc_turn_start_pending"] is True
    assert len(worker.settled) == 1
    # The settle pass only reads, then frees the thread.
    codex_scoped._settle(*worker.settled[0], sleep=lambda s: None)
    assert not server._CODEX_APP_SERVER_THREAD_STATE[SID].get("ccc_turn_start_pending")
    assert worker.methods() == ["thread/read", "turn/start", "thread/read"]


def test_settle_adopts_a_turn_that_did_start(worker):
    worker.replies["turn/start"] = {"ok": False, "error": "timeout"}
    codex_scoped.deliver_here(SID, "hi")
    worker.replies["thread/read"]["result"]["thread"]["turns"] = [{"id": "landed", "status": "inProgress"}]
    codex_scoped._settle(*worker.settled[0], sleep=lambda s: None)
    state = server._CODEX_APP_SERVER_THREAD_STATE[SID]
    assert state["active_turn_id"] == "landed" and not state.get("ccc_turn_start_pending")


def test_settle_leaves_a_newer_marker_alone(worker):
    server._CODEX_APP_SERVER_THREAD_STATE[SID] = {
        "ccc_turn_start_pending": True, "ccc_turn_start_pending_at": 2.0}
    codex_scoped._settle(worker.transport, SID, 1.0, sleep=lambda s: None)
    assert server._CODEX_APP_SERVER_THREAD_STATE[SID]["ccc_turn_start_pending"] is True


def test_worker_starts_its_lazy_app_server_but_the_dashboard_does_not(worker, monkeypatch):
    live, started = [False], []
    monkeypatch.setattr(server, "_codex_app_server_is_live", lambda: live[0])
    monkeypatch.setattr(server, "_ensure_codex_app_server",
                        lambda: started.append(1) or live.__setitem__(0, True))
    assert codex_scoped.deliver_here(SID, "hi")["code"] == "scoped_transport_unavailable"
    assert started == []
    assert codex_scoped.deliver_here(SID, "hi", start_transport=True)["ok"]
    assert started == [1]


# ── Recorded settings ──────────────────────────────────────────────────────

def test_recorded_settings_reads_the_last_real_turn_context(tmp_path, monkeypatch):
    rows = [
        {"type": "turn_context", "payload": {"model": "first"}},
        {"type": "turn_context", "payload": {"model": "last"}},
        # Transcript text quoting the marker is not a settings row.
        {"type": "response_item", "payload": {"text": 'x', "type": "turn_context"}},
    ]
    path = tmp_path / "rollout.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + '\n{"type": "turn_context", "payl')
    monkeypatch.setattr(server, "_resolve_codex_rollout_path", lambda sid: str(path))
    assert codex_scoped.recorded_settings(SID) == {"model": "last"}


def test_recorded_settings_missing_or_empty(tmp_path, monkeypatch):
    empty = tmp_path / "empty.jsonl"
    empty.touch()
    for path in (None, str(empty), str(tmp_path / "gone.jsonl")):
        monkeypatch.setattr(server, "_resolve_codex_rollout_path", lambda sid: path)
        assert codex_scoped.recorded_settings(SID) is None


def test_account_thread_goes_to_its_own_worker_with_the_delivery_id(worker, monkeypatch):
    from ccc_server import codex_accounts
    monkeypatch.delenv("CCC_CODEX_ACCOUNT_KEY", raising=False)
    monkeypatch.setattr(codex_accounts, "session_account", lambda sid: {"label": "Secondary", "home": "/nonexistent"})
    asked = []
    monkeypatch.setattr(codex_accounts, "query_account", lambda account, operation, args:
                        asked.append((operation, args)) or {"ok": True, "same_session": True, "queued": False})
    result = engine_host()._call(
        "codex", "scoped_deliver", {"session_id": SID, "text": "takeover prompt", "delivery_id": "d-1"})
    assert result["same_session"] is True
    (operation, args), = asked
    assert operation == "scoped_deliver" and args["delivery_id"] == "d-1"
    assert worker.calls == []
