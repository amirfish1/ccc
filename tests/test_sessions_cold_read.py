"""CCC-1016: /api/sessions?repo_path= must not leave a caller without a byte."""

import json
import sqlite3
import threading
import time

import pytest

import server
from ccc_server import hermes, session_snapshots, slow_request_stacks


@pytest.fixture
def snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("CCC_SESSION_SNAPSHOT_DIR", str(tmp_path / "snaps"))
    monkeypatch.setenv("CCC_SESSIONS_CACHE_TTL_MS", "2000")
    monkeypatch.setattr(session_snapshots, "_loaded", set())
    monkeypatch.setattr(session_snapshots, "_saved_at", {})
    monkeypatch.setattr(server, "_SESSIONS_SINGLEFLIGHT", {})
    monkeypatch.setattr(server, "_SESSIONS_RESPONSE_CACHE", {})
    monkeypatch.setattr(server, "resolve_repo_path", str)

    def restart():
        session_snapshots._loaded.clear()
        session_snapshots._saved_at.clear()
        server._SESSIONS_RESPONSE_CACHE.clear()

    return restart


def test_first_read_after_restart_answers_while_the_scan_runs(monkeypatch, snapshots):
    key = ("/tmp/repo-a", False)
    monkeypatch.setattr(server, "find_all_sessions", lambda *a, **k: [{"id": "old"}])
    assert server._load_sessions_singleflight(key[0], progress=False) == [{"id": "old"}]

    snapshots()
    (path,) = session_snapshots.directory().glob("*.json")
    saved = json.loads(path.read_text())
    saved["ts"] -= 600  # older than the in-memory TTL, so a refresh is due
    path.write_text(json.dumps(saved))
    release, started = threading.Event(), threading.Event()

    def slow_scan(*a, **k):
        started.set()
        assert release.wait(5)
        return [{"id": "new"}]

    monkeypatch.setattr(server, "find_all_sessions", slow_scan)
    try:
        t0 = time.monotonic()
        assert server._load_sessions_singleflight(key[0], progress=False) == [{"id": "old"}]
        assert time.monotonic() - t0 < 1
        assert started.wait(2)
        flight = server._SESSIONS_SINGLEFLIGHT[key]["event"]
    finally:
        release.set()
    assert flight.wait(2)
    assert server._load_sessions_singleflight(key[0], progress=False) == [{"id": "new"}]


def test_snapshot_is_scoped_private_aged_and_read_once(snapshots):
    now = time.time()
    key = ("/tmp/repo-b", False)
    assert session_snapshots.save(key, [{"id": "b"}], now)
    (path,) = session_snapshots.directory().glob("*.json")
    assert path.stat().st_mode & 0o077 == 0
    assert not session_snapshots.save(key, [{"id": "c"}], now + 1)  # throttled
    assert session_snapshots.load_once(key) is None  # this process already has rows

    snapshots()
    assert session_snapshots.load_once((key[0], True)) is None  # other age scope
    assert session_snapshots.load_once(key)["rows"] == [{"id": "b"}]
    assert session_snapshots.load_once(key) is None

    snapshots()
    assert session_snapshots.load_once(key, now=now + session_snapshots.MAX_AGE_S + 1) is None
    snapshots()
    path.write_text("{broken")
    assert session_snapshots.load_once(key) is None


def test_snapshot_files_are_bounded(snapshots, monkeypatch):
    monkeypatch.setattr(session_snapshots, "MAX_FILES", 3)
    for i in range(6):
        assert session_snapshots.save((f"/tmp/r{i}", False), [], time.time())
    assert len(list(session_snapshots.directory().iterdir())) == 3


