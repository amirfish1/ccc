# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Optional packed list projections of published cold archive rows."""

from collections import defaultdict
import hashlib
import json
import sqlite3
import zlib

from ccc_server.archive_list_replay import pack_row_layouts
from ccc_server.archive_read_ahead import ROW_BODIES, ROW_ORDER, ROW_POSITIONS, read_ahead
from ccc_server.sqlite_batch import fetch_rows


_BUCKETS = 128
MAX_INCREMENTAL_CHANGES = _BUCKETS
_PAGE_MAX_BYTES = 4 << 20
_ORDER_BATCH_ITEMS = 32768
_MAX_UNPACKED_ROWS = 1024
_UNPACKED_QUERY_ROWS = 64
_UNPACKED_BATCH_BODY_LIMIT = 32 << 10
_DEFERRED_COLD_BUCKET = -1
# Above this, one pass over the wide index beats a row lookup per bucket member.
_MAX_POINT_BUCKETS = 8
_MAX_DEFERRED_COLD_ROWS = _BUCKETS
_MAX_DEFERRED_COLD_BODY = 16 << 10
_MAX_DEFERRED_COLD_BYTES = 512 << 10
# Past one page, rows are folded into this many buckets per publication. The
# rest wait on more pages of the same size, up to this many pages' worth.
_MAX_FOLDED_BUCKETS = 4
_MAX_DEFERRED_OVERFLOW = 4
# A page closes on its row count or within one body of its byte limit.
_MAX_DEFERRED_PAGES = 2 * _MAX_DEFERRED_OVERFLOW + 1


# Finding one page compares, and so loads, whole payloads on its way.
_PAGE_BODIES = "SELECT sum(length(payload)) FROM sidebar_pages WHERE variant=? AND bucket IN ({marks})"


class StoredRow(dict):
    """A cold sidebar projection with the canonical lane fallback."""

    __slots__ = ("cwd",)

    def __init__(self, fields, values, cwd):
        super().__init__(zip(fields, values))
        self.cwd = cwd

    def copy(self):
        # Copy the dict directly. Lifecycle overlays may update thousands of
        # packed rows, and rebuilding each one from zipped fields is costly.
        clone = StoredRow.__new__(StoredRow)
        clone.update(self)
        clone.cwd = self.cwd
        return clone


