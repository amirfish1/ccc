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

    def spy(con, query, items, params=(), **options):
        items = list(items)
        calls.append((query, len(items)))
        return real(con, query, items, params, **options)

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
    assert (archive_read_ahead.ROW_POSITIONS in queries) == (len(changed) <= 8)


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


def test_rows_that_cooled_together_are_folded_a_few_pages_at_a_time(tmp_path, monkeypatch):
    """CCC-1011: one row over the limit repacked most of the archive at once."""
    target = tmp_path / "archive.json"
    week = archive_store.HOT_SECONDS
    rows = [_row(i, NOW - week + 50 if i < 300 else NOW if i < 320 else OLD) for i in range(1500)]
    for row in rows:
        row["text"] = "x" * 100
    _publish(target, rows, NOW)
    built = []
    real = archive_sidebar_pages._build_bucket
    monkeypatch.setattr(archive_sidebar_pages, "_build_bucket",
                        lambda con, group, project: built.append(len(group)) or real(con, group, project))
    waiting = []
    for step in range(1, 41):
        stamp = NOW + 100 + step
        built.clear()
        fresh = [_row(310, stamp, title=f"step {step}")]
        assert _publish(target, fresh, stamp, base_entry={
            "cached_at": NOW if step == 1 else stamp - 1}, point_update=True)
        # The folded buckets and the small pages still waiting.
        assert len(built) <= (archive_sidebar_pages._MAX_FOLDED_BUCKETS
                              + archive_sidebar_pages._MAX_DEFERRED_OVERFLOW)
        con = archive_store._connect(target)
        try:
            pages = dict(con.execute("SELECT bucket,payload FROM sidebar_pages"))
            hot = {f"row-{i}" for i in range(300, 320)}
            stored = [row["session_id"] for payload in pages.values()
                      for row in archive_sidebar_pages._decode_page(payload)[1].values()]
        finally:
            con.close()
        # Every cold row is on exactly one page after each step.
        assert sorted(stored) == sorted({row["session_id"] for row in rows} - hot)
        small = [len(archive_sidebar_pages._decode_page(payload)[1])
                 for bucket, payload in pages.items() if bucket < 0]
        assert max(small) <= archive_sidebar_pages._MAX_DEFERRED_COLD_ROWS
        waiting.append(sum(small))
    assert waiting[0] > archive_sidebar_pages._MAX_DEFERRED_COLD_ROWS
    assert waiting[-1] <= archive_sidebar_pages._MAX_DEFERRED_COLD_ROWS
    assert waiting == sorted(waiting, reverse=True)


def test_cold_page_queries_use_their_narrow_indexes(tmp_path):
    """Without a named index SQLite walked every preview row and page body."""
    from ccc_server import archive_preview
    target = tmp_path / "archive.json"
    _publish(target, [_row(i, NOW) for i in range(200)], NOW)
    con = archive_store._connect(target)
    try:
        plan = " ".join(row[3] for row in con.execute(
            "EXPLAIN QUERY PLAN " + archive_preview._PAGE_ROWS.format(marks="?,?"), (KEY, 1, 2)))
        stale = " ".join(row[3] for row in con.execute(
            "EXPLAIN QUERY PLAN " + archive_preview._STALE_PAGES, (KEY,)))
    finally:
        con.close()
    assert "sidebar_preview_order (variant=? AND position=?)" in plan
    assert "sidebar_preview_pack_stale" in stale


def test_changed_session_is_found_without_walking_the_archive(tmp_path):
    """CCC-1011: SQLite walked the position index until it met the session."""
    target = tmp_path / "archive.json"
    rows = [_row(i, OLD) for i in range(3000)]
    _publish(target, rows, NOW)
    con = archive_store._connect(target)
    try:
        steps = [0]
        con.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1), 100)
        existing, _ = archive_store._point_update_positions(con, KEY, [rows[2990]])
        assert [position for _, position in existing.values()] == [2990]
        existing, position = archive_store._point_update_positions(con, KEY, [_row(9999, NOW)])
    finally:
        con.close()
    assert (existing, position) == ({}, 3000)
    assert steps[0] < 5  # walking 2,990 index entries takes over 100
