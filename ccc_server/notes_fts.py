# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Full-text index of the notes people and agents already wrote down.

Session and ticket search finds *where something was discussed*. The settled
answer usually lives in a short note instead, and each kind of note was only
visible from the folder it was written in. This indexes them together for
`ccc recall` and `ccc decisions`:

- ``memory``    every project's auto-memory notes (~/.claude/projects/*/memory)
- ``learnings`` WatchTower queue learnings (~/.watchtower/learnings)
- ``tracker``   dashboard apps whose data.json holds a plan or checklist
- ``decision``  choices recorded with the decision desk; reversed ones are dropped
- ``doc``       extra globs from ~/.claude/command-center/notes-sources.json:
                {"globs": ["~/notes/**/*.md"],
                 "aliases": [["widget", "wdg"]],
                 "daily": ["~/notes/daily/*.md"]}
                Words in one alias group find each other.
- ``daily``     automatic day summaries, from "daily" in the same file. They
                repeat what better notes say, so they never take a note's
                place: the best one is added after the results.

Cost rules (CLAUDE.md performance gates): a search lists and stats the source
files, reads only those whose (mtime, size) moved, and never opens a
transcript or spawns a process. The index is derived; deleting it is safe.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

_SYNC_MIN_INTERVAL_S = 10.0
_CHUNK_CHARS = 1100
_MAX_FILE_BYTES = 2_000_000
_SCHEMA_VERSION = "4"
_CLOSE_MATCH = 0.75  # share of the file's best score a newer passage needs to lead it

_DAILY_MATCH = 0.5  # share of the query's words a day summary must mention to be added

_lock = threading.Lock()
_last_sync: dict[tuple[str, str | None], float] = {}

_STOPWORDS = frozenset("""
    a about all also am an and any are as at be been but by can could did do does
    doing for from get got had has have he her him his how i if in into is it its
    just me my need no not now of on or our out please she should so still tell
    that the their them then there these they this those to up us use was we were
    what when where which who why will with would you your
""".split())


# ── where the notes are ──────────────────────────────────────────────────────

def _home() -> Path:
    return Path(os.environ.get("CCC_NOTES_HOME") or Path.home())


def _ccc_dir() -> Path:
    return _home() / ".claude" / "command-center"


def _get_db_path() -> Path:
    # The format is in the name: a CLI and a dashboard on different versions
    # would otherwise take turns rebuilding one shared index on every search.
    name = f"notes_fts.v{_SCHEMA_VERSION}.sqlite"
    env = os.environ.get("CCC_NOTES_FTS_DB")
    if env:
        return Path(env)
    sfts = os.environ.get("CCC_SESSION_FTS_DB")  # keep beside a redirected session index
    if sfts:
        return Path(sfts).parent / name
    return _ccc_dir() / name


def _projects_dir() -> Path:
    return Path(os.environ.get("CCC_PROJECTS_ROOT") or _home() / ".claude" / "projects")


def _learnings_dir() -> Path:
    return Path(os.environ.get("WATCHTOWER_LEARNINGS_DIR")
                or _home() / ".watchtower" / "learnings")


def _desk_log() -> Path:
    base = os.environ.get("DECISION_DESK_DIR")
    return (Path(base) if base else _home() / ".local" / "state" / "decision-desk") / "decisions.jsonl"


def _config_path() -> Path:
    return Path(os.environ.get("CCC_NOTES_SOURCES") or _ccc_dir() / "notes-sources.json")


def _config(key: str) -> list:
    try:
        value = json.loads(_config_path().read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError):
        return []
    return value if isinstance(value, list) else []


def _extra_globs(key: str = "globs") -> list[str]:
    return [os.path.expanduser(g) for g in _config(key) if isinstance(g, str)]


def _aliases() -> dict[str, list[str]]:
    groups = [[str(w).lower() for w in g] for g in _config("aliases") if isinstance(g, list)]
    return {w: [o for o in g if o != w] for g in groups for w in g}


