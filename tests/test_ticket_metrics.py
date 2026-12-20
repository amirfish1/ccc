"""CCC-970: hourly/daily ticket, Needs-you and Decision Desk history.

Synthetic WatchTower store + desk log only; no real queue data."""
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccc_server import ticket_metrics as tm  # noqa: E402


def iso(s):
    return s if s.endswith("Z") else s + "Z"


def ep(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=timezone.utc).timestamp()


def ev(event, at, kind="worker", **extra):
    return {"event": event, "at": iso(at), "by": {"kind": kind}, **extra}


def write_db(path, items):
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE items (number INTEGER PRIMARY KEY, project TEXT, ref TEXT, "
                 "status TEXT, updated_at TEXT, item_json TEXT NOT NULL)")
    for n, item in enumerate(items, 1):
        item.setdefault("number", n)
        conn.execute("INSERT INTO items VALUES (?,?,?,?,?,?)",
                     (n, item["project"], f"{item['project']}-{n}", item["status"],
                      item.get("updated_at", ""), json.dumps(item)))
    conn.commit()
    conn.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = tmp_path / "queues.db"
    desk = tmp_path / "desk"
    desk.mkdir()
    monkeypatch.setenv("WATCHTOWER_DB", str(db))
    monkeypatch.setenv("DECISION_DESK_DIR", str(desk))
    monkeypatch.setenv("CCC_METRICS_DIR", str(tmp_path / "metrics"))
    tm._ROLLUP.clear()
    return {"db": db, "desk": desk / "decisions.jsonl", "tmp": tmp_path}


NOW = ep("2026-07-09T18:30:00Z")


def fixture_items():
    return [
        # Filed, waits on the owner, owner answers, closed.
        {"project": "AAA", "status": "closed", "created_at": iso("2026-07-07T16:05:00"), "history": [
            ev("filed", "2026-07-07T16:05:00", "system"),
            ev("block", "2026-07-07T17:00:00", wait_on="owner", kind="input"),
            ev("answer", "2026-07-07T19:00:00", "human", text="yes"),
            ev("close", "2026-07-07T20:10:00"),
        ]},
        # Agent decides, then closed, then reopened after close (still open).
        {"project": "AAA", "status": "open", "created_at": iso("2026-07-08T01:00:00"), "history": [
            ev("filed", "2026-07-08T01:00:00", "system"),
            ev("block", "2026-07-08T02:00:00", kind="input"),  # legacy block = owner
            ev("answer", "2026-07-08T02:30:00", "worker", text="decided"),
            ev("close", "2026-07-08T03:00:00"),
            ev("reopen", "2026-07-08T04:00:00", "human", reason="not fixed"),
        ]},
        # Auto-approved; a reopen while still open is not "reopened".
        {"project": "BBB", "status": "closed", "created_at": iso("2026-07-08T06:30:00"), "history": [
            ev("filed", "2026-07-08T06:30:00", "system"),
            ev("reopen", "2026-07-08T06:40:00", "system", reason="orphan"),
            ev("block", "2026-07-08T07:00:00", wait_on="owner", kind="input"),
            ev("answer", "2026-07-08T07:20:00", "system", text="WatchTower (system) auto"),
            ev("duplicate_link", "2026-07-08T07:30:00", "human", original="AAA-1"),
            ev("close", "2026-07-08T08:00:00"),
        ]},
        # Waits on a client: never "Needs you".
        {"project": "BBB", "status": "open", "created_at": iso("2026-07-09T10:00:00"), "history": [
            ev("filed", "2026-07-09T10:00:00", "system"),
            ev("block", "2026-07-09T10:05:00", wait_on="external", kind="awaiting-client"),
        ]},
        # Owner wait set without a history event; the current wait counts.
        {"project": "CCC", "status": "awaiting_answer", "created_at": iso("2026-07-09T11:00:00"),
         "wait": {"on": "owner", "lane": "hands", "at": iso("2026-07-09T12:00:00")}, "history": [
            ev("filed", "2026-07-09T11:00:00", "system"),
        ]},
    ]


def desk_rows():
    return [
        {"kind": "decided", "id": "D1", "ts": "2026-07-08T05:00:00+00:00", "by": "a", "rules": ["rule-1"]},
        {"kind": "decided", "id": "D2", "ts": "2026-07-08T05:10:00+00:00", "by": "a"},
        {"kind": "asked", "ts": "2026-07-08T05:20:00+00:00", "by": "a", "tag": "[Q1:x]"},
        {"kind": "feedback_review", "ts": "2026-07-09T01:00:00+00:00", "by": "r", "sources": ["RULE-1", "RULE-2"]},
        {"kind": "reversed", "id": "D1", "ts": "2026-07-09T02:00:00+00:00", "by": "o", "note": "too loose"},
        {"kind": "block_feedback", "ts": "2026-07-07T00:00:00+00:00", "by": "x", "source": "RULE-1"},
    ]


