"""Per-session task checklist written by the agent (CCC-924).

When one message carries several asks, the agent records them with
``ccc tasks add``, marks what it is working on with ``ccc tasks start``
(CCC-1038) and ticks them off with ``ccc tasks done``. The transcript
view shows the list as a collapsed one-line strip above the composer, only
while a list exists. The UI never edits it: the agent owns the list.

A finished list retires at the owner's next message (CCC-976): it answered an
earlier message, so above the current one it reads as someone else's list. The
view then carries ``retired`` and the strip hides; the next ``add`` starts over.

One small JSON file per session under ``<state>/session-tasks/``. Reads are
cached by (mtime, size), so the per-open lookup is a single ``stat``.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from ccc_server.paths import COMMAND_CENTER_STATE_DIR

TASKS_DIR = COMMAND_CENTER_STATE_DIR / "session-tasks"
MAX_TASKS = 60
MAX_TEXT = 200
_SID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_LOCK = threading.Lock()
_CACHE = {}  # sid -> ((mtime_ns, size), payload)


def valid_sid(sid):
    return bool(_SID_RE.match(str(sid or ""))) and str(sid) not in (".", "..")


def _path(sid):
    return TASKS_DIR / f"{sid}.json"


def _empty(sid):
    return {"session_id": sid, "tasks": [], "updated_at": None}


def _epoch(stamp):
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _owner_input_at(sid):
    """Epoch of the owner's last message to this session; 0 when unknown.

    Reads the transcript's own cached metadata. The list row lags an active
    session by minutes, so it only covers engines without a transcript file.
    """
    from ccc_server import core
    try:
        path = core._find_session_jsonl(sid)
        if path:
            return float(core._extract_tail_meta(path).get("last_owner_input_at") or 0)
        rollout = core._resolve_codex_rollout_path(sid)
        if rollout:
            return float(core._extract_codex_tail_meta(Path(rollout)).get("last_owner_input_at") or 0)
        return float((core.compute_conversation_row(sid) or {}).get("last_owner_input_at") or 0)
    except Exception:
        return 0.0


def _is_retired(payload):
    """True once the owner has written again after every task was done."""
    tasks = payload.get("tasks") or []
    if not tasks or not all(t.get("done") for t in tasks):
        return False
    finished = max(_epoch(t.get("done_at")) for t in tasks)
    # done_at has whole seconds; do not let its rounding retire a new list.
    return finished > 0 and _owner_input_at(payload.get("session_id")) >= finished + 1


def _view(payload):
    tasks = list(payload.get("tasks") or [])
    done = sum(1 for t in tasks if t.get("done"))
    nxt = next((t for t in tasks if not t.get("done")), None)
    doing = [t["text"] for t in tasks if t.get("doing") and not t.get("done")]
    return {
        "session_id": payload.get("session_id"),
        "tasks": tasks,
        "total": len(tasks),
        "done": done,
        "next": nxt["text"] if nxt else None,
        "doing": doing,
        "updated_at": payload.get("updated_at"),
        "retired": _is_retired(payload),
    }


def _read(sid):
    path = _path(sid)
    try:
        st = path.stat()
    except OSError:
        _CACHE.pop(sid, None)
        return _empty(sid)
    key = (st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(sid)
    if hit and hit[0] == key:
        return hit[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), list):
        payload = _empty(sid)
    payload["session_id"] = sid
    _CACHE[sid] = (key, payload)
    return payload


def get(sid):
    """The session's list view; an empty list when it has none."""
    if not valid_sid(sid):
        raise ValueError("invalid session id")
    return _view(_read(sid))


def _write(sid, payload):
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    path = _path(sid)
    if not payload["tasks"]:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        _CACHE.pop(sid, None)
        return
    tmp = path.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    _CACHE.pop(sid, None)


def _clean_text(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:MAX_TEXT]


def _numbers(raw):
    out = []
    for item in raw if isinstance(raw, (list, tuple)) else [raw]:
        try:
            n = int(str(item).strip())
        except (TypeError, ValueError):
            raise ValueError(f"not a task number: {item!r}")
        if n not in out:
            out.append(n)
    if not out:
        raise ValueError("give at least one task number")
    return out


def apply(sid, action, texts=None, ids=None):
    """Change the list. Returns the new view; raises ValueError on bad input."""
    if not valid_sid(sid):
        raise ValueError("invalid session id")
    action = str(action or "").strip().lower()
    fresh = action == "add" and _is_retired(_read(sid))
    with _LOCK:
        payload = dict(_read(sid))
        tasks = [dict(t) for t in payload.get("tasks") or []]
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if action == "add":
            items = [_clean_text(t) for t in (texts or [])]
            items = [t for t in items if t]
            if not items:
                raise ValueError("give the text of at least one task")
            if fresh and all(t.get("done") for t in tasks):
                tasks = []
            if len(tasks) + len(items) > MAX_TASKS:
                raise ValueError(f"a list holds at most {MAX_TASKS} tasks")
            next_id = max((int(t.get("id") or 0) for t in tasks), default=0) + 1
            for text in items:
                tasks.append({"id": next_id, "text": text, "done": False, "added_at": now})
                next_id += 1
        elif action in ("start", "done", "undo", "remove"):
            wanted = _numbers(ids)
            known = {int(t.get("id") or 0) for t in tasks}
            missing = [n for n in wanted if n not in known]
            if missing:
                raise ValueError("no task numbered " + ", ".join(map(str, missing)))
            if action == "remove":
                tasks = [t for t in tasks if int(t.get("id") or 0) not in wanted]
            elif action == "start":
                # What is being worked on now: exactly the numbers given.
                for t in tasks:
                    if int(t.get("id") or 0) in wanted:
                        t["doing"], t["done"] = True, False
                        t.pop("done_at", None)
                    else:
                        t.pop("doing", None)
            else:
                for t in tasks:
                    if int(t.get("id") or 0) in wanted:
                        t["done"] = action == "done"
                        t.pop("doing", None)
                        if action == "done":
                            t["done_at"] = now
                        else:
                            t.pop("done_at", None)
        elif action == "clear":
            tasks = []
        else:
            raise ValueError("action must be add, start, done, undo, remove or clear")
        payload = {"session_id": sid, "tasks": tasks, "updated_at": now}
        _write(sid, payload)
    return _view(payload)
