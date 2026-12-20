"""Hourly / daily history of tickets, "Needs you" waits and Decision Desk
activity (CCC-970), behind GET /api/metrics/tickets and the /metrics page.

Three sources, all already on disk; nothing new is collected except one
small backlog snapshot per hour:

* WatchTower's queue store (``queues.db``), opened read-only. Every ticket's
  history gives the FLOW series: filed, closed, reopened after close, owner
  waits entered and resolved (and by whom), duplicate links, sibling
  re-check notes. Replaying the same history gives an approximate
  end-of-bucket backlog for any past hour.
* The Decision Desk log (``decisions.jsonl``): self-decided questions,
  questions asked, reversals and codified-rule hits.
* ``stock-hourly.jsonl`` (this module): the exact open backlog and owner
  waits per lane, captured once per hour going forward. History never
  recorded the lane, so lanes over time exist only from these snapshots.

Each machine answers for itself; ``scope=all`` asks paired peers for their
own local answer and adds the series together, labelling an unreachable
peer instead of failing. Building the replay costs about a second for ~9k
tickets, so the result is cached in memory and on disk by the sources'
(mtime, size) and the HTTP layer serves it stale-while-revalidate.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import sqlite3
import statistics
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROLLUP_SCHEMA = 1
HOUR = 3600
DEFAULT_TZ = "America/Los_Angeles"
LANES = ("decision", "hands", "precondition", "reviewer")
MAX_DAYS = {"hour": 31, "day": 400}
DEFAULT_DAYS = {"hour": 2, "day": 30}
# A snapshot taken this long after the top of the hour still describes the
# hour that just ended; later captures would describe a half-finished hour.
SNAPSHOT_GRACE_S = 600
ROLLUP_REUSE_S = 90.0

# Counters kept per hour per queue (WatchTower) or per hour (desk).
WT_COUNTERS = (
    "filed", "closed", "reopened", "owner_entered",
    "resolved_owner", "resolved_agent", "resolved_auto", "resolved_closed",
    "resolved_moved", "duplicate_links", "sibling_rechecks", "auto_declined",
)
DESK_COUNTERS = ("desk_decided", "desk_asked", "desk_reversed", "desk_reviewed", "desk_rule_hits")

UNRECORDED = [
    "OPS queue scope hints and filing-time duplicate warnings are printed by "
    "wt add but not stored, so they cannot be counted.",
]

# Agents answering on the owner's behalf say so ("Decided for <owner> (low
# blast)"), even when the CLI records them as a human.
_AGENT_ANSWER = re.compile(r"\bdecided for\b|\(low blast\)|auto-?approv", re.I)


# -- paths -------------------------------------------------------------------

def wt_db_path() -> Path:
    env = os.environ.get("WATCHTOWER_DB")
    if env:
        return Path(env)
    return Path.home() / ".local" / "share" / "watchtower" / "queues.db"


def desk_log_path() -> Path:
    base = os.environ.get("DECISION_DESK_DIR")
    root = Path(base) if base else Path.home() / ".local" / "state" / "decision-desk"
    return root / "decisions.jsonl"


def metrics_dir() -> Path:
    env = os.environ.get("CCC_METRICS_DIR")
    if env:
        return Path(env)
    return Path.home() / ".claude" / "command-center" / "metrics"


def snapshot_path() -> Path:
    return metrics_dir() / "stock-hourly.jsonl"


def _stat_sig(path: Path):
    try:
        st = path.stat()
        return [int(st.st_mtime_ns), int(st.st_size)]
    except OSError:
        return None


def sources_sig() -> list:
    db = wt_db_path()
    return [_stat_sig(db), _stat_sig(Path(str(db) + "-wal")),
            _stat_sig(desk_log_path()), _stat_sig(snapshot_path())]


# -- small helpers -----------------------------------------------------------

def _ts(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _hour(ts: float) -> int:
    return int(ts // HOUR) * HOUR


def _bump(table: dict, hour: int, queue: str, name: str, n: int = 1) -> None:
    row = table.setdefault(hour, {}).setdefault(queue, {})
    row[name] = row.get(name, 0) + n


def _is_owner_block(h: dict) -> bool:
    """Blocks before WatchTower recorded ``wait_on`` were owner questions;
    waiting on a client, a dependency, a worker or an outside party is not
    "Needs you"."""
    on = h.get("wait_on")
    if on is not None:
        return on == "owner"
    return h.get("kind") != "awaiting-client"


def classify_answer(h: dict) -> str:
    """owner | agent | auto for one ``answer`` history event."""
    by = h.get("by") or {}
    kind = by.get("kind")
    if kind == "system":
        return "auto"
    if kind == "worker" or _AGENT_ANSWER.search(str(h.get("text") or "")):
        return "agent"
    return "owner"


# -- WatchTower replay -------------------------------------------------------

def replay_item(item: dict, hours: dict, waits: list, spans: list) -> None:
    """Replay one ticket's history into hourly counters, owner-wait
    intervals [start, end|None, queue, resolver] and open intervals
    [start, end|None, queue]."""
    queue = str(item.get("project") or "")
    history = [h for h in (item.get("history") or []) if isinstance(h, dict)]
    stamped = []
    for h in history:
        t = _ts(h.get("at"))
        if t is not None:
            stamped.append((t, h))
    stamped.sort(key=lambda pair: pair[0])
    open_start = None
    closed = False
    wait_start = None
    filed_seen = any(h.get("event") == "filed" for _, h in stamped)
    if not filed_seen:
        created = _ts(item.get("created_at"))
        if created is not None:
            open_start = created
            _bump(hours, _hour(created), queue, "filed")

    def end_wait(t, resolver):
        nonlocal wait_start
        waits.append([wait_start, t, queue, resolver])
        _bump(hours, _hour(t), queue, "resolved_" + resolver)
        wait_start = None

    for t, h in stamped:
        event = h.get("event")
        if event == "filed":
            if open_start is None and not closed:
                open_start = t
                _bump(hours, _hour(t), queue, "filed")
        elif event == "close":
            if wait_start is not None:
                end_wait(t, "closed")
            if not closed:
                spans.append([open_start if open_start is not None else t, t, queue])
                _bump(hours, _hour(t), queue, "closed")
                closed = True
                open_start = None
        elif event == "reopen":
            if closed:
                closed = False
                open_start = t
                _bump(hours, _hour(t), queue, "reopened")
        elif event in ("block", "wait"):
            owner = _is_owner_block(h) if event == "block" else h.get("wait_on") == "owner"
            if owner and wait_start is None and not closed:
                wait_start = t
                _bump(hours, _hour(t), queue, "owner_entered")
            elif not owner and wait_start is not None:
                end_wait(t, "moved")
        elif event == "answer":
            if wait_start is not None:
                end_wait(t, classify_answer(h))
        elif event == "duplicate_link":
            _bump(hours, _hour(t), queue, "duplicate_links")
        elif event == "auto_decision_declined":
            _bump(hours, _hour(t), queue, "auto_declined")
        elif event == "comment" and (h.get("recheck") or h.get("related_close")):
            _bump(hours, _hour(t), queue, "sibling_rechecks")

    status = item.get("status")
    if not closed and open_start is not None:
        if status == "closed":
            end = _ts(item.get("closed_at")) or _ts(item.get("updated_at")) or open_start
            spans.append([open_start, end, queue])
        else:
            spans.append([open_start, None, queue])
    current = item.get("wait") or {}
    if wait_start is None and status != "closed" and current.get("on") == "owner":
        # Some paths set the owner wait without a block/wait history event;
        # the current wait is authoritative, so start it at its own stamp.
        began = _ts(current.get("block_at")) or _ts(current.get("at")) or _ts(item.get("updated_at"))
        if began is not None:
            wait_start = began
            _bump(hours, _hour(began), queue, "owner_entered")
    if wait_start is not None:
        if status != "closed" and current.get("on") == "owner":
            waits.append([wait_start, None, queue, None])
        else:
            # The history lost the event that ended this wait; end it at the
            # ticket's last update rather than leaving a phantom open wait.
            end = _ts(item.get("updated_at")) or wait_start
            waits.append([wait_start, max(end, wait_start), queue, "moved"])


def current_stock(items, now: float) -> dict:
    """Open backlog and owner waits by lane right now, per queue, plus the
    age of every open ticket (for the aged-backlog table)."""
    by_queue: dict = {}
    total = 0
    owner = {lane: 0 for lane in LANES}
    for item in items:
        if item.get("status") == "closed":
            continue
        queue = str(item.get("project") or "")
        row = by_queue.setdefault(queue, {"open": 0, "owner": {}, "ages": [0, 0, 0, 0]})
        row["open"] += 1
        total += 1
        created = _ts(item.get("created_at"))
        if created is not None:
            age_d = (now - created) / 86400
            row["ages"][0 if age_d < 1 else 1 if age_d < 7 else 2 if age_d < 30 else 3] += 1
        wait = item.get("wait") or {}
        if wait.get("on") == "owner":
            lane = wait.get("lane") if wait.get("lane") in LANES else "decision"
            owner[lane] += 1
            row["owner"][lane] = row["owner"].get(lane, 0) + 1
    return {"open": total, "owner": owner, "by_queue": by_queue}


def _read_items(db: Path):
    """Every ticket's JSON, from a read-only connection. Yields nothing when
    the store is missing or unreadable (a machine without WatchTower)."""
    if not db.is_file():
        return []
    uri = "file:" + str(db) + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error:
        return []
    try:
        rows = conn.execute("SELECT item_json FROM items").fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    items = []
    for (raw,) in rows:
        try:
            item = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(item, dict):
            items.append(item)
    return items


# -- Decision Desk -----------------------------------------------------------

def read_desk(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and _ts(row.get("ts")) is not None:
            rows.append(row)
    return rows


def replay_desk(rows: list[dict]) -> dict:
    """Hourly desk counters and the rule-hit events, counted the way
    ``desk rules`` counts incidents: a ``feedback_review`` naming the rule
    in ``sources`` (reviewed), a ``decided`` row naming it in ``rules``
    (applied), and a reversal of such a decision (reversed)."""
    hours: dict = {}
    hits: list = []
    decided_rules = {}
    for row in rows:
        if row.get("kind") == "decided" and row.get("id"):
            decided_rules[str(row["id"])] = [str(r).upper() for r in (row.get("rules") or [])]

    def bump(t, name, n=1):
        slot = hours.setdefault(_hour(t), {})
        slot[name] = slot.get(name, 0) + n

    for row in rows:
        t = _ts(row.get("ts"))
        kind = row.get("kind")
        if kind == "decided":
            bump(t, "desk_decided")
            for rule in row.get("rules") or []:
                hits.append([t, str(rule).upper(), "applied"])
                bump(t, "desk_rule_hits")
        elif kind == "asked":
            bump(t, "desk_asked")
        elif kind == "reversed":
            bump(t, "desk_reversed")
            for rule in decided_rules.get(str(row.get("id") or ""), []):
                hits.append([t, rule, "reversed"])
        elif kind == "feedback_review":
            bump(t, "desk_reviewed")
            for rule in row.get("sources") or []:
                hits.append([t, str(rule).upper(), "reviewed"])
                bump(t, "desk_rule_hits")
    return {"hours": hours, "hits": hits, "rows": len(rows)}


# -- hourly stock snapshot ---------------------------------------------------

_SNAPSHOT_LOCK = threading.Lock()


def read_snapshots(path: Path | None = None) -> dict:
    """{hour_start: snapshot} from the hourly stock file (last line wins)."""
    path = path or snapshot_path()
    out = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("hour"), int):
            out[row["hour"]] = row
    return out


def take_snapshot(now: float | None = None, *, db: Path | None = None,
                  path: Path | None = None) -> dict | None:
    """Record the backlog at the end of the hour that just finished.

    Idempotent per hour: a second call for the same hour writes nothing.
    Returns the written row, or None when skipped (already recorded, too
    long after the top of the hour to describe it, or no WatchTower store)."""
    now = time.time() if now is None else now
    if now % HOUR > SNAPSHOT_GRACE_S:
        return None
    hour = _hour(now) - HOUR
    path = path or snapshot_path()
    db = db or wt_db_path()
    with _SNAPSHOT_LOCK:
        if hour in read_snapshots(path):
            return None
        if not db.is_file():
            return None
        stock = current_stock(_read_items(db), now)
        row = {
            "schema": 1, "hour": hour, "at": round(now, 1),
            "open": stock["open"], "owner": stock["owner"],
            "by_queue": {q: {"open": v["open"], "owner": v["owner"]}
                         for q, v in stock["by_queue"].items()},
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
        return row


def _snapshot_loop() -> None:
    while True:
        try:
            take_snapshot()
        except Exception:
            pass
        now = time.time()
        time.sleep(max(5.0, HOUR - (now % HOUR) + 30.0))


def start_snapshot_thread() -> bool:
    """Start the hourly backlog snapshot (dashboard server only)."""
    if os.environ.get("CCC_EPHEMERAL") or os.environ.get("CCC_METRICS_SNAPSHOT_DISABLED"):
        return False
    threading.Thread(target=_snapshot_loop, daemon=True, name="ccc-metrics-snapshot").start()
    return True


# -- rollup cache ------------------------------------------------------------

_ROLLUP_LOCK = threading.Lock()
_ROLLUP: dict = {}


def build_rollup(now: float | None = None) -> dict:
    now = time.time() if now is None else now
    items = _read_items(wt_db_path())
    hours: dict = {}
    waits: list = []
    spans: list = []
    for item in items:
        replay_item(item, hours, waits, spans)
    desk = replay_desk(read_desk(desk_log_path()))
    return {
        "schema": ROLLUP_SCHEMA, "built_at": now, "sig": sources_sig(),
        "wt_available": wt_db_path().is_file(),
        "desk_available": desk_log_path().is_file(),
        "items": len(items),
        "hours": {str(k): v for k, v in hours.items()},
        "waits": waits, "spans": spans,
        "stock": current_stock(items, now),
        "desk": {"hours": {str(k): v for k, v in desk["hours"].items()},
                 "hits": desk["hits"], "rows": desk["rows"]},
    }


def _rollup_cache_file() -> Path:
    return metrics_dir() / f"rollup-v{ROLLUP_SCHEMA}.json"


def get_rollup(force: bool = False) -> dict:
    """The replayed history, rebuilt only when a source changed and the
    cached copy is older than ROLLUP_REUSE_S. A restart reuses the copy on
    disk when its sources are unchanged."""
    sig = sources_sig()
    with _ROLLUP_LOCK:
        cur = _ROLLUP.get("value")
        if cur and not force and (cur["sig"] == sig or time.time() - cur["built_at"] < ROLLUP_REUSE_S):
            return cur
        if not cur and not force:
            try:
                disk = json.loads(_rollup_cache_file().read_text(encoding="utf-8"))
                if disk.get("schema") == ROLLUP_SCHEMA and disk.get("sig") == sig:
                    _ROLLUP["value"] = disk
                    return disk
            except (OSError, ValueError, AttributeError):
                pass
        value = build_rollup()
        _ROLLUP["value"] = value
    try:
        path = _rollup_cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return value


# -- bucketing ---------------------------------------------------------------

def _zone(tz_name: str):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(tz_name)
    except Exception:
        return timezone.utc


def bucket_starts(bucket: str, days: int, now: float, tz_name: str = DEFAULT_TZ) -> list[int]:
    """Bucket start epochs, oldest first, ending with the current bucket.
    Hours are clock hours; days start at local midnight in ``tz_name``, so
    two machines asked the same question produce the same keys."""
    if bucket == "hour":
        end = _hour(now)
        return list(range(end - (days * 24 - 1) * HOUR, end + HOUR, HOUR))
    zone = _zone(tz_name)
    today = datetime.fromtimestamp(now, zone).date()
    out = []
    for back in range(days - 1, -1, -1):
        d = today - timedelta(days=back)
        out.append(int(datetime(d.year, d.month, d.day, tzinfo=zone).timestamp()))
    return out


def _index(starts: list[int], t: float, end: float) -> int:
    if t < starts[0] or t >= end:
        return -1
    return bisect.bisect_right(starts, t) - 1


def _stock_at(intervals, queue, starts, end_of):
    """Count intervals open at each bucket's end (the last moment inside it)."""
    deltas = []
    for iv in intervals:
        if queue and iv[2] != queue:
            continue
        deltas.append((iv[0], 1))
        if iv[1] is not None:
            deltas.append((iv[1], -1))
    deltas.sort(key=lambda d: d[0])
    out = []
    level = 0
    i = 0
    for b in range(len(starts)):
        cut = end_of[b]
        while i < len(deltas) and deltas[i][0] < cut:
            level += deltas[i][1]
            i += 1
        out.append(level)
    return out


