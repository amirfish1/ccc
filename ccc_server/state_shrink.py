# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Keep CCC's own state files from growing without limit (CCC-1005).

Two kinds of file only ever grew:

- JSONL sinks that several processes append to. ``trim_jsonl`` drops the oldest
  rows while writers keep appending through ``append_line``. The path stays one
  time-ordered file, so readers that seek by byte offset need no change.
- SQLite indexes whose deleted rows leave free pages inside the file.
  ``compact_sqlite`` hands them back in short steps while other processes read
  and write the same database.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: append without locks, never trim.
    fcntl = None

MB = 1024 * 1024

# ---------------------------------------------------------------------------
# JSONL sinks
# ---------------------------------------------------------------------------

_COPY_CHUNK = MB
_COPY_PAUSE_S = 0.005


def append_line(path, line):
    """Append one line, safe against a concurrent ``trim_jsonl``.

    A trim swaps a new file onto ``path``. The shared lock keeps the swap out
    while a line is written; the inode check catches a swap that happened
    between the open and the lock.
    """
    path = Path(path)
    data = line if line.endswith("\n") else line + "\n"
    while True:
        with open(path, "a", encoding="utf-8") as f:
            if fcntl is not None:
                fcntl.flock(f, fcntl.LOCK_SH)
                try:
                    if os.stat(path).st_ino != os.fstat(f.fileno()).st_ino:
                        continue
                except FileNotFoundError:
                    continue
            f.write(data)
            return


def _row_ts(line):
    try:
        return datetime.fromisoformat(
            str(json.loads(line)["ts"]).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, KeyError):
        return None


def _line_start(f, offset):
    """First line boundary at or after ``offset``."""
    if offset <= 0:
        return 0
    f.seek(offset - 1)
    f.readline()
    return f.tell()


def _age_offset(f, size, cutoff_ts):
    """A line boundary with (nearly) no row newer than ``cutoff_ts`` before it.

    Rows are appended in time order, give or take seconds, so bisect. Lines
    without a readable time are skipped; if none can be read, keep more.
    """
    lo, hi = 0, size
    while hi - lo > 64 * 1024:
        mid = (lo + hi) // 2
        f.seek(_line_start(f, mid))
        ts = None
        for _ in range(64):
            line = f.readline()
            if not line:
                break
            ts = _row_ts(line)
            if ts is not None:
                break
        if ts is not None and ts < cutoff_ts:
            lo = mid
        else:
            hi = mid
    return _line_start(f, lo)


