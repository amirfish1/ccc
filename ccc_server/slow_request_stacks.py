"""Sample Python stacks while a watched read is still running (CCC-958).

The sidebar's first archive read after a dashboard restart sometimes waits
10-23 s while its thread uses about 1 s of CPU. The per-phase timings
(serve_ms, delta_ms) show *where* the wait sits but not *what* it waits on,
and by the time the request finishes the blocker is gone. This module keeps
one daemon thread that notices a watched request still running after
``WATCH_AFTER_S`` and asks the server to dump every thread's stack, so the
holder of the lock (or the I/O it waits on) is on record in
python-stacks.log next to the slow request's thread id.

Cheap by construction: begin/end are a dict insert/pop under a lock, the
watcher wakes once per ``POLL_S`` only while something is being watched, and
a dump fires at most once per ``MIN_GAP_S``.
"""

import os
import threading
import time


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


WATCH_AFTER_S = _env_float("CCC_SLOW_STACK_AFTER_S", 4.0)
MIN_GAP_S = _env_float("CCC_SLOW_STACK_MIN_GAP_S", 120.0)
POLL_S = 0.5

# Bounded list reads only: long-lived streams and waits would always fire.
WATCHED_PREFIXES = (
    "/api/conversations/list",
    "/api/conversations/all",
    "/api/archive/",
)

_lock = threading.Lock()
_wake = threading.Event()
_watched = {}  # key -> {"started": monotonic, "label": str, "ident": int, "fired": bool}
_state = {"thread": None, "last_fire": None, "dumper": None}


def set_dumper(dumper):
    """dumper(reason, cancelled) samples stacks; cancelled() -> bool."""
    _state["dumper"] = dumper


def watched(method, path):
    if method not in ("GET", "HEAD") or WATCH_AFTER_S <= 0:
        return False
    route = str(path or "").split("?", 1)[0]
    return route == "/api/sessions" or route.startswith(WATCHED_PREFIXES)


def begin(key, method, path, *, ident=None, now=None):
    """Watch request ``key`` if its route is watched. Returns True if watched."""
    if not watched(method, path):
        return False
    started = time.monotonic() if now is None else now
    entry = {
        "started": started,
        "label": "%s %s" % (method, str(path or "")[:200]),
        "ident": threading.get_ident() if ident is None else ident,
        "fired": False,
    }
    with _lock:
        _watched[key] = entry
        if _state["thread"] is None and _state["dumper"] is not None:
            thread = threading.Thread(target=_loop, name="slow-request-stacks", daemon=True)
            _state["thread"] = thread
            thread.start()
    _wake.set()
    return True


def end(key):
    with _lock:
        _watched.pop(key, None)


def due(now=None):
    """Mark and return the one entry whose stacks should be sampled now."""
    now = time.monotonic() if now is None else now
    with _lock:
        last = _state["last_fire"]
        if last is not None and now - last < MIN_GAP_S:
            return None
        oldest_key, oldest = None, None
        for key, entry in _watched.items():
            if entry["fired"] or now - entry["started"] < WATCH_AFTER_S:
                continue
            if oldest is None or entry["started"] < oldest["started"]:
                oldest_key, oldest = key, entry
        if oldest is None:
            return None
        oldest["fired"] = True
        _state["last_fire"] = now
        others = sum(1 for key in _watched if key != oldest_key)
        return dict(oldest, key=oldest_key, age_s=now - oldest["started"], others=others)


def _still_running(key):
    with _lock:
        return key in _watched


def fire(entry):
    dumper = _state["dumper"]
    if dumper is None:
        return
    reason = "slow request %.1fs thread=0x%x %s (+%d in flight)" % (
        entry["age_s"], entry["ident"], entry["label"], entry["others"])
    print("[SLOW-STACKS] %s %s -> python-stacks.log" % (time.strftime("%H:%M:%S"), reason), flush=True)
    try:
        dumper(reason, lambda: not _still_running(entry["key"]))
    except Exception:
        pass


def _loop():
    while True:
        with _lock:
            idle = not _watched
        if idle:
            _wake.wait()
            _wake.clear()
            continue
        time.sleep(POLL_S)
        entry = due()
        if entry is not None:
            fire(entry)