def source_files(decision_path: str | None = None) -> dict[str, tuple[str, float, int]]:
    """{path: (kind, mtime, size)} for every note file on this machine."""
    out: dict[str, tuple[str, float, int]] = {}

    def add(kind, paths):
        for p in paths:
            p = str(p)
            if p in out:
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            if 0 < st.st_size and (kind == "decision" or st.st_size <= _MAX_FILE_BYTES):
                out[p] = (kind, st.st_mtime, st.st_size)

    if decision_path is not None:
        add("decision", [decision_path])
        return out

    add("memory", (p for p in _projects_dir().glob("*/memory/*.md") if p.name != "MEMORY.md"))
    add("learnings", _learnings_dir().glob("*.md"))
    add("tracker", (_ccc_dir() / "apps").glob("*/data.json"))
    add("decision", [_desk_log()])
    for kind, key in (("daily", "daily"), ("doc", "globs")):  # a file in both is a day summary
        for g in _extra_globs(key):
            add(kind, (p for p in glob.iglob(g, recursive=True) if os.path.isfile(p)))
    return out


# ── turning a file into dated chunks ─────────────────────────────────────────

_FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
_FRONT_LINE_RE = re.compile(r"^[ \t]*([A-Za-z_]+):[ \t]*(\S.*?)[ \t]*$", re.M)
_DATE_RE = re.compile(r"\b(20\d\d-[01]\d-[0-3]\d)(?!\d)")
_MONTH_DAY_RE = re.compile(  # "Dec 15", "December 15, 2026"
    r"\b(?:(Jan)(?:uary)?|(Feb)(?:ruary)?|(Mar)(?:ch)?|(Apr)(?:il)?|(May)|(June?)|(July?)|(Aug)(?:ust)?"
    r"|(Sep)(?:t(?:ember)?)?|(Oct)(?:ober)?|(Nov)(?:ember)?|(Dec)(?:ember)?)\.? (\d{1,2})\b(?!:\d)(?:,? (20\d\d)\b)?")


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _latest_date(text: str, today: str) -> str:
    """Newest past date written in the text; a future one is a plan, not an age.
    A day without a year is read as its most recent occurrence only within the
    last six months: "Dec 28" written just before the day is a plan too."""
    found = _DATE_RE.findall(text)
    for *months, day, year in _MONTH_DAY_RE.findall(text):
        if not 1 <= int(day) <= 31:
            continue
        rest = f"-{next(i for i, m in enumerate(months, 1) if m):02d}-{int(day):02d}"
        if year or today[:4] + rest <= today:
            found.append((year or today[:4]) + rest)
        elif int(today[5:7]) + 12 - int(rest[1:3]) <= 6:
            found.append(str(int(today[:4]) - 1) + rest)
    return max((d for d in found if d <= today), default="")


def _split_long(text: str) -> list[str]:
    """Pack lines into pieces of about _CHUNK_CHARS, never cutting a line
    unless that single line is longer than a piece."""
    out, cur = [], ""
    for line in text.splitlines():
        while len(line) > 2 * _CHUNK_CHARS:
            cut = line.rfind(". ", 0, _CHUNK_CHARS) + 1 or _CHUNK_CHARS
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:cut])
            line = line[cut:].lstrip()
        if cur and len(cur) + len(line) > _CHUNK_CHARS:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return [c.strip() for c in out if c.strip()]


