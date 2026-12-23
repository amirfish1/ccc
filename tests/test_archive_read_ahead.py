"""Cold archive refreshes read ahead in parallel and publish the same rows."""

import json

import pytest

from ccc_server import archive_read_ahead, archive_sidebar_pages, archive_store

KEY = "base"
VERSION = "test"
NOW = 2_000_000_000
OLD = NOW - 30 * 86400


def _project(row, _fields):
    return {"session_id": row["session_id"], "title": row.get("title")}


def _row(index, mtime, title="first"):
    return {"session_id": f"row-{index}", "mtime": mtime, "title": title, "text": "x" * 6000}


def _publish(target, rows, stamp, **options):
    return archive_store.save(
        target, {"entries": {KEY: {"cached_at": stamp, "conversations": rows}}},
        complete=True, sidebar_key=KEY, sidebar_pages=(VERSION, _project), **options)


def _dump(target):
    con = archive_store._connect(target)
    try:
        return {table: con.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall() for table in (
            "rows", "sidebar_pages", "sidebar_page_hot_basis", "sidebar_page_generation",
            "sidebar_preview_rows", "sidebar_preview_pack_pages", "sidebar_preview_generation")}
    finally:
        con.close()


def _refresh(tmp_path, monkeypatch, name, cold, changed):
    """Publish an archive, update some cold rows, then load the hot rows."""
    target = tmp_path / f"{name}.json"
    rows = [_row(i, NOW if i < 500 else OLD) for i in range(1500)]
    _publish(target, rows, NOW)
    calls = []
    real = archive_read_ahead.read_ahead

    def spy(con, query, items, params=()):
        items = list(items)
        calls.append((query, len(items)))
        return real(con, query, items, params)

    with monkeypatch.context() as patch:
        patch.setattr(archive_read_ahead, "disk_read_bytes",
                      iter(range(0, 1 << 40, 1 << 20)).__next__ if cold else lambda: 0)
        for module in (archive_read_ahead, archive_sidebar_pages, archive_store.archive_read_ahead):
            patch.setattr(module, "read_ahead", spy)
        from ccc_server import archive_preview
        patch.setattr(archive_preview, "read_ahead", spy)
        fresh = [_row(i, OLD, title="second") for i in changed]
        assert _publish(target, fresh, NOW + 1, base_entry={"cached_at": NOW}, point_update=True)
        hot = archive_store.load(target, hot=True, key=KEY, now=NOW)
    return _dump(target), hot["entries"][KEY]["conversations"], calls


@pytest.mark.parametrize("changed", [[700], range(700, 760)])
def test_cold_refresh_reads_ahead_without_changing_the_result(tmp_path, monkeypatch, changed):
    warm = _refresh(tmp_path, monkeypatch, "warm", False, changed)
    cold = _refresh(tmp_path, monkeypatch, "cold", True, changed)
    assert cold[:2] == warm[:2]
    assert len(warm[1]) == 500
    assert warm[2] == []  # a cached archive must not pay for a second read
    queries = {query for query, _ in cold[2]}
    assert archive_read_ahead.ROW_BODIES in queries
    # Many dirty pages take the pass over the wide index instead.
    assert (archive_read_ahead.ROW_ORDER in queries) == (len(changed) > 8)


def test_read_ahead_failure_leaves_the_refresh_working(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_read_ahead, "ROW_BODIES", "SELECT missing FROM nowhere WHERE 1 IN ({marks})")
    _, hot, calls = _refresh(tmp_path, monkeypatch, "failing", True, [700])
    assert calls and len(hot) == 500


def test_hot_selection_reads_only_recent_and_sticky_index_entries(tmp_path):
    """CCC-1011: one OR read the index entry of every archived row."""
    target = tmp_path / "archive.json"
    rows = [_row(i, NOW if i < 5 else OLD) for i in range(3000)]
    rows[2000]["parent_session_id"] = "row-2500"
    rows[2000]["pinned"] = True
    _publish(target, rows, NOW)
    con = archive_store._connect(target)
    try:
        query = archive_store._HOT_ROWS_CTE + "SELECT sid FROM selected"
        params = archive_store._hot_params(KEY, NOW)
        steps = [0]
        con.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1), 100)
        found = {sid for sid, in con.execute(query, params)}
        plan = " ".join(row[3] for row in con.execute("EXPLAIN QUERY PLAN " + query, params))
    finally:
        con.close()
    assert {f"row-{i}" for i in range(5)} <= found
    assert len(found) < 20
    assert steps[0] < 30  # 3,000 index entries would take hundreds
    assert "rows_hot_roots (variant=? AND activity>?)" in plan
    assert "rows_sticky (variant=?)" in plan
