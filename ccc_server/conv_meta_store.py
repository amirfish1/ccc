# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Path-keyed persistence for rebuildable transcript metadata."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3


def database_path(legacy):
    legacy = Path(legacy)
    return legacy.with_suffix(".sqlite3" if legacy.suffix != ".sqlite3" else ".rows.sqlite3")


def open_reader(legacy):
    return sqlite3.connect(database_path(legacy).resolve().as_uri() + "?mode=ro",
                           uri=True, timeout=0.5, check_same_thread=False)


def ready(conn, version):
    return conn.execute("SELECT version FROM initialized WHERE version=?", (version,)).fetchone()


# CCC-962: full worker prompts made these two fields 387 of the store's
# 460 MB, and decoding them was most of the 2.5 s the dashboard spends
# loading this store before it accepts requests. Readers show at most 200
# characters. The JSON-verdict check (_session_state_from_tail_meta) can
# match anywhere in the prompt, so a cut prompt carries its answer as
# ``last_prompt_json_verdict``, computed from the full text.
TEXT_FIELD_CAP = 1200
TEXT_FIELDS = ("last_prompt", "first_message")
_ELISION = "\n…\n"
JSON_ONLY_RE = re.compile(r"\b(?:return|output|respond)\s+only\s+(?:an?\s+|the\s+)?JSON\b", re.I)
VERDICT_RE = re.compile(r"\b(?:verdict|classification|assessment)\b", re.I)


def prompt_requests_json_verdict(prompt):
    return bool(prompt) and bool(JSON_ONLY_RE.search(prompt)) and bool(VERDICT_RE.search(prompt))


def is_compacted_text(value):
    half = TEXT_FIELD_CAP // 2
    return (isinstance(value, str) and len(value) == TEXT_FIELD_CAP + len(_ELISION)
            and value[half:half + len(_ELISION)] == _ELISION)


def meta_requests_json_verdict(meta):
    """Verdict check for a meta whose prompt may have been cut (CCC-962).

    The stored flag only describes the prompt it was computed from: a later
    parse can replace ``last_prompt`` with a new, full prompt."""
    prompt = meta.get("last_prompt") or ""
    flag = meta.get("last_prompt_json_verdict")
    if flag is not None and is_compacted_text(prompt):
        return bool(flag)
    return prompt_requests_json_verdict(prompt)


def compact_text(value):
    if not isinstance(value, str) or len(value) <= TEXT_FIELD_CAP or is_compacted_text(value):
        return value
    half = TEXT_FIELD_CAP // 2
    return value[:half] + _ELISION + value[-half:]


def compacted(meta):
    """``meta`` with long prompt fields cut to head and tail (a copy if cut)."""
    if not isinstance(meta, dict):
        return meta
    long_fields = [f for f in TEXT_FIELDS
                   if isinstance(meta.get(f), str) and len(meta[f]) > TEXT_FIELD_CAP
                   and not is_compacted_text(meta[f])]
    if not long_fields:
        return meta
    out = dict(meta)
    if "last_prompt" in long_fields:
        out["last_prompt_json_verdict"] = prompt_requests_json_verdict(meta["last_prompt"])
    for field in long_fields:
        out[field] = compact_text(out[field])
    return out


def _encode(meta):
    return json.dumps(compacted(meta), separators=(",", ":"))


def decode(body):
    # Never compact here: the verdict regexes over every full prompt took a
    # 2.5 s load to 10 s. save() and compact_stored() shrink stored rows.
    meta = json.loads(body)
    if isinstance(meta.get("cache_key"), list):
        meta["cache_key"] = tuple(meta["cache_key"])
    return meta


def compact_stored(legacy, version, *, batch=200, min_chars=None, pause=None):
    """Rewrite stored rows whose prompt fields exceed the cap; return the count.

    Compare-and-swap on the old body, so a concurrent save always wins.
    """
    database = database_path(legacy)
    if not database.exists():
        return 0
    threshold = TEXT_FIELD_CAP + 64 if min_chars is None else min_chars
    done = 0
    with closing(sqlite3.connect(database, timeout=1)) as conn:
        last = ""
        while True:
            rows = conn.execute(
                "SELECT path, body FROM metadata WHERE version=? AND path>? AND length(body)>?"
                " ORDER BY path LIMIT ?", (version, last, threshold, batch)).fetchall()
            if not rows:
                return done
            updates = []
            for path, body in rows:
                last = path
                try:
                    meta = json.loads(body)
                except ValueError:
                    continue
                small = compacted(meta)
                if small is not meta:
                    updates.append((_encode(small), version, path, body))
            if updates:
                try:
                    with conn:
                        cur = conn.executemany(
                            "UPDATE metadata SET body=? WHERE version=? AND path=? AND body=?", updates)
                        done += cur.rowcount
                except sqlite3.OperationalError:
                    pass  # Busy writer: the next pass picks these rows up.
            if pause is not None:
                pause()