def local_metrics(bucket: str = "day", days: int | None = None, queue: str = "",
                  tz_name: str = DEFAULT_TZ, now: float | None = None,
                  rollup: dict | None = None, snapshots: dict | None = None) -> dict:
    """This machine's series for one window. ``raw_wait_minutes`` carries
    the per-bucket owner-wait durations so a merged view can compute a true
    median across machines."""
    bucket = bucket if bucket in MAX_DAYS else "day"
    days = max(1, min(int(days or DEFAULT_DAYS[bucket]), MAX_DAYS[bucket]))
    now = time.time() if now is None else now
    rollup = rollup if rollup is not None else get_rollup()
    snapshots = snapshots if snapshots is not None else read_snapshots()
    starts = bucket_starts(bucket, days, now, tz_name)
    window_end = (starts[-1] + HOUR) if bucket == "hour" else int(
        (datetime.fromtimestamp(starts[-1], _zone(tz_name)) + timedelta(days=1)).timestamp())
    end_of = starts[1:] + [window_end]
    # A bucket that has not finished yet reports the backlog as of now.
    end_of = [min(e, now) for e in end_of]
    n = len(starts)
    series = {name: [0] * n for name in WT_COUNTERS + DESK_COUNTERS}

    for key, queues in rollup.get("hours", {}).items():
        idx = _index(starts, int(key), window_end)
        if idx < 0:
            continue
        for q, counters in queues.items():
            if queue and q != queue:
                continue
            for name, value in counters.items():
                if name in series:
                    series[name][idx] += value
    for key, counters in (rollup.get("desk") or {}).get("hours", {}).items():
        idx = _index(starts, int(key), window_end)
        if idx < 0:
            continue
        for name, value in counters.items():
            if name in series:
                series[name][idx] += value

    wait_minutes = [[] for _ in range(n)]
    for start, end, q, resolver in rollup.get("waits", []):
        if end is None or (queue and q != queue):
            continue
        idx = _index(starts, end, window_end)
        if idx >= 0:
            wait_minutes[idx].append(int(round((end - start) / 60)))

    series["owner_backlog"] = _stock_at(rollup.get("waits", []), queue, starts, end_of)
    series["open_backlog"] = _stock_at(rollup.get("spans", []), queue, starts, end_of)

    # Exact stock from hourly snapshots: the last snapshot hour inside each
    # bucket. A bucket with no snapshot is None (unknown, not zero).
    snap_open = [None] * n
    snap_lanes = {lane: [None] * n for lane in LANES}
    snap_hours = 0
    for hour in sorted(snapshots):
        idx = _index(starts, hour, window_end)
        if idx < 0:
            continue
        snap = snapshots[hour]
        snap_hours += 1
        if queue:
            row = (snap.get("by_queue") or {}).get(queue) or {"open": 0, "owner": {}}
        else:
            row = snap
        snap_open[idx] = int(row.get("open") or 0)
        lanes = row.get("owner") or {}
        for lane in LANES:
            snap_lanes[lane][idx] = int(lanes.get(lane) or 0)
    series["snapshot_open"] = snap_open
    for lane in LANES:
        series["snapshot_owner_" + lane] = snap_lanes[lane]
    series["owner_wait_median_min"] = [
        int(statistics.median(m)) if m else None for m in wait_minutes]

    # Per-queue table over the window, plus the open backlog by age now.
    lo, hi = starts[0], window_end
    qtab: dict = {}
    for key, queues in rollup.get("hours", {}).items():
        if not lo <= int(key) < hi:
            continue
        for q, counters in queues.items():
            row = qtab.setdefault(q, {"filed": 0, "closed": 0, "owner_entered": 0})
            for name in row:
                row[name] += counters.get(name, 0)
    stock = rollup.get("stock") or {}
    for q, cur in (stock.get("by_queue") or {}).items():
        row = qtab.setdefault(q, {"filed": 0, "closed": 0, "owner_entered": 0})
        row["open_now"] = cur.get("open", 0)
        row["owner_now"] = sum((cur.get("owner") or {}).values())
        row["aged"] = list(cur.get("ages") or [0, 0, 0, 0])
    queues_out = [{"queue": q, "open_now": 0, "owner_now": 0, "aged": [0, 0, 0, 0], **v}
                  for q, v in qtab.items() if not queue or q == queue]
    queues_out.sort(key=lambda r: (-r["owner_entered"], -r["open_now"], r["queue"]))

    rules: dict = {}
    for t, rule, kind in (rollup.get("desk") or {}).get("hits", []):
        if lo <= t < hi:
            row = rules.setdefault(rule, {"rule": rule, "applied": 0, "reviewed": 0, "reversed": 0})
            row[kind] = row.get(kind, 0) + 1
    rules_out = sorted(rules.values(), key=lambda r: (-(r["applied"] + r["reviewed"]), -r["reversed"], r["rule"]))

    if queue:
        cur = (stock.get("by_queue") or {}).get(queue) or {}
        now_stock = {"open": cur.get("open", 0),
                     "owner": {lane: (cur.get("owner") or {}).get(lane, 0) for lane in LANES}}
    else:
        now_stock = {"open": stock.get("open", 0), "owner": dict(stock.get("owner") or {})}

    return {
        "ok": True, "bucket": bucket, "days": days, "tz": tz_name, "queue": queue,
        "generated_at": now, "rollup_built_at": rollup.get("built_at"),
        "buckets": starts, "series": series, "raw_wait_minutes": wait_minutes,
        "queues": queues_out[:40], "rules": rules_out[:40], "now": now_stock,
        "sources": {"watchtower": bool(rollup.get("wt_available")),
                    "tickets": rollup.get("items", 0),
                    "desk": bool(rollup.get("desk_available")),
                    "desk_rows": (rollup.get("desk") or {}).get("rows", 0),
                    "snapshot_hours": snap_hours},
        "queue_names": sorted((stock.get("by_queue") or {}).keys() | {
            q for queues in rollup.get("hours", {}).values() for q in queues}),
        "unrecorded": UNRECORDED,
    }


