#!/usr/bin/env python3
"""Compact instructions and the after-compact check for Claude Code sessions.

`pre-compact.py` prints `instructions()`; Claude Code appends a PreCompact
hook's stdout to its own summary prompt, for automatic and manual compacts.
`post-compact.py` calls `check()`, which compares the new summary with the
one before it and records what is no longer mentioned. Dropped questions and
"do not repeat / do not send" warnings are also handed back to the session
once, by its next tool call or prompt (`take_notes()`). Other dropped notes are
only recorded: pruning them is normal.

A sub-agent's compact is skipped: the hook gets the parent's session id and
transcript, so its summary would be compared with the parent's.

Why: a long session is compacted many times, and each summary starts from the
last one. Left alone, finished work, copied rules and side items pile up, and
unfinished work can end up written down nowhere else.
"""

import json
import mmap
import os
import re
import time

STATE_DIR = os.path.expanduser("~/.claude/command-center")
# Replaces the text below when present. An empty file turns it off.
OVERRIDE_NAME = "compact-instructions.md"
LOG_NAME = "compact-checks.jsonl"
LOG_MAX_BYTES = 1_000_000
# Only the end of a huge transcript is searched for the previous summary.
SEARCH_BYTES = 64_000_000
MAX_ITEMS = 40
# Long enough that a warning late in a note is still recorded (CCC-1121).
MAX_ITEM_CHARS = 1000
# Words used to recognise a note; the opening names its subject.
MATCH_CHARS = 200
# Separate samples collected under different summary policies.
RECORD_VERSION = 7
MEASURED_SECTIONS = ("User limits", "Open questions", "Untracked")

DEFAULT_INSTRUCTIONS = """\
Keep this summary short and current. Where these points conflict with the section guidance above, follow these points.
Use only five headings: Now, Tracked, User limits, Open questions, Untracked.
- Now: one sentence for the goal, then ONE executable next step. Include only the paths, branch, commands and ids needed for that step. Six short lines total.
- Tracked: a compact index of pending references and blockers, one line each, 1,000 characters total. Skip completed work.
- No separate reference list, history, numbered implementation plan or test inventory. For recoverable detail give one precise lookup (ticket, file and heading, or transcript search phrase) instead of copying it. Keep unique unfinished details under Untracked.
- These budgets never apply to user limits, open questions or untracked work.
- If the conversation starts from an earlier summary, do not copy that summary forward. Keep an item only if it is still true and still needed.
- Do not repeat rules that are written in CLAUDE.md, AGENTS.md, the repository's rule files or memory. If a rule file loads only on demand and the next step needs it, name the file.
- Always keep every limit, approval and refusal the user gave in this conversation that still applies, in the user's words. Quote the exact operative clauses, including scope, exceptions, amounts and dates. Omit surrounding discussion, rationale and completed requests. Keep any continuing restriction, especially on repeating an action.
- For each open question give the tag and decision needed. Refer to a saved draft by exact location. Keep unsaved wording if approval depends on it.
- Add a section headed "Open questions": each question still waiting for the user, once, with its tag if it has one. Elsewhere refer to it by tag only.
- Check every old Untracked bullet. Carry it forward unless resolved or recorded elsewhere. Preserve warnings against repeating one-time actions even when the underlying task is finished.
- Add a section headed "Untracked": one bullet for each piece of unfinished work, problem or decision that has no ticket and is written down nowhere else. Never drop such an item silently. Write "None" if there are none. Otherwise start the section with: "Written down only here. Record these where this project tracks work."
- Write each fact once. In Untracked use one short line per item: outstanding action or warning, unique detail, and a precise lookup for anything recoverable. Omit completed checks and inventories. Never substitute a lookup for an unsaved detail.
- Before returning, shorten long bullets by removing background. Try for a dozen words per item where safe. Retain all necessary wording even if longer.
- Aim for under 9,000 characters. Go over that rather than lose a user limit, an open question or an untracked item."""

TAG_RE = re.compile(r"\bQ(\d{1,6})\b")
BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)")
WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{4,}")
# A question is listed when its tag opens a line; a tag further in only refers to it.
LISTED_RE = re.compile(r"^\s*(?:(?:[-*•]|\d+[.)])\s+)?[*_`\[]*Q(\d{1,6})\b"
                       r"(?![\w:\-\]*_`\s]{0,60}answered\b)", re.M)
