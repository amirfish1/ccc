# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Which skills and plugins sessions actually used, per day (the Add-ons page).

The session index (ccc_server/session_fts.py) already visits every transcript
once per change. It calls ``scan()`` on the same file and stores the answer in
its own database, so a page view only reads one small table.

What counts as a use:
  claude  a Skill tool call, a typed /command, a plugin's agent or MCP tool
  codex   a tool call that opens a SKILL.md, or an MCP tool
  agy     a file read or command that opens a SKILL.md

Names are stored as ``plugin:skill``, a bare ``skill``, or ``mcp:<server>``.
Work a plugin does from hooks is not visible in a transcript and is not
counted; callers must say so instead of reading zero as "unused".

Stdlib-only leaf module.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime

ENGINES = ("claude", "codex", "agy")
WINDOW_DAYS = 30
DAY_S = 86400
# Sessions indexed before this table existed are read once, newest first. The
# cap keeps that one-off pass small on a machine with gigabytes of history;
# ``coverage()`` reports how far back it reached.
BACKFILL_BYTES = 512 * 1024 * 1024
_BACKFILL_BATCH = 40

# Lines that cannot hold a use are skipped before the JSON decode.
_GATES = {
    "claude": re.compile(rb'"name":\s*"Skill"|<command-name>|mcp__plugin_|"subagent_type"'),
    "codex": re.compile(rb"SKILL\.md|mcp__"),
    "agy": re.compile(rb"SKILL\.md"),
}
_COMMAND_RE = re.compile(r"<command-name>/?([\w.:@-]{1,120})</command-name>")
_SKILL_PATH_RE = re.compile(r"([^\s\"'`\\=(]*)/SKILL\.md")
_CODEX_CACHE_RE = re.compile(r"/plugins/cache/[^/]+/([^/]+)/")
_AGY_PLUGIN_RE = re.compile(r"/config/plugins/([^/]+)/")
_MCP_RE = re.compile(r"\bmcp__([A-Za-z0-9_.-]+?)__[A-Za-z0-9]")
_AGY_TOOLS = ("read_file", "view_file", "run_command")


def _ts(value) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _from_paths(text: str, plugin_re) -> set[str]:
    out = set()
    for match in _SKILL_PATH_RE.finditer(text):
        folder = match.group(1)
        skill = folder.rsplit("/", 1)[-1]
        if not skill or not re.fullmatch(r"[\w.:@-]{1,120}", skill):
            continue
        plugin = plugin_re.search(folder + "/")
        out.add(f"{plugin.group(1)}:{skill}" if plugin else skill)
    return out


def _claude_names(event: dict) -> list[str]:
    content = (event.get("message") or {}).get("content")
    kind = event.get("type")
    names: list[str] = []
    if kind == "assistant" and isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            tool = str(block.get("name") or "")
            args = block.get("input") if isinstance(block.get("input"), dict) else {}
            if tool == "Skill":
                names.append(str(args.get("skill") or ""))
            elif tool.startswith("mcp__plugin_"):
                match = _MCP_RE.match(tool)
                if match:
                    names.append("mcp:" + match.group(1))
            elif ":" in str(args.get("subagent_type") or ""):
                names.append(str(args["subagent_type"]))
    elif kind == "user":
        if isinstance(content, list):
            content = "\n".join(b["text"] for b in content if isinstance(b, dict)
                                and isinstance(b.get("text"), str))
        if isinstance(content, str):
            names += _COMMAND_RE.findall(content)
    return names


def _codex_names(event: dict) -> list[str]:
    payload = event.get("payload")
    if (event.get("type") != "response_item" or not isinstance(payload, dict)
            or payload.get("type") not in ("function_call", "custom_tool_call")):
        return []
    args = payload.get("arguments") or payload.get("input") or ""
    if not isinstance(args, str):
        args = json.dumps(args)
    found = _from_paths(args, _CODEX_CACHE_RE)
    calls = _MCP_RE.findall(str(payload.get("name") or "")) + _MCP_RE.findall(args)
    return sorted(found | {"mcp:" + server for server in calls})


def _agy_names(event: dict) -> list[str]:
    names: set[str] = set()
    for call in event.get("tool_calls") or []:
        if isinstance(call, dict) and call.get("name") in _AGY_TOOLS:
            names |= _from_paths(json.dumps(call.get("args")), _AGY_PLUGIN_RE)
    return sorted(names)


_READERS = {"claude": (_claude_names, "timestamp"), "codex": (_codex_names, "timestamp"),
            "agy": (_agy_names, "created_at")}


