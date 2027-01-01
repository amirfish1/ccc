# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Which composer sends the server accepted, by the browser's own key.

A browser that loses the response (network drop, page reload, dashboard
restart) cannot tell a delivered message from a lost one. Matching words in
the transcript settles most of them, but not a message that is still queued
or one whose text the server changed. The key the browser minted for the send
does. Durable, because a restart is one way the response gets lost.

Accepted includes queued: from then on the server owns the text.
"""

from __future__ import annotations

import os
import re
import time

from ccc_server import inject_receipts

KEEP = 300
KEEP_S = 24 * 3600
KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


def _default_path():
    return os.path.join(
        os.path.dirname(inject_receipts._default_path()), "send-outcomes.json")


def record(key, result, *, now=None, path=None):
    """Remember an accepted send. Never fails the send it describes."""
    key = str(key or "").strip()
    if not KEY_RE.fullmatch(key) or not isinstance(result, dict) or not result.get("ok"):
        return
    now = time.time() if now is None else now

    def fn(state):
        state[key] = now
        fresh = sorted((ts, k) for k, ts in state.items()
                       if isinstance(ts, (int, float)) and now - ts <= KEEP_S)
        state.clear()
        state.update((k, ts) for ts, k in fresh[-KEEP:])

    try:
        inject_receipts._mutate(path or _default_path(), fn)
    except OSError as e:
        print(f"  [send-outcomes] record failed: {e}", flush=True)


def accepted(key, *, now=None, path=None):
    now = time.time() if now is None else now
    ts = inject_receipts._load(path or _default_path()).get(str(key or "").strip())
    return isinstance(ts, (int, float)) and now - ts <= KEEP_S