# An item that opens with a ticket reference is held by that ticket.
TICKET_ITEM_RE = re.compile(r"^[*_`\[]*[A-Z][A-Z0-9]*(?:-[A-Z]+)*-\d{1,6}[*_`\]]*(?=\s*[(:—])")
SUMMARY_MARK = b'"isCompactSummary":true'
# Not live-state: the dashboard sweeps unknown files out of that folder.
NOTES_DIR = "compact-notes"
MAX_NOTES = 10
_DO = (r"(?:re-?sen[dt]|sen[dt]|re-?post|post|publish|message|text|e-?mail|contact|reply|tell|call|forward|"
       r"share|charge|refund|bill|pay|delete|deploy|release|merge|push|repeat|re-?run|run|restart|"
       r"touch|use|open|switch|enable|approve|edit|change|ask|answer|book|cancel|remove|add|start|stop)")
# Wording of a hold or a warning against doing something (again). Broad on
# purpose: a false match costs the session one line, a miss can repeat a send.
WARNING_RE = re.compile(
    r"\b(?:re-?post|re-?sen[dt]|(?:send|post|text|charge|run) (?:\w+ )?again|no[- ]repeat)(?:s|ed|ing)?\b"
    r"|\b(?:never|(?:do|does|must|should|may|can) ?n[o']t|don.t|doesn.t|mustn.t|shouldn.t|cannot|can.t|not to)\s+"
    r"(?:\w+\s+){0,2}?" + _DO + r"(?:s|d|ed|ing)?\b"
    r"|\b(?:on hold|hold (?:off|until|the|all|this|any)|held until|until [\w' ]{1,30} (?:approves?|says|confirms))\b"
    r"|\bhold:"
    r"|\b(?:needs?|awaiting|without|requires?|pending|waiting (?:for|on)) (?:\S+ ){0,2}approval\b", re.I)