# -- merging machines --------------------------------------------------------

def _add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return a + b


def merge_hosts(parts: list[tuple[dict, dict]]) -> dict:
    """Add several machines' local answers into one. ``parts`` is a list of
    (host_entry, local_metrics_result) for the machines that answered."""
    base = None
    for _host, res in parts:
        if base is None:
            base = json.loads(json.dumps(res))
            continue
        keys = base["buckets"]
        pos = {k: i for i, k in enumerate(keys)}
        for name, values in res.get("series", {}).items():
            mine = base["series"].setdefault(name, [None if name.startswith("snapshot_") or name.endswith("_min") else 0] * len(keys))
            for k, v in zip(res.get("buckets", []), values):
                i = pos.get(k)
                if i is not None and not name.endswith("_min"):
                    mine[i] = _add(mine[i], v)
        for k, mins in zip(res.get("buckets", []), res.get("raw_wait_minutes", [])):
            i = pos.get(k)
            if i is not None:
                base["raw_wait_minutes"][i] = base["raw_wait_minutes"][i] + list(mins)
        qmap = {r["queue"]: r for r in base["queues"]}
        for r in res.get("queues", []):
            mine = qmap.get(r["queue"])
            if mine is None:
                base["queues"].append(dict(r))
                qmap[r["queue"]] = base["queues"][-1]
                continue
            for f in ("filed", "closed", "owner_entered", "open_now", "owner_now"):
                mine[f] = mine.get(f, 0) + r.get(f, 0)
            mine["aged"] = [x + y for x, y in zip(mine.get("aged") or [0] * 4, r.get("aged") or [0] * 4)]
        rmap = {r["rule"]: r for r in base["rules"]}
        for r in res.get("rules", []):
            mine = rmap.get(r["rule"])
            if mine is None:
                mine = rmap[r["rule"]] = {"rule": r["rule"], "applied": 0, "reviewed": 0, "reversed": 0}
                base["rules"].append(mine)
            for f in ("applied", "reviewed", "reversed"):
                mine[f] = mine.get(f, 0) + r.get(f, 0)
        base["now"]["open"] += res.get("now", {}).get("open", 0)
        for lane in LANES:
            base["now"]["owner"][lane] = base["now"]["owner"].get(lane, 0) + res.get("now", {}).get("owner", {}).get(lane, 0)
        for k in ("tickets", "desk_rows", "snapshot_hours"):
            base["sources"][k] = base["sources"].get(k, 0) + res.get("sources", {}).get(k, 0)
        base["queue_names"] = sorted(set(base["queue_names"]) | set(res.get("queue_names", [])))
    if base is None:
        return {}
    base["series"]["owner_wait_median_min"] = [
        int(statistics.median(m)) if m else None for m in base["raw_wait_minutes"]]
    base["queues"].sort(key=lambda r: (-r.get("owner_entered", 0), -r.get("open_now", 0), r["queue"]))
    base["rules"].sort(key=lambda r: (-(r["applied"] + r["reviewed"]), -r["reversed"], r["rule"]))
    return base


