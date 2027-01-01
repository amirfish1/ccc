#!/usr/bin/env python3
"""UserPromptSubmit hook: enforce Hold and refresh reply-chip guidance.

The runaway card's Hold (ccc_server/runaway_hold.py) writes the session id to
~/.claude/command-center/runaway-holds.json. Timer fires (ScheduleWakeup,
CronCreate, /loop), peer messages and typed prompts all pass this hook, so a
held session wakes for nothing: the prompt is dropped before any model call.
Release on the card (or a dashboard composer send) removes the hold.

Allowed prompts also receive a short reply-chip reminder and the task-list
line (CCC-924). Turns woken by a notification or another session instead get
the short-footer rule (read back by ccc_server/session_footer.py). Hooks are read from
disk on each prompt, so this reaches already-running sessions without waking
them or restarting their agent process. Any error lets the prompt through.
"""

import json
import os
import re
import sys
import time

STATE_DIR = os.path.expanduser("~/.claude/command-center")
HOLDS_FILE = os.path.join(STATE_DIR, "runaway-holds.json")
BLOCKS_LOG = os.path.join(STATE_DIR, "runaway-hold-blocks.log")


REPLY_CHIP_CONTEXT = """CCC reply-chip reminder: In your final <session-state> footer, supply
NEXT_ACTION as a single-line JSON array of {"label":"...","reply":"..."} for
2-4 explicit answer choices, including categorical questions such as which
notification type the user sees. Use one object for a genuinely required,
scoped go-ahead. Labels: 1-4 words, letters/spaces and optional commas between words,
at most 24 characters.
Replies: at most 400 characters; preserve the exact question tag and scope.
NEXT_STEP_USER must describe the actual pending question. Use NEXT_ACTION: null
when no reply choice or approval is needed. Do not invent choices, ask again
for authorized work, or create buttons claiming offline tasks were completed.
For each tagged choice in the answer body, put one question per line and
immediately below it a one-line <!-- Q_ACTION: [...] --> using the same
NEXT_ACTION JSON choices and limits. Begin each reply with that exact [Qn:slug]
and a space. For actions in another app, put its known /view/ app link on
the question line instead of an approval chip. Keep the footer separate.
Keep your existing completion-assessment and footer requirements.

If a tool is denied or cancelled, promptly report the tool, the rejection
and the blocked next step to the user instead of silently pausing. State
whether the source is known; runtime cancellation text alone does not prove
who requested it. Do not infer permission to retry, bypass a denial or lift
a hold. Honour explicit user stops and existing permission boundaries.

If you identify opportunities to improve the system or the software you are
working on, include them in the session-state summary block.
"""

# Sent alone on turns another session or a background task woke: the full
# reminder is already in the conversation, and repeating the footer there was
# most of what such replies cost.
UNCHANGED_FOOTER_CONTEXT = """CCC short footer: when a background task notification or a message from
another session or service woke this turn or arrived during it, and what the
user must do and the remaining plan are the same as in your last <session-state> footer, end with
exactly this line instead of the full footer:
<session-state>UNCHANGED</session-state>
CCC keeps showing the earlier footer and its buttons. Do not restate the open
question in prose either. If the message arrived while you were answering the
user, keep answering the user and mention it only if it changes that answer.
Otherwise reply to it in one or two short sentences, unless it needs more from
the user. Reworded text, new evidence, a new DID or INSIGHT, or
a small score change is not a change. If the user's next step or the plan did
change, put UNCHANGED on the first line inside the tags, then only the changed
lines: NEXT_STEP_USER with its NEXT_ACTION, or a full COMPLETION. Write the full
footer when a goal is finished or when no earlier footer is visible to you.
This overrides the instruction to end every reply with a full footer.
"""

_AUTOMATED_SENDER_RE = re.compile(r"\[sender: [^\n]*?\((?:session|service)\)")


def _woken_by_automation(prompt):
    """True when no person wrote this prompt. Unsure means False."""
    head = str(prompt or "").lstrip()[:600]
    return (head.startswith(("<task-notification", "[watchtower]"))
            or (head.startswith(("[sender: ", "<cross-session-message", "Another Claude session sent"))
                and bool(_AUTOMATED_SENDER_RE.search(head))))


TASKS_CONTEXT = """CCC task list: when one message gives you 3 or more separate asks, record
them with `ccc tasks add "ask one" "ask two" ...` (one argument per ask), run
`ccc tasks start N` when you begin one (several numbers if you do them together)
and `ccc tasks done N` as soon as each one is finished. CCC shows the list above
this session's composer."""


def _open_task_count(sid):
    """Open tasks on this session's CCC list (CCC-924); 0 when none."""
    if not sid.replace("-", "").replace("_", "").replace(".", "").isalnum():
        return 0
    try:
        with open(os.path.join(STATE_DIR, "session-tasks", sid + ".json"), "r", encoding="utf-8") as f:
            tasks = json.load(f).get("tasks") or []
    except (OSError, ValueError, AttributeError):
        return 0
    return sum(1 for t in tasks if isinstance(t, dict) and not t.get("done"))


def _dropped_compact_notes(sid):
    """Questions and warnings the last compact summary left out, once (CCC-1124)."""
    if not os.path.exists(os.path.join(STATE_DIR, "compact-notes", sid + ".json")):
        return ""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from _compact_check import take_notes
        return take_notes(sid, STATE_DIR)
    except Exception:
        return ""


def main():
    try:
        payload = json.load(sys.stdin)
        sid = str(payload.get("session_id") or "")
    except (ValueError, TypeError, AttributeError):
        return
    if not sid:
        return
    holds = {}
    try:
        with open(HOLDS_FILE, "r", encoding="utf-8") as f:
            holds = json.load(f)
    except (OSError, ValueError):
        pass
    if isinstance(holds, dict) and sid in holds:
        try:
            with open(BLOCKS_LOG, "a", encoding="utf-8") as f:
                f.write("%d %s\n" % (int(time.time()), sid))
        except OSError:
            pass
        print(json.dumps({
            "decision": "block",
            "reason": "This session is on Hold in Claude Command Center (runaway card). "
                      "Release it there, or send from the CCC composer, to let it run.",
        }))
        return
    open_tasks = _open_task_count(sid)
    if _woken_by_automation(payload.get("prompt")):
        context = UNCHANGED_FOOTER_CONTEXT
    else:
        context = REPLY_CHIP_CONTEXT + "\n" + TASKS_CONTEXT
    dropped = "" if payload.get("agent_id") else _dropped_compact_notes(sid)
    if dropped:
        context += "\n" + dropped
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": context + (
            "\nThis session's list has %d open task(s): keep it current "
            "(`ccc tasks list`, `ccc tasks start N`, `ccc tasks done N`)." % open_tasks if open_tasks else ""),
    }}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
