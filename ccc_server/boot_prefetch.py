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
One missing page is enough to read the file. A store with 6 of 64 probed pages
missing used to count as cached; loading it then took 5 s instead of 1, one
scattered read at a time on a busy disk (CCC-1024). Cached chunks cost almost
nothing to skip, so there is no share too small to be worth reading.
"""

import errno
import os
import random
import sys
import threading
import time

PROBE_PAGES = 64
# Times warm() goes over the stores, the first included.
WARM_PASSES = 3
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


def read_sequential(path):
    """Read ``path`` front to back into the page cache; return bytes read from disk.

    The disk is bandwidth-bound (more threads did not help), so a chunk
    that is already cached is skipped: a non-blocking read of it succeeds in
    full. A partly evicted file then costs only its cold chunks.
    """
    nowait = True
    total = offset = 0
    fd = os.open(path, os.O_RDONLY)
    try:
        size = os.fstat(fd).st_size
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
        except (AttributeError, OSError):
            pass
        buf = bytearray(CHUNK)
        view = memoryview(buf)
        while True:
            if nowait:
                try:
                    got = nowait_read(fd, buf, offset)
                    if got is None:
                        nowait = False
                    elif got == CHUNK or (got and offset + got >= size):
                        offset += got
                        continue
                except BlockingIOError:
                    pass
                except OSError:
                    nowait = False
            n = os.preadv(fd, [view], offset)
            if not n:
                return total
            total += n
            offset += n
    finally:
        os.close(fd)


def _prefetch_one(path, log):
    share = cold_share(path)
    entry = {"path": str(path), "cold_share": share, "bytes": 0, "seconds": 0.0}
    name = os.path.basename(str(path))
    if not share:
        entry["skipped"] = True
        if share is not None:
            log(f"  [boot-prefetch] {name}: {round(share * PROBE_PAGES)}/{PROBE_PAGES} pages cold, skipped")
        return entry
    t0 = time.perf_counter()
    try:
        entry["bytes"] = read_sequential(path)
    except OSError as exc:
        entry["error"] = str(exc)
        log(f"  [boot-prefetch] {name}: read failed: {exc}")
        return entry
    entry["seconds"] = round(time.perf_counter() - t0, 2)
    log(f"  [boot-prefetch] {name}: {round(share * PROBE_PAGES)}/{PROBE_PAGES} pages cold, "
        f"read {entry['bytes'] / 1e6:.0f} MB in {entry['seconds']:.2f}s")
    return entry


def prefetch(paths, log=print):
    """Prefetch each cold file in order. Returns one result dict per path.

    Pass the stores in the order boot loads them: the disk is
    bandwidth-bound, so a load waits for everything listed before it.
    """
    return [_prefetch_one(path, log) for path in paths]


def start(paths, log=print):
    """Run prefetch() on a daemon thread. CCC_BOOT_PREFETCH=0 disables."""
    if os.environ.get("CCC_BOOT_PREFETCH", "1") == "0":
        return None
    paths = [p for p in paths if p]
    if not paths:
        return None
    thread = threading.Thread(target=prefetch, args=(paths,), kwargs={"log": log},
                              name="ccc-boot-prefetch", daemon=True)
    thread.start()
    return thread


def warm(paths, *, timeout, log=print):
    """Cache every cold chunk of ``paths`` before an in-place restart (CCC-993).

    The outgoing dashboard calls this while it still serves requests, so the
    disk read (640 MB, 2-6 s depending on what else uses the disk) no longer
    happens inside the outage. No residency threshold: cached chunks cost
    almost nothing to skip. A busy host drops some of these pages again while the
    rest is still being read, so further passes read those back (CCC-1024).
    Returns False when ``timeout`` ran out first; the
    read then carries on behind the caller and boot prefetches what is left.
    """
    if os.environ.get("CCC_BOOT_PREFETCH", "1") == "0":
        return True
    t0 = time.perf_counter()
    done = [0] * WARM_PASSES

    def run():
        todo, seen = paths, []
        for i in range(WARM_PASSES):
            for path in todo:
                if not i:
                    seen.append(path)  # ``paths`` may be a generator.
                try:
                    done[i] += read_sequential(path)
                except (OSError, AttributeError):
                    continue  # Missing WAL or unreadable store: boot copes.
            if not done[i]:
                return
            todo = seen

    thread = threading.Thread(target=run, name="ccc-restart-warm", daemon=True)
    thread.start()
    thread.join(timeout)
    finished = not thread.is_alive()
    again = sum(done[1:])
    log(f"  [restart-warm] boot stores {'cached' if finished else 'still reading'}, "
        f"{done[0] / 1e6:.0f} MB from disk in {time.perf_counter() - t0:.2f}s"
        + (f", {again / 1e6:.0f} MB read again" if again else ""))
    return finished