def _markdown_chunks(path: str, text: str, mtime: float) -> list[tuple[str, str, str]]:
    today = _day(time.time())
    front: dict[str, str] = {}
    m = _FRONT_RE.match(text)
    if m:
        front = {k.lower(): v.strip("\"'") for k, v in _FRONT_LINE_RE.findall(m.group(1))}
        text = text[m.end():]
    name = front.get("title") or front.get("name") or Path(path).stem
    about = front.get("description", "")
    stated = ""
    for key in ("reviewed", "updated", "modified", "date"):
        stated = _latest_date(front.get(key, ""), today)
        if stated:
            break
    out = []
    heading, body = "", []

    def flush():
        for piece in _split_long("\n".join(body)):
            title = f"{name} › {heading}" if heading and heading != name else name
            out.append((title, piece, stated or _latest_date(piece, today) or _day(mtime)))

    fenced = False
    for line in text.splitlines():
        fenced ^= line.lstrip().startswith("```")
        if not fenced and re.match(r"#{1,4} ", line):
            flush()
            heading, body = line.lstrip("# ").strip(), []
        else:
            body.append(line)
    flush()
    if about:  # the one-line summary a note's author wrote for exactly this purpose
        if out and len(out) == 1:
            t, b, d = out[0]
            out[0] = (t, f"{about}\n{b}", d)
        else:
            out.insert(0, (name, about, stated or _day(mtime)))
    return out


def _leaves(x) -> list[str]:
    if isinstance(x, dict):
        return [s for v in x.values() for s in _leaves(v)]
    if isinstance(x, list):
        return [s for v in x for s in _leaves(v)]
    return [x] if isinstance(x, str) and x.strip() else []


def _tracker_chunks(path: str, text: str, mtime: float) -> list[tuple[str, str, str]]:
    data = json.loads(text)
    if not isinstance(data, dict) or not ({"plan", "checklist"} & data.keys()):
        return []  # a generated dashboard feed, not a hand-kept project tracker
    today, app, out = _day(time.time()), Path(path).parent.name, []
    for section, value in data.items():
        for item in value if isinstance(value, list) else [value]:
            words = _leaves(item)
            if not words or (not isinstance(item, (dict, list)) and len(words[0]) < 25):
                continue
            head = next((str(item[k]) for k in ("title", "step", "system", "what", "question", "name")
                         if item.get(k)), "") if isinstance(item, dict) else ""
            body = "\n".join(words)
            # No file date here: one edit anywhere restamps every old item as
            # new, and an outdated line would then outrank the current answer.
            date = _latest_date(body, today)
            for piece in _split_long(body):
                out.append((f"{app} › {section}" + (f" › {head[:90]}" if head else ""), piece, date))
    return out


def _decision_chunks(text: str) -> list[tuple[str, str, str]]:
    rows, reversed_ids = [], set()
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("kind") == "reversed":
            reversed_ids.add(row.get("id"))
        elif row.get("kind") == "decided" and row.get("chose"):
            rows.append(row)
    out = []
    for r in rows:
        if r.get("id") in reversed_ids:
            continue
        ref = " ".join(str(r[k]) for k in ("id", "ref") if r.get(k))
        out.append((f"{ref}: {r.get('question', '')}",
                    f"Chose: {r['chose']}\nWhy: {r.get('why', '')}", str(r.get("ts") or "")[:10]))
    return out


def file_chunks(kind: str, path: str, mtime: float) -> list[tuple[str, str, str]]:
    """[(title, body, date), ...] for one source file."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    if kind == "decision":
        return _decision_chunks(text)
    if kind == "tracker":
        return _tracker_chunks(path, text, mtime)
    return _markdown_chunks(path, text, mtime)


# ── index ────────────────────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    """A fresh connection per call: request threads never share one."""
    path = _get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists()
    conn = sqlite3.connect(str(path), timeout=5.0)
    if fresh:
        os.chmod(path, 0o600)  # it copies private notes
        conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE VIRTUAL TABLE IF NOT EXISTS note USING fts5(
            title, body, path UNINDEXED, kind UNINDEXED, date UNINDEXED,
            tokenize='porter unicode61'
        );
        -- Apart, because word rarity is counted per table: day summaries in
        -- `note` would shift the ranking of every other note.
        CREATE VIRTUAL TABLE IF NOT EXISTS day USING fts5(
            title, body, path UNINDEXED, kind UNINDEXED, date UNINDEXED,
            tokenize='porter unicode61'
        );
        CREATE TABLE IF NOT EXISTS src (
            path TEXT PRIMARY KEY, mtime REAL, size INTEGER, first INTEGER, last INTEGER
        );
        CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);
    """)
    return conn


