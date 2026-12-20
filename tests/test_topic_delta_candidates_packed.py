"""CCC-964: topic delta candidates are read as one packed SQLite row."""

import sqlite3

import pytest

import server  # noqa: F401  (ccc_server modules need the core loaded)
from ccc_server import continuation_topics as ct


def _db(edges, meta):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE continuation_topics (sid, origin NOT NULL DEFAULT '')")
    conn.execute("CREATE TABLE session_meta (sid, continuation_origin)")
    conn.execute("CREATE TABLE continuation_topic_meta (id INTEGER PRIMARY KEY, revision INTEGER)")
    conn.execute("INSERT INTO continuation_topic_meta VALUES (1, 7)")
    conn.executemany("INSERT INTO continuation_topics VALUES (?, ?)", edges)
    conn.executemany("INSERT INTO session_meta VALUES (?, ?)", meta)
    return conn


def _row_by_row(conn):
    return sorted((tuple(r) for r in conn.execute(
        ct._DELTA_CANDIDATE_EDGES, (ct._DELTA_CANDIDATE_LIMIT + 1,)).fetchall()), key=repr)


@pytest.mark.parametrize("edges,meta", [
    ([("a", "root"), ("b", ""), ("c", "a")], [("d", "c"), ("e", ""), ("f", None)]),
    ([], []),
    # Separators and non-text values cannot be packed; the row read keeps them.
    ([("a\x1eb", "root"), ("c", "x\x1fy")], [("d", "c")]),
    ([(5, "root")], [("d", 9)]),
])
def test_packed_cut_matches_row_by_row_read(edges, meta):
    conn = _db(edges, meta)
    revision, got = ct._delta_candidate_cut(conn)
    assert revision == 7
    assert sorted(got, key=repr) == _row_by_row(conn)


def test_packed_cut_is_one_fetched_row(monkeypatch):
    conn = _db([(f"s{n}", "root") for n in range(300)], [("m", "s1")])
    traced = []
    conn.set_trace_callback(traced.append)
    revision, edges = ct._delta_candidate_cut(conn)
    assert len(edges) == 301 and revision == 7
    assert len(traced) == 1  # no row-by-row fallback query


def test_packed_cut_over_limit_returns_none(monkeypatch):
    monkeypatch.setattr(ct, "_DELTA_CANDIDATE_LIMIT", 3)
    conn = _db([(f"s{n}", "root") for n in range(5)], [])
    assert ct._delta_candidate_cut(conn) == (7, None)
    monkeypatch.setattr(ct, "_DELTA_CANDIDATE_LIMIT", 5)
    assert len(ct._delta_candidate_cut(conn)[1]) == 5
