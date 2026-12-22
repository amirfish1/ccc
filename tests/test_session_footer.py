"""UNCHANGED footers: the prompt-hook rule and carrying the earlier state."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import server
from ccc_server import relay_context, session_footer as sf

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "user-prompt-submit.py"
FULL = ('Done.\n\n<session-state>\nDID: Shipped it\nINSIGHT: Cache was stale\n'
        'NEXT_STEP_USER: Choose: A or B?\n<!--\n'
        'NEXT_ACTION: [{"label":"Pick A","reply":"A"},{"label":"Pick B","reply":"B"}]\n'
        'COMPLETION: {"version":1}\n-->\n</session-state>')
MARK = "Nothing new.\n\n<session-state>UNCHANGED</session-state>"


def _line(role, text, **extra):
    content = [{"type": "text", "text": text}] if role == "assistant" else text
    return json.dumps({"type": role, "timestamp": "2026-12-22T00:00:00Z",
                       "message": {"role": role, "content": content}, **extra}) + "\n"


def test_marker_keeps_the_whole_earlier_state():
    text = sf.carry(MARK, FULL)
    assert text.startswith("Nothing new.")
    assert server._parse_session_state(text) == server._parse_session_state(FULL)
    assert sf.carry(text, "") == text and sf.carry(MARK, "") == MARK


def test_changed_fields_win_and_a_new_step_drops_old_buttons():
    text = sf.carry("x\n<session-state>\nUNCHANGED\nNEXT_STEP_USER: None.\n</session-state>", FULL)
    state = server._parse_session_state(text)
    assert state["did"] == "Shipped it" and state["next_step_user"] == "None."
    assert "NEXT_ACTION" not in text and "COMPLETION" in text


def test_ordinary_footers_are_never_rewritten():
    other = FULL.replace("Shipped it", "UNCHANGED prices")
    assert sf.carry(other, FULL) == other
    assert sf.carry("The value is UNCHANGED", FULL) == "The value is UNCHANGED"


def test_transcript_metadata_carries_state_through_appends(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text(_line("user", "go") + _line("assistant", FULL))
    want = server._parse_session_state(FULL)
    assert "carried_footer" not in server._extract_tail_meta(path)
    for chunk in (_line("user", "<task-notification>x</task-notification>")
                  + _line("assistant", "Checking the log."), _line("assistant", MARK),
                  _line("user", "again") + _line("assistant", MARK)):
        with path.open("a") as f:
            f.write(chunk)
        meta = server._extract_tail_meta(path)
    assert server._session_state_from_tail_meta(meta) == want
    assert "carried_footer" not in meta
    assert server._parse_session_state(relay_context._last_assistant_text(str(path))) == want


def test_a_real_reply_without_a_footer_still_has_no_state(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text(_line("assistant", FULL) + _line("user", "hi") + _line("assistant", "Hello."))
    assert server._session_state_from_tail_meta(server._extract_tail_meta(path)) is None


def _context(prompt, tmp_path):
    out = subprocess.run([sys.executable, str(HOOK)], text=True, capture_output=True,
                         input=json.dumps({"session_id": "s1", "prompt": prompt}),
                         env={**os.environ, "HOME": str(tmp_path)}, check=True).stdout
    return json.loads(out)["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize("prompt", [
    "<task-notification>\n<status>completed</status>\n</task-notification>",
    "[sender: wt:notify (service) · msg 1]\n[watchtower] X-1 closed",
    'Another Claude session sent a message:\n<cross-session-message from-name="a">\n'
    "[sender: a (session) · msg 1]\nhi",
    '<cross-session-message from-name="chat-activity">\n[sender: chat-activity (session) · msg 1]\n'
    "Announced from: chat-activity\n\n[Bot] FYI only.",
])
def test_hook_asks_automated_turns_for_the_short_footer(prompt, tmp_path):
    text = _context(prompt, tmp_path)
    assert "<session-state>UNCHANGED</session-state>" in text
    assert "reply-chip reminder" not in text
    # Notices also land while the owner's own question is being answered (CCC-999).
    assert "arrived during it" in text and "keep answering the user" in text


@pytest.mark.parametrize("prompt", [
    "ship it", "[sender: Amir (human) · msg 1]\nyes",
    "why did [sender: x (service)] show up?",
])
def test_hook_keeps_the_full_reminder_for_people(prompt, tmp_path):
    text = _context(prompt, tmp_path)
    assert "reply-chip reminder" in text and "UNCHANGED" not in text
