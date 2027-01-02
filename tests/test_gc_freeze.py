"""Keep long-lived dashboard heaps out of request-blocking GC passes."""

import gc
import weakref

import pytest

import server


class Node:
    pass


@pytest.fixture(autouse=True)
def unfrozen():
    yield
    gc.unfreeze()


def _aged_cycle():
    """Only a gen-2 pass can find a dead cycle that outlived young passes."""
    node = Node()
    node.me = node
    ref = weakref.ref(node)
    gc.collect(1)
    gc.collect(1)
    del node
    gc.collect(1)
    assert ref() is not None
    return ref


def test_tick_takes_the_heap_out_of_later_passes():
    gc.unfreeze()
    server._gc_freeze_tick()
    assert gc.get_freeze_count() > 0


def test_frozen_objects_are_still_freed_by_refcount():
    node = Node()
    ref = weakref.ref(node)
    server._gc_freeze_tick()
    del node
    assert ref() is None


def test_tick_reclaims_cycles_that_died_before_the_freeze():
    ref = _aged_cycle()
    server._gc_freeze_tick()
    assert ref() is None


def test_tick_never_walks_the_frozen_generation(monkeypatch):
    node = Node()
    node.me = node
    frozen_cycle = weakref.ref(node)
    server._gc_freeze_tick()
    del node

    rows = []
    monkeypatch.setattr(server, "_GC_PAUSE_RECORD_MS", 0)
    monkeypatch.setattr(server, "record_diag", lambda kind, ms, detail: rows.append(detail))
    callback_count = len(gc.callbacks)
    server._install_gc_pause_diag()
    try:
        gc.collect()
        server._gc_freeze_tick()
        server._gc_freeze_tick()
    finally:
        del gc.callbacks[callback_count:]

    assert frozen_cycle() is not None
    assert [row.get("pass") for row in rows if row["generation"] == 2] == [None, "young", "young"]
    assert server._gc_freeze_collector is None


def test_boot_gc_pause_restores_collection_after_a_failed_load():
    import gc

    import server

    assert gc.isenabled()
    try:
        with server._boot_gc_paused():
            assert not gc.isenabled()
            raise RuntimeError("load failed")
    except RuntimeError:
        pass
    assert gc.isenabled()
    gc.unfreeze()


def test_burst_wakes_freezer_before_quiet_timeout(monkeypatch):
    from types import SimpleNamespace

    callbacks = []
    pending = []
    ticks = []
    counts = iter([4, 5])
    fake_gc = SimpleNamespace(
        callbacks=callbacks, freeze=lambda: None,
        get_count=lambda: (0, 0, next(counts)),
        get_threshold=lambda: (700, 10, 10), set_threshold=lambda *args: None,
    )

    def wait(timeout):
        assert timeout == server._GC_FREEZE_EVERY_S
        if not ticks:
            callback, = callbacks
            callback("start", {"generation": 1})
            callback("stop", {"generation": 0})
            callback("stop", {"generation": 1})
            assert not pending
            callback("stop", {"generation": 1})
            assert pending == [None]
            assert not ticks
            return pending.pop()
        if len(ticks) == 1:
            raise server.queue.Empty
        raise StopIteration

    monkeypatch.setenv("CCC_GC_FREEZE", "1")
    monkeypatch.setattr(server, "gc", fake_gc)
    monkeypatch.setattr(server, "threading", SimpleNamespace(
        Thread=lambda target, **kwargs: SimpleNamespace(start=target)))
    monkeypatch.setattr(server, "queue", SimpleNamespace(
        SimpleQueue=lambda: SimpleNamespace(put=pending.append, get=wait),
        Empty=server.queue.Empty))
    monkeypatch.setattr(server, "_gc_freeze_tick", lambda: ticks.append(True))
    with pytest.raises(StopIteration):
        server._start_gc_freeze_thread()
    assert len(ticks) == 2


def test_pause_record_separates_another_threads_work(monkeypatch):
    """CCC-1129: a 1.2 s lock wait was reported as a GC pause."""
    import types

    rows = []
    clock = {"perf_counter": 0.0, "thread_time": 0.0, "process_time": 0.0}
    monkeypatch.setattr(server, "time", types.SimpleNamespace(
        **{name: (lambda name=name: clock[name]) for name in clock}))
    monkeypatch.setattr(server, "record_diag", lambda kind, ms, detail: rows.append((ms, detail)))
    count = len(gc.callbacks)
    server._install_gc_pause_diag()
    on_gc = gc.callbacks.pop()
    assert len(gc.callbacks) == count
    on_gc("start", {"generation": 1})
    clock.update(perf_counter=1.367, thread_time=0.124, process_time=1.364)
    on_gc("stop", {"generation": 1, "collected": 0})
    (ms, detail), = rows
    assert round(ms) == 1367
    assert detail["cpu_ms"] == 124.0 and detail["other_cpu_ms"] == 1240.0
