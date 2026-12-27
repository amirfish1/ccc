# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Say which module-level objects hold a long-running process's memory.

RSS alone cannot tell a growing cache from allocator slack or from cyclic
garbage stranded in gc's frozen generation (CCC-1059). Reports names, sizes and
counts only, never contents. Diagnostic use: a walk of a multi-GB heap takes
tens of seconds.
"""

from __future__ import annotations

import collections
import ctypes
import gc
import os
import sys
import tempfile
import time
import types

_SKIP = (type, types.ModuleType, types.CodeType, types.FrameType)


def _walk(root, seen, deadline, types_bytes):
    """Deep size of everything reachable from root and not already counted."""
    total = count = 0
    stack = [root]
    while stack:
        obj = stack.pop()
        if id(obj) in seen or isinstance(obj, _SKIP):
            continue
        seen.add(id(obj))
        if isinstance(obj, types.FunctionType):
            # Closures can hold caches; module globals are walked by name.
            stack.extend(obj.__closure__ or ())
            stack.extend(obj.__defaults__ or ())
            continue
        try:
            size = sys.getsizeof(obj)
        except (TypeError, ReferenceError):
            continue
        total += size
        count += 1
        types_bytes[type(obj).__name__] += size
        try:
            stack.extend(gc.get_referents(obj))
        except ReferenceError:
            continue
        if not count % 4096 and time.monotonic() > deadline:
            break
    return total, count


def _mallinfo():
    fields = ("arena", "ordblks", "smblks", "hblks", "hblkhd",
              "usmblks", "fsmblks", "uordblks", "fordblks", "keepcost")

    class Info(ctypes.Structure):
        _fields_ = [(name, ctypes.c_size_t) for name in fields]

    try:
        fn = ctypes.CDLL(None).mallinfo2
    except (OSError, AttributeError):
        return None
    fn.restype = Info
    info = fn()
    return {name: getattr(info, name) for name in ("arena", "hblks", "hblkhd", "uordblks", "fordblks")}


def _rss_bytes():
    try:
        with open("/proc/self/statm") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def _pymalloc():
    """Bytes CPython's small-object allocator holds, used and free.

    The stats only print to the C stderr, so fd 2 points at a temp file for
    the few milliseconds of the call.
    """
    stats = getattr(sys, "_debugmallocstats", None)
    if stats is None:
        return None
    try:
        with tempfile.TemporaryFile() as tmp:
            saved = os.dup(2)
            try:
                os.dup2(tmp.fileno(), 2)
                stats()
            finally:
                os.dup2(saved, 2)
                os.close(saved)
            tmp.seek(0)
            text = tmp.read().decode("ascii", "replace")
    except OSError:
        return None
    wanted = {"arenas *": "arena_bytes", "bytes in allocated blocks": "used_bytes",
              "bytes in available blocks": "free_block_bytes", "unused pools *": "free_pool_bytes"}
    found = {}
    for line in text.splitlines():
        label, sep, value = line.rpartition("=")
        for marker, key in wanted.items():
            if sep and marker in label:
                try:
                    found[key] = int(value.strip().replace(",", ""))
                except ValueError:
                    pass
    return found or None


def census(modules, *, top=40, budget_s=60.0, collect=False):
    """Rank module globals by the bytes first reached from each.

    A shared object counts once, for the first name that reaches it.
    collect=True also unfreezes and runs a full collection, which stalls the
    process but measures how much frozen cyclic garbage there was.
    """
    started = time.monotonic()
    deadline = started + budget_s
    out = {
        "rss_bytes": _rss_bytes(),
        "allocated_blocks": sys.getallocatedblocks(),
        "gc_frozen": gc.get_freeze_count(),
        "gc_counts": gc.get_count(),
        "malloc": _mallinfo(),
        "pymalloc": _pymalloc(),
    }
    seen = {id(out)}
    types_bytes = collections.Counter()
    rows = []
    for mod_name, mod in sorted(modules.items()):
        seen.add(id(mod.__dict__))
    for mod_name, mod in sorted(modules.items()):
        for name, value in list(mod.__dict__.items()):
            if name.startswith("__") or time.monotonic() > deadline:
                continue
            size, count = _walk(value, seen, deadline, types_bytes)
            if size < 1 << 20:
                continue
            try:
                length = len(value)
            except Exception:
                length = None
            rows.append({"name": f"{mod_name}.{name}", "bytes": size,
                         "objects": count, "len": length})
    rows.sort(key=lambda row: -row["bytes"])
    out["globals"] = rows[:top]
    out["globals_bytes"] = sum(row["bytes"] for row in rows)
    out["types"] = dict(types_bytes.most_common(12))
    out["truncated"] = time.monotonic() > deadline
    if collect:
        del seen
        before = _rss_bytes()
        gc.unfreeze()
        collected = gc.collect()
        gc.freeze()
        try:
            ctypes.CDLL(None).malloc_trim(0)
        except (OSError, AttributeError):
            pass
        out["collect"] = {"collected": collected, "rss_before": before, "rss_after": _rss_bytes()}
    out["elapsed_s"] = round(time.monotonic() - started, 2)
    return out


def repo_modules(root):
    """Loaded modules whose source lives under root, keyed by import name."""
    root = os.path.join(os.path.abspath(root), "")
    found = {}
    for name, mod in list(sys.modules.items()):
        path = getattr(mod, "__file__", None)
        if path and os.path.abspath(path).startswith(root) and os.sep + ".venv" + os.sep not in path:
            found[name] = mod
    return found