# CCC-965: the CCC-962 compaction left 350 MB of free pages in a 512 MB
# file, and the live rows scattered through them. A cold boot load then
# took 23.7 s (73k scattered page reads); after VACUUM, 1.3 s.
VACUUM_MIN_FREE_SHARE = 0.5
VACUUM_MIN_FREE_BYTES = 32 << 20


def vacuum_if_sparse(legacy, *, warm=None, timeout=1):
    """VACUUM the store when most of the file is free pages.

    Returns (before_bytes, after_bytes) when it ran, else None. ``warm`` is
    called with the database path first: reading the file sequentially makes
    VACUUM take ~2 s instead of ~24 s of scattered cold reads, and that is
    how long it holds the write lock. Saves that meet the lock keep their
    paths dirty and retry. Raises sqlite3.OperationalError if busy.
    """
    database = database_path(legacy)
    if not database.exists():
        return None
    with closing(sqlite3.connect(database, timeout=timeout)) as conn:
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
        if not pages or free / pages < VACUUM_MIN_FREE_SHARE or free * page_size < VACUUM_MIN_FREE_BYTES:
            return None
        before = pages * page_size
        if warm is not None:
            warm(database)
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        after = conn.execute("PRAGMA page_count").fetchone()[0] * page_size
    return before, after


def get(conn, version, transcript_path):
    found = conn.execute("SELECT body FROM metadata WHERE version=? AND path=?",
                         (version, transcript_path)).fetchone()
    return decode(found[0]) if found else None


def lineage_ready(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lineage'"
    ).fetchone() is not None


def get_lineage(conn, version, transcript_path):
    found = conn.execute("SELECT body FROM lineage WHERE version=? AND path=?",
                         (version, transcript_path)).fetchone()
    return json.loads(found[0]) if found else None


def entries(conn, version):
    for path, body in conn.execute("SELECT path,body FROM metadata WHERE version=?", (version,)):
        yield path, decode(body)


def title_entries(conn, version):
    """Read only the metadata fields the detached sidebar title pass uses."""
    try:
        # Python-written legacy bodies may contain non-standard floats.
        # Leave them to the existing decoder when SQLite would reject them.
        rows = conn.execute("""
            SELECT path, CASE WHEN json_valid(body) THEN json_object(
                'custom_title', body -> '$.custom_title',
                'agent_name', body -> '$.agent_name',
                'ai_title', body -> '$.ai_title'
            ) ELSE body END
            FROM metadata WHERE version=?
        """, (version,))
    except sqlite3.OperationalError as exc:
        message = str(exc).lower()
        if not (message.startswith("no such function: ") or message == 'near ">": syntax error'):
            raise
        return entries(conn, version)
    return ((path, decode(body)) for path, body in rows)


LOAD_BATCH = 500


def load(conn, version):
    """Decode every row, a batch per json.loads call.

    CCC-981: SQLite gives up the GIL on every row, so decoding between rows
    let busy boot threads in ~28,000 times. Batches also share key strings.
    Much larger batches were slower (one huge joined string).
    """
    out = {}
    cursor = conn.execute("SELECT path,body FROM metadata WHERE version=?", (version,))
    while rows := cursor.fetchmany(LOAD_BATCH):
        metas = json.loads("[" + ",".join([body for _path, body in rows]) + "]")
        if len(metas) != len(rows):
            raise ValueError("malformed metadata row")
        for (path, _body), meta in zip(rows, metas):
            if isinstance(meta.get("cache_key"), list):
                meta["cache_key"] = tuple(meta["cache_key"])
            out[path] = meta
    return out


def save(legacy, version, entries, *, migration=False, legacy_lineage=None):
    database = database_path(legacy)
    database.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(database, os.O_CREAT | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(database, timeout=1)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS initialized (version INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS metadata (
                version INTEGER NOT NULL, path TEXT NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY (version, path)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS lineage (
                version INTEGER NOT NULL, path TEXT NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY (version, path)
            ) WITHOUT ROWID;
        """)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if migration and ready(conn, version):
                return
            conn.executemany("""
                INSERT OR REPLACE INTO metadata VALUES(?,?,?)
            """, ((version, path, _encode(meta))
                  for path, meta in entries.items() if meta is not None))
            conn.executemany("DELETE FROM metadata WHERE version=? AND path=?",
                             ((version, path) for path, meta in entries.items() if meta is None))
            conn.executemany("INSERT OR IGNORE INTO lineage VALUES(?,?,?)", (
                (version, path, json.dumps(head, separators=(",", ":")))
                for path, head in (legacy_lineage or {}).items()
            ))
            conn.executemany("INSERT OR REPLACE INTO lineage VALUES(?,?,?)", (
                (version, path, json.dumps(meta["lineage_head"], separators=(",", ":")))
                for path, meta in entries.items() if meta and isinstance(meta.get("lineage_head"), dict)
            ))
            conn.executemany("DELETE FROM lineage WHERE version=? AND path=?",
                             ((version, path) for path, meta in entries.items() if meta is None))
            conn.execute("INSERT OR IGNORE INTO initialized VALUES(?)", (version,))
