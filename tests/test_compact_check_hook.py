"""hooks/_compact_check.py: compact instructions and the after-compact check."""

import json
import os
import pathlib
import subprocess
import sys

HOOKS = pathlib.Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))

import _compact_check as cc  # noqa: E402

OLD = """## 1. Current state
Working on the export.

### Open questions
- [Q12:font] Which font?
- [Q13:launch-date] When to launch?

### Untracked
- Website Analytics page takes twelve seconds to load
- Portal calendar shows wrong timezone for travellers

## 2. Next step
Ask about Q99.
"""


def _summary(text):
    return json.dumps({"type": "user", "isCompactSummary": True,
                       "message": {"role": "user", "content": text}}, separators=(",", ":"))


def _transcript(tmp_path, *texts):
    path = tmp_path / "s.jsonl"
    other = json.dumps({"type": "user", "message": {"role": "user", "content": "hello"}})
    path.write_text("\n".join(x for t in texts for x in (other, _summary(t), other)) + "\n")
    return str(path)


def _run(hook, home, payload):
    return subprocess.run([sys.executable, str(HOOKS / hook)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=10,
                          env={**os.environ, "HOME": str(home)})


def test_sections_only_count_their_own_items():
    got = cc.compare(OLD, "## Open questions\n- Q12 font\n\nThe portal calendar timezone bug remains.")
    assert got["baseline"] == "sections"
    assert got["missing_questions"] == ["Q13"]  # Q99 was not an open question
    assert got["missing_untracked"] == ["Website Analytics page takes twelve seconds to load"]


def test_heading_styles_and_none():
    for heading in ("## Untracked", "**Untracked**", "10. Untracked:", "### Untracked items (2)"):
        assert cc.bullets(cc.section(f"{heading}\n- a thing\n\n## Next\n- other", "Untracked")) == ["a thing"]
    assert cc.bullets(cc.section("## Untracked\n- None.\n", "Untracked")) == []
    assert cc.section("nothing is untracked here", "Untracked") is None


def test_old_style_summary_uses_every_tag():
    got = cc.compare("Pending: [Q7:a], [Q8:b]", "Q8 is waiting")
    assert got["baseline"] == "whole-summary"
    assert got["missing_questions"] == ["Q7"]


def test_previous_summary_skips_the_new_one(tmp_path):
    new = "<summary>\nBrand new state\n</summary>"
    assert cc.previous_summary(_transcript(tmp_path, "first", OLD), new) == OLD
    assert cc.previous_summary(
        _transcript(tmp_path, OLD, "This session is being continued.\n\nBrand new state"), new) == OLD
    assert cc.previous_summary(_transcript(tmp_path, "Brand new state"), new) == ""


def test_pre_compact_prints_default_override_or_nothing(tmp_path):
    payload = {"session_id": "abc", "trigger": "auto"}
    assert "Untracked" in _run("pre-compact.py", tmp_path, payload).stdout
    override = tmp_path / ".claude" / "command-center" / cc.OVERRIDE_NAME
    override.write_text("Only my words.\n")
    assert _run("pre-compact.py", tmp_path, payload).stdout == "Only my words.\n"
    override.write_text("")
    assert _run("pre-compact.py", tmp_path, payload).stdout == ""


def test_post_compact_records_losses_without_failing(tmp_path):
    payload = {"session_id": "abc", "trigger": "auto", "compact_summary": "Nothing kept.",
               "transcript_path": _transcript(tmp_path, OLD)}
    proc = _run("post-compact.py", tmp_path, payload)
    assert proc.returncode == 0
    log = tmp_path / ".claude" / "command-center" / cc.LOG_NAME
    rec = json.loads(log.read_text())
    assert rec["missing_questions"] == ["Q12", "Q13"]
    assert len(rec["missing_untracked"]) == 2
    assert rec["has_sections"] is False
    assert _run("post-compact.py", tmp_path, {"compact_summary": "x", "transcript_path": "/nope"}).returncode == 0


def _msg(role, content):
    return json.dumps({"type": role, "message": {"role": role, "content": content}},
                      separators=(",", ":"))


def test_previous_summary_that_opens_like_the_new_one(tmp_path):
    opening = "## 1. Request\n" + "same opening text " * 60
    old, new = opening + "\nold ending", opening + "\nnew ending"
    path = _transcript(tmp_path, "much older", old, new)
    assert cc.previous_summary(path, f"<summary>\n{new}\n</summary>") == old


def test_subagent_compacts_are_not_recorded(tmp_path):
    payload = {"session_id": "abc", "trigger": "auto", "agent_id": "a1",
               "compact_summary": "x", "transcript_path": _transcript(tmp_path, OLD)}
    assert cc.check(payload, state_dir=str(tmp_path)) is None
    assert not (tmp_path / cc.LOG_NAME).exists()


def test_items_dealt_with_since_are_not_untouched(tmp_path):
    path = pathlib.Path(_transcript(tmp_path, OLD))
    with path.open("a") as f:
        f.write(_msg("user", "[Q13:launch-date] next week") + "\n")
        f.write(_msg("assistant", [{"type": "tool_use", "name": "Bash", "input": {
            "command": "wt add --title 'Website Analytics page takes twelve seconds'"}}]) + "\n")
        f.write(_msg("user", [{"type": "tool_result", "content":
                               "Portal calendar shows wrong timezone for travellers"}]) + "\n")
    rec = cc.check({"session_id": "abc", "trigger": "auto", "compact_summary": "Nothing kept.",
                    "transcript_path": str(path)}, state_dir=str(tmp_path))
    assert rec["missing_questions"] == ["Q12", "Q13"]
    assert rec["untouched_questions"] == ["Q12"]
    assert rec["untouched_untracked"] == ["Portal calendar shows wrong timezone for travellers"]


def test_warning_late_in_a_long_note_is_recorded():
    note = "Campaign letters for spring clients " + "background detail " * 20 + "never resend them"
    missing = cc.compare(f"## Open questions\nNone\n\n## Untracked\n- {note}\n",
                         "## Open questions\nNone\n\n## Untracked\nNone\n")["missing_untracked"]
    assert missing == [note]
    # Matching still goes by the opening, so a longer record adds no false leads.
    assert cc.untouched([], missing, ["campaign letters spring clients background detail"]) == {
        "untouched_questions": [], "untouched_untracked": []}


def test_referenced_or_answered_tags_and_ticketed_items_are_not_losses():
    old = """## Open questions
(Q2282 is answered: from Amir, visit promised.)
- Q14 **answered**: ship it.
- **[Q15:coupon]** Create the discount? (match the Q2279 answer)
None from this session. Q2206 belongs to another one.

## Untracked
- BYMOPS-5618 (invite page offers no discount): cause unproven.
- SHA-256 cache keys collide between two studios
"""
    got = cc.compare(old, "## Open questions\nNone.")
    assert got["missing_questions"] == ["Q15"]
    assert got["missing_untracked"] == ["SHA-256 cache keys collide between two studios"]


def test_compact_resume_protects_against_replay_before_summary_is_saved(tmp_path, monkeypatch):
    monkeypatch.setenv("CCC_SESSION_RUNTIME", "free")
    payload = {"session_id": "test-session", "source": "compact"}

    def context():
        result = _run("session-start.py", tmp_path, payload)
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    restored = context()
    assert "free model" in restored
    assert "Never repost" in restored and "prior delivery" in restored
    payload["agent_id"] = "child"
    assert "Never repost" not in context()
    del payload["agent_id"]
    payload["source"] = "resume"
    assert "Never repost" not in context()


def test_compact_budget_keeps_safeguards(tmp_path):
    prompt = _run("pre-compact.py", tmp_path, {"session_id": "test-session"}).stdout
    assert "compact index" in prompt and "Check every old Untracked bullet" in prompt
    assert "never apply to user limits, open questions or untracked work" in prompt


def test_large_compact_feedback_is_local_and_respects_override(tmp_path):
    state = tmp_path / ".claude" / "command-center"
    state.mkdir(parents=True)
    log = state / cc.LOG_NAME
    log.write_text('{"session_id":"a","chars":19891,"missing_untracked":["private"]}\n'
                   '{"session_id":"b","chars":13000}\npartial')
    payload = {"session_id": "a"}
    prompt = _run("pre-compact.py", tmp_path, payload).stdout
    assert "19,891 characters" in prompt and "ONE executable next step" in prompt
    assert "private" not in prompt
    assert cc.instructions(state, session_id="b") == cc.DEFAULT_INSTRUCTIONS
    assert cc.instructions(state, session_id="unknown") == cc.DEFAULT_INSTRUCTIONS
    (state / cc.OVERRIDE_NAME).write_text("")
    assert not _run("pre-compact.py", tmp_path, payload).stdout


def test_compact_feedback_measures_protected_sections_without_echoing_text(tmp_path):
    text = ("## User limits\n" + "x" * 14000 +
            "\n## Open questions\n- Q99 private\n## Untracked\n- hold")
    rec = cc.check({"session_id": "abc", "trigger": "auto", "compact_summary": text,
                    "transcript_path": _transcript(tmp_path, OLD)}, state_dir=tmp_path)
    assert rec["section_chars"] == {"User limits": 14000, "Open questions": 13,
                                    "Untracked": 6}
    prompt = cc.instructions(tmp_path, session_id="abc")
    assert "User limits 14,000, Open questions 13, Untracked 6" in prompt
    assert "private" not in prompt and "Q99" not in prompt
    assert "exact operative clauses" in prompt and "unsaved detail" in prompt
    rec["section_chars"] = {"User limits": "private", "private": 15, "Untracked": -1}
    (tmp_path / cc.LOG_NAME).write_text(json.dumps(rec))
    assert "private" not in cc.instructions(tmp_path, session_id="abc")


def test_large_summary_bookmark_only_for_saved_main_session(tmp_path):
    state = tmp_path / ".claude" / "command-center"
    state.mkdir(parents=True)
    (state / cc.LOG_NAME).write_text('{"session_id":"a","chars":19000}\n')
    key = "00000000-0000-4000-8000-000000000001"
    row = dict(json.loads(_summary("private history")), sessionId="a", uuid=key)
    path = tmp_path / "session.jsonl"
    payload = {"session_id": "a", "transcript_path": str(path)}

    def prompt(**changes):
        path.write_text(json.dumps({**row, **changes}, separators=(",", ":")) + "\n")
        return _run("pre-compact.py", tmp_path, payload).stdout

    text = prompt()
    assert key in text and "private history" not in text
    assert "no-repeat warning" in text and "never chain" in text
    assert key not in prompt(sessionId="b")
    assert key not in prompt(isSidechain=True)
    assert "injected" not in prompt(uuid="injected")
    assert key not in prompt(message={})
    payload["agent_id"] = "child"
    assert key not in prompt()
    del payload["agent_id"]
    (state / cc.OVERRIDE_NAME).write_text("custom")
    assert prompt().strip() == "custom"


WARNED = OLD.replace("- Website Analytics", "- Posted once; make sure Becky doesn't repost it\n- Website Analytics")


def _compact(home, summary="Nothing kept.", sid="abc"):
    _run("post-compact.py", home, {"session_id": sid, "trigger": "auto", "compact_summary": summary,
                                   "transcript_path": _transcript(home, WARNED)})


def _context(hook, home, **payload):
    out = _run(hook, home, {"session_id": "abc", **payload}).stdout
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def test_dropped_warnings_and_questions_come_back_once(tmp_path):
    _compact(tmp_path)
    tool = {"tool_name": "Read", "tool_input": {}}
    assert _context("post-tool-use.py", tmp_path, agent_id="a1", **tool) == ""  # not a helper's business
    text = _context("post-tool-use.py", tmp_path, **tool)
    assert "make sure Becky doesn't repost it" in text
    assert "[Q12:font] Which font?" in text and "When to launch?" in text
    assert "Website Analytics" not in text  # an ordinary note may be pruned
    assert _context("post-tool-use.py", tmp_path, **tool) == ""
    assert not list((tmp_path / ".claude/command-center/compact-notes").iterdir())


def test_dropped_warnings_come_back_with_the_next_prompt(tmp_path):
    _compact(tmp_path)
    assert "doesn't repost it" in _context("user-prompt-submit.py", tmp_path, prompt="go on")
    assert "doesn't repost it" not in _context("user-prompt-submit.py", tmp_path, prompt="go on")


def test_nothing_comes_back_when_kept_or_turned_off(tmp_path):
    _compact(tmp_path, WARNED + "\nmore")
    assert cc.take_notes("abc", str(tmp_path / ".claude/command-center")) == ""
    (tmp_path / ".claude/command-center" / cc.OVERRIDE_NAME).write_text("")
    _compact(tmp_path)
    assert cc.take_notes("abc", str(tmp_path / ".claude/command-center")) == ""


def test_undelivered_notes_survive_a_second_compact(tmp_path):
    cc._save_notes("abc", ["Do not resend A"], str(tmp_path))
    cc._save_notes("abc", ["Do not resend A", "Never text B"], str(tmp_path))
    text = cc.take_notes("abc", str(tmp_path))
    assert text.count("Do not resend A") == 1 and "Never text B" in text


def test_warning_wording():
    for w in ("Do not send the Jan 5 email again.", "Don’t text clients before 9.", "Must not be re-sent.",
              "Campaign is on hold until Amir approves.", "HOLD: no texts.", "Never message the client."):
        assert cc.WARNING_RE.search(w), w
    for w in ("Passed: full suite, CI 123.", "Still to check: consent.", "New file `a.py`."):
        assert not cc.WARNING_RE.search(w), w
