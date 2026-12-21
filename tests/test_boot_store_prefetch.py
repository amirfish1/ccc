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
    assert result["cold_share"] >= boot_prefetch.COLD_SHARE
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


def test_next_stores_jump_ahead_of_the_rest_of_a_long_read(monkeypatch, tmp_path):
    """CCC-981: boot waited on cold metadata while the prefetch finished the archive."""
    archive, meta = tmp_path / "archive", tmp_path / "meta"
    archive.write_bytes(os.urandom(4 * boot_prefetch.CHUNK))
    meta.write_bytes(os.urandom(boot_prefetch.CHUNK))
    ready = threading.Event()
    reads = []
    real_preadv = os.preadv

    def preadv(fd, bufs, offset):
        n = real_preadv(fd, bufs, offset)
        if n:
            reads.append((os.readlink(f"/proc/self/fd/{fd}").rsplit("/", 1)[1], offset // boot_prefetch.CHUNK))
        if len(reads) == 2:
            ready.set()
        return n

    monkeypatch.setattr(boot_prefetch, "cold_share", lambda _p: 1.0)
    monkeypatch.setattr(boot_prefetch, "nowait_read", lambda *_a: None)
    monkeypatch.setattr(os, "preadv", preadv)
    results = boot_prefetch.prefetch([archive], log=lambda _m: None, then=[meta], then_ready=ready)
    assert reads == [("archive", 0), ("archive", 1), ("meta", 0), ("archive", 2), ("archive", 3)]
    assert [r["bytes"] for r in results] == [4 * boot_prefetch.CHUNK, boot_prefetch.CHUNK]


def test_next_stores_are_read_last_when_never_signalled(monkeypatch, tmp_path):
    monkeypatch.setattr(boot_prefetch, "cold_share", lambda _p: 0.0)
    results = boot_prefetch.prefetch(["a", "b"], log=lambda _m: None, then=["c"], then_ready=threading.Event())
    assert [r["path"] for r in results] == ["a", "b", "c"]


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
