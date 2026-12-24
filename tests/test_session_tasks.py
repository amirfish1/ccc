"""Per-session task checklist (CCC-924): store, prompt-hook line, CLI shape."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from ccc_server import session_tasks as st

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "hooks" / "user-prompt-submit.py"


@pytest.fixture
def tasks_dir(tmp_path):
    d = tmp_path / "session-tasks"
    with mock.patch.object(st, "TASKS_DIR", d):
        st._CACHE.clear()
        with mock.patch.object(st, "_owner_input_at", return_value=0.0):
            yield d
    st._CACHE.clear()


def test_empty_session_has_no_list(tasks_dir):
    view = st.get("s1")
    assert view["total"] == 0 and view["tasks"] == [] and view["next"] is None
    assert not tasks_dir.exists()


def test_add_done_undo_remove_clear_round_trip(tasks_dir):
    view = st.apply("s1", "add", texts=["Fix the vault search", "  Add   search\nbox ", ""])
    assert [t["id"] for t in view["tasks"]] == [1, 2]
    assert view["tasks"][1]["text"] == "Add search box"
    assert (view["done"], view["total"], view["next"]) == (0, 2, "Fix the vault search")

    view = st.apply("s1", "done", ids=["1"])
    assert (view["done"], view["next"]) == (1, "Add search box")
    assert st.get("s1")["tasks"][0]["done"] is True  # persisted, re-read from disk

    view = st.apply("s1", "undo", ids=[1])
    assert view["done"] == 0 and "done_at" not in view["tasks"][0]

    view = st.apply("s1", "add", texts=["third"])
    assert view["tasks"][-1]["id"] == 3
    view = st.apply("s1", "remove", ids=[2])
    assert [t["id"] for t in view["tasks"]] == [1, 3]

    view = st.apply("s1", "done", ids=[1, 3])
    assert view["next"] is None and view["done"] == 2

    view = st.apply("s1", "clear")
    assert view["total"] == 0
    assert not (tasks_dir / "s1.json").exists()


def test_start_marks_exactly_what_is_being_worked_on(tasks_dir):
    st.apply("s1", "add", texts=["one", "two", "three"])
    assert st.get("s1")["doing"] == []
    assert st.apply("s1", "start", ids=[1, 2])["doing"] == ["one", "two"]
    view = st.apply("s1", "done", ids=[1])
    assert view["doing"] == ["two"] and view["done"] == 1
    assert st.apply("s1", "start", ids=[3])["doing"] == ["three"]  # replaces the previous one
    view = st.apply("s1", "start", ids=[1])                        # reopens a finished one
    assert view["done"] == 0 and "done_at" not in view["tasks"][0]


def test_tool_hook_reminds_about_a_stale_list_then_goes_quiet(tmp_path):
    cc = tmp_path / ".claude" / "command-center"
    (cc / "session-tasks").mkdir(parents=True)
    f = cc / "session-tasks" / "s1.json"

    def save(tasks, age_min):
        f.write_text(json.dumps({"tasks": tasks}))
        os.utime(f, (time.time() - age_min * 60,) * 2)

    def run(**extra):
        out = subprocess.run(
            [sys.executable, str(ROOT / "hooks" / "post-tool-use.py")], capture_output=True, text=True, timeout=10,
            input=json.dumps(dict({"session_id": "s1", "tool_name": "Read", "tool_input": {}}, **extra)),
            env=dict(os.environ, HOME=str(tmp_path)))
        assert out.returncode == 0
        return json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"] if out.stdout else ""

    one, two = {"id": 1, "text": "a", "done": False}, {"id": 2, "text": "b", "done": False}
    assert run() == ""                                    # no list
    save([one, two], 1)
    assert run() == ""                                    # just changed
    save([dict(one, doing=True), two], 5)
    assert run() == ""                                    # in progress and recent
    save([dict(one, done=True), dict(two, done=True)], 60)
    assert run() == ""                                    # finished
    save([one, two], 5)
    assert run(agent_id="sub") == ""                      # a subagent does not own the list
    text = run()
    assert "2 of 2 open, none marked in progress" in text and "ccc tasks start N" in text
    assert run() == ""                                    # not again straight away
    marker = cc / "live-state" / "s1_tasks_nudge.json"
    seen = json.loads(marker.read_text())
    marker.write_text(json.dumps(dict(seen, at=0, count=3)))
    assert run() == ""                                    # ignored three times: quiet
    save([dict(one, doing=True), two], 11)
    assert "in progress: 1, unchanged for 11 minutes" in run()  # the list moved, so it may ask again


def test_finished_list_retires_at_the_owners_next_message(tasks_dir):
    st.apply("s1", "add", texts=["one", "two"])
    later = time.time() + 60
    with mock.patch.object(st, "_owner_input_at", return_value=later) as owner:
        assert st.get("s1")["retired"] is False  # open work stays on screen
        assert not owner.called                  # and costs no lookup
    st.apply("s1", "done", ids=[1, 2])
    assert st.get("s1")["retired"] is False      # finished, owner has not written since
    with mock.patch.object(st, "_owner_input_at", return_value=later):
        view = st.get("s1")
        assert view["retired"] is True and view["total"] == 2  # `ccc tasks list` keeps it
        view = st.apply("s1", "add", texts=["new ask"])
        assert [(t["id"], t["text"]) for t in view["tasks"]] == [(1, "new ask")]
        assert view["retired"] is False


def test_add_in_the_same_exchange_extends_a_finished_list(tasks_dir):
    st.apply("s1", "add", texts=["one"])
    st.apply("s1", "done", ids=[1])
    assert [t["id"] for t in st.apply("s1", "add", texts=["two"])["tasks"]] == [1, 2]


def test_owner_input_time_comes_from_the_transcript(tmp_path):
    import server  # noqa: F401  binds ccc_server.core
    from ccc_server import core
    path = tmp_path / "s9.jsonl"

    def user(text, stamp):
        return json.dumps({"type": "user", "timestamp": stamp, "sessionId": "s9",
                           "message": {"role": "user", "content": text}}) + "\n"

    path.write_text(user("first ask", "2026-12-21T00:30:00Z")
                    + user("[sender: wt:notify (service) \u00b7 msg 1cac055b-df2c-4b4d-9214-e527abf84795]\nclosed",
                           "2026-12-21T01:40:00Z"))
    with mock.patch.object(core, "_find_session_jsonl", return_value=path):
        assert st._owner_input_at("s9") == st._epoch("2026-12-21T00:30:00Z")
        with path.open("a") as fh:
            fh.write(user("which one member?", "2026-12-21T02:19:19Z"))
        assert st._owner_input_at("s9") == st._epoch("2026-12-21T02:19:19Z")


def test_bad_input_is_refused(tasks_dir):
    st.apply("s1", "add", texts=["one"])
    for action, kwargs in (("add", {"texts": ["  "]}), ("done", {"ids": [9]}),
                           ("done", {"ids": ["x"]}), ("done", {"ids": []}), ("rename", {})):
        with pytest.raises(ValueError):
            st.apply("s1", action, **kwargs)
    for sid in ("../etc", "a/b", "", ".."):
        with pytest.raises(ValueError):
            st.get(sid)
    with pytest.raises(ValueError):
        st.apply("s1", "add", texts=["t"] * st.MAX_TASKS)


def test_sessions_are_independent(tasks_dir):
    st.apply("a", "add", texts=["for a"])
    assert st.get("b")["total"] == 0
    assert st.get("a")["total"] == 1


def _run_hook(home, sid):
    out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"session_id": sid, "prompt": "x"}),
                         capture_output=True, text=True, env=dict(os.environ, HOME=str(home)), timeout=10)
    assert out.returncode == 0
    return json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]


def test_hook_tells_agents_about_the_list_and_counts_open_tasks(tmp_path):
    ctx = _run_hook(tmp_path, "s1")
    assert "ccc tasks add" in ctx and "3 or more separate asks" in ctx
    assert "open task" not in ctx
    d = tmp_path / ".claude" / "command-center" / "session-tasks"
    d.mkdir(parents=True)
    (d / "s1.json").write_text(json.dumps({"tasks": [
        {"id": 1, "text": "a", "done": True}, {"id": 2, "text": "b", "done": False}]}))
    assert "1 open task(s)" in _run_hook(tmp_path, "s1")
    assert "open task" not in _run_hook(tmp_path, "../s1")


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("ccc_cli_tasks", str(ROOT / "ccc"))
    spec = importlib.util.spec_from_loader("ccc_cli_tasks", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_cli_posts_own_session_or_caller_pids():
    cli = _load_cli()
    sent = []

    def fake_post(base, path, payload, timeout=60):
        sent.append((path, payload))
        return 200, {"ok": True, "tasks": [], "total": 0, "done": 0}

    with mock.patch.object(cli, "_resolve_server", return_value="http://x"), \
            mock.patch.object(cli, "_post_json", side_effect=fake_post):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sid-1", "CCC_SESSION_ID": ""}):
            assert cli.main(["tasks", "add", "one", "two"]) == 0
        env = {k: v for k, v in os.environ.items()
               if k not in ("CCC_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CODEX_THREAD_ID")}
        with mock.patch.dict(os.environ, env, clear=True):
            assert cli.main(["tasks", "done", "2"]) == 0
    assert sent[0] == ("/api/session/tasks", {"action": "add", "session_id": "sid-1", "texts": ["one", "two"]})
    assert sent[1][1]["action"] == "done" and sent[1][1]["ids"] == ["2"]
    assert "session_id" not in sent[1][1] and sent[1][1]["caller_pids"]