def build(env, items=None, desk=None):
    write_db(env["db"], items if items is not None else fixture_items())
    env["desk"].write_text("".join(json.dumps(r) + "\n" for r in (desk if desk is not None else desk_rows())))
    return tm.build_rollup(now=NOW)


def test_daily_flow_from_first_day_in_pacific(env):
    rollup = build(env)
    m = tm.local_metrics("day", 400, rollup=rollup, now=NOW, snapshots={})
    s = m["series"]
    idx = {datetime.fromtimestamp(b, tm._zone(tm.DEFAULT_TZ)).date().isoformat(): i
           for i, b in enumerate(m["buckets"])}
    jul7, jul8, jul9 = idx["2026-07-07"], idx["2026-07-08"], idx["2026-07-09"]
    # 2026-07-08T01:00Z and 06:30Z are still Jul 7 in Pacific (PDT, UTC-7).
    assert s["filed"][jul7] == 3
    assert s["filed"][jul9] == 2
    assert s["closed"][jul7] == 2 and s["closed"][jul8] == 1
    assert s["reopened"][jul7] == 1 and sum(s["reopened"]) == 1
    # 2026-07-08T07:00Z is midnight Jul 8 in Pacific.
    assert s["owner_entered"][jul7] == 2 and s["owner_entered"][idx["2026-07-08"]] == 1
    assert s["owner_entered"][jul9] == 1
    assert s["resolved_owner"][jul7] == 1
    assert s["resolved_agent"][jul7] == 1
    assert s["resolved_auto"][jul8] == 1
    assert sum(s["duplicate_links"]) == 1
    # Backlog at day end: Jul 7 ends with ticket 2 open (reopened), ticket 3 open.
    assert s["open_backlog"][jul7] == 2
    assert s["open_backlog"][jul9] == 3  # tickets 2, 4, 5
    assert s["owner_backlog"][jul7] == 0 and s["owner_backlog"][jul9] == 1
    assert sum(s["filed"]) == 5 and sum(s["closed"]) == 3