def test_repo_list_never_waits_for_a_ticket_fetch(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("a waiting caller fetched WatchTower tickets")

    items = [{"ref": "X-1"}]
    monkeypatch.setattr(server, "_WT_DISPLAY_SNAPSHOT_ONLY", False)
    monkeypatch.setattr(server, "_wt_list_items_display_cached", blocked)
    monkeypatch.setattr(server, "_wt_list_items_for_requests", lambda: items)
    monkeypatch.setattr(server, "_wt_read_workers", lambda **k: [])
    assert server._watchtower_worker_display_inputs(wait=False)[3] is items


def test_slow_repo_list_reads_get_stack_samples():
    assert slow_request_stacks.watched("GET", "/api/sessions?repo_path=/x")
    assert not slow_request_stacks.watched("GET", "/api/sessions/census")


def _hermes_db(path):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL, message_count INTEGER);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
            role TEXT, content TEXT, timestamp REAL, active INTEGER);
    """)
    for sid in ("s1", "s2"):
        con.execute("INSERT INTO sessions VALUES (?, 1.0, 1)", (sid,))
        con.execute("INSERT INTO messages (session_id, role, content, timestamp, active)"
                    " VALUES (?, 'user', ?, 1780315200.0, 1)", (sid, f"hello {sid}"))
    con.commit()
    return con


def test_hermes_rescans_only_changed_sessions(tmp_path, monkeypatch):
    db = tmp_path / "state.db"
    con = _hermes_db(db)
    monkeypatch.setattr(server, "HERMES_HOME", tmp_path)
    monkeypatch.setattr(server, "HERMES_STATE_DB", db)
    monkeypatch.setattr(server, "HERMES_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(server, "HERMES_WHATSAPP_BRIDGE_LOG", tmp_path / "bridge.log")
    monkeypatch.setattr(hermes, "_HERMES_SUMMARY_CACHE", {})
    scanned = []
    real = hermes._hermes_message_summary
    monkeypatch.setattr(hermes, "_hermes_message_summary",
                        lambda c, sid: scanned.append(sid) or real(c, sid))

    def prompts():
        scanned.clear()
        rows = server.find_hermes_conversations(repo_only=False)
        return {r["id"]: r["last_prompt"] for r in rows}

    assert prompts() == {"s1": "hello s1", "s2": "hello s2"}
    assert sorted(scanned) == ["s1", "s2"]
    assert prompts() == {"s1": "hello s1", "s2": "hello s2"}
    assert scanned == []

    con.execute("INSERT INTO messages (session_id, role, content, timestamp, active)"
                " VALUES ('s2', 'user', 'again', 1780315300.0, 1)")
    con.commit()
    assert prompts()["s2"] == "again"
    assert scanned == ["s2"]

    # A rewind hides a message without adding one.
    con.execute("UPDATE messages SET active = 0 WHERE content = 'again'")
    con.commit()
    assert prompts()["s2"] == "hello s2"
    assert scanned == ["s2"]

    con.execute("DELETE FROM sessions WHERE id = 's1'")
    con.commit()
    prompts()
    con.close()
    assert {k[1] for k in hermes._HERMES_SUMMARY_CACHE} == {"s2"}


def test_bridge_log_is_read_once_until_it_grows(tmp_path, monkeypatch):
    log = tmp_path / "bridge.log"

    def line(text):
        return json.dumps({"event": "upsert", "chatId": "c1", "body": text,
                           "time": "2026-12-23T00:00:00Z"}) + "\n"

    log.write_text(line("one") + "noise\n" + line("two"), encoding="utf-8")
    monkeypatch.setattr(server, "HERMES_WHATSAPP_BRIDGE_LOG", log)
    monkeypatch.setattr(hermes, "_HERMES_BRIDGE_EVENTS_CACHE", {"key": None, "by_chat": {}})
    reads = []
    real = hermes._hermes_bridge_tail_lines
    monkeypatch.setattr(hermes, "_hermes_bridge_tail_lines",
                        lambda *a: reads.append(1) or real(*a))
    for _ in range(3):
        events = hermes._hermes_bridge_events_by_chat()["c1"]
        assert [(e["line"], e["text"]) for e in events] == [(1, "one"), (3, "two")]
    assert len(reads) == 1
    with log.open("a", encoding="utf-8") as fh:
        fh.write(line("three"))
    assert [e["text"] for e in hermes._hermes_bridge_events_by_chat()["c1"]] == ["one", "two", "three"]
    assert len(reads) == 2
