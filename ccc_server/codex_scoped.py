"""Exact-thread, immediate Codex delivery for WatchTower takeover messages.

One attempt at one named thread: no queue, no replacement session, no steer.
The process that owns the Codex connection does the work. That is normally the
engine worker (or the isolated worker of the thread's own account), so the
dashboard hands the request over instead of refusing it (CCC-1004).

Codex unloads idle threads, so the usual target is on disk only. It is loaded
by id with the model and permissions its own rollout recorded; ambient config
defaults must never replace them. Anything unproven refuses before the turn.

Stdlib-only.  Core globals in server.py are reached via `_core` at call time.
"""
from __future__ import annotations

import json
import mmap
import os
import threading
import time

from ccc_server import core as _core

OPERATION = "scoped_deliver"
# WatchTower waits 30s for the whole reply; stay inside it.
READ_TIMEOUT_S = 5
RESUME_TIMEOUT_S = 10
START_TIMEOUT_S = 10
SETTLE_DELAY_S = 15.0
SETTLE_ATTEMPTS = 20

# Refusals made before the request was written to Codex, so nothing landed.
_NOT_SENT_CODES = frozenset({
    "codex_restart_pending", "codex_handover_pending", "codex_app_server_slow",
})
_SANDBOX_TYPES = {
    "read-only": "readOnly",
    "workspace-write": "workspaceWrite",
    "danger-full-access": "dangerFullAccess",
}


def refused(code, error, **extra):
    return {"ok": False, "same_session": False, "queued": False,
            "code": code, "error": error, **extra}


def _unknown():
    return refused("delivery_unknown", "Turn acceptance is unknown; reconcile before retrying", uncertain=True)


def _busy(state):
    status = str(state.get("status") or "").lower()
    if status == "notloaded":
        # Nothing runs on an unloaded thread; a leftover turn id is stale
        # (OPS-1916). thread/read still has to show no open turn.
        state = {**state, "active_turn_id": None}
    return (any(state.get(key) for key in (
        "active_turn_id", "ccc_turn_start_pending", "thread_needs_approval",
        "active_flags", "pending_approval_request", "active_items",
    )) or status == "active")


def _error_text(response):
    from ccc_server.codex import _codex_error_text
    return _codex_error_text(response)


def deliver(session_id, text, *, attr=None, idempotency_key=None):
    """Dashboard entry: hand over to the connection's owner, or act as it."""
    from ccc_server import delivery
    delivery_id = delivery.bound_id() or delivery.mint(attr=attr, idempotency_key=idempotency_key)
    transport = _core._CODEX_APP_SERVER_TRANSPORT
    managed_here = (getattr(transport, "kind", None) == "managed-unix"
                    and _core._codex_app_server_is_live())
    if not managed_here:
        routed = _core._control_plane_engine_call(
            "codex", OPERATION,
            {"session_id": session_id, "text": text, "delivery_id": delivery_id},
            mutate=False,
        )
        if routed is not None:
            return _from_owner(routed)
    return deliver_here(session_id, text, delivery_id=delivery_id)


def _from_owner(routed):
    """The owner's answer. Once it may have the message there is no fallback."""
    if not isinstance(routed, dict):
        return _unknown()
    if routed.get("ok") and routed.get("same_session") is True:
        return routed
    if routed.get("ok") or routed.get("ambiguous"):
        return _unknown()
    if routed.get("code") == "invalid_request":
        return refused("scoped_transport_unavailable",
                       "The CCC worker predates exact-session Codex delivery; restart it")
    return {**refused("scoped_transport_unavailable", "Codex owner refused the delivery"), **routed}