def sync(conn: sqlite3.Connection, *, force: bool = False,
         decision_path: str | None = None) -> int:
    """Re-read changed sources in scope. Returns how many were read."""
    key = (str(_get_db_path()), decision_path)
    with _lock:
        if not force and time.monotonic() - _last_sync.get(key, -1e9) < _SYNC_MIN_INTERVAL_S:
            return 0
        _last_sync[key] = time.monotonic()
    schema_key = "schema" if decision_path is None else "decision_schema"
    version = conn.execute("SELECT v FROM state WHERE k=?", (schema_key,)).fetchone()
    select_sources = "SELECT path, mtime, size FROM src"
    params = ()
    if decision_path is not None:
        select_sources += " WHERE path=?"
        params = (decision_path,)
    have = {p: (m, s) for p, m, s in conn.execute(select_sources, params)}
    if not version or version[0] != _SCHEMA_VERSION:
        have = {p: (0.0, -1) for p in have}  # reread everything
    files = source_files(decision_path)
    changed = [p for p, (_, m, s) in files.items() if have.get(p) != (m, s)]
    gone = [p for p in have if p not in files]
    if not changed and not gone and version:
        return 0
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for p in [*gone, *changed]:
            row = conn.execute("SELECT first, last FROM src WHERE path=?", (p,)).fetchone()
            if row and row[0] is not None:
                for table in ("note", "day"):
                    conn.execute(f"DELETE FROM {table} WHERE rowid BETWEEN ? AND ?", row)
            conn.execute("DELETE FROM src WHERE path=?", (p,))
        nxt = (conn.execute("SELECT max(last) FROM src").fetchone()[0] or 0) + 1
        for p in changed:
            kind, mtime, size = files[p]
            try:
                chunks = file_chunks(kind, p, mtime)
            except (OSError, ValueError):
                chunks = []  # unreadable now; retried when the file changes again
            conn.executemany(
                f"INSERT INTO {'day' if kind == 'daily' else 'note'} (rowid, title, body, path, kind, date) VALUES (?,?,?,?,?,?)",
                [(nxt + i, t, b, p, kind, d) for i, (t, b, d) in enumerate(chunks)])
            span = (nxt, nxt + len(chunks) - 1) if chunks else (None, None)
            conn.execute("INSERT INTO src VALUES (?,?,?,?,?)", (p, mtime, size, *span))
            nxt += len(chunks)
        conn.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (schema_key, _SCHEMA_VERSION))
    return len(changed)


# ── search ───────────────────────────────────────────────────────────────────

def query_terms(query: str) -> list[str]:
    words = re.findall(r"[^\W_]+", (query or "")[:512].lower())
    return list(dict.fromkeys(w for w in words if len(w) > 1 and w not in _STOPWORDS))[:14]


def _stem(word: str) -> str:
    return re.sub(r"(?:ing|ers?|ed|es|s|ly)$", "", word) if len(word) > 4 else word


def _age_days(date: str, now: float) -> float:
    try:
        return max(0.0, (now - time.mktime(time.strptime(date, "%Y-%m-%d"))) / 86400)
    except (TypeError, ValueError):
        return 3650.0


def _excerpt(body: str, terms: list[str], room: int) -> str:
    """The stretch of the note holding the most distinct query words."""
    text = " ".join(body.split())
    if len(text) <= room:
        return text
    low = text.lower()
    stems = [_stem(t) for t in terms]
    starts = sorted({max(0, m.start() - 60) for s in stems
                     for m in list(re.finditer(r"\b" + re.escape(s), low))[:6]}) or [0]
    best = max(starts, key=lambda a: (sum(s in low[a:a + room] for s in stems), -a))
    best = min(best, len(text) - room)
    if best:
        best = text.find(" ", best) + 1
    piece = text[best:best + room].rsplit(" ", 1)[0]
    return ("… " if best else "") + piece + (" …" if best + room < len(text) else "")


