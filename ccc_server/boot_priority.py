"""Let a page's first sidebar read run ahead of the reconnect storm at boot.

CCC-961: for about a minute after a dashboard restart, every open page
reconnects at once (conversation streams, family trees, queue and worker
lists). Twenty-odd request threads each give up the GIL on every stat(),
directory read and SQLite row, so a sidebar list read that needs well under
a second of CPU took 7-12 s of wall time. While a page-boot list read
(``initial=1``) is running during the boot window, other API requests wait
briefly before they start. Requests already running are not touched, and
no request waits longer than ``max_wait_s``.

``CCC_BOOT_LIST_PRIORITY_S`` sets the boot window in seconds (0 disables).
"""

from contextlib import contextmanager
import os
import threading
import time


def _env_float(name, default):
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


class BootPriority:
    def __init__(self, window_s=120.0, max_wait_s=3.0, clock=time.monotonic):
        self._clock = clock
        self._started = clock()
        self.window_s = window_s
        self.max_wait_s = max_wait_s
        self._cond = threading.Condition()
        self._running = 0
        self.waits = 0

    def active(self):
        return self.window_s > 0 and self._clock() - self._started < self.window_s

    @contextmanager
    def priority(self):
        if not self.active():
            yield
            return
        with self._cond:
            self._running += 1
        try:
            yield
        finally:
            with self._cond:
                self._running -= 1
                if not self._running:
                    self._cond.notify_all()

    def wait_turn(self):
        """Return seconds waited behind a running priority read (0.0 if none)."""
        if not self._running or not self.active():
            return 0.0
        start = self._clock()
        deadline = start + self.max_wait_s
        with self._cond:
            if not self._running:
                return 0.0
            self.waits += 1
            while self._running:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
        return self._clock() - start


BOOT_PRIORITY = BootPriority(
    window_s=_env_float("CCC_BOOT_LIST_PRIORITY_S", 120.0),
    max_wait_s=_env_float("CCC_BOOT_LIST_PRIORITY_WAIT_S", 3.0),
)


def is_priority_read(path, query):
    return path == "/api/conversations/list" and "initial=1" in (query or "")