def test_hourly_buckets_and_median_wait(env):
    rollup = build(env)
    m = tm.local_metrics("hour", 3, rollup=rollup, now=NOW, snapshots={})
    assert len(m["buckets"]) == 72
    assert m["buckets"][-1] == int(NOW // 3600) * 3600
    i19 = m["buckets"].index(int(ep("2026-07-07T19:00:00")))
    assert m["series"]["resolved_owner"][i19] == 1
    assert m["series"]["owner_wait_median_min"][i19] == 120
    i17 = m["buckets"].index(int(ep("2026-07-07T17:00:00")))
    assert m["series"]["owner_backlog"][i17] == 1
    assert m["series"]["owner_wait_median_min"][i17] is None


def test_queue_filter_and_current_stock(env):
    rollup = build(env)
    m = tm.local_metrics("day", 30, queue="BBB", rollup=rollup, now=NOW, snapshots={})
    assert sum(m["series"]["filed"]) == 2
    assert sum(m["series"]["owner_entered"]) == 1
    assert m["now"] == {"open": 1, "owner": {"decision": 0, "hands": 0, "precondition": 0, "reviewer": 0}}
    allq = tm.local_metrics("day", 30, rollup=rollup, now=NOW, snapshots={})
    assert allq["now"]["owner"]["hands"] == 1
    assert {r["queue"] for r in allq["queues"]} == {"AAA", "BBB", "CCC"}


def test_desk_counts_rules_and_reversals(env):
    rollup = build(env)
    m = tm.local_metrics("day", 30, rollup=rollup, now=NOW, snapshots={})
    s = m["series"]
    assert sum(s["desk_decided"]) == 2 and sum(s["desk_asked"]) == 1
    assert sum(s["desk_reversed"]) == 1 and sum(s["desk_reviewed"]) == 1
    rules = {r["rule"]: r for r in m["rules"]}
    assert rules["RULE-1"] == {"rule": "RULE-1", "applied": 1, "reviewed": 1, "reversed": 1}
    assert rules["RULE-2"]["reviewed"] == 1 and rules["RULE-2"]["reversed"] == 0


def test_snapshot_is_idempotent_per_hour_and_feeds_lanes(env):
    write_db(env["db"], fixture_items())
    t = ep("2026-07-09T19:00:40Z")
    row = tm.take_snapshot(t)
    assert row["hour"] == int(ep("2026-07-09T18:00:00Z"))
    assert row["open"] == 3 and row["owner"]["hands"] == 1
    assert tm.take_snapshot(t + 60) is None  # same hour: nothing written
    assert tm.take_snapshot(ep("2026-07-09T19:30:00Z")) is None  # mid-hour: skipped
    assert len(tm.snapshot_path().read_text().splitlines()) == 1
    snaps = tm.read_snapshots()
    m = tm.local_metrics("hour", 1, rollup=build(env), now=ep("2026-07-09T19:05:00Z"), snapshots=snaps)
    i = m["buckets"].index(row["hour"])
    assert m["series"]["snapshot_owner_hands"][i] == 1
    assert m["series"]["snapshot_open"][i] == 3
    assert m["series"]["snapshot_open"][i - 1] is None  # unknown, not zero
    q = tm.local_metrics("hour", 1, queue="CCC", rollup=build(env), now=ep("2026-07-09T19:05:00Z"), snapshots=snaps)
    assert q["series"]["snapshot_owner_hands"][i] == 1


def test_snapshot_without_watchtower_store_is_skipped(env):
    assert tm.take_snapshot(ep("2026-07-09T19:00:40Z")) is None
    assert not tm.snapshot_path().exists()


def test_rollup_cached_on_disk_by_source_signature(env):
    build(env)
    first = tm.get_rollup()
    tm._ROLLUP.clear()
    again = tm.get_rollup()
    assert again["built_at"] == first["built_at"]  # served from the disk copy


def fake_fan(results):
    def fan(args):
        assert args["bucket"] in ("hour", "day")
        return results
    return fan


def test_offline_peer_is_labelled_not_fatal(env, monkeypatch):
    build(env)
    me = {"node_id": "n-self", "name": "host-a"}
    offline = [{"node_id": "n-b", "name": "host-b", "status": "peer_offline", "result": None,
                "stale": False, "detail": "ssh: connect timed out"}]
    out = tm.metrics("day", 30, now=NOW, fan_out=fake_fan(offline), self_node=me)
    local = tm.metrics("day", 30, now=NOW, scope="local", self_node=me)
    assert out["series"]["filed"] == local["series"]["filed"]
    assert out["partial"] is True
    peer = [h for h in out["hosts"] if h["name"] == "host-b"][0]
    assert peer["included"] is False and "timed out" in peer["detail"]


def test_peer_series_are_added_and_median_recomputed(env):
    build(env)
    me = {"node_id": "n-self", "name": "host-a"}
    local = tm.metrics("day", 30, now=NOW, scope="local", self_node=me)
    peer_res = json.loads(json.dumps(local))
    entries = [{"node_id": "n-b", "name": "host-b", "status": "ok", "result": peer_res}]
    out = tm.metrics("day", 30, now=NOW, fan_out=fake_fan(entries), self_node=me)
    assert sum(out["series"]["filed"]) == 2 * sum(local["series"]["filed"])
    assert out["now"]["owner"]["hands"] == 2
    assert out["partial"] is False
    rules = {r["rule"]: r for r in out["rules"]}
    assert rules["RULE-1"]["applied"] == 2
    only_b = tm.metrics("day", 30, now=NOW, scope="host-b", fan_out=fake_fan(entries), self_node=me)
    assert only_b["series"]["filed"] == local["series"]["filed"]
    assert "raw_wait_minutes" not in tm.public(out)


def test_peer_route_forces_local_scope(monkeypatch):
    from ccc_server import fleet
    seen = {}

    def fake_self_api(method, api_path, body=None, query=None, timeout=60.0):
        seen.update(method=method, path=api_path, query=query)
        return {"ok": True, "series": {}}

    monkeypatch.setattr(fleet, "_federation_self_api", fake_self_api)
    payload, status = fleet._federation_execute_route(
        {"action": "metrics_tickets", "hops": 1,
         "args": {"bucket": "hour", "days": 2, "queue": "AAA", "scope": "all", "evil": "x"}})
    assert status == 200 and payload["ok"]
    assert seen["path"] == "/api/metrics/tickets"
    assert seen["query"] == {"scope": "local", "raw": "1", "bucket": "hour", "days": "2", "queue": "AAA"}


def test_metrics_app_and_page_registered():
    src = (ROOT / "server.py").read_text()
    assert '"id": "metrics"' in src and 'path in ("/metrics", "/metrics.html")' in src
    page = (ROOT / "static" / "metrics.html").read_text()
    assert 'data-app="metrics" data-layout="drawer"' in page
    assert "/static/metrics.js" in page
