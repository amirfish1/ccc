"""CCC-965: cold boot stores are read sequentially and the sparse conv-meta store is vacuumed."""
import os
import shutil
import sqlite3
import tempfile
import threading
from pathlib import Path

import pytest

from ccc_server import boot_prefetch
from ccc_server import conv_meta_store as store


def _evict(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def _disk_file(tmp_path, size):
    """A file on a filesystem with non-blocking reads (tmpfs has none), or None."""
    for base in (tmp_path, Path("/var/tmp")):
        try:
            folder = Path(tempfile.mkdtemp(dir=base))
        except OSError:
            continue
        path = folder / "store.sqlite3"
        path.write_bytes(os.urandom(size))
        if boot_prefetch.cold_share(path) is not None:
            return path
        shutil.rmtree(folder, ignore_errors=True)
    return None


def test_probe_sees_cold_then_warm_file(tmp_path):
    path = _disk_file(tmp_path, 16 << 20)
    if path is None:
        pytest.skip("no filesystem with non-blocking reads")
    try:
        _check_cold_then_warm(path)
    finally:
        shutil.rmtree(path.parent, ignore_errors=True)


def _check_cold_then_warm(path):
    _evict(path)
    # Probe once only: a miss starts kernel readahead, so a second probe reads warmer.
    result = boot_prefetch.prefetch([path], log=lambda _m: None)[0]
    assert result["cold_share"] > 0
    assert result["bytes"] > 0 and not result.get("skipped")
    assert boot_prefetch.cold_share(path) == 0.0
    again = boot_prefetch.prefetch([path], log=lambda _m: None)[0]
    assert again.get("skipped") and again["bytes"] == 0


def test_missing_and_empty_files_are_skipped(tmp_path):
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    results = boot_prefetch.prefetch([tmp_path / "missing", empty], log=lambda _m: None)
    assert all(r.get("skipped") for r in results)


def test_start_honours_off_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("CCC_BOOT_PREFETCH", "0")
    assert boot_prefetch.start([tmp_path / "x"]) is None


def test_restart_warm_caches_stores_without_a_threshold(tmp_path, monkeypatch):
    monkeypatch.delenv("CCC_BOOT_PREFETCH", raising=False)
    path = _disk_file(tmp_path, 16 << 20)
    if path is None:
        pytest.skip("no filesystem with non-blocking reads")
    try:
        _evict(path)
        logs = []
        assert boot_prefetch.warm([path.parent / "missing-wal", path], timeout=30, log=logs.append)
        assert boot_prefetch.cold_share(path) == 0.0
        # The watch attributes "[boot-prefetch]" lines to the boot above them.
        assert len(logs) == 1 and "[restart-warm]" in logs[0] and "[boot-prefetch]" not in logs[0]
    finally:
        shutil.rmtree(path.parent, ignore_errors=True)


def test_one_missing_page_is_enough_to_read_a_store(monkeypatch):
    # CCC-1024: 6 of 64 pages missing was skipped as cached; the load took 5 s.
    shares = {"meta": 1 / 64, "archive": 0.0, "wal": None}
    monkeypatch.setattr(boot_prefetch, "cold_share", shares.get)
    reads = []
    monkeypatch.setattr(boot_prefetch, "read_sequential", lambda p: reads.append(p) or 1)
    results = boot_prefetch.prefetch(["meta", "archive", "wal"], log=lambda _m: None)
    assert reads == ["meta"]
    assert [bool(r.get("skipped")) for r in results] == [False, True, True]


def test_cached_file_reads_nothing_from_disk(tmp_path):
    # Not a whole number of chunks: the short tail counted as a disk read.
    path = _disk_file(tmp_path, (2 << 20) + 5000)
    if path is None:
        pytest.skip("no filesystem with non-blocking reads")
    try:
        _evict(path)
        assert boot_prefetch.read_sequential(path) > 0
        assert boot_prefetch.read_sequential(path) == 0
    finally:
        shutil.rmtree(path.parent, ignore_errors=True)


def test_restart_warm_reads_back_what_was_dropped_meanwhile(monkeypatch):
    monkeypatch.delenv("CCC_BOOT_PREFETCH", raising=False)
    cold = {"meta": [8_000_000, 3_000_000], "archive": [9_000_000]}
    reads = []

    def read(path):
        reads.append(path)
        return cold[path].pop(0) if cold[path] else 0

    monkeypatch.setattr(boot_prefetch, "read_sequential", read)
    logs = []
    assert boot_prefetch.warm(iter(["meta", "archive"]), timeout=30, log=logs.append)
    assert reads == ["meta", "archive"] * 3  # The last pass finds nothing missing.
    assert "17 MB from disk" in logs[0] and "3 MB read again" in logs[0]


def test_restart_warm_stops_when_pages_keep_disappearing(monkeypatch):
    monkeypatch.delenv("CCC_BOOT_PREFETCH", raising=False)
    reads = []
    monkeypatch.setattr(boot_prefetch, "read_sequential", lambda p: reads.append(p) or 1)
    assert boot_prefetch.warm(["a"], timeout=30, log=lambda _m: None)
    assert len(reads) == boot_prefetch.WARM_PASSES


def test_restart_warm_gives_up_on_a_stalled_disk(monkeypatch):
    monkeypatch.delenv("CCC_BOOT_PREFETCH", raising=False)
    release = threading.Event()
    monkeypatch.setattr(boot_prefetch, "read_sequential", lambda _p: release.wait(30) and 0)
    try:
        assert boot_prefetch.warm(["a"], timeout=0.05, log=lambda _m: None) is False
    finally:
        release.set()


def test_restart_warms_stores_before_it_stops_accepting(monkeypatch):
    import server
    order = []
    monkeypatch.setattr(server, "_warm_boot_stores_for_restart", lambda force: order.append("warm"))
    # False cancels the restart, so nothing is exec'd.
    monkeypatch.setattr(server, "_quiesce_http_for_restart", lambda **_k: order.append("quiesce"))

    class Now:
        def __init__(self, _delay, fn):
            self.start = fn

    monkeypatch.setattr(server.threading, "Timer", Now)
    server._schedule_restart()
    assert order == ["warm", "quiesce"]


def test_only_a_routine_restart_waits_out_a_slow_disk(monkeypatch):
    import server
    waits = []
    monkeypatch.setattr(server, "_boot_store_paths", lambda: ([], []))
    monkeypatch.setattr(boot_prefetch, "warm", lambda _paths, timeout: waits.append(timeout))
    monkeypatch.setattr(server, "_quiesce_http_for_restart", lambda **_k: False)

    class Now:
        def __init__(self, _delay, fn):
            self.start = fn

    monkeypatch.setattr(server.threading, "Timer", Now)
    server._schedule_restart()
    server._schedule_restart(force=True)
    routine, forced = waits
    assert forced <= 15
    # 162 MB in 15 s was the overloaded disk; about 1 GB has to fit, and the
    # drain and boot still have to fit in the clients' 120 s.
    assert 45 <= routine <= 75


def test_restart_warm_covers_small_boot_files(monkeypatch, tmp_path):
    import server
    state = tmp_path / "live-state"
    state.mkdir()
    for name in ("a_autotitled", "b_autotitled", "c_needs_approval.json"):
        (state / name).write_text("{}")
    monkeypatch.delenv("CCC_BOOT_PREFETCH", raising=False)
    monkeypatch.setattr(server, "SIDECAR_STATE_DIR", state)
    monkeypatch.setattr(server, "_boot_store_paths", lambda: (["meta"], ["archive"]))
    read = []
    monkeypatch.setattr(boot_prefetch, "read_sequential", lambda p: read.append(str(p)) or 0)
    server._warm_boot_stores_for_restart()
    assert read[:2] == ["meta", "archive"]  # The big stores still come first.
    assert str(server.SESSION_GRAPH_FILE) in read
    assert sorted(p for p in read if p.startswith(str(state))) == [
        str(state / "a_autotitled"), str(state / "b_autotitled")]


def _fill(legacy, rows, size):
    store.save(legacy, 1, {f"/p/{i}.jsonl": {"last_prompt": "x" * size, "i": i} for i in range(rows)})


def test_vacuum_shrinks_sparse_store_and_keeps_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "VACUUM_MIN_FREE_BYTES", 1 << 20)
    legacy = tmp_path / "meta.json"
    _fill(legacy, 400, 20000)
    keep = {f"/p/{i}.jsonl": {"last_prompt": "y", "i": i} for i in range(400)}
    store.save(legacy, 1, keep)  # Rows shrink: most pages go to the freelist.
    warmed = []
    before, after = store.vacuum_if_sparse(legacy, warm=warmed.append)
    assert warmed == [store.database_path(legacy)]
    assert after < before / 2
    with sqlite3.connect(store.database_path(legacy)) as conn:
        assert store.load(conn, 1) == keep
    assert store.vacuum_if_sparse(legacy) is None  # Dense now: no second run.


