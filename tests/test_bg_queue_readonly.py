"""Background queue polls must not deep-copy or re-encode the whole board."""

import json

import pytest

import server
from ccc_server import bg_helper, queue_events


class Engine:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def list_items(self, project=None, status=None, lane=None, *, readonly=False, fresh=False):
        self.calls.append(readonly)
        return list(self.rows)


class PlainEngine:
    """An engine without the ``readonly`` keyword."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def list_items(self, project=None):
        self.calls += 1
        return list(self.rows)


ROWS = [{"ref": "TEST-1", "project": "TEST", "status": "open", "history": []}]


@pytest.fixture
def clean_watch(monkeypatch):
    monkeypatch.setattr(queue_events, "_ux_fixes_list_cache", {})
    monkeypatch.setitem(server._gh_watch, "sig", None)
    monkeypatch.setitem(server._gh_watch, "version", 0)


def test_poll_reads_readonly(monkeypatch, clean_watch):
    engine = Engine(ROWS)
    monkeypatch.setattr(server, "_q", engine)
    queue_events._gh_queue_poll_once()
    assert engine.calls == [True]
    assert queue_events._ux_fixes_list_cache[("", "")]["items"] == ROWS


def test_cheap_probe_reads_readonly(monkeypatch):
    engine = Engine(ROWS)
    engine._github_projects = lambda: ["TEST"]
    engine._db_path = lambda: "store"
    engine._db_stamp = lambda path: (1, 2)
    monkeypatch.setattr(server, "_q", engine)
    assert queue_events._gh_queue_cheap_probe() == (ROWS, (1, 2))
    assert engine.calls == [True]


def test_health_payload_reads_readonly_once(monkeypatch):
    engine = Engine(ROWS)
    monkeypatch.setattr(server, "_q", engine)
    server._build_ux_fixes_health_payload_uncached()
    assert engine.calls == [True]


def test_board_list_reads_share_rows(monkeypatch, clean_watch):
    """CCC-1129: the private copy held the GIL for 1.5 s per full board read."""
    engine = Engine(ROWS)
    monkeypatch.setattr(server, "_q", engine)
    before = json.dumps(ROWS)
    queue_events._ux_fixes_list_items_cached()
    queue_events._ux_fixes_list_refresh(None, None)
    queue_events._ux_fixes_list_items_cached(fresh=True)
    server._queue_replay_events_uncached()
    server._throughput_daily_ticket_counts_local(0, 1)
    assert engine.calls == [True] * 5
    assert json.dumps(ROWS) == before


def test_engine_without_readonly_still_reads(monkeypatch, clean_watch):
    engine = PlainEngine(ROWS)
    monkeypatch.setattr(server, "_q", engine)
    assert queue_events._list_items_readonly() == ROWS
    queue_events._gh_queue_poll_once()
    assert queue_events._ux_fixes_list_cache[("", "")]["items"] == ROWS
    assert engine.calls == 2


def test_manifest_encodes_only_new_row_objects(monkeypatch):
    kept = {"ref": "TEST-1", "history": [{"value": 1}]}
    old = {"ref": "TEST-2", "history": [{"value": 1}]}
    base = bg_helper._board_manifest([kept, old])
    changed = {"ref": "TEST-2", "history": [{"value": 1.0}]}

    encoded = []
    dumps = json.dumps
    monkeypatch.setattr(bg_helper.json, "dumps",
                        lambda row, **kw: encoded.append(row) or dumps(row, **kw))
    manifest = bg_helper._board_manifest([changed, kept], previous=base)

    assert encoded == [changed]
    assert manifest["TEST-1"][:2] == (1, base["TEST-1"][1])
    assert manifest["TEST-2"][1] != base["TEST-2"][1]  # 1 and 1.0 differ
    monkeypatch.undo()
    assert {ref: e[:2] for ref, e in manifest.items()} == {
        ref: e[:2] for ref, e in bg_helper._board_manifest([changed, kept]).items()}


def test_idle_reaper_releases_manifest_rows(monkeypatch):
    class Stop(Exception):
        pass

    def stop():
        raise Stop

    fake = type("Server", (), {"gh_queue_watch_exit": staticmethod(stop)})()
    child = bg_helper._Child(fake)
    child.board_manifest = (3, bg_helper._board_manifest(ROWS))
    child.gh_entered = True
    child.gh_last_tick = -bg_helper.GH_TICK_GRACE_S * 2
    monkeypatch.setattr(bg_helper.time, "sleep", lambda s: None)
    with pytest.raises(Stop):
        child.gh_reaper()
    revision, manifest = child.board_manifest
    assert revision == 3 and manifest["TEST-1"][2] is None
    assert manifest["TEST-1"][1]


def test_dashboard_never_copies_the_whole_store():
    """CCC-1130: an unscoped private copy freezes the dashboard for ~1.5 s.

    Every store read goes through _list_items_readonly (or a scoped call)."""
    import pathlib
    import re

    root = pathlib.Path(server.__file__).parent
    offenders = []
    for path in [root / "server.py", *sorted((root / "ccc_server").glob("*.py"))]:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"\b_q\.list_items\(\s*(fresh=\w+\s*)?\)", code) and "`" not in code:
                offenders.append(f"{path.name}:{number}")
    assert offenders == []
