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
