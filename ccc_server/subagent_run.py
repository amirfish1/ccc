"""Is the open Claude subagent still running, and on which command?

A Task/Agent subagent runs inside its parent's process. It has no process,
spawn entry or hook state of its own, so the normal live probe always says
"not live", and a subagent sitting in one long silent command looked like a
session that had died (CCC-1118). The evidence used instead:

- its transcript tail: a tool call with no result, or a result the model has
  not answered yet;
- the parent process: live, and started before the subagent's last record
  (otherwise the subagent died with an earlier process);
- an end notice: `finished` in the subagent's meta file, or a task
  notification / TaskStop in the parent transcript, newer than that record.

Cost: only the open subagent is read, a bounded tail cached by (mtime, size);
the parent transcript is read incrementally by background_waits.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from ccc_server import background_waits as _waits

_TAIL_BYTES = 512 * 1024
_MAX_CACHE = 64
_MISS_TTL_S = 30.0
# Only a background agent started by the main session reports its end in the
# parent transcript. For any other kind a kill leaves no notice, so a call is
# believed only until its own time limit (plus slack) has passed.
_SHELL_LIMIT_S = 600.0
_OTHER_LIMIT_S = 3600.0
_LIMIT_SLACK_S = 300.0
_SID_RE = re.compile(r"^(?:[0-9a-fA-F-]{8,}:)?(agent-[0-9A-Za-z-]+)$")
_INTERRUPTED = "[Request interrupted by user"

_LOCK = threading.Lock()
_PATHS = {}  # sid -> (path or None, looked up at)
_TAILS = {}  # path -> ((mtime_ns, size), tail dict or None)


def is_subagent_id(sid):
    return bool(_SID_RE.match(str(sid or "")))


def _remember(cache, key, value):
    with _LOCK:
        if key not in cache and len(cache) >= _MAX_CACHE:
            cache.pop(next(iter(cache)), None)
        cache[key] = value


def transcript_path(sid, resolve, now=None):
    """Path of a subagent transcript. `resolve(sid)` does the disk walk; its
    answer is kept, because the open pane asks again every few seconds."""
    now = time.time() if now is None else now
    hit = _PATHS.get(sid)
    if hit and hit[0] is not None and hit[0].is_file():
        return hit[0]
    if hit and hit[0] is None and now - hit[1] < _MISS_TTL_S:
        return None
    path = resolve(sid)
    path = Path(path) if path and Path(path).is_file() else None
    _remember(_PATHS, sid, (path, now))
    return path


def parent_dir(path):
    """The parent session's directory: <project>/<parent sid>/subagents/..."""
    for folder in Path(path).parents:
        if folder.name == "subagents":
            return folder.parent
    return None


def _parse_tail(path, size):
    """{"ts", "tool"} for a transcript that stops mid-turn, None if it ended."""
    with open(path, "rb") as fh:
        if size > _TAIL_BYTES:
            fh.seek(-_TAIL_BYTES, 2)
            fh.readline()
        lines = fh.read().split(b"\n")
    last = None
    calls, call_msg = {}, None
    for raw in lines:
        if b'"assistant"' not in raw and b'"user"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") not in ("assistant", "user"):
            continue
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        content = msg.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        ts = _waits._ts(row.get("timestamp"))
        last = (row, msg, blocks, ts)
        if row["type"] == "assistant":
            # Parallel calls share one message id. A new message means every
            # earlier call was answered or abandoned.
            if msg.get("id") != call_msg:
                calls, call_msg = {}, msg.get("id")
            for b in blocks:
                if b.get("type") == "tool_use" and b.get("id"):
                    calls[b["id"]] = (b, ts)
        else:
            for b in blocks:
                if b.get("type") == "tool_result":
                    calls.pop(b.get("tool_use_id"), None)
    if last is None:
        return None
    row, msg, blocks, ts = last
    if row["type"] == "user":
        text = msg.get("content") if isinstance(msg.get("content"), str) else _waits._text_of(blocks)
        if text.lstrip().startswith(_INTERRUPTED):
            return None
    else:
        types = {b.get("type") for b in blocks}
        # Same rule as session_graph._agent_transcript_active: a text record
        # that closes the message is the final report.
        if "tool_use" not in types and not calls and "text" in types and not (
                "stop_reason" in msg and msg["stop_reason"] is None):
            return None
    tool = None
    if calls:
        block, started = next(iter(calls.values()))
        inp = block.get("input") if isinstance(block.get("input"), dict) else {}
        tool = {"name": str(block.get("name") or "tool"), "id": str(block["id"]),
                "input": inp, "started_at": started}
    return {"ts": ts, "tool": tool}


def _tail(path):
    st = os.stat(path)
    key = (st.st_mtime_ns, st.st_size)
    hit = _TAILS.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    tail = _parse_tail(path, st.st_size)
    _remember(_TAILS, str(path), (key, tail))
    return tail


def _meta(path):
    """(meta dict, mtime) of the sidecar Claude Code writes beside it."""
    meta_path = Path(path).with_name(Path(path).stem + ".meta.json")
    try:
        mtime = meta_path.stat().st_mtime
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, 0.0
    return (data if isinstance(data, dict) else {}), mtime


def _past_limit(tool, ts, now):
    if not tool:
        return now - ts > _SHELL_LIMIT_S
    limit = _OTHER_LIMIT_S
    if tool["name"] == "Bash":
        try:
            limit = max(_SHELL_LIMIT_S, float(tool["input"].get("timeout") or 0) / 1000)
        except (TypeError, ValueError):
            limit = _SHELL_LIMIT_S
    return now - (tool["started_at"] or ts) > limit + _LIMIT_SLACK_S


def run_state(path, parent_status, now=None):
    """What a running subagent is doing, or None when it is not running.

    `parent_status(parent_sid)` returns the parent's {"live", "pid"}; it is
    only asked when the transcript itself stops mid-turn.
    """
    now = time.time() if now is None else now
    try:
        tail = _tail(path)
    except OSError:
        return None
    folder = parent_dir(path)
    if not tail or not tail["ts"] or folder is None:
        return None
    ts, tool = tail["ts"], tail["tool"]
    meta, meta_mtime = _meta(path)
    # A resumed agent keeps the old flag, so it only counts when it was
    # written after the last record.
    if meta.get("finished") and meta_mtime >= ts:
        return None
    parent = parent_status(folder.name) or {}
    if not parent.get("live"):
        return None
    started = _waits._pid_start_epoch(parent.get("pid")) if parent.get("pid") else 0.0
    if started and ts < started - 5:
        return None
    if _waits.task_ended_at(folder.with_suffix(".jsonl"), Path(path).stem[len("agent-"):]) >= ts:
        return None
    reports_end = meta.get("requestShape") == "background" and meta.get("spawnDepth") == 1
    if not reports_end and _past_limit(tool, ts, now):
        return None
    return {"tool": tool["name"] if tool else "", "tool_use_id": tool["id"] if tool else "",
            "input": tool["input"] if tool else {}, "started_at": (tool["started_at"] if tool else 0) or ts}