def test_dense_store_is_left_alone(tmp_path):
    legacy = tmp_path / "meta.json"
    _fill(legacy, 50, 2000)
    assert store.vacuum_if_sparse(legacy) is None
    assert store.vacuum_if_sparse(tmp_path / "absent.json") is None


def test_stores_are_read_in_the_order_given(monkeypatch):
    monkeypatch.setattr(boot_prefetch, "cold_share", lambda _p: 1.0)
    reads = []
    monkeypatch.setattr(boot_prefetch, "read_sequential", lambda p: reads.append(p) or 1)
    results = boot_prefetch.prefetch(["meta", "archive"], log=lambda _m: None)
    assert reads == ["meta", "archive"]
    assert [r["path"] for r in results] == reads


def test_batched_load_matches_row_by_row_decode(tmp_path):
    legacy = tmp_path / "meta.json"
    rows = store.LOAD_BATCH * 2 + 7
    store.save(legacy, 1, {f"/p/{i}.jsonl": {"cache_key": (i, 2), "ai_title": 'q"\u00e9\n', "i": i} for i in range(rows)})
    with sqlite3.connect(store.database_path(legacy)) as conn:
        loaded = store.load(conn, 1)
        assert loaded == dict(store.entries(conn, 1))
        assert len(loaded) == rows and loaded["/p/3.jsonl"]["cache_key"] == (3, 2)
        conn.execute("UPDATE metadata SET body='{' WHERE path='/p/3.jsonl'")
        with pytest.raises(ValueError):
            store.load(conn, 1)
