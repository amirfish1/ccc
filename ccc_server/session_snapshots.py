# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Last per-repo session list, kept across dashboard restarts (CCC-1016).

``/api/sessions?repo_path=`` serves its last in-memory list while a refresh
runs, but the first caller after a restart had no list and waited for the
whole scan: 40-53 s without a byte on a busy host, which reads as a hang.
The list the previous process served answers that caller instead, under the
same stale-while-refreshing rule.

Each process reads a repo's file at most once, before its first own scan, so
a file can never replace a newer in-memory list.
"""

import hashlib
import json
import os
from pathlib import Path
import threading
import time

SCHEMA = 1
MAX_AGE_S = 24 * 3600.0
MIN_SAVE_GAP_S = 300.0
MAX_FILES = 40

_lock = threading.Lock()
_loaded = set()
_saved_at = {}


def directory():
    """Snapshot folder, or None when CCC_SESSION_SNAPSHOT_DIR is empty."""
    raw = os.environ.get("CCC_SESSION_SNAPSHOT_DIR")
    if raw is not None:
        return Path(raw).expanduser() if raw.strip() else None
    return Path.home() / ".claude" / "command-center" / "session-snapshots"


def _path(root, key):
    digest = hashlib.sha256(json.dumps([str(key[0]), bool(key[1])]).encode()).hexdigest()
    return root / f"{digest[:32]}.json"


def load_once(key, now=None):
    """``{"ts", "rows"}`` from an earlier process, or None. One try per key."""
    root = directory()
    with _lock:
        if root is None or key in _loaded:
            return None
        _loaded.add(key)
    try:
        with _path(root, key).open(encoding="utf-8") as handle:
            data = json.load(handle)
        if data["schema"] != SCHEMA or data["key"] != [str(key[0]), bool(key[1])]:
            return None
        ts, rows = float(data["ts"]), data["rows"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    age = (time.time() if now is None else now) - ts
    if not isinstance(rows, list) or not 0 <= age <= MAX_AGE_S:
        return None
    return {"ts": ts, "rows": rows}


def save(key, rows, ts):
    """Write one repo's list, at most once per MIN_SAVE_GAP_S. Best effort."""
    root = directory()
    if root is None:
        return False
    with _lock:
        _loaded.add(key)
        last = _saved_at.get(key)
        if last is not None and 0 <= ts - last < MIN_SAVE_GAP_S:
            return False
        _saved_at[key] = ts
    path = _path(root, key)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        body = json.dumps({"schema": SCHEMA, "key": [str(key[0]), bool(key[1])],
                           "ts": ts, "rows": rows})
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.replace(tmp, path)
        _prune(root)
    except (OSError, TypeError, ValueError):
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    return True


def _prune(root):
    files = []
    for path in root.glob("*.json"):
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            continue
    files.sort(key=lambda item: item[0], reverse=True)
    for _mtime, path in files[MAX_FILES:]:
        try:
            path.unlink()
        except OSError:
            pass