def _newer_first(scored: list[tuple]) -> list[tuple]:
    """At most two passages per file, led by the current one.

    A tracker keeps its old entries, so the best match can be outdated while
    the entry that replaced it, worded differently, ranks just below. When a
    close match in the same file is newer, it takes the second place and goes
    first. The decision log is one file of many decisions: left alone."""
    groups: dict[str, list[tuple]] = {}
    for row in scored:
        groups.setdefault(row[4], []).append(row)
    out, done = [], set()
    for row in scored:
        path, kind = row[4], row[5]
        if kind == "decision":
            out.append(row)
            continue
        if path in done:
            continue
        lead, *rest = groups[path]
        newer = next((r for r in rest if lead[1] and r[1] > lead[1]
                      and r[0] >= _CLOSE_MATCH * lead[0]), None)
        if row is lead and newer:
            out += [newer, lead]
            done.add(path)
        elif row is lead or row is rest[0]:
            out.append(row)
            if row is not lead:
                done.add(path)
    return out


def search(query: str, limit: int = 5, *, kinds: tuple[str, ...] | None = None,
           excerpt_chars: int = 420) -> list[dict]:
    """Best-matching notes (the top two with a longer excerpt), at most two passages per file (the decision log
    is one file of many decisions, so it is exempt), then possibly one day summary. Never raises: notes are
    an addition to recall, not a reason for it to fail."""
    terms = query_terms(query)
    if not terms or limit <= 0:
        return []
    # A decision lookup only needs the desk log. Project notes may live on
    # slow filesystems and should be discovered by a general notes search.
    decision_path = str(_desk_log()) if kinds == ("decision",) else None
    try:
        conn = _connect()
    except (OSError, sqlite3.Error):
        return []
    try:
        try:
            sync(conn, decision_path=decision_path)
        except (OSError, sqlite3.Error):
            pass  # another process is writing; the existing index still answers
        aliases = _aliases()
        words = [[t, *aliases.get(t, [])] for t in terms]
        match = " OR ".join(f'"{w}"' for group in words for w in group)
        def fetch(table, where, params, most):
            return conn.execute(
                f"SELECT title, body, path, kind, date, bm25({table}, 3.0, 1.0) FROM {table} "
                f"WHERE {table} MATCH ? {where} ORDER BY 6 LIMIT {most}", [match, *params]).fetchall()
        where = f"AND kind IN ({','.join('?' * len(kinds))})" if kinds else ""
        params = kinds or ()
        if decision_path is not None:
            where += " AND path=?"
            params += (decision_path,)
        rows = fetch("note", where, params, 80)
        daily = [] if kinds else fetch("day", "", (), 20)
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    stems = [[_stem(w) for w in group] for group in words]
    now = time.time()
    scored, days = [], []
    for title, body, path, kind, date, rank in [*rows, *daily]:
        low = f"{title} {body}".lower()
        covered = sum(any(re.search(r"\b" + re.escape(s), low) for s in group)
                      for group in stems) / len(stems)
        # Facts change, so between similar matches the newer one leads; a long
        # document mentions everything, so a note written to state a fact leads it.
        fresh = 1 + 0.3 * 0.5 ** (_age_days(date, now) / 30)
        weight = fresh * (0.8 if kind == "doc" else 1.0)
        row = (-rank * (0.4 + covered) * weight, date or "", title, body, path, kind)
        if kind != "daily":
            scored.append(row)
        elif covered >= _DAILY_MATCH:
            days.append(row)
    scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
    picked = _newer_first(scored)[:limit] + sorted(days, reverse=True)[:1]
    out = []
    for score, date, title, body, path, kind in picked:
        out.append({"title": title, "text": _excerpt(body, terms, excerpt_chars * (2 if len(out) < 2 else 1)), "path": path,
                    "kind": kind, "date": date, "score": round(score, 2)})
    return out