def scan(engine: str, path: str) -> dict[tuple[str, int], list]:
    """{(name, utc day): [count, last timestamp]} for one transcript."""
    gate = _GATES.get(engine)
    out: dict[tuple[str, int], list] = {}
    if gate is None:
        return out
    read, stamp = _READERS[engine]
    try:
        with open(path, "rb") as stream:
            for raw in stream:
                if not gate.search(raw):
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                names = [n for n in read(event) if n]
                ts = _ts(event.get(stamp)) if names else 0.0
                if not ts:
                    continue
                for name in names:
                    row = out.setdefault((name[:200], int(ts // DAY_S)), [0, 0.0])
                    row[0] += 1
                    row[1] = max(row[1], ts)
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- storage


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS skill_use (
            sid TEXT, engine TEXT, name TEXT, day INTEGER, n INTEGER, last_ts REAL
        );
        CREATE INDEX IF NOT EXISTS idx_skill_use_sid ON skill_use(sid);
        CREATE INDEX IF NOT EXISTS idx_skill_use_day ON skill_use(day);
        CREATE TABLE IF NOT EXISTS skill_use_meta (k TEXT PRIMARY KEY, v INTEGER);
    """)
    # file_cache.uses: 1 once this transcript's uses are in skill_use.
    if "uses" not in {r[1] for r in conn.execute("PRAGMA table_info(file_cache)")}:
        conn.execute("ALTER TABLE file_cache ADD COLUMN uses INTEGER DEFAULT 0")
    conn.commit()


def delete(conn: sqlite3.Connection, sid: str) -> None:
    conn.execute("DELETE FROM skill_use WHERE sid = ?", (sid,))


def store(conn: sqlite3.Connection, sid: str, engine: str, uses: dict) -> None:
    conn.executemany(
        "INSERT INTO skill_use (sid, engine, name, day, n, last_ts) VALUES (?, ?, ?, ?, ?, ?)",
        [(sid, engine, name, day, n, last) for (name, day), (n, last) in uses.items()])


def _marks() -> str:
    return ",".join("?" for _ in ENGINES)


def backfill(conn: sqlite3.Connection, now: float | None = None) -> int:
    """Read recent transcripts indexed before uses were recorded, newest first,
    until the window or the lifetime byte cap is reached. Background only.
    Returns the number of transcripts read."""
    now = time.time() if now is None else now
    done = 0
    while True:
        spent = (conn.execute("SELECT v FROM skill_use_meta WHERE k = 'backfill_bytes'").fetchone()
                 or (0,))[0]
        rows = conn.execute(
            f"SELECT path, sid, engine, mtime, size FROM file_cache WHERE uses = 0 AND sid != '' "
            f"AND mtime >= ? AND engine IN ({_marks()}) ORDER BY mtime DESC LIMIT ?",
            (now - WINDOW_DAYS * DAY_S, *ENGINES, _BACKFILL_BATCH)).fetchall()
        batch = []
        for row in rows:
            if spent + row[4] > BACKFILL_BYTES:
                break
            spent += row[4]
            batch.append((row, scan(row[2], row[0])))
        if not batch:
            return done
        with conn:
            for (path, sid, engine, mtime, size), uses in batch:
                # A sync may have re-read this file meanwhile; its rows win.
                claimed = conn.execute(
                    "UPDATE file_cache SET uses = 1 WHERE path = ? AND mtime = ? AND size = ? "
                    "AND uses = 0", (path, mtime, size)).rowcount
                if claimed:
                    delete(conn, sid)
                    store(conn, sid, engine, uses)
            conn.execute("INSERT OR REPLACE INTO skill_use_meta (k, v) VALUES ('backfill_bytes', ?)",
                         (spent,))
        done += len(batch)
        if len(batch) < len(rows):
            return done


def coverage(conn: sqlite3.Connection, now: float | None = None) -> float:
    """Every use after this time is recorded. Sessions are read newest first,
    so it is the newest transcript still unread, or the whole window."""
    now = time.time() if now is None else now
    floor = now - WINDOW_DAYS * DAY_S
    row = conn.execute(
        f"SELECT MAX(mtime) FROM file_cache WHERE uses = 0 AND sid != '' AND mtime >= ? "
        f"AND engine IN ({_marks()})", (floor, *ENGINES)).fetchone()
    return max(floor, row[0] or 0.0)


def totals(conn: sqlite3.Connection, now: float | None = None) -> dict[str, dict]:
    """{engine: {name: {sid: (count, last timestamp)}}} for the window."""
    now = time.time() if now is None else now
    out: dict[str, dict] = {engine: {} for engine in ENGINES}
    for engine, name, sid, n, last in conn.execute(
            "SELECT engine, name, sid, SUM(n), MAX(last_ts) FROM skill_use WHERE day >= ? "
            "GROUP BY engine, name, sid", (int(now // DAY_S) - WINDOW_DAYS,)):
        out.setdefault(engine, {}).setdefault(name, {})[sid] = (n, last or 0.0)
    return out


def session_times(conn: sqlite3.Connection, now: float | None = None) -> dict[str, list[float]]:
    """Sorted last-activity times of each engine's sessions in the window."""
    now = time.time() if now is None else now
    out: dict[str, list[float]] = {engine: [] for engine in ENGINES}
    for engine, mtime in conn.execute(
            f"SELECT engine, mtime FROM file_cache WHERE mtime >= ? AND sid != '' "
            f"AND engine IN ({_marks()}) ORDER BY mtime", (now - WINDOW_DAYS * DAY_S, *ENGINES)):
        out[engine].append(mtime)
    return out


def read(db_path, now: float | None = None) -> tuple[dict, float | None, dict]:
    """(totals, coverage, session_times) from the index, read-only.
    ({}, None, {}) before the first index pass has created the tables."""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return {}, None, {}
    try:
        return totals(conn, now), coverage(conn, now), session_times(conn, now)
    except sqlite3.Error:
        return {}, None, {}
    finally:
        conn.close()
