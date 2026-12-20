"""CCC-965: cold boot stores are read sequentially and the sparse conv-meta store is vacuumed."""
import os
import sqlite3

from ccc_server import boot_prefetch
from ccc_server import conv_meta_store as store


def _evict(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def test_probe_sees_cold_then_warm_file(tmp_path):
    path = tmp_path / "store.sqlite3"
    path.write_bytes(os.urandom(4 << 20))
    _evict(path)
    cold = boot_prefetch.cold_share(path)
    if cold is None:  # Filesystem without NOWAIT reads: prefetch never runs.
        return
    result = boot_prefetch.prefetch([path], log=lambda _m: None)[0]
    if cold >= boot_prefetch.COLD_SHARE:
        assert result["bytes"] == 4 << 20 and not result.get("skipped")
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
