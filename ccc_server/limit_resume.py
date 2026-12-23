"""Resume Claude sessions that a usage limit stopped, once Claude answers again.

Off by default (Settings > Session defaults). The trigger is evidence, never a
timer alone: added credit does not move the plan's printed reset time, so a
real successful turn is the only proof the wall is gone.

  * A real turn on the same model, after the newest stop on it, resumes the
    stopped sessions on that model (MAX_PER_PASS per watcher pass).
  * The reset time passing, or a real turn on a different Claude model, sends
    ONE canary session. Its success is the proof for the rest.

Why this cannot loop: every new limit stop moves the bar the proof has to
clear, canaries are spaced CANARY_GAP_S apart, wake_guard allows each session
two automatic wakes a day, and MAX_PER_DAY caps the whole machine.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ccc_server import core as _core
from ccc_server import limit_events as _limit_events
from ccc_server import runaway_hold as _runaway_hold

STATE_FILENAME = "limit-resume.json"
MAX_PER_PASS = 2
MAX_PER_DAY = 40
CANARY_GAP_S = 3600
# Requests already in flight when the wall hit can still succeed just after it.
PROOF_MARGIN_S = 60
MAX_STOP_AGE_S = 24 * 3600
RESUME_TEXT = (
    "The usage limit that stopped you has lifted. Continue where you left off. "
    "Time has passed, so check the current state first; existing approvals and "
    "holds are unchanged."
)

_turns_cache = {}  # path -> (signature, turns)


def _state_path():
    return _core.COMMAND_CENTER_STATE_DIR / STATE_FILENAME


def _load_state():
    try:
        data = json.loads(_state_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _rewrite_state(mutate):
    """flock'd read-modify-write: dashboard and worker both run the watcher."""
    import fcntl
    import os
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        data = _load_state()
        result = mutate(data)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, path)
    return result


def limit_resume_enabled():
    return _load_state().get("enabled") is True


def set_limit_resume_enabled(enabled):
    value = enabled is True

    def mutate(data):
        data["enabled"] = value

    _rewrite_state(mutate)
    _core._log_activity("limit-resume", "ENABLED" if value else "DISABLED", "")
    return {"ok": True, "enabled": value}


def _transcript_turns(path):
    """Real (model-answered) Claude turns and any later input, from the tail."""
    sig = _limit_events.signature(path)
    if sig is None:
        return None
    cached = _turns_cache.get(str(path))
    if cached and cached[0] == sig:
        return cached[1]
    turns = {"ok": {}, "model": None, "last_input": 0.0}
    for line in _core._tail_read_lines(path):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") not in ("user", "assistant"):
            continue
        parsed = _core._stats_parse_ts(event.get("timestamp"))
        if parsed is None:
            continue
        at = parsed.timestamp()
        if event["type"] == "user":
            turns["last_input"] = max(turns["last_input"], at)
            continue
        model = str((event.get("message") or {}).get("model") or "")
        if event.get("isApiErrorMessage") or not model.startswith("claude-"):
            continue
        turns["ok"][model] = max(turns["ok"].get(model, 0.0), at)
        if not event.get("isSidechain"):
            turns["model"] = model
    _turns_cache[str(path)] = (sig, turns)
    return turns


def _pending(tracked, now):
    """Claude limit stops that are still waiting for someone to resume them."""
    failovers = _core._load_free_failovers() or {}
    out = {}
    for sid, entry in tracked.items():
        if not isinstance(entry, dict) or entry.get("engine") != "claude":
            continue
        if entry.get("fired") or entry.get("dismissed") or entry.get("auto_resume_disabled"):
            continue
        rec = failovers.get(sid) or {}
        if rec.get("auto_resume") or rec.get("state"):
            continue  # the user already chose another path for this stop
        detected = entry.get("detected_at") or 0
        expires = max(detected + MAX_STOP_AGE_S, (entry.get("resume_at") or 0) + 2 * 3600)
        if detected and now < expires:
            out[sid] = entry
    return out


def limit_resume_owns(sid):
    """Keeps the watcher's "reset passed" sweep from consuming a stop we hold."""
    if not limit_resume_enabled():
        return False
    return sid in _pending(_core._load_usage_limit_resumes(), time.time())