def trim_jsonl(path, keep_s, max_bytes, min_drop=64 * MB, now=None):
    """Drop rows older than ``keep_s``, and more if the rest tops ``max_bytes``.

    Rewrites only when at least ``min_drop`` bytes and a quarter of the file
    would go, so the copy stays rare. Returns the bytes dropped.
    """
    if fcntl is None:
        return 0
    path = Path(path)
    try:
        if path.stat().st_size < min_drop:
            return 0
    except OSError:
        return 0
    tmp = path.with_name(path.name + ".trim.tmp")
    with open(path.with_name(path.name + ".trim.lock"), "a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # another process is trimming
        try:
            with open(path, "rb") as src:
                size = os.fstat(src.fileno()).st_size
                cut = _age_offset(src, size, (now or time.time()) - keep_s)
                if size - cut > max_bytes:
                    cut = _line_start(src, size - max_bytes)
                if cut < max(min_drop, size // 4):
                    return 0
                if shutil.disk_usage(path.parent).free < 2 * (size - cut):
                    return 0
                src.seek(cut)
                with open(tmp, "wb") as dst:
                    # The bulk is copied while writers keep appending.
                    while src.tell() < size:
                        dst.write(src.read(min(_COPY_CHUNK, size - src.tell())))
                        time.sleep(_COPY_PAUSE_S)
                    dst.flush()
                    os.fsync(dst.fileno())
                    # Only the rows that arrived meanwhile are copied locked.
                    fcntl.flock(src, fcntl.LOCK_EX)
                    if os.stat(path).st_ino != os.fstat(src.fileno()).st_ino:
                        return 0
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                    os.fchmod(dst.fileno(), os.fstat(src.fileno()).st_mode & 0o777)
                    os.replace(tmp, path)
                return cut
        finally:
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# SQLite indexes
# ---------------------------------------------------------------------------

# Small enough that another writer waits well under 0.1 s for one step; steps
# of 8192 pages held the write lock for up to 10 s on a 3.7 GB index.
_STEP_PAGES = 512
_MERGE_PAGES = 500
_STEP_PAUSE_S = 0.02
_DAY_S = 86400


def _pragma(conn, name):
    return int(conn.execute(f"PRAGMA {name}").fetchone()[0])


def _meta_get(conn, key):
    row = conn.execute("SELECT val FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else ""


def _meta_set(conn, key, val):
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta (key, val) VALUES (?, ?)", (key, str(val)))


def _due(stamp, every_s):
    try:
        return time.time() - float(stamp) >= every_s
    except (TypeError, ValueError):
        return True


def _merge_fts(conn, table, deadline):
    """Rewrite an FTS5 index without its deleted rows, one short commit at a
    time. True when finished; an unfinished merge resumes on the next call."""
    key = f"fts_merge:{table}"
    state = _meta_get(conn, key)
    if state != "running":
        if not _due(state, 7 * _DAY_S):
            return True
        # A negative size queues every segment for merging, once.
        with conn:
            conn.execute(f"INSERT INTO {table}({table}, rank) VALUES ('merge', ?)",
                         (-_MERGE_PAGES,))
        _meta_set(conn, key, "running")
    while time.monotonic() < deadline:
        before = conn.total_changes
        with conn:
            conn.execute(f"INSERT INTO {table}({table}, rank) VALUES ('merge', ?)",
                         (_MERGE_PAGES,))
        if conn.total_changes - before < 2:  # documented "nothing left" signal
            _meta_set(conn, key, time.time())
            return True
        time.sleep(_STEP_PAUSE_S)
    return False


def _vacuum_once(conn, db_path, used_bytes, limit_s):
    """Rebuild a database made before ``auto_vacuum`` was on, which also turns
    it on. Readers carry on; writers wait, so it aborts well inside their 30 s
    lock timeout. An abort leaves the file as it was."""
    need = 3 * used_bytes + 256 * MB
    if min(shutil.disk_usage(d).free for d in
           (Path(db_path).parent, tempfile.gettempdir())) < need:
        return False
    # Read the file first, so the time limit is spent rebuilding and not
    # waiting for a cold disk.
    with open(db_path, "rb") as f:
        while f.read(4 * MB):
            pass
    cache = _pragma(conn, "cache_size")
    stop = time.monotonic() + limit_s
    conn.set_progress_handler(lambda: time.monotonic() > stop, 10000)
    try:
        conn.execute("PRAGMA cache_size=-262144")
        conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
        conn.execute("VACUUM")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.set_progress_handler(None, 0)
        conn.execute(f"PRAGMA cache_size={cache}")


def compact_sqlite(conn, db_path, fts_tables=(), min_free=256 * MB,
                   keep_free=64 * MB, budget_s=120.0, vacuum_limit_s=20.0):
    """Return a database's unused space to the disk. Safe while it is in use.

    Needs a ``meta(key, val)`` table. Does nothing until at least ``min_free``
    bytes and a quarter of the file are free (or a large FTS index has not been
    merged for a week). Returns the bytes the database shrank by.
    """
    page = _pragma(conn, "page_size")
    before = _pragma(conn, "page_count")
    if before * page < min_free:
        return 0
    deadline = time.monotonic() + budget_s
    # A list, not a generator: every table gets its turn.
    if not all([_merge_fts(conn, t, deadline) for t in fts_tables]):
        return 0

    count, free = _pragma(conn, "page_count"), _pragma(conn, "freelist_count")
    if free * page < min_free or free * 4 < count:
        return 0
    if _pragma(conn, "auto_vacuum") == 2:
        target = keep_free // page
        while free > target and time.monotonic() < deadline:
            conn.execute(f"PRAGMA incremental_vacuum({min(_STEP_PAGES, free - target)})").fetchall()
            conn.commit()
            left = _pragma(conn, "freelist_count")
            if left >= free:
                break
            free = left
            time.sleep(_STEP_PAUSE_S)
    else:
        if not _due(_meta_get(conn, "vacuum_tried_at"), _DAY_S):
            return 0
        _meta_set(conn, "vacuum_tried_at", time.time())
        if not _vacuum_once(conn, db_path, (count - free) * page, vacuum_limit_s):
            return 0
    # The file itself shrinks at a checkpoint. Do not make writers wait for a
    # slow reader: a later checkpoint finishes the job.
    timeout = _pragma(conn, "busy_timeout")
    try:
        conn.execute("PRAGMA busy_timeout=1000")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    finally:
        conn.execute(f"PRAGMA busy_timeout={timeout}")
    return (before - _pragma(conn, "page_count")) * page
