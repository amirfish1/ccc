# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Read cold SQLite stores sequentially before boot loads them (CCC-965).

The archive and conversation-metadata stores are fragmented: a hot load
touches tens of MB as thousands of scattered 4 KB pages. When the page cache
has dropped them (a busy host evicts it between restarts), each page is a
separate disk round-trip: on a copy with the cache dropped the two boot loads
took 6.8 s and 23.7 s, against 0.4 s and 1.1 s warm. Reading the same files
front to back runs at disk speed (~300 MB/s here), so a thread that does
that ahead of the loads brought the cold total from 30.5 s to 4.9 s.
``posix_fadvise(WILLNEED)`` had no measurable effect, so this reads.

A residency probe (``preadv`` with ``RWF_NOWAIT`` on a few random pages)
skips files that are already cached, so a warm restart does no extra work.
"""

import os
import random
import threading
import time

PROBE_PAGES = 64
# Prefetch when at least this share of the probed pages is not cached.
COLD_SHARE = 0.125
CHUNK = 1 << 20
_PAGE = 4096


def cold_share(path, pages=PROBE_PAGES):
    """Share of ``pages`` random pages of ``path`` not in the page cache.

    Returns None when the probe is unsupported (no RWF_NOWAIT) or the file
    is missing or empty.
    """
    flag = getattr(os, "RWF_NOWAIT", None)
    if flag is None or not hasattr(os, "preadv"):
        return None
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        size = os.fstat(fd).st_size
        if size <= 0:
            return None
        buf = bytearray(_PAGE)
        rnd = random.Random(size)
        last = max(0, size // _PAGE - 1)
        missing = 0
        for _ in range(pages):
            try:
                os.preadv(fd, [buf], rnd.randint(0, last) * _PAGE, flag)
            except BlockingIOError:
                missing += 1
            except OSError:
                return None  # Filesystem without NOWAIT reads.
        return missing / pages
    finally:
        os.close(fd)


def read_sequential(path):
    """Read ``path`` front to back into the page cache; return bytes read from disk.

    The disk is bandwidth-bound (more threads did not help), so a chunk
    that is already cached is skipped: a non-blocking read of it succeeds in
    full. A partly evicted file then costs only its cold chunks.
    """
    nowait = getattr(os, "RWF_NOWAIT", None) if hasattr(os, "preadv") else None
    total = 0
    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
        except (AttributeError, OSError):
            pass
        buf = bytearray(CHUNK)
        view = memoryview(buf)
        offset = 0
        while True:
            if nowait is not None:
                try:
                    if os.preadv(fd, [view], offset, nowait) == CHUNK:
                        offset += CHUNK
                        continue
                except BlockingIOError:
                    pass
                except OSError:
                    nowait = None
            n = os.preadv(fd, [view], offset)
            if not n:
                return total
            total += n
            offset += n
    finally:
        os.close(fd)


def prefetch(paths, log=print):
    """Prefetch each cold file in order. Returns one result dict per path."""
    results = []
    for path in paths:
        share = cold_share(path)
        entry = {"path": str(path), "cold_share": share, "bytes": 0, "seconds": 0.0}
        name = os.path.basename(str(path))
        if share is None or share < COLD_SHARE:
            entry["skipped"] = True
            if share is not None:
                log(f"  [boot-prefetch] {name}: {round(share * PROBE_PAGES)}/{PROBE_PAGES} pages cold, skipped")
            results.append(entry)
            continue
        t0 = time.perf_counter()
        try:
            entry["bytes"] = read_sequential(path)
        except OSError as exc:
            entry["error"] = str(exc)
            log(f"  [boot-prefetch] {name}: read failed: {exc}")
            results.append(entry)
            continue
        entry["seconds"] = round(time.perf_counter() - t0, 2)
        log(f"  [boot-prefetch] {name}: {round(share * PROBE_PAGES)}/{PROBE_PAGES} pages cold, "
            f"read {entry['bytes'] / 1e6:.0f} MB in {entry['seconds']:.2f}s")
        results.append(entry)
    return results


def start(paths, log=print):
    """Prefetch ``paths`` in order on a daemon thread. CCC_BOOT_PREFETCH=0 disables."""
    if os.environ.get("CCC_BOOT_PREFETCH", "1") == "0":
        return None
    paths = [p for p in paths if p]
    if not paths:
        return None
    thread = threading.Thread(target=prefetch, args=(paths,), kwargs={"log": log},
                              name="ccc-boot-prefetch", daemon=True)
    thread.start()
    return thread
