"""One lock for every spawn-markers/<session_id>.json read-merge-write.

Several processes own different keys of the same marker: the dashboard writes
the lane, `ccc run` its own label, the session-start hook the caller. Each
merges what it read, so an unlocked writer that read before another one wrote
puts the old copy back and the label is lost (a routine session then shows up
among the owner's own).

hooks/session-start.py runs as a standalone copy and cannot import this module;
it takes the same lock file with the same wait limit.
"""

import contextlib
import fcntl
import time
from pathlib import Path

# Not *.json, so marker scans skip it.
LOCK_NAME = ".lock"
# Holders keep it for one small read and rename. Past this, something is stuck
# and a rare lost key is better than a hung session start.
WAIT_LIMIT_S = 2.0


@contextlib.contextmanager
def marker_lock(markers_dir):
    """Hold the marker directory's lock; proceeds without it after the limit."""
    with open(Path(markers_dir) / LOCK_NAME, "a") as handle:
        deadline = time.monotonic() + WAIT_LIMIT_S
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
        yield  # closing the handle releases the lock