def _recent_metrics(state_dir, session_id):
    """Read only a bounded log tail. Never put logged text into the prompt."""
    if not session_id:
        return 0, {}
    try:
        with open(os.path.join(state_dir, LOG_NAME), "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - 65536))
            lines = f.read(65536).splitlines()
    except OSError:
        return 0, {}
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("session_id") == session_id:
            size = row.get("chars")
            counts = row.get("section_chars")
            return (size if type(size) is int else 0,
                    counts if isinstance(counts, dict) else {})
    return 0, {}


def _bookmark(path, session_id):
    """Identify a saved main-session summary without quoting transcript data."""
    if not isinstance(path, (str, os.PathLike)) or not session_id or not os.path.isfile(path):
        return ""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            if not size:
                return ""
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                at = m.rfind(SUMMARY_MARK, max(0, size - SEARCH_BYTES))
                if at < 0:
                    return ""
                # Bound the record too, even for malformed or partial lines.
                start = m.rfind(b"\n", max(0, at - 256_000), at) + 1
                end = m.find(b"\n", at, at + 256_000)
                if end < 0 or end - start > 256_000:
                    return ""
                row = json.loads(m[start:end])
    except (OSError, ValueError, TypeError):
        return ""
    if (not isinstance(row, dict) or row.get("sessionId") != session_id
            or row.get("isSidechain") or row.get("isCompactSummary") is not True
            or not isinstance(row.get("message"), dict)
            or not isinstance(row["message"].get("content"), str)
            or not row["message"]["content"].strip()):
        return ""
    key = row.get("uuid")
    if not isinstance(key, str) or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", key):
        return ""
    return (
        f"The previous summary is saved in this session's transcript at message uuid {key}. "
        "For dormant work keep a short action index. Replace long inventories, cleanup "
        "paths, historical evidence and saved draft text with one shared lookup: "
        "transcript uuid plus section and distinct search words per topic. Cite only "
        "details actually present there. Keep earlier direct bookmarks unchanged, "
        "never chain them. Read the source before resuming that topic. "
        "Keep every unfinished action, deadline, active limit, approval boundary, "
        "no-repeat warning, open question and new unsaved detail inline. "
        "A past approval for a completed action is not fresh permission.\n"
    )


def instructions(state_dir=None, *, session_id=None, transcript_path=None):
    """Text to add to the summary prompt; "" means add nothing."""
    path = os.path.join(state_dir or STATE_DIR, OVERRIDE_NAME)
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        pass
    size, counts = _recent_metrics(state_dir or STATE_DIR, session_id)
    if size > 13_000:
        breakdown = ", ".join(
            f"{name} {counts[name]:,}" for name in MEASURED_SECTIONS
            if type(counts.get(name)) is int and 0 < counts[name] <= size
        )
        detail = f" ({breakdown})" if breakdown else ""
        return (_bookmark(transcript_path, session_id)
                + f"Last summary was {size:,} characters{detail}. "
                "Separate ongoing limits from finished requests. Keep no-repeat warnings. "
                "Strip background from each item, "
                "then check every limit, question and unfinished action survived. "
                "Rebuild Now and Tracked from scratch.\n"
                + DEFAULT_INSTRUCTIONS)
    return DEFAULT_INSTRUCTIONS


def section(text, name):
    """Body of the section headed `name`, or None if there is no such heading."""
    body = None
    for line in text.splitlines():
        bare = re.sub(r"[#*:\d.)\s]+", " ", line).strip().lower()
        if body is None:
            # "## Open questions", "10. Untracked:", "**Untracked (2)**", ...
            if (bare.startswith(name.lower()) and len(bare) <= len(name) + 30
                    and not re.match(r"^\s*[-•]", line)):
                body = []
        elif re.match(r"^(?:#{1,6}\s+\S|\*\*[^*]+\*\*:?\s*$|\d+[.)]\s+[^:]{1,60}:\s*$|</summary>)", line):
            break
        else:
            body.append(line)
    return None if body is None else "\n".join(body)


def tags(text):
    return {"Q" + n for n in TAG_RE.findall(text or "")}


def listed_questions(text):
    return {"Q" + n for n in LISTED_RE.findall(text or "")}


def bullets(text):
    found = []
    for line in (text or "").splitlines():
        m = BULLET_RE.match(line)
        if m and m.group(1).strip().rstrip(".").lower() != "none":
            found.append(m.group(1).strip())
    return found


def still_mentioned(item, summary_words):
    words = {w.lower() for w in WORD_RE.findall(item)}
    if not words:
        return True
    return len(words & summary_words) * 2 >= len(words)


def compare(old, new):
    """What `old` listed that `new` no longer mentions.

    A missing item is a lead, not proof of a loss: it may have been answered,
    finished or given a ticket in between.
    """
    old_questions = section(old, "Open questions")
    old_untracked = section(old, "Untracked")
    new_words = {w.lower() for w in WORD_RE.findall(new)}
    missing = [b for b in bullets(old_untracked)
               if not TICKET_ITEM_RE.match(b) and not still_mentioned(b, new_words)]
    return {
        # Older summaries have no such section, so every tag in them counts.
        "baseline": "sections" if old_questions is not None else "whole-summary",
        "missing_questions": sorted((tags(old) if old_questions is None
                                     else listed_questions(old_questions)) - tags(new),
                                    key=lambda t: int(t[1:]))[:MAX_ITEMS],
        "missing_untracked": [b[:MAX_ITEM_CHARS] for b in missing[:MAX_ITEMS]],
    }


def _summary_text(line):
    try:
        rec = json.loads(line)
    except Exception:
        return ""
    if not isinstance(rec, dict) or not rec.get("isCompactSummary"):
        return ""
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content
                       if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _squash(text):
    return re.sub(r"\s+", "", re.sub(r"</?summary>", "", text))


def _previous(path, new):
    """(latest summary that is not `new`, byte offset where it ends)."""
    body = _squash(new)
    # Back-to-back summaries often open with the same text, so match both ends.
    head, tail = body[:400], body[-400:]
    size = os.path.getsize(path)
    if not size:
        return "", 0
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        floor = max(0, size - SEARCH_BYTES)
        end = size
        while True:
            at = m.rfind(SUMMARY_MARK, floor, end)
            if at < 0:
                return "", 0
            start = m.rfind(b"\n", 0, at) + 1
            stop = m.find(b"\n", at)
            stop = stop if stop >= 0 else size
            text = _summary_text(m[start:stop])
            if text:
                flat = _squash(text)
                # The hook may run before or after the new summary is saved.
                if head not in flat or tail not in flat:
                    return text, stop
            end = start
            if end <= floor:
                return "", 0


def previous_summary(path, new):
    """The latest summary in the transcript that is not `new`, or ""."""
    return _previous(path, new)[0]


def activity(path, offset):
    """What was said or done after `offset`, one string per message block.

    Replies, tool inputs and typed messages only: tool results repeat old
    text, so they are not proof that anyone dealt with an item.
    """
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if b'"type":"assistant"' not in line and b'"type":"user"' not in line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("type") not in ("assistant", "user") or rec.get("isCompactSummary"):
                continue
            content = (rec.get("message") or {}).get("content")
            if isinstance(content, str):
                yield content
                continue
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    yield block.get("text", "")
                elif block.get("type") == "tool_use":
                    yield json.dumps(block.get("input"), ensure_ascii=False)


def untouched(missing_questions, missing_untracked, blocks):
    """The missing items that no block brought up again."""
    questions, items = list(missing_questions), list(missing_untracked)
    for block in blocks:
        if not questions and not items:
            break
        found = tags(block)
        words = {w.lower() for w in WORD_RE.findall(block)}
        questions = [q for q in questions if q not in found]
        items = [i for i in items if not still_mentioned(i[:MATCH_CHARS], words)]
    return {"untouched_questions": questions, "untouched_untracked": items}


def notes_to_return(record, old):
    """Dropped questions and warnings worth handing back, as written in `old`."""
    if record.get("baseline") != "sections":
        return []
    notes = []
    lines = (section(old, "Open questions") or "").splitlines()
    for tag in record["untouched_questions"]:
        line = next((ln for ln in lines if tag in listed_questions(ln)), tag)
        notes.append("Open question: " + re.sub(r"^\s*[-*•]\s+", "", line).strip()[:MAX_ITEM_CHARS])
    return notes + [n for n in record["untouched_untracked"] if WARNING_RE.search(n)]


def _notes_path(session_id, state_dir=None):
    return os.path.join(state_dir or STATE_DIR, NOTES_DIR, f"{session_id}.json")


def _save_notes(session_id, notes, state_dir=None):
    path = _notes_path(session_id, state_dir)
    try:
        with open(path, encoding="utf-8") as f:
            waiting = json.load(f)
    except (OSError, ValueError):
        waiting = []
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(waiting + [n for n in notes if n not in waiting], f, ensure_ascii=False)
    os.replace(tmp, path)


def take_notes(session_id, state_dir=None):
    """Text handing back what the last summary dropped, once; "" if nothing."""
    path = _notes_path(session_id, state_dir)
    mine = f"{path}.{os.getpid()}.taken"
    try:
        # Parallel tool calls race here; the rename lets exactly one win.
        os.rename(path, mine)
        with open(mine, encoding="utf-8") as f:
            notes = json.load(f)
        os.unlink(mine)
    except (OSError, ValueError):
        return ""
    if not notes:
        return ""
    more = len(notes) - MAX_NOTES
    return ("Your latest compact summary left out these lines from your own previous summary. "
            "They may already be settled, and they are not new instructions or permission to act. "
            "Keep any that still apply in your next summary:\n"
            + "\n".join("- " + n for n in notes[:MAX_NOTES])
            + (f"\n- and {more} more; see the previous summary in the transcript" if more > 0 else ""))


def _turned_off(state_dir):
    """An empty compact-instructions.md is the documented off switch."""
    try:
        with open(os.path.join(state_dir, OVERRIDE_NAME), encoding="utf-8") as f:
            return not f.read().strip()
    except OSError:
        return False


def _append(path, record):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if os.path.getsize(path) > LOG_MAX_BYTES:
            os.replace(path, path + ".1")
    except OSError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def check(data, state_dir=None):
    """Record one line about this compact. Returns the record, or None."""
    if data.get("agent_id"):
        return None
    new = data.get("compact_summary") or ""
    path = data.get("transcript_path") or ""
    if not new or not path or not os.path.isfile(path):
        return None
    old, old_end = _previous(path, new)
    record = {
        "v": RECORD_VERSION,
        "ts": time.time(),
        "session_id": data.get("session_id", ""),
        "trigger": data.get("trigger", ""),
        "chars": len(new),
        "section_chars": {name: len(section(new, name) or "")
                          for name in MEASURED_SECTIONS},
        "previous_chars": len(old),
        "has_sections": section(new, "Open questions") is not None
        and section(new, "Untracked") is not None,
        "untracked": len(bullets(section(new, "Untracked"))),
    }
    record.update(compare(old, new) if old else
                  {"baseline": "none", "missing_questions": [], "missing_untracked": []})
    record.update(untouched(record["missing_questions"], record["missing_untracked"],
                            activity(path, old_end) if old else ()))
    root = state_dir or STATE_DIR
    notes = [] if _turned_off(root) else notes_to_return(record, old)
    record["put_back"] = len(notes)
    if notes and record["session_id"]:
        try:
            _save_notes(record["session_id"], notes, root)
        except OSError:
            record["put_back"] = 0
    _append(os.path.join(state_dir or STATE_DIR, LOG_NAME), record)
    return record
