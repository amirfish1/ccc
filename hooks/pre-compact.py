#!/usr/bin/env python3
"""PreCompact hook — marks a session as mid-/compact so the dashboard can
show a "Compacting…" badge instead of a stale/misleading tool-activity pill,
then prints CCC's compact instructions (see _compact_check.py), which Claude
Code adds to its summary prompt.

Pairs with post-compact.py, which clears the marker once compaction ends.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

LIVE_STATE_DIR = os.path.expanduser("~/.claude/command-center/live-state")


def _print_instructions(session_id, transcript_path=None):
    try:
        from _compact_check import instructions
        text = instructions(session_id=session_id, transcript_path=transcript_path)
        if text:
            print(text)
    except Exception:
        pass


def main():
    session_id = transcript_path = None
    try:
        raw = sys.stdin.read()
        data = json.loads(raw)

        session_id = data.get("session_id", "")
        if not session_id:
            return None, None
        if not data.get("agent_id"):
            transcript_path = data.get("transcript_path")

        os.makedirs(LIVE_STATE_DIR, exist_ok=True)

        marker = {
            "session_id": session_id,
            "status": "compacting",
            "trigger": data.get("trigger", ""),
            "started_at": time.time(),
        }

        path = os.path.join(LIVE_STATE_DIR, f"{session_id}_compacting.json")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(marker, f)
        os.replace(tmp, path)

    except Exception:
        pass
    return session_id, transcript_path


if __name__ == "__main__":
    _print_instructions(*main())