def metrics(bucket="day", days=None, queue="", scope="all", tz_name=DEFAULT_TZ,
            fan_out=None, self_node=None, now=None) -> dict:
    """The /api/metrics/tickets answer. ``scope``: local | all | a host's
    name or node id. ``fan_out(args)`` returns memory_fanout-style peer
    entries; injectable for tests."""
    local = local_metrics(bucket, days, queue, tz_name, now=now)
    me = self_node or {"node_id": "", "name": "this machine"}
    hosts = [{"node_id": me["node_id"], "name": me["name"], "self": True,
              "status": "ok", "snapshot_hours": local["sources"]["snapshot_hours"]}]
    if scope == "local":
        out = local
        out["hosts"] = hosts
        out["scope"] = "local"
        return out
    parts = [(hosts[0], local)]
    if fan_out is not None:
        args = {"bucket": local["bucket"], "days": local["days"], "queue": queue, "tz": tz_name}
        for entry in fan_out(args):
            res = entry.get("result")
            host = {"node_id": entry.get("node_id"), "name": entry.get("name"), "self": False,
                    "status": entry.get("status")}
            usable = isinstance(res, dict) and res.get("ok") and isinstance(res.get("series"), dict)
            if entry.get("stale"):
                host["stale"] = True
                host["cache_age_s"] = entry.get("cache_age_s")
            if entry.get("detail"):
                host["detail"] = str(entry["detail"])[:200]
            if usable:
                host["snapshot_hours"] = (res.get("sources") or {}).get("snapshot_hours", 0)
                parts.append((host, res))
            else:
                host["included"] = False
            hosts.append(host)
    if scope not in ("all", ""):
        wanted = [(h, r) for h, r in parts if scope in (h.get("name"), h.get("node_id"))]
        parts = wanted or parts[:0]
    merged = merge_hosts(parts) if parts else dict(local, series={k: [None] * len(v) for k, v in local["series"].items()}, queues=[], rules=[])
    for h in hosts:
        h.setdefault("included", any(p[0] is h for p in parts))
    merged["hosts"] = hosts
    merged["scope"] = scope or "all"
    merged["partial"] = any(not h["self"] and not h["included"] for h in hosts) and scope in ("all", "")
    return merged


def public(result: dict) -> dict:
    """Drop the merge-only fields before a browser sees the answer."""
    out = dict(result)
    out.pop("raw_wait_minutes", None)
    return out
