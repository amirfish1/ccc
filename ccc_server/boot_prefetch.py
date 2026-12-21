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

A residency probe (``preadv2`` with ``RWF_NOWAIT`` on a few random pages)
skips files that are already cached, so a warm restart does no extra work.
"""

import errno
import os
import random
import sys
import threading
import time

PROBE_PAGES = 64
# Prefetch when at least this share of the probed pages is not cached.
COLD_SHARE = 0.125
CHUNK = 1 << 20
_PAGE = 4096


_RWF_NOWAIT_LINUX = 8
_libc_preadv2 = False  # False: not looked up yet; None: unavailable.


def _ctypes_preadv2():
    """glibc preadv2 for Python builds whose os.preadv rejects flags (CCC-965)."""
    global _libc_preadv2
    if _libc_preadv2 is False:
        _libc_preadv2 = None
        if sys.platform.startswith("linux"):
            try:
                import ctypes

                class _IOVec(ctypes.Structure):
                    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]

                fn = ctypes.CDLL(None, use_errno=True).preadv2
                fn.argtypes = [ctypes.c_int, ctypes.POINTER(_IOVec), ctypes.c_int,
                               ctypes.c_longlong, ctypes.c_int]
                fn.restype = ctypes.c_ssize_t

                def call(fd, buf, offset):
                    view = (ctypes.c_char * len(buf)).from_buffer(buf)
                    vec = _IOVec(ctypes.addressof(view), len(buf))
                    n = fn(fd, ctypes.byref(vec), 1, offset, _RWF_NOWAIT_LINUX)
                    del view
                    if n < 0:
                        err = ctypes.get_errno()
                        raise OSError(err, os.strerror(err))
                    return n

                _libc_preadv2 = call
            except (AttributeError, OSError, ImportError):
                _libc_preadv2 = None
    return _libc_preadv2


def nowait_read(fd, buf, offset):
    """Read into bytearray ``buf`` only from the page cache.

    Returns the byte count, raises BlockingIOError when the data is not
    cached, or returns None when this platform has no non-blocking read.
    """
    flag = getattr(os, "RWF_NOWAIT", None)
    if flag is not None and hasattr(os, "preadv"):
        try:
            return os.preadv(fd, [buf], offset, flag)
        except NotImplementedError:
            pass  # Built without preadv2: try libc directly.
        except BlockingIOError:
            raise
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS):
                raise
            return None
    call = _ctypes_preadv2()
    if call is None:
        return None
    try:
        return call(fd, buf, offset)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
            raise BlockingIOError(exc.errno, exc.strerror) from None
        if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS):
            return None
        raise


def cold_share(path, pages=PROBE_PAGES):
    """Share of ``pages`` random pages of ``path`` not in the page cache.

    Returns None when the probe is unsupported (no non-blocking read) or
    the file is missing or empty.
    """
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
                if nowait_read(fd, buf, rnd.randint(0, last) * _PAGE) is None:
                    return None
            except BlockingIOError:
                missing += 1
            except OSError:
                return None
        return missing / pages
    finally:
        os.close(fd)


def _read_from(path, offset=0, stop=None):
    """Read cold chunks from ``offset`` on; return (bytes read, resume offset).

    The resume offset is None at end of file. ``stop`` is polled per chunk.
    """
    nowait = True
    total = 0
    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
        except (AttributeError, OSError):
            pass
        buf = bytearray(CHUNK)
        view = memoryview(buf)
        while True:
            if stop is not None and stop():
                return total, offset
            if nowait:
                try:
                    got = nowait_read(fd, buf, offset)
                    if got is None:
                        nowait = False
                    elif got == CHUNK:
                        offset += CHUNK
                        continue
                except BlockingIOError:
                    pass
                except OSError:
                    nowait = False
            n = os.preadv(fd, [view], offset)
            if not n:
                return total, None
            total += n
            offset += n
    finally:
        os.close(fd)


def read_sequential(path):
    """Read ``path`` front to back into the page cache; return bytes read from disk.

    The disk is bandwidth-bound (more threads did not help), so a chunk
    that is already cached is skipped: a non-blocking read of it succeeds in
    full. A partly evicted file then costs only its cold chunks.
    """
    return _read_from(path)[0]


def _prefetch_one(path, log, interrupt=None):
    share = cold_share(path)
    entry = {"path": str(path), "cold_share": share, "bytes": 0, "seconds": 0.0}
    name = os.path.basename(str(path))
    if share is None or share < COLD_SHARE:
        entry["skipped"] = True
        if share is not None:
            log(f"  [boot-prefetch] {name}: {round(share * PROBE_PAGES)}/{PROBE_PAGES} pages cold, skipped")
        return entry
    offset, seconds = 0, 0.0
    try:
        while offset is not None:
            t0 = time.perf_counter()
            stop = interrupt.pending if interrupt is not None else None
            n, offset = _read_from(path, offset, stop)
            entry["bytes"] += n
            seconds += time.perf_counter() - t0
            if offset is not None:
                interrupt.run()
    except OSError as exc:
        entry["error"] = str(exc)
        log(f"  [boot-prefetch] {name}: read failed: {exc}")
        return entry
    entry["seconds"] = round(seconds, 2)
    log(f"  [boot-prefetch] {name}: {round(share * PROBE_PAGES)}/{PROBE_PAGES} pages cold, "
        f"read {entry['bytes'] / 1e6:.0f} MB in {entry['seconds']:.2f}s")
    return entry


class _NextStores:
    """Paths the boot needs next, read once as soon as ``ready`` is set."""

    def __init__(self, paths, ready, log):
        self._paths, self._ready, self._log = list(paths), ready, log
        self.results = []

    def pending(self):
        return bool(self._paths) and self._ready is not None and self._ready.is_set()

    def run(self):
        paths, self._paths = self._paths, []
        self.results += [_prefetch_one(path, self._log) for path in paths]


def prefetch(paths, log=print, *, then=(), then_ready=None):
    """Prefetch each cold file in order. Returns one result dict per path read.

    ``then`` follows ``paths``, but jumps the queue once the ``then_ready``
    event is set. CCC-981: boot is done with the archive store long before
    its ~630 MB are read, and the metadata load that follows was waiting
    on scattered cold pages behind them.
    """
    following = _NextStores(then, then_ready, log)
    results = []
    for path in paths:
        if following.pending():
            following.run()
        results.append(_prefetch_one(path, log, following))
    following.run()
    return results + following.results


def start(paths, log=print, *, then=(), then_ready=None):
    """Run prefetch() on a daemon thread. CCC_BOOT_PREFETCH=0 disables."""
    if os.environ.get("CCC_BOOT_PREFETCH", "1") == "0":
        return None
    paths = [p for p in paths if p]
    if not paths:
        return None
    thread = threading.Thread(target=prefetch, args=(paths,), kwargs={"log": log, "then": [p for p in then if p], "then_ready": then_ready},
                              name="ccc-boot-prefetch", daemon=True)
    thread.start()
    return thread
