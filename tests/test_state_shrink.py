"""CCC-1005: CCC's own state files shrink while they are in use."""
import json
import multiprocessing
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

from ccc_server import ship_graph, state_shrink as ss

DAY = 86400


def _row(ts, n, pad=200):
    stamp = datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")
    return json.dumps({"ts": stamp, "kind": "list_server", "n": n, "pad": "x" * pad})


def _fill(path, now, days=20, per_day=500):
    rows = [_row(now - days * DAY + i * DAY / per_day, i) for i in range(days * per_day)]
    path.write_text("\n".join(rows) + "\n")
    return rows


def test_trim_drops_only_old_rows_and_leaves_the_rest_byte_identical(tmp_path):
    now = time.time()
    path = tmp_path / "log.jsonl"
    rows = _fill(path, now)
    os.chmod(path, 0o640)
    before = path.read_bytes()
    dropped = ss.trim_jsonl(path, 10 * DAY, 1 << 40, min_drop=1024, now=now)
    after = path.read_bytes()
    assert dropped and before[dropped:] == after
    kept = [json.loads(x)["n"] for x in after.splitlines()]
    want = [json.loads(r)["n"] for r in rows if json.loads(r)["n"] >= 10 * 500]
    assert set(want) <= set(kept)  # nothing inside the window is lost
    assert len(kept) < len(want) + 1000  # and little outside it survives
    assert path.stat().st_mode & 0o777 == 0o640
    assert not (tmp_path / "log.jsonl.trim.tmp").exists()
    # Little left to gain: no second rewrite.
    inode = path.stat().st_ino
    assert ss.trim_jsonl(path, 10 * DAY, 1 << 40, min_drop=1024, now=now) == 0
    assert path.stat().st_ino == inode


def test_size_cap_applies_when_every_row_is_recent(tmp_path):
    now = time.time()
    path = tmp_path / "log.jsonl"
    _fill(path, now, days=2, per_day=3000)
    ss.trim_jsonl(path, 10 * DAY, 300_000, min_drop=1024, now=now)
    lines = path.read_text().splitlines()
    assert path.stat().st_size <= 300_000
    assert json.loads(lines[0]) and json.loads(lines[-1])["n"] == 5999


def test_unreadable_rows_and_missing_files_are_left_alone(tmp_path):
    path = tmp_path / "log.jsonl"
    path.write_text("not json\n" * 50_000)
    assert ss.trim_jsonl(path, DAY, 1 << 40, min_drop=1024) == 0
    assert ss.trim_jsonl(tmp_path / "missing.jsonl", DAY, 1, min_drop=1) == 0


# A trim is skipped unless a quarter of the file would go, so unbounded writers
# on a slow disk outgrow the old rows and the later trims rightly do nothing.
# Short rows and this cap keep three writers below 7 days' worth of old rows,
# the most at which the 10, 5 and 2 day trims all still qualify.
_WRITER_ROWS = 12_000


def _writer(path, who, go, stop):
    go.wait()
    n = 0
    while not stop.is_set():
        if n == _WRITER_ROWS:
            stop.wait()
            break
        ss.append_line(path, _row(time.time(), f"{who}:{n}", pad=0))
        n += 1
    ss.append_line(path, _row(time.time(), f"{who}:end:{n}"))


@pytest.mark.skipif(ss.fcntl is None, reason="needs flock")
def test_no_row_is_lost_while_processes_append_during_trims(tmp_path):
    path = tmp_path / "log.jsonl"
    _fill(path, time.time(), days=20, per_day=2000)
    ctx = multiprocessing.get_context("fork")
    go, stop = ctx.Event(), ctx.Event()
    procs = [ctx.Process(target=_writer, args=(path, w, go, stop)) for w in range(3)]
    for p in procs:
        p.start()
    go.set()
    trims = 0
    for keep in (15, 10, 5, 2, 1):
        time.sleep(0.05)
        trims += bool(ss.trim_jsonl(path, keep * DAY, 1 << 40, min_drop=1024))
    stop.set()
    for p in procs:
        p.join(20)
        assert p.exitcode == 0
    assert trims >= 3
    seen = [json.loads(x)["n"] for x in path.read_text().splitlines()]
    seen = [n for n in seen if isinstance(n, str)]
    for who in range(3):
        end = next(n for n in seen if n.startswith(f"{who}:end:"))
        total = int(end.rsplit(":", 1)[1])
        assert total and [n for n in seen if n.startswith(f"{who}:")][:-1] == [
            f"{who}:{i}" for i in range(total)]


# --- SQLite ---------------------------------------------------------------

