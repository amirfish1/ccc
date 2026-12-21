"""Sidebar sections the owner picked by hand (On autopilot or Active).

The server stores only the pick and when it was made. The dashboard sorts
sessions automatically and decides when newer activity outranks a pick.
Entries older than ``KEEP_SECONDS`` are pruned on every write.
"""

import json
import os
import threading
import time

KEEP_SECONDS = 90 * 24 * 3600
MAX_PICKS = 500
SECTIONS = ("autopilot", "active")

_lock = threading.Lock()


def _read(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for sid, pick in data.items():
        if not sid or not isinstance(pick, dict):
            continue
        at = pick.get("at")
        if pick.get("section") in SECTIONS and isinstance(at, (int, float)) and at > 0:
            out[sid] = {"section": pick["section"], "at": float(at)}
    return out


def _prune(picks, now):
    kept = [(sid, pick) for sid, pick in picks.items() if pick["at"] >= now - KEEP_SECONDS]
    kept.sort(key=lambda kv: kv[1]["at"], reverse=True)
    return dict(kept[:MAX_PICKS])


def load(path, now=None):
    """Return {session_id: {"section": ..., "at": epoch_seconds}}."""
    return _prune(_read(path), time.time() if now is None else now)


def set_sections(path, sections, now=None):
    """Apply {session_id: section}; an empty section clears. Returns all picks."""
    now = time.time() if now is None else now
    if not isinstance(sections, dict) or not sections:
        raise ValueError("missing sections")
    if not all(str(sid).strip() for sid in sections):
        raise ValueError("missing session_id")
    if any(section not in ("",) + SECTIONS for section in sections.values()):
        raise ValueError("unknown section")
    with _lock:
        picks = _read(path)
        for sid, section in sections.items():
            if section:
                picks[sid.strip()] = {"section": section, "at": now}
            else:
                picks.pop(sid.strip(), None)
        picks = _prune(picks, now)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(picks, indent=2, sort_keys=True))
        os.replace(tmp, path)
    return picks
