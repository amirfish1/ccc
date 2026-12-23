# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Parallel read-ahead for archive rows the host dropped from its page cache.

SQLite reads one page at a time, so a few thousand scattered rows wait for
the disk a few thousand times. Reading them on several connections first lets
the disk serve those waits together. Only cache state changes: the caller
still runs its own query on its own snapshot.
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3

_WORKERS = 12
_MIN_ITEMS = 64
_COLD_BYTES = 256 << 10
# Touching the last byte of a body also loads its overflow pages.
ROW_BODIES = "SELECT sum(instr(body, char(0))) FROM rows WHERE rowid IN ({marks})"

ROW_ORDER = """
    SELECT sum(length(digest)) FROM rows INDEXED BY rows_sidebar_history
    WHERE variant=? AND position IN ({marks})
"""
# The narrow index a few buckets' members are picked from.
ROW_POSITIONS = """
    SELECT sum(rowid) FROM rows INDEXED BY rows_position
    WHERE variant=? AND position IN ({marks})
"""


def disk_read_bytes():
    """Bytes this thread caused to be read from disk, or None off Linux."""
    try:
        with open("/proc/thread-self/io", encoding="ascii") as f:
            for line in f:
                if line.startswith("read_bytes:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


class ColdReads:
    """Tell a cold page cache from a busy host by this thread's disk reads."""

    def __init__(self):
        self._start = disk_read_bytes()

    def __bool__(self):
        if self._start is None:
            return False
        now = disk_read_bytes()
        return now is not None and now - self._start >= _COLD_BYTES


def read_ahead(con, query, items, params=(), *, each=False):
    """Run an aggregate query over slices of items on separate connections.

    each gives every item its own slice, for a few items of many pages each.
    """
    items = list(items)
    if len(items) < (2 if each else _MIN_ITEMS):
        return
    path = con.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        return
    uri = Path(path).as_uri() + "?mode=ro"
    size = 1 if each else max(16, min(256, -(-len(items) // _WORKERS)))

    def read(start):
        batch = items[start:start + size]
        try:
            reader = sqlite3.connect(uri, uri=True, timeout=0.5)
            try:
                reader.execute(query.format(marks=",".join("?" for _ in batch)),
                               (*params, *batch)).fetchone()
            finally:
                reader.close()
        except sqlite3.Error:
            pass  # the caller's own query reads whatever is still missing

    with ThreadPoolExecutor(_WORKERS, thread_name_prefix="archive-read-ahead") as pool:
        list(pool.map(read, range(0, len(items), size)))
