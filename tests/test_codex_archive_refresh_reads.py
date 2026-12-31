"""CCC-1019: an archive refresh leaves unchanged Codex prompts and other engines' rows on disk."""
import json
import sqlite3
import time

import pytest

import server
from ccc_server import archive_read_ahead, archive_store, codex, codex_accounts

OLD = int(time.time()) - 7200


@pytest.fixture
def index(tmp_path, monkeypatch):
    db = tmp_path / "state_5.sqlite"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, updated_at INTEGER, source TEXT,
            cwd TEXT, title TEXT, archived INTEGER, first_user_message TEXT, model TEXT,
            reasoning_effort TEXT, updated_at_ms INTEGER);
        CREATE INDEX idx_threads_updated_at ON threads(updated_at DESC, id DESC);
        CREATE INDEX idx_threads_source ON threads(source);
        CREATE INDEX idx_threads_archived_cwd_updated_at_ms
            ON threads(archived, cwd, updated_at_ms DESC, id DESC);
    """)
    for n in range(6):
        rollout = tmp_path / f"r{n}.jsonl"
        rollout.write_text("{}\n")
        source = json.dumps({"subagent": {"thread_spawn": {"parent_thread_id": "t0"}}}) if n == 5 else "cli"
        con.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            f"t{n}", str(rollout), OLD + n, source, str(tmp_path), f"ask {n} " + "x" * 9000, n == 4,
            f"ask {n} " + "x" * 9000, "gpt", "high", (OLD + n) * 1000))
    con.commit()
    monkeypatch.setattr(codex_accounts, "homes", lambda: [server._codex_home()])
    monkeypatch.setattr(codex, "_codex_state_db_candidates", lambda *a: [db])
    monkeypatch.setattr(server, "_codex_deleted_thread_ids", lambda: set())
    monkeypatch.setattr(server, "_codex_capture_rows", lambda *a: [])
    monkeypatch.setattr(server, "_codex_spawn_pid_by_thread_id", lambda: {})
    monkeypatch.setattr(server, "_load_session_name_overrides", lambda: {})
    codex._CODEX_THREADS_CACHE.clear()
    yield con
    con.close()
    codex._CODEX_THREADS_CACHE.clear()


def _scan(reuse=None):
    return server.find_codex_conversations(
        repo_only=False, resolve_pr_states=False, resolve_worktree_dirty=False, reuse_rows=reuse)


def _spy_fetches(monkeypatch):
    fetches, real = [], codex._codex_fetch_threads
    monkeypatch.setattr(server, "_codex_fetch_threads",
                        lambda *a, **k: fetches.append(k.get("exact_ids")) or real(*a, **k))
    return fetches


def test_unchanged_threads_are_reused_without_reading_their_prompts(index, monkeypatch):
    before = _scan()
    assert len(before) == 6 and before[0]["reasoning_effort"] == "high"
    fetches = _spy_fetches(monkeypatch)
    again = _scan({row["id"]: row for row in before})
    assert fetches == []
    assert again == before
    assert {r["id"]: r["archived"] for r in again}["t4"] is True
    assert {r["id"]: r["parent_session_id"] for r in again}["t5"] == "t0"


def test_only_new_changed_and_renamed_threads_are_read_in_full(index, monkeypatch):
    reuse = {row["id"]: row for row in _scan()}
    del reuse["t0"]
    index.execute("UPDATE threads SET updated_at=updated_at+60, updated_at_ms=updated_at_ms+60000 WHERE id='t1'")
    index.execute("UPDATE threads SET archived=1 WHERE id='t2'")
    index.commit()
    monkeypatch.setattr(server, "_load_session_name_overrides", lambda: {"t3": "My name"})
    fetches = _spy_fetches(monkeypatch)
    rows = _scan(reuse)
    assert fetches == [("t0", "t1", "t3")]
    by_id = {row["id"]: row for row in rows}
    assert by_id["t2"]["archived"] is True and by_id["t3"]["display_name"] == "My name"
    monkeypatch.setattr(server, "_codex_threads_for_reuse", lambda settled: None)
    assert _scan(reuse) == rows


def test_a_store_without_the_indexes_is_read_in_full(index, monkeypatch):
    before = _scan()
    index.execute("DROP INDEX idx_threads_source")
    index.commit()
    fetches = _spy_fetches(monkeypatch)
    assert _scan({row["id"]: row for row in before}) == before
    assert fetches == [None]


@pytest.mark.parametrize("cold", [False, True])
def test_engine_bodies_come_in_archive_order_without_other_engines(monkeypatch, cold):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE rows (variant TEXT, identity TEXT, position INTEGER, body TEXT, "
                "PRIMARY KEY (variant, identity))")
    con.execute("CREATE INDEX rows_position ON rows(variant, position)")
    names = ["codex", "codex-cloud", "claude", "hermes"]
    for n in range(1000):
        engine = names[n % 4]
        con.execute("INSERT INTO rows VALUES ('v',?,?,?)", (
            json.dumps([engine, engine, f"s{n}", None], separators=(",", ":")), 5000 - n,
            json.dumps({"engine": engine, "n": n})))
    ahead = []
    monkeypatch.setattr(archive_read_ahead, "ColdReads", lambda: cold)
    monkeypatch.setattr(archive_read_ahead, "read_ahead", lambda c, q, ids, *a: ahead.extend(ids))
    rows = archive_store._load_engine_bodies(con, "v", {"codex", "hermes"})
    assert [row["n"] for row in rows] == [n for n in range(999, -1, -1) if n % 4 in (0, 3)]
    assert len(ahead) == (500 if cold else 0)
    plan = con.execute("EXPLAIN QUERY PLAN SELECT rowid FROM rows WHERE variant=? AND identity>=? AND identity<?",
                       ("v", "a", "b")).fetchall()
    assert "COVERING INDEX sqlite_autoindex_rows_1" in plan[0][3]


def test_compact_refresh_validates_digests_and_preserves_mixed_order(tmp_path, monkeypatch):
    target = tmp_path / "cache.json"
    rows = [{"engine": engine, "id": str(i), "title": "sample"}
            for i, engine in enumerate(["codex", "eve", "codex", "claude"])]

    def save(stamp, base=None):
        data = {"entries": {"v": {"cached_at": stamp, "conversations": rows}}}
        assert archive_store.save(target, data, complete=True, base_entry=base)

    def read(**options):
        return archive_store.load(target, key="v", **options)["entries"]["v"]

    save(1)
    index = read(row_index=True)
    original = archive_store._load_engine_bodies
    queried = []

    def trace(con, key, engines, **kwargs):
        queried.append(set(engines))
        return original(con, key, engines, **kwargs)

    monkeypatch.setattr(archive_store, "_load_engine_bodies", trace)
    mixed = read(reuse_engines={"eve", "codex"}, reuse_index=index)
    assert mixed["conversations"] == rows[:3]
    assert queried == [{"eve"}]

    with sqlite3.connect(archive_store.database_path(target)) as con:
        con.execute("UPDATE codex_refresh SET compressed=(SELECT compressed FROM codex_refresh LIMIT 1)")
    fallback = read(reuse_engines={"codex"}, reuse_index=index)
    assert fallback["conversations"] == [rows[0], rows[2]]
    assert fallback["_rebuild_codex"] and queried[-1] == {"codex"}
    index.update(_rebuild_codex=True, conversations=rows.copy())
    save(2, index)
    rows.pop(0)
    rows[1] = dict(rows[1], title="changed")
    save(3)
    assert read(reuse_engines={"codex"}, reuse_index=index)["conversations"] == [rows[1]]
    assert queried[-1] == {"codex"}  # stale generation
    assert read(reuse_engines={"codex"}, reuse_index=read(row_index=True))["conversations"] == [rows[1]]
    assert queried[-1] == set()
