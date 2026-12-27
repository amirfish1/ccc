"""Feedback is public and must never include dashboard context."""
from unittest.mock import patch

import server


@patch.object(server.subprocess, "run")
def test_feedback_only_posts_text(run):
    url = "https://github.com/amirfish1/ccc/issues/123"
    run.return_value.returncode = 0
    run.return_value.stdout = url + "\n"
    result = server._create_feedback_issue({
        "message": "  Keep filters\non refresh  ", "session_id": "private",
        "screenshot_b64": "private", "reporter_contact": "private",
    })
    assert result == {"ok": True, "url": url}
    assert run.call_args.args[0] == [
        "gh", "issue", "create", "-R", "amirfish1/ccc",
        "--title", "Feedback: Keep filters on refresh", "--body-file", "-"]
    assert run.call_args.kwargs["input"] == "Keep filters\non refresh"


@patch.object(server.subprocess, "run")
def test_feedback_validation_and_missing_cli(run):
    for value in [" ", None, 42, "x" * 1001, "a\0b"]:
        assert not server._create_feedback_issue({"message": value})["ok"]
    run.assert_not_called()
    run.side_effect = FileNotFoundError
    assert server._create_feedback_issue({"message": "test"}) == {"ok": False, "manual": True}