def _db(tmp_path, incremental):
    path = tmp_path / "g.sqlite"
    if incremental:
        conn = ship_graph._connect(path)
    else:
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, val TEXT)")
    conn.execute("CREATE TABLE t (repo TEXT, body TEXT)")
    conn.execute("CREATE VIRTUAL TABLE f USING fts5(repo, body)")
    for repo in ("gone", "gone2", "kept"):
        rows = [(repo, f"word{i} " + os.urandom(300).hex()) for i in range(3000)]
        with conn:
            conn.executemany("INSERT INTO t VALUES (?,?)", rows)
            conn.executemany("INSERT INTO f VALUES (?,?)", rows)
    with conn:
        for table in ("t", "f"):
            conn.execute(f"DELETE FROM {table} WHERE repo LIKE 'gone%'")
    return path, conn


def _compact(conn, path, **kw):
    kw = {"min_free": 1 << 20, "keep_free": 1 << 18, "fts_tables": ("f",), **kw}
    return ss.compact_sqlite(conn, path, **kw)


def _check(conn):
    assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
    assert conn.execute("SELECT count(*) FROM t").fetchone() == (3000,)
    assert conn.execute("SELECT repo FROM f WHERE f MATCH 'word7'").fetchall() == [("kept",)]


@pytest.mark.parametrize("incremental", [True, False])
def test_free_space_goes_back_to_the_disk(tmp_path, incremental):
    path, conn = _db(tmp_path, incremental)
    assert ss._pragma(conn, "auto_vacuum") == (2 if incremental else 0)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    size = path.stat().st_size
    # A second connection reads throughout, as the dashboard does.
    reader = sqlite3.connect(path)
    reader.execute("SELECT count(*) FROM t").fetchall()
    assert _compact(conn, path) > 0
    assert path.stat().st_size < size * 0.6
    assert ss._pragma(conn, "auto_vacuum") == 2  # a legacy file is converted
    assert ss._pragma(conn, "busy_timeout") == (30000 if incremental else 5000)
    _check(conn)
    _check(reader)
    assert _compact(conn, path) == 0


def test_aborted_rebuild_changes_nothing_and_waits_a_day(tmp_path, monkeypatch):
    path, conn = _db(tmp_path, incremental=False)
    pages = ss._pragma(conn, "page_count")
    assert _compact(conn, path, vacuum_limit_s=-1) == 0
    assert ss._pragma(conn, "page_count") >= pages
    _check(conn)
    calls = []
    monkeypatch.setattr(ss, "_vacuum_once", lambda *a: calls.append(a))
    _compact(conn, path)
    assert not calls
    ss._meta_set(conn, "vacuum_tried_at", time.time() - 2 * DAY)
    _compact(conn, path)
    assert calls


def test_rebuild_is_skipped_without_disk_room(tmp_path, monkeypatch):
    path, conn = _db(tmp_path, incremental=False)
    usage = type("U", (), {"free": 1 << 20})
    monkeypatch.setattr(ss.shutil, "disk_usage", lambda _p: usage)
    assert _compact(conn, path) == 0
    assert ss._pragma(conn, "auto_vacuum") == 0


def test_unfinished_merge_resumes_next_time(tmp_path):
    path, conn = _db(tmp_path, incremental=True)
    assert _compact(conn, path, budget_s=0) == 0
    assert ss._meta_get(conn, "fts_merge:f") == "running"
    assert _compact(conn, path) > 0
    assert float(ss._meta_get(conn, "fts_merge:f")) > time.time() - 60
    _check(conn)


def test_small_database_is_left_alone(tmp_path):
    path, conn = _db(tmp_path, incremental=True)
    assert ss.compact_sqlite(conn, path, fts_tables=("f",)) == 0
    assert ss._meta_get(conn, "fts_merge:f") == ""


def test_perf_log_keeps_the_longest_window_its_readers_use(tmp_path, monkeypatch):
    from ccc_server import perf_events as pe
    monkeypatch.setattr(pe, "_STATE_DIR_OVERRIDE", tmp_path)
    monkeypatch.setenv("CCC_PERF_EVENTS_KEEP_DAYS", "1")  # below the floor
    real = ss.trim_jsonl
    monkeypatch.setattr(ss, "trim_jsonl", lambda *a, **k: real(*a, **{**k, "min_drop": 1024}))
    _fill(pe._events_path(), time.time())
    assert pe.trim_perf_events() > 0
    first = json.loads(pe._events_path().read_text().splitlines()[0])["ts"]
    age = datetime.now(timezone.utc) - datetime.fromisoformat(first.replace("Z", "+00:00"))
    assert timedelta(days=7, hours=1) < age < timedelta(days=9)