def setup(con):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS sidebar_page_generation (
            variant TEXT PRIMARY KEY, cached_at REAL NOT NULL, version TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sidebar_pages (
            variant TEXT NOT NULL, bucket INTEGER NOT NULL, version TEXT NOT NULL,
            fingerprint BLOB NOT NULL, payload BLOB NOT NULL,
            PRIMARY KEY(variant, bucket)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS sidebar_page_hot_basis (
            variant TEXT PRIMARY KEY, cached_at REAL NOT NULL,
            version TEXT NOT NULL, rowids TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS sidebar_page_insert
        AFTER INSERT ON rows BEGIN
            DELETE FROM sidebar_page_generation WHERE variant=NEW.variant;
        END;
        CREATE TRIGGER IF NOT EXISTS sidebar_page_update
        AFTER UPDATE OF variant, identity, body, digest ON rows BEGIN
            DELETE FROM sidebar_page_generation WHERE variant=OLD.variant OR variant=NEW.variant;
            DELETE FROM sidebar_pages WHERE variant=OLD.variant AND bucket=OLD.rowid%128;
        END;
        CREATE TRIGGER IF NOT EXISTS sidebar_page_delete
        AFTER DELETE ON rows BEGIN
            DELETE FROM sidebar_page_generation WHERE variant=OLD.variant;
        END;
    """)


def _digest(records):
    return hashlib.sha256(json.dumps(records, separators=(",", ":")).encode()).digest()


def _build_bucket(con, group, project):
    rowids = [rowid for _, rowid, _ in group]
    metadata = []
    projections = []
    fields_by_shape = {}
    for identity, body in _stored_bodies(con, rowids):
        row = json.loads(body)
        if not isinstance(row, dict):
            continue
        sid = row.get("session_id") or row.get("id")
        if not isinstance(sid, str) or not sid or sid.startswith("#"):
            continue
        cwd = row.get("cwd")
        # Live sidecars still decide the final values. Keep the last
        # published values so matching rows can be borrowed without copying.
        row.setdefault("archived", False)
        row.setdefault("trashed", False)
        row.setdefault("all_lane_override", "")
        try:
            output = project(row, fields_by_shape)
        except (TypeError, ValueError, OverflowError):
            continue
        projections.append(output)
        metadata.append((identity, cwd))
    layouts, packed = pack_row_layouts(projections)
    entries = [(identity, layout, values, cwd)
               for (layout, values), (identity, cwd) in zip(packed, metadata)]
    data = json.dumps((layouts, entries), separators=(",", ":")).encode()
    return zlib.compress(data, 1) if len(data) <= _PAGE_MAX_BYTES else None


def _positions(con, key):
    last, = con.execute("SELECT MAX(position) FROM rows WHERE variant=?", (key,)).fetchone()
    return range((last or 0) + 1)


def _bucket_rows(con, params, bucket_filter, excluded, cold=False):
    """Read a few buckets' cold members without a pass over the wide index."""
    if cold:
        read_ahead(con, ROW_POSITIONS, _positions(con, params[0]), params[:1])
    rowids = [rowid for rowid, in con.execute(
        "SELECT rowid FROM rows INDEXED BY rows_position WHERE variant=?" + bucket_filter, params,
    ) if rowid not in excluded]
    rowids.sort()
    if cold:
        # A dirty bucket is repacked from these same rows' bodies.
        read_ahead(con, ROW_BODIES, rowids)
    for start in range(0, len(rowids), 256):
        batch = rowids[start:start + 256]
        marks = ",".join("?" for _ in batch)
        yield from con.execute(
            f"SELECT identity,rowid,digest FROM rows WHERE rowid IN ({marks}) ORDER BY rowid", batch)


def _stored_bodies(con, rowids):
    for start in range(0, len(rowids), 256):
        batch = rowids[start:start + 256]
        marks = ",".join("?" for _ in batch)
        yield from con.execute(
            f"SELECT identity,body FROM rows WHERE rowid IN ({marks}) ORDER BY rowid", batch)


def _defer_cooled(con, cooled, repacked, cold=False):
    """Group the cooled rows that can wait on small pages of their own.

    The others go to their buckets, which are added to repacked. Emptying a
    full page at once repacked most of the archive in a single refresh
    (CCC-1011), so it is emptied a few buckets per publication.
    """
    waiting = defaultdict(list)
    count = total = 0
    rowids = sorted(cooled)
    if cold:
        read_ahead(con, ROW_BODIES, rowids)
    for start in range(0, len(rowids), 256):
        batch = rowids[start:start + 256]
        marks = ",".join("?" for _ in batch)
        for rowid, rid, digest, size in con.execute(
            f"""SELECT rowid,identity,digest,length(CAST(body AS BLOB))
                FROM rows WHERE rowid IN ({marks}) ORDER BY rowid""", batch,
        ):
            if size > _MAX_DEFERRED_COLD_BODY:
                repacked.add(rowid % _BUCKETS)
            else:
                waiting[rowid % _BUCKETS].append((rid, rowid, digest, size))
                count += 1
                total += size
    def fullness():
        return max(count / _MAX_DEFERRED_COLD_ROWS, total / _MAX_DEFERRED_COLD_BYTES)

    def fold(bucket):
        nonlocal count, total
        rows = waiting.pop(bucket)
        count -= len(rows)
        total -= sum(row[3] for row in rows)

    for bucket in repacked & waiting.keys():
        fold(bucket)
    if fullness() > 1:
        fullest = sorted(waiting, key=lambda bucket: (-len(waiting[bucket]), bucket))
        for folded, bucket in enumerate(fullest):
            if folded >= _MAX_FOLDED_BUCKETS and fullness() <= _MAX_DEFERRED_OVERFLOW:
                break
            repacked.add(bucket)
            fold(bucket)
    pages = []
    room = 0
    for rid, rowid, digest, size in sorted(
            (row for rows in waiting.values() for row in rows), key=lambda row: row[1]):
        if not pages or len(pages[-1]) >= _MAX_DEFERRED_COLD_ROWS or size > room:
            pages.append([])
            room = _MAX_DEFERRED_COLD_BYTES
        pages[-1].append((rid, rowid, digest))
        room -= size
    return {_DEFERRED_COLD_BUCKET - index: page for index, page in enumerate(pages)}


def hot_basis(con, key, cached_at, version):
    """Read the row IDs excluded from the previously published pages."""
    record = con.execute("""
        SELECT b.rowids FROM sidebar_page_hot_basis b
        JOIN sidebar_page_generation g USING (variant, cached_at, version)
        WHERE b.variant=? AND b.cached_at=? AND b.version=?
    """, (key, cached_at, version)).fetchone()
    if not record:
        return None
    try:
        return set(json.loads(record[0]))
    except (TypeError, ValueError):
        return None


def publish(con, key, cached_at, version, hot_ids, project, *,
            hot_rowids=None, previous_hot=None, previous_changed=(), inserted=(), cold=False):
    """Repack buckets affected by changed bodies or hot membership.

    Hot rows are named by row ID when hot_rowids is given, else by hot_ids.
    The prior basis includes the rows held in the small cooled pages.
    When cold, member rows are read in parallel before they are repacked.
    """
    buckets = range(_BUCKETS)
    params = (key,)
    bucket_filter = ""
    deferred = {}
    excluded = hot_rowids
    if previous_hot is not None:
        # Rows crossing the age cutoff can dirty many otherwise
        # unchanged pages. Pack small cooled rows together with fixed count
        # and byte bounds. The byte budget admits more small rows without
        # increasing the maximum amount of raw data on this page.
        changed = set(previous_changed) | set(inserted)
        cooled = (previous_hot - hot_rowids) - changed
        # Replaced hot rows often acquire a new rowid. Neither end of a hot
        # replacement was in a cold page, so it does not dirty a bucket.
        dirty = (hot_rowids - previous_hot) - changed
        dirty.update(set(previous_changed) - previous_hot)
        dirty.update(set(inserted) - hot_rowids)
        repacked = {rowid % _BUCKETS for rowid in dirty}
        deferred = _defer_cooled(con, cooled, repacked, cold)
        excluded = hot_rowids | {rowid for page in deferred.values() for _, rowid, _ in page}
        buckets = sorted(repacked)
        if buckets:
            marks = ",".join("?" for _ in buckets)
            bucket_filter = f" AND rowid%{_BUCKETS} IN ({marks})"
            params = (key, *buckets)

    groups = defaultdict(list, deferred)
    deferred_ids = {rid for page in deferred.values() for rid, _, _ in page}
    point_read = previous_hot is not None and len(buckets) <= _MAX_POINT_BUCKETS
    if cold and buckets and not point_read:
        read_ahead(con, ROW_ORDER, _positions(con, key), (key,))
    if buckets:
        for rid, rowid, digest in (
            _bucket_rows(con, params, bucket_filter, excluded, cold) if point_read else con.execute(
                "SELECT identity,rowid,digest FROM rows WHERE variant=?"
                + bucket_filter + " ORDER BY rowid", params)
        ):
            hot = rid in hot_ids if hot_rowids is None else rowid in hot_rowids
            if not hot and rid not in deferred_ids:
                groups[rowid % _BUCKETS].append((rid, rowid, digest))

    pages_sql = "SELECT bucket,fingerprint FROM sidebar_pages WHERE variant=? AND version=?"
    if point_read:
        # Stepping this table reads whole payloads, so name the pages needed.
        if cold:
            read_ahead(con, _PAGE_BODIES, (_DEFERRED_COLD_BUCKET, *buckets), (key,), each=True)
        wanted = (*range(_DEFERRED_COLD_BUCKET, _DEFERRED_COLD_BUCKET - _MAX_DEFERRED_PAGES, -1),
                  *buckets)
        marks = ",".join("?" for _ in wanted)
        previous = dict(con.execute(
            pages_sql + f" AND bucket IN ({marks})", (key, version, *wanted)))
    else:
        if cold:
            read_ahead(con, _PAGE_BODIES, range(_DEFERRED_COLD_BUCKET, _BUCKETS), (key,))
        previous = dict(con.execute(pages_sql, (key, version)))
    if cold and not point_read:
        read_ahead(con, ROW_BODIES, sorted(
            rowid for bucket, group in groups.items()
            if previous.get(bucket) != _digest(group) for _, rowid, _ in group))
    for bucket, group in groups.items():
        fingerprint = _digest(group)
        if previous.get(bucket) == fingerprint:
            continue
        payload = _build_bucket(con, group, project)
        if payload is None:
            con.execute("DELETE FROM sidebar_page_generation WHERE variant=?", (key,))
            return
        con.execute("INSERT OR REPLACE INTO sidebar_pages VALUES (?,?,?,?,?)",
                    (key, bucket, version, fingerprint, payload))
    for bucket in buckets:
        if bucket not in groups:
            con.execute("DELETE FROM sidebar_pages WHERE variant=? AND bucket=?", (key, bucket))
    for bucket in previous:
        if bucket < 0 and bucket not in deferred:
            con.execute("DELETE FROM sidebar_pages WHERE variant=? AND bucket=?", (key, bucket))
    if excluded is None:
        con.execute("DELETE FROM sidebar_page_hot_basis WHERE variant=?", (key,))
    else:
        con.execute("INSERT OR REPLACE INTO sidebar_page_hot_basis VALUES (?,?,?,?)",
                    (key, cached_at, version,
                     json.dumps(sorted(excluded), separators=(",", ":"))))
    con.execute("INSERT OR REPLACE INTO sidebar_page_generation VALUES (?,?,?)",
                (key, cached_at, version))


def _decode_page(payload):
    decoder = zlib.decompressobj()
    data = decoder.decompress(payload, _PAGE_MAX_BYTES + 1)
    if not decoder.eof or len(data) > _PAGE_MAX_BYTES:
        raise ValueError("invalid sidebar page size")
    layouts, entries = json.loads(data)
    rows = {rid: StoredRow(layouts[shape], fields, cwd)
            for rid, shape, fields, cwd in entries}
    return len(data) * 4 + len(entries) * 224 + len(payload), rows


def _ordered_identities(con, key):
    sql = "SELECT identity FROM rows WHERE variant=? ORDER BY position,rowid"
    # Moving the canonical order out of SQLite one row at a time yields the
    # GIL at each step. Read it in bounded batches; the caller's transaction
    # keeps them on one snapshot.
    identities = []
    try:
        while True:
            encoded, = con.execute(
                f"SELECT json_group_array(identity) FROM ({sql} LIMIT ? OFFSET ?)",
                (key, _ORDER_BATCH_ITEMS, len(identities)),
            ).fetchone()
            batch = json.loads(encoded)
            identities += batch
            if len(batch) < _ORDER_BATCH_ITEMS:
                return identities
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such function: json_group_array":
            raise
    return [rid for rid, in con.execute(sql, (key,))]


def _unpacked_bodies(con, key, missing, check_client):
    for start in range(0, len(missing), _UNPACKED_QUERY_ROWS):
        if check_client is not None:
            check_client()
        batch = missing[start:start + _UNPACKED_QUERY_ROWS]
        marks = ",".join("?" for _ in batch)
        # Batch the small bodies to avoid releasing the GIL at every SQLite
        # row. Read large bodies individually to bound the aggregate buffer.
        records = fetch_rows(
            con, f"""SELECT identity, CASE
                WHEN length(CAST(body AS BLOB)) <= ? THEN body END AS body
                FROM rows WHERE variant=? AND identity IN ({marks})""",
            (_UNPACKED_BATCH_BODY_LIMIT, key, *batch), ("identity", "body"))
        for rid, body in records:
            if body is None:
                if check_client is not None:
                    check_client()
                body, = con.execute(
                    "SELECT body FROM rows WHERE variant=? AND identity=?", (key, rid)
                ).fetchone()
            yield rid, body


def read(con, key, cached_at, version, current, max_bytes, page_cache, *, check_client=None):
    """Load a current projection, borrowing read-only rows from recent pages."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='sidebar_page_generation'").fetchone():
        return None
    if not con.execute("""
        SELECT 1 FROM sidebar_page_generation WHERE variant=? AND cached_at=? AND version=?
    """, (key, cached_at, version)).fetchone():
        return None

    decoded, pages = {}, {}
    weight = 0
    try:
        for payload, in con.execute(
            "SELECT payload FROM sidebar_pages WHERE variant=? AND version=?", (key, version),
        ):
            if check_client is not None:
                check_client()
            # A peer publication can invalidate the ordered layout while
            # leaving most pages byte-identical. Validate the new generation
            # and order in this transaction even when reusing decoded rows.
            page = page_cache.get(payload)
            if page is None:
                page = _decode_page(payload)
            size, page_rows = page
            weight += size
            if weight > max_bytes:
                return None
            pages[payload] = page
            decoded.update(page_rows)
    except (IndexError, TypeError, ValueError, zlib.error):
        return None

    ordered = _ordered_identities(con, key)
    missing = [rid for rid in ordered if rid not in current and rid not in decoded]
    # A stale publication after restart can have hundreds of formerly hot
    # rows. Recover them within the byte budget without unpacking the rest
    # of the archive or exceeding SQLite's older parameter limit.
    if len(missing) > _MAX_UNPACKED_ROWS:
        return None
    for rid, body in _unpacked_bodies(con, key, missing, check_client):
        weight += 4 * len(body) + 224 + 4 * len(rid)
        if weight > max_bytes:
            return None
        decoded[rid] = json.loads(body)
    layout = []
    rows = []
    for rid in ordered:
        hot = current.pop(rid, None)
        stored = None if hot is not None else decoded[rid]
        layout.append((rid, stored))
        rows.append(hot if hot is not None else stored)
    rows.extend(current.values())
    page_cache.clear()
    page_cache.update(pages)
    return rows, layout
