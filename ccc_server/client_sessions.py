"""Coding sessions related to each client in the Clients list (CCC-990).

A client's front agent (an eve chat, see ``client_conversations``) files
requests into that client's own WatchTower queue. That queue is the link to
the work. A session is related to the client when it

- worked a ticket in one of the client's queues, or
- ran inside the repository of one of those queues, or inside a folder listed
  for the queue under ``session_folders`` in ``client-conversations.json``::

      {"session_folders": {"EXAMPLE": ["~/projects/example-site"]}}

A queue counts as the client's own only when no other client files into it,
so a shared product queue never pulls its whole repository into one client.

Cost rules (CLAUDE.md performance gates): session identities come from the
census map, which is memoized for the whole archive. Tickets are re-read only
for a queue whose row count or revision moved, and the answer is kept until
one of its inputs changes. Nothing here opens a transcript.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading

from ccc_server import client_conversations as cc

MAX_SESSIONS = 30  # rows returned per client; "total" says how many exist
_HELPER_VIA = {"subagent", "ccc-run"}
_WORKER_NAME = re.compile(r"drain the \S+ watchtower queue\b|\S+ (?:queue )?worker$", re.I)

_LOCK = threading.Lock()
_QUEUES = {}  # queue -> {"sig": (...), "sessions": {session_id: (ref, title)}}
_ANSWER = {"key": None, "value": None}
# Work counters for the performance budget test.
COUNTERS = {"tickets": 0, "build": 0}


def _clients(cfg):
    """(chat session -> client id, client id -> its own queues)."""
    chats, queues = {}, {}
    with cc._LOCK:
        cc._load_parsed()
        for idx, src in enumerate(cfg.get("sources") or []):
            if not isinstance(src, dict) or src.get("type") != "eve":
                continue
            for chat in cc._eve_chats(src, idx, [], set()):
                client = chat.get("tenant")
                if not client:
                    continue
                chats[chat["session_id"]] = client
                for ticket in chat["tickets_at"]:
                    ref = cc._ref(ticket["ref"])
                    if ref:
                        queues.setdefault(client, set()).add(ref.rsplit("-", 1)[0])
    users = {}
    for client, names in queues.items():
        for name in names:
            users.setdefault(name, set()).add(client)
    return chats, {c: {q for q in names if len(users[q]) == 1} for c, names in queues.items()}


def _worked_by(item):
    """Every session that held this ticket, oldest first."""
    for event in item.get("history") or []:
        if isinstance(event, dict) and event.get("event") == "claim" and isinstance(event.get("by"), dict):
            yield event["by"].get("session_id")
    yield item.get("claimed_session_id")


def _read_queue(con, queue):
    # rev is a random 64-bit value per write: total() cannot overflow like sum().
    sig = tuple(con.execute(
        "select count(*), total(rev), max(updated_at) from items where project = ?", (queue,)).fetchone())
    hit = _QUEUES.get(queue)
    if hit and hit["sig"] == sig:
        return hit["sessions"]
    COUNTERS["tickets"] += 1
    sessions = {}
    for ref, raw in con.execute(
            "select ref, item_json from items where project = ? order by updated_at", (queue,)):
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        for sid in _worked_by(item):
            if sid:  # the latest ticket names the session
                sessions[str(sid)] = (ref, cc._short(item.get("title"), 90))
    _QUEUES[queue] = {"sig": sig, "sessions": sessions}
    return sessions


def _ticket_sessions(cfg, queues):
    path = cc._wt_path(cfg)
    if not queues or not path or cc._stat_sig(path) is None:
        return {}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            return {q: _read_queue(con, q) for q in sorted(queues)}
        finally:
            con.close()
    except sqlite3.Error:
        return {q: _QUEUES[q]["sessions"] for q in queues if q in _QUEUES}


def _folders(cfg, queue_cfg, owned):
    """folder -> client id. A folder two clients share belongs to neither."""
    extra = cfg.get("session_folders") if isinstance(cfg.get("session_folders"), dict) else {}
    out, shared = {}, set()
    for client, queues in owned.items():
        for queue in queues:
            entry = queue_cfg.get(queue)
            paths = [entry.get("repo_path")] if isinstance(entry, dict) else []
            more = extra.get(queue)
            for raw in paths + (more if isinstance(more, list) else []):
                folder = str(cc._expand(raw) or "").rstrip("/")
                if folder.count("/") < 2:
                    continue  # never a filesystem root
                if out.setdefault(folder, client) != client:
                    shared.add(folder)
    return {f: c for f, c in out.items() if f not in shared}


def _client_of(path, folders):
    """The client whose folder holds ``path`` (nearest folder wins)."""
    path = str(path or "").rstrip("/")
    while path.count("/") >= 2:
        if path in folders:
            return folders[path]
        path = path.rsplit("/", 1)[0]
    return None


def _title(ident, title):
    name = str(ident.get("name") or "").strip()
    bare = name.lstrip("🧵 ").strip()
    if not bare or _WORKER_NAME.match(bare):
        return title  # a queue worker is known by its ticket
    return bare


def _result(chat):
    if chat is None:
        return _ANSWER["value"]
    client = _ANSWER["value"]["chats"].get(chat)
    rows = _ANSWER["rows"].get(client, [])
    return {"chat": chat, "client": client, "sessions": rows, "total": len(rows)}


def payload(identities, queue_cfg, *, chat=None):
    """``{"chats": {chat session: client}, "clients": {client: {total, sessions}}}``.

    A chat lookup returns only its client and complete session list.
    ``identities`` is the census map (session id -> name, engine, repo_path,
    mtime, ...); it is replaced, never edited, so its identity is its version.
    """
    cfg = cc.load_config()
    with _LOCK:
        chats, owned = _clients(cfg)
        queues = {q for names in owned.values() for q in names}
        worked = _ticket_sessions(cfg, queues)
        folders = _folders(cfg, queue_cfg or {}, owned)
        key = (id(identities), chats, owned, folders, [(q, _QUEUES[q]["sig"]) for q in worked])
        if _ANSWER["key"] == key and _ANSWER.get("identities") is identities:
            return _result(chat)
        COUNTERS["build"] += 1
        found = {}  # client -> {session id: (ref, title)}
        for client, names in owned.items():
            for queue in names:
                found.setdefault(client, {}).update(worked.get(queue) or {})
        for sid, ident in identities.items():
            if ident.get("has_conversation_row") and ident.get("spawned_via") not in _HELPER_VIA:
                client = _client_of(ident.get("repo_path"), folders) if folders else None
                if client:
                    found.setdefault(client, {}).setdefault(sid, ("", ""))
        clients, complete = {}, {}
        for client, sessions in found.items():
            rows = []
            for sid, (ref, title) in sessions.items():
                ident = identities.get(sid) or {}
                if not ident.get("has_conversation_row") or ident.get("trashed") or sid in chats:
                    continue
                name = _title(ident, title)
                if not name:
                    continue  # a worker that never took a ticket
                rows.append({"session_id": sid, "title": name, "ref": ref,
                             "engine": ident.get("engine") or "claude",
                             "modified": float(ident.get("mtime") or 0),
                             "archived": bool(ident.get("archived"))})
            if rows:
                rows.sort(key=lambda r: (-r["modified"], r["session_id"]))
                complete[client] = rows
                clients[client] = {"total": len(rows), "sessions": rows[:MAX_SESSIONS]}
        value = {"chats": chats, "clients": clients}
        _ANSWER.update(key=key, value=value, identities=identities, rows=complete)
        return _result(chat)


def reset_for_tests():
    with _LOCK:
        _QUEUES.clear()
        _ANSWER.update(key=None, value=None, identities=None, rows={})
        for name in COUNTERS:
            COUNTERS[name] = 0