def recorded_settings(session_id):
    """The thread's last recorded turn settings, read back from its rollout."""
    path = _core._resolve_codex_rollout_path(session_id)
    if not path:
        return None
    try:
        with open(path, "rb") as handle, mmap.mmap(
                handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
            end = len(data)
            while True:
                found = data.rfind(b'"turn_context"', 0, end)
                if found < 0:
                    return None
                start = data.rfind(b"\n", 0, found) + 1
                stop = data.find(b"\n", found)
                try:
                    row = json.loads(data[start:stop if stop >= 0 else len(data)])
                except ValueError:
                    row = None
                if (isinstance(row, dict) and row.get("type") == "turn_context"
                        and isinstance(row.get("payload"), dict)):
                    return row["payload"]
                end = start
    except (OSError, ValueError):
        return None


def _load_thread(transport, session_id):
    """Load the exact unloaded thread. Returns (refusal, turn params)."""
    from ccc_server.codex import _codex_thread_open_params
    settings = recorded_settings(session_id) or {}
    policy = settings.get("sandbox_policy")
    policy = policy if isinstance(policy, dict) else {}
    sandbox = policy.get("type")
    approval, model = settings.get("approval_policy"), settings.get("model")
    if not approval or not model or sandbox not in _SANDBOX_TYPES:
        return refused("session_settings_unavailable",
                       "The thread's own model and permissions are not on record, so it was not loaded"), None
    wire_policy = {}
    for key, value in policy.items():
        head, *rest = key.split("_")
        wire_policy[head + "".join(part.title() for part in rest)] = value
    wire_policy["type"] = _SANDBOX_TYPES[sandbox]
    params = {"threadId": session_id, "excludeTurns": True, "model": model,
              "approvalPolicy": approval, "sandbox": sandbox}
    for source, field in (("cwd", "cwd"), ("approvals_reviewer", "approvalsReviewer")):
        if settings.get(source):
            params[field] = settings[source]
    response = _core._codex_app_server_request_to_transport(
        transport, "thread/resume", _codex_thread_open_params(params),
        timeout=RESUME_TIMEOUT_S,
    )
    if not _core._codex_response_succeeded(response):
        # Loading starts no turn, so even a lost reply delivered nothing.
        code = response.get("code") if isinstance(response, dict) else None
        error = _error_text(response) or "thread/resume failed"
        if code not in _NOT_SENT_CODES:
            code = "session_busy" if "active writer" in error.lower() else "session_load_failed"
        return refused(code, error), None
    result = response.get("result") or {}
    thread = result.get("thread") or {}
    mode = (settings.get("collaboration_mode") or {}).get("mode") or "default"
    live_mode = (result.get("collaborationMode") or {}).get("mode") or "default"
    refusal = None
    if (thread.get("id") != session_id
            or (thread.get("status") or {}).get("type") != "idle"):
        refusal = refused("session_not_idle", "The loaded thread is not provably the idle target")
    elif (result.get("model") != model
            or result.get("approvalPolicy") != approval
            or (result.get("sandbox") or {}).get("type") != wire_policy["type"]
            or live_mode != mode):
        refusal = refused("session_settings_changed",
                          "Codex loaded the thread with a different model, mode or permissions; nothing was sent")
    if refusal:
        try:
            _core._codex_app_server_request_to_transport(
                transport, "thread/unsubscribe", {"threadId": session_id}, timeout=READ_TIMEOUT_S)
        except Exception:
            pass
        return refusal, None
    turn = {"model": model, "approvalPolicy": approval, "sandboxPolicy": wire_policy}
    if settings.get("effort"):
        turn["effort"] = settings["effort"]
    return None, turn


def deliver_here(session_id, text, *, delivery_id=None, start_transport=False):
    """One attempt on this process's own Codex connection.

    `start_transport` is for the owning worker, whose app-server starts lazily
    after a restart. Never uses the generic RPC wrapper: it could reroute the
    request or replace the connection between the checks and the send.
    """
    if (not isinstance(session_id, str) or not session_id.strip()
            or not isinstance(text, str) or not text.strip()):
        return refused("invalid_scoped_delivery", "missing session_id or text")
    if start_transport and not _core._codex_app_server_is_live():
        try:
            _core._ensure_codex_app_server()
        except Exception:
            pass
    transport = _core._CODEX_APP_SERVER_TRANSPORT
    if transport is None or not _core._codex_app_server_is_live():
        return refused("scoped_transport_unavailable", "No current Codex connection; no fallback attempted")
    # Do not break stale locks: a competing writer must never be bypassed.
    lock = _core._codex_thread_turn_lock(session_id)
    if not lock.acquire(blocking=False):
        return refused("session_busy", "Another operation owns this thread")
    try:
        return _deliver_locked(transport, session_id, text, delivery_id)
    except Exception:
        return refused("scoped_transport_unavailable", "Unable to prove exact-thread delivery; no fallback attempted")
    finally:
        lock.release()


def _deliver_locked(transport, session_id, text, delivery_id):
    before = _core._codex_app_server_thread_state(session_id)
    if _busy(before):
        return refused("session_busy", "Thread has an active or unresolved operation")
    response = _core._codex_app_server_request_to_transport(
        transport, "thread/read", {"threadId": session_id, "includeTurns": True},
        timeout=READ_TIMEOUT_S,
    )
    thread = (response.get("result") or {}).get("thread") or {}
    status = (thread.get("status") or {}).get("type")
    if (not _core._codex_response_succeeded(response)
            or thread.get("id") != session_id
            or status not in ("idle", "notLoaded")
            or _core._codex_latest_active_turn(thread)):
        return refused("session_not_idle", "Exact thread is not provably idle on this connection")
    snap = _core._codex_thread_writer_snapshot(session_id)
    if snap.get("external_active") or snap.get("writer"):
        return refused("session_busy", "A competing or unknown writer owns this thread")
    # A loaded thread keeps its native settings: omit them all.
    restored = {}
    # Loading replays the last finished turn's token usage, which reads as a
    # running turn. The read above proved that none of these is running.
    finished = {turn.get("id") for turn in thread.get("turns") or [] if isinstance(turn, dict)}
    finished.add(before.get("active_turn_id"))
    finished.discard(None)
    if status == "notLoaded":
        refusal, restored = _load_thread(transport, session_id)
        if refusal:
            return refusal
    # Recheck identity and volatile state immediately before sending on this
    # same transport.
    with _core._CODEX_APP_SERVER_LOCK:
        state = _core._CODEX_APP_SERVER_THREAD_STATE.setdefault(session_id, {})
        if status == "notLoaded" and state.get("active_turn_id") in finished:
            state.pop("active_turn_id", None)
            state.pop("turn_started_at", None)
        if (transport is not _core._CODEX_APP_SERVER_TRANSPORT
                or not _core._codex_app_server_is_live()
                or _busy(state)):
            return refused("session_busy", "Connection or thread state changed before delivery")
        # Only explicit session picks override native settings; generic turn
        # params also widen permissions, and defaults can change the model.
        turn_params = {
            "threadId": session_id,
            "input": _core._codex_user_input(_core._strip_lone_surrogates(text)),
            **restored,
        }
        override = _core._get_session_override(session_id) or {}
        for setting, field in (("model", "model"), ("reasoning_effort", "effort")):
            value = override.get(setting)
            if isinstance(value, str) and value.strip():
                turn_params[field] = value
        pending_at = time.time()
        state["ccc_turn_start_pending"] = True
        state["ccc_turn_start_pending_at"] = pending_at

        def clear_pending():
            state.pop("ccc_turn_start_pending", None)
            state.pop("ccc_turn_start_pending_at", None)

        try:
            from ccc_server import delivery
            started = delivery.within(
                delivery_id or delivery.bound_id() or delivery.mint(), text,
                lambda: _core._codex_app_server_request_to_transport(
                    transport, "turn/start", turn_params, timeout=START_TIMEOUT_S,
                ),
            )
        except Exception:
            started = None
        body = started.get("result") if isinstance(started, dict) else None
        turn = body.get("turn") if isinstance(body, dict) else None
        turn_id = turn.get("id") if isinstance(turn, dict) else None
        if (not _core._codex_response_succeeded(started)
                or not isinstance(turn_id, str) or not turn_id.strip()):
            from ccc_server.codex_thread_wedge import SKIPPED_ERROR
            reply = started if isinstance(started, dict) else {}
            # A JSON-RPC rejection is definitive, and so is a local refusal
            # to write the request. Timeouts and lost replies are neither.
            if reply.get("code") in _NOT_SENT_CODES or reply.get("error") == SKIPPED_ERROR:
                clear_pending()
                return refused(reply.get("code") or "session_busy", _error_text(reply))
            if isinstance(reply.get("error"), dict):
                clear_pending()
                return refused("delivery_rejected", _error_text(reply))
            # Keep the marker so nothing else starts a turn meanwhile.
            _settle_later(transport, session_id, pending_at)
            return _unknown()
        clear_pending()
        state["active_turn_id"] = turn_id
        state["active_writer"] = "ccc"
        state["turn_started_at"] = time.time()
        _core._CODEX_APP_SERVER_TURN_THREAD[turn_id] = session_id
    return {"ok": True, "same_session": True, "queued": False,
            "session_id": session_id, "turn_id": turn_id,
            "via": "codex-app-server", "landed": "now"}


def _settle_later(transport, session_id, pending_at):
    threading.Thread(target=_settle, args=(transport, session_id, pending_at),
                     daemon=True, name="codex-scoped-settle").start()


def _settle(transport, session_id, pending_at, *, sleep=time.sleep):
    """Release an unanswered turn/start's marker once Codex can say.

    The owning worker is long-lived: a marker left behind would block every
    later send to the thread and every worker restart. Never resends.
    """
    for _ in range(SETTLE_ATTEMPTS):
        sleep(SETTLE_DELAY_S)
        thread = None
        if transport is _core._CODEX_APP_SERVER_TRANSPORT and _core._codex_app_server_is_live():
            try:
                response = _core._codex_app_server_request_to_transport(
                    transport, "thread/read", {"threadId": session_id, "includeTurns": True},
                    timeout=READ_TIMEOUT_S,
                )
                if _core._codex_response_succeeded(response):
                    thread = (response.get("result") or {}).get("thread") or {}
            except Exception:
                pass
            if thread is None:
                continue
        with _core._CODEX_APP_SERVER_LOCK:
            state = _core._CODEX_APP_SERVER_THREAD_STATE.get(session_id) or {}
            if state.get("ccc_turn_start_pending_at") != pending_at:
                return
            active = _core._codex_latest_active_turn(thread) if thread else None
            if active and not state.get("active_turn_id"):
                state["active_turn_id"] = active["id"]
                state["active_writer"] = "ccc"
                _core._CODEX_APP_SERVER_TURN_THREAD[active["id"]] = session_id
            state.pop("ccc_turn_start_pending", None)
            state.pop("ccc_turn_start_pending_at", None)
        return