def limit_resume_pass(now=None):
    now = time.time() if now is None else now
    if not limit_resume_enabled():
        return []
    tracked = _core._load_usage_limit_resumes()
    pending = _pending(tracked, now)
    if not pending:
        return []
    archived = set(_core._load_archived_conversations(sweep=False) or [])

    waiting = {}  # model -> [(detected_at, sid, entry, path)]
    for sid, entry in pending.items():
        if sid in archived or _runaway_hold.is_held(sid):
            continue
        path = Path(entry.get("transcript_path") or "")
        turns = _transcript_turns(path)
        # No answered turn means a one-shot that never started: leave it.
        if not turns or not turns["model"]:
            continue
        detected = entry["detected_at"]
        if turns["last_input"] > detected + 1 or max(turns["ok"].values()) > detected + 1:
            continue  # somebody already sent it something
        waiting.setdefault(turns["model"], []).append((detected, sid, entry, path))
    if not waiting:
        return []

    # Newest stop per model, including ones already resumed: hitting the wall
    # again closes the gate until a newer success.
    barrier = {}
    for sid, entry in tracked.items():
        if not isinstance(entry, dict) or entry.get("engine") != "claude":
            continue
        model = entry.get("model_at_stop")
        if model:
            barrier[model] = max(barrier.get(model, 0), entry.get("detected_at") or 0)
    for model, rows in waiting.items():
        barrier[model] = max([barrier.get(model, 0)] + [r[0] for r in rows])
    wall = max(barrier.values())

    proof = {}
    floor = min(barrier.values()) + PROOF_MARGIN_S
    for _sid, path in _core._usage_limit_claude_candidates(now):
        try:
            if path.stat().st_mtime <= floor:
                continue
        except OSError:
            continue
        for model, at in (_transcript_turns(path) or {"ok": {}})["ok"].items():
            proof[model] = max(proof.get(model, 0), at)

    canaries = _load_state().get("canaries") or {}
    sent = []
    for model, rows in sorted(waiting.items()):
        rows.sort()
        if proof.get(model, 0) > barrier[model] + PROOF_MARGIN_S:
            batch, canary = rows[:MAX_PER_PASS - len(sent)], False
        else:
            other = max(proof.values(), default=0) > wall + PROOF_MARGIN_S
            due = [r for r in rows if now >= (r[2].get("resume_at") or float("inf"))]
            if now - (canaries.get(model) or 0) < CANARY_GAP_S or not (other or due):
                continue
            batch, canary = (due or rows)[:1], True
        for _detected, sid, entry, path in batch:
            if len(sent) >= MAX_PER_PASS:
                break
            if _resume(sid, entry, path, model, canary, now):
                sent.append(sid)
    return sent


def _claim_slot(model, canary, now):
    def mutate(data):
        recent = [t for t in data.get("sent") or [] if now - t < 24 * 3600]
        canaries = data.setdefault("canaries", {})
        if len(recent) >= MAX_PER_DAY:
            return False
        if canary and now - (canaries.get(model) or 0) < CANARY_GAP_S:
            return False
        if canary:
            canaries[model] = now
        data["sent"] = recent + [now]
        return True

    return _rewrite_state(mutate)


def _resume(sid, entry, path, model, canary, now):
    if _core._is_session_auto_resume_disabled(sid) or not _claim_slot(model, canary, now):
        return False
    _core._save_usage_limit_resume_entry(sid, {**entry, "model_at_stop": model})
    if not _core._mark_usage_limit_resume_fired(sid):
        return False
    from ccc_server import wake_guard
    allowed, why = wake_guard.request(
        sid, source="limit-resume", incident=str(entry.get("detected_at")),
        transcript_path=str(path),
        path=str(_core.COMMAND_CENTER_STATE_DIR / "session-wakes.json"),
    )
    if not allowed:
        _core._log_activity("limit-resume", "GUARDED", f"session={sid} reason={why}")
        return False
    try:
        result = _core._inject_text_into_session(
            sid, RESUME_TEXT, mode="send", source="limit-resume")
    except Exception as exc:
        result = {"ok": False, "error": str(exc)}
    ok = bool(result.get("ok"))
    _core._log_activity(
        "limit-resume", "RESUMED" if ok else "FAILED",
        f"session={sid} model={model} canary={canary} error={result.get('error') or ''}")
    return ok
