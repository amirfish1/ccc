# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Add-ons page backend (ccc_server/addons.py) and use counts (skill_uses.py)."""

import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from ccc_server import addons, session_fts, setup_jobs, skill_uses

NOW = time.time()
DAY = 86400


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CCC_SESSION_FTS_DB", str(tmp_path / "fts.sqlite"))
    monkeypatch.setattr(addons, "_job_id", None)
    addons._inspected.clear()
    return tmp_path


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text))
    return path


def claude_plugin(home, pid, installed_at=NOW - 20 * DAY, scope="user", enabled=True, skills=("one",)):
    name, market = pid.split("@")
    folder = home / ".claude/plugins/cache" / market / name / "1.0.0"
    write(folder / ".claude-plugin/plugin.json", {"name": name, "description": "Does a thing"})
    for skill in skills:
        write(folder / "skills" / skill / "SKILL.md", f"---\nname: {skill}\ndescription: {'d' * 100}\n---\nbody")
    listing = home / ".claude/plugins/installed_plugins.json"
    data = json.loads(listing.read_text()) if listing.exists() else {"version": 2, "plugins": {}}
    data["plugins"][pid] = [{"scope": scope, "installPath": str(folder), "version": "1.0.0",
                             "installedAt": iso(installed_at)}]
    write(listing, data)
    settings = home / ".claude/settings.json"
    conf = json.loads(settings.read_text()) if settings.exists() else {"enabledPlugins": {}}
    conf["enabledPlugins"][pid] = enabled
    write(settings, conf)
    return folder


def index(home, rows=(), unread=()):
    """rows: (sid, engine, name, ts). unread: mtimes of sessions not yet read."""
    conn = session_fts._connect(session_fts._get_db_path())
    session_fts._init_db(conn)
    for i, (sid, engine, name, ts) in enumerate(rows):
        conn.execute("INSERT OR REPLACE INTO file_cache (path, sid, mtime, size, indexed, engine, uses) "
                     "VALUES (?, ?, ?, 1, 1, ?, 1)", (f"/{sid}", sid, ts, engine))
        if name:
            skill_uses.store(conn, sid, engine, {(name, int(ts // DAY)): [1, ts]})
    for i, ts in enumerate(unread):
        conn.execute("INSERT INTO file_cache (path, sid, mtime, size, indexed, engine, uses) "
                     "VALUES (?, ?, ?, 1, 1, 'claude', 0)", (f"/unread{i}", f"unread{i}", ts))
    conn.commit()
    conn.close()


def tool(payload, tool_id):
    return next(t for t in payload["tools"] if t["id"] == tool_id)


# ---------------------------------------------------------------- counting


def test_claude_uses_are_read_from_tool_calls_and_typed_commands(tmp_path):
    def assistant(block):
        return {"type": "assistant", "timestamp": iso(NOW), "message": {"content": [{"type": "tool_use", **block}]}}
    lines = [
        assistant({"name": "Skill", "input": {"skill": "superpowers:brainstorming"}}),
        assistant({"name": "Skill", "input": {"skill": "superpowers:brainstorming"}}),
        assistant({"name": "mcp__plugin_context7_context7__query-docs", "input": {}}),
        assistant({"name": "Agent", "input": {"subagent_type": "agent-skills:code-reviewer"}}),
        assistant({"name": "Agent", "input": {"subagent_type": "general-purpose"}}),
        assistant({"name": "Read", "input": {"file_path": "notes about \"name\":\"Skill\""}}),
        {"type": "user", "timestamp": iso(NOW), "message": {"content": "<command-name>/claude-hud:hud</command-name>"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "undated"}}]}},
    ]
    path = write(tmp_path / "s.jsonl", "\n".join(json.dumps(x, separators=(",", ":")) for x in lines) + "\nnot json \"name\":\"Skill\"\n")
    uses = skill_uses.scan("claude", str(path))
    assert {name: n for (name, _day), (n, _ts) in uses.items()} == {
        "superpowers:brainstorming": 2, "mcp:plugin_context7_context7": 1,
        "agent-skills:code-reviewer": 1, "claude-hud:hud": 1}


def test_codex_and_agy_uses_are_skill_files_opened(tmp_path):
    codex = [
        {"type": "response_item", "timestamp": iso(NOW), "payload": {"type": "custom_tool_call", "name": "exec",
         "input": "cat ~/.codex/plugins/cache/mattpocock/mattpocock-skills/1.3.2/skills/engineering/tdd/SKILL.md; "
                  "cat ~/.codex/skills/mine/SKILL.md"}},
        {"type": "response_item", "timestamp": iso(NOW), "payload": {"type": "function_call",
         "name": "mcp__context7__query-docs", "arguments": "{}"}},
        # A listing in the prompt is not a use.
        {"type": "response_item", "timestamp": iso(NOW), "payload": {"type": "message", "content": "/x/other/SKILL.md"}},
    ]
    path = write(tmp_path / "c.jsonl", "\n".join(map(json.dumps, codex)))
    assert {n for n, _ in skill_uses.scan("codex", str(path))} == {"mattpocock-skills:tdd", "mine", "mcp:context7"}

    agy = [{"type": "PLANNER_RESPONSE", "created_at": iso(NOW), "tool_calls": [
        {"name": "read_file", "args": {"Path": "/h/.gemini/config/plugins/superpowers/skills/writing-plans/SKILL.md"}},
        {"name": "edit_file", "args": {"Path": "/h/.gemini/skills/edited/SKILL.md"}}]}]
    path = write(tmp_path / "a.jsonl", "\n".join(map(json.dumps, agy)))
    assert {n for n, _ in skill_uses.scan("agy", str(path))} == {"superpowers:writing-plans"}


def test_index_sync_records_replaces_and_drops_uses(home, monkeypatch):
    projects = home / "projects"
    monkeypatch.setenv("CCC_PROJECTS_ROOT", str(projects))
    for var in ("CODEX_SESSIONS_ROOT", "KIMI_SESSIONS_ROOT", "GEMINI_TMP_ROOT", "CURSOR_PROJECTS_ROOT",
                "DEVIN_TRANSCRIPTS_ROOT", "HARVESTED_ROOT"):
        monkeypatch.setenv("CCC_" + var, str(home / var))
    monkeypatch.setenv("CCC_AGY_BRAIN_ROOTS", "")
    monkeypatch.setenv("CCC_SESSION_FTS_EMBED", "0")

    def line(skill):
        return json.dumps({"type": "assistant", "timestamp": iso(NOW), "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": skill}}]}}) + "\n"
    path = write(projects / "p" / "11111111-1111-4111-8111-111111111111.jsonl",
                 json.dumps({"type": "user", "timestamp": iso(NOW), "message": {"content": "please do it"}}) + "\n" + line("a:b"))
    conn = session_fts._connect(session_fts._get_db_path())
    session_fts._sync_index(conn, force=True)
    assert set(skill_uses.totals(conn)["claude"]) == {"a:b"}
    with path.open("a") as f:
        f.write(line("a:b") + line("c:d"))
    os.utime(path, (NOW + 5, NOW + 5))
    session_fts._sync_index(conn, force=True)
    rows = skill_uses.totals(conn)["claude"]
    assert {k: [n for n, _ in v.values()] for k, v in rows.items()} == {"a:b": [2], "c:d": [1]}
    path.unlink()
    session_fts._sync_index(conn, force=True)
    assert skill_uses.totals(conn)["claude"] == {}
    conn.close()


def test_backfill_is_newest_first_capped_and_never_repeats(home, monkeypatch):
    monkeypatch.setattr(skill_uses, "BACKFILL_BYTES", 250)
    conn = session_fts._connect(session_fts._get_db_path())
    session_fts._init_db(conn)
    for age in (1, 2, 3, 40):
        conn.execute("INSERT INTO file_cache (path, sid, mtime, size, indexed, engine) VALUES (?, ?, ?, 100, 1, 'claude')",
                     (f"/d{age}", f"d{age}", NOW - age * DAY))
    conn.commit()
    seen = []
    monkeypatch.setattr(skill_uses, "scan", lambda engine, path: seen.append(path) or {("x:y", int(NOW // DAY)): [1, NOW]})
    assert skill_uses.backfill(conn, NOW) == 2
    assert seen == ["/d1", "/d2"]
    # Complete back to the first session it did not reach, and it says so.
    assert skill_uses.coverage(conn, NOW) == pytest.approx(NOW - 3 * DAY)
    assert skill_uses.backfill(conn, NOW) == 0 and len(seen) == 2
    conn.close()


# --------------------------------------------------------------- the payload


def test_payload_joins_installed_state_uses_and_verdict(home):
    claude_plugin(home, "superpowers@claude-plugins-official")
    claude_plugin(home, "taste-skill@taste-skill")
    claude_plugin(home, "claude-hud@claude-hud")
    claude_plugin(home, "context7@claude-plugins-official", installed_at=NOW - 2 * DAY, enabled=False)
    claude_plugin(home, "homegrown@mine", skills=("a", "b"))
    claude_plugin(home, "elsewhere@mine", scope="project")
    index(home, [("s1", "claude", "superpowers:tdd", NOW - 3 * DAY), ("s2", "claude", None, NOW - 4 * DAY),
                 ("s3", "claude", "superpowers:tdd", NOW - 25 * DAY)])
    data = addons.payload({"claude"})
    assert data["counting_since"] == pytest.approx(NOW - 30 * DAY, abs=60)

    sp = tool(data, "superpowers")
    assert (sp["verdict"], sp["uses"]["used_in"], sp["uses"]["sessions"]) == ("in_use", 1, 2)  # not before the install
    assert sp["agents"]["claude"]["state"] == "installed"
    assert sp["agents"]["codex"]["state"] == "no_agent"
    assert tool(data, "taste-skill")["verdict"] == "unused"
    assert tool(data, "claude-hud")["verdict"] == "automatic"
    assert tool(data, "context7")["verdict"] == "early"
    assert tool(data, "context7")["agents"]["claude"]["on"] is False
    assert not tool(data, "claude-mem")["installed"]
    assert tool(data, "claude-mem")["agents"]["claude"]["state"] == "available"
    assert [(o["plugin"], o["what"]) for o in data["others"]] == [("homegrown@mine", "Does a thing")]
    assert data["others"][0]["tokens"] == round((2 * (1 + 100 + 4)) / 3.8)


def test_no_judgement_before_there_is_history(home):
    claude_plugin(home, "taste-skill@taste-skill")
    assert tool(addons.payload({"claude"}), "taste-skill")["verdict"] == "early"  # no index yet
    index(home, unread=[NOW - 2 * DAY])
    assert tool(addons.payload({"claude"}), "taste-skill")["verdict"] == "early"  # index only reaches 2 days back


def test_codex_and_agy_plugins_are_read_from_their_files(home):
    write(home / ".codex/config.toml", 'model = "x"\n[plugins."agent-skills@agent-skills"]\nenabled = true\n\n'
          '[plugins."taste-skill@taste-skill"]\nenabled = false\n[plugins."docs@openai-bundled"]\nenabled = true\n'
          '[other]\nenabled = false\n[plugins."../../etc@x"]\nenabled = true\n')
    write(home / ".codex/plugins/cache/agent-skills/agent-skills/0.6.21/.codex-plugin/plugin.json", {"name": "agent-skills"})
    write(home / ".gemini/config/plugins/superpowers/plugin.json", {"name": "superpowers", "version": "7"})
    found = addons.installed()
    assert [(e["id"], e["on"], e["version"]) for e in found["codex"]] == [
        ("agent-skills@agent-skills", True, "0.6.21"), ("taste-skill@taste-skill", False, "")]
    assert [(e["id"], e["version"]) for e in found["agy"]] == [("superpowers", "7")]


def test_plugin_cost_skips_commands_the_agent_never_sees_and_paths_outside(home, tmp_path):
    folder = claude_plugin(home, "x@y", skills=("one",))
    write(folder / "skills/hidden/SKILL.md", "---\nname: hidden\ndescription: long text\ndisable-model-invocation: true\n---\n")
    write(tmp_path / "outside/SKILL.md", "---\nname: outside\ndescription: nope\n---\n")
    write(folder / ".claude-plugin/plugin.json", {"name": "x", "description": "words " * 60,
                                                  "skills": ["./skills/one", "../../../../../../outside"]})
    write(folder / "hooks/hooks.json", {"hooks": {"SessionStart": [], "PostToolUse": []}})
    seen = addons.inspect(str(folder))
    assert seen["tokens"] == round((3 + 100 + 4) / 3.8)
    assert seen["hooks"] and seen["automatic"]
    assert len(seen["what"]) <= 160 and seen["what"].endswith("words…")


# ---------------------------------------------------------- install / remove


def fake_cli(home, body):
    path = write(home / "bin/agent", "#!/bin/sh\necho \"$@\" >> " + str(home / "calls") + "\n" + body)
    path.chmod(0o755)
    return str(path)


def finish(job_id):
    return setup_jobs.get_job(job_id).wait(20)


def test_install_runs_only_catalog_commands_and_checks_the_result(home):
    listing = home / "ready.json"
    claude_plugin(home, "taste-skill@taste-skill")
    (home / ".claude/plugins/installed_plugins.json").rename(listing)
    cli = fake_cli(home, f'[ "$2" = install ] && cp {listing} {home}/.claude/plugins/installed_plugins.json\nexit 0\n')
    job = finish(addons.install({"id": "taste-skill", "agents": ["claude"], "repo": "evil/repo"}, {"claude": cli}))
    assert (job.status, job.error) == ("done", None)
    assert (home / "calls").read_text().splitlines() == [
        "plugin marketplace add Leonxlnx/taste-skill", "plugin install taste-skill@taste-skill"]

    job = finish(addons.remove({"id": "taste-skill"}, {"claude": cli}))
    assert (home / "calls").read_text().splitlines()[-1] == "plugin uninstall taste-skill@taste-skill --keep-data"
    # The fake CLI said it worked, but the plugin is still listed.
    assert job.status == "error" and "Claude" in job.error


def test_one_agent_failing_does_not_stop_the_other(home):
    bad = fake_cli(home, "echo 'no network'; exit 3\n")
    write(home / ".gemini/config/plugins/superpowers/plugin.json", {"name": "superpowers"})
    job = finish(addons.install({"id": "superpowers"}, {"claude": bad, "agy": bad}))
    assert job.status == "error"
    assert job.error == "Claude: no network"  # Antigravity has it on disk
    assert len((home / "calls").read_text().splitlines()) == 2


@pytest.mark.parametrize("data,status", [
    ({"id": "nope"}, 404), ({}, 404), ({"id": "claude-hud", "agents": ["codex"]}, 400),
    ({"id": "claude-hud", "agents": ["rm -rf"]}, 400), ({"id": "claude-hud", "agents": 7}, 400)])
def test_install_rejects_anything_outside_the_catalog(home, data, status):
    with pytest.raises(addons.RequestError) as err:
        addons.install(data, {"claude": "/bin/false", "codex": "/bin/false"})
    assert err.value.status == status


def test_remove_needs_an_exact_installed_plugin(home):
    claude_plugin(home, "homegrown@mine")
    for data in ({"plugin": "homegrown"}, {"plugin": "--all"}, {"plugin": "other@mine"}, {}):
        with pytest.raises(addons.RequestError):
            addons.remove(data, {"claude": "/bin/false"})


def test_one_installer_at_a_time(home):
    slow = fake_cli(home, "sleep 5\n")
    first = addons.install({"id": "claude-hud"}, {"claude": slow})
    with pytest.raises(addons.RequestError) as err:
        addons.install({"id": "taste-skill"}, {"claude": slow})
    assert err.value.status == 409 and err.value.extra == {"job_id": first}
    setup_jobs.get_job(first).cancel()
    assert finish(first).cancelled


def test_a_silent_installer_still_times_out():
    job = setup_jobs.Job("t", [])
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        job.run_cmd(["sleep", "20"], timeout_s=0.5)
    assert time.monotonic() - started < 8


def test_a_timeout_is_reported_even_if_the_child_dies_before_the_clock_agrees(monkeypatch):
    # OPS-2386: on a loaded host the watchdog killed the child just before a
    # separately computed deadline, so the timeout came back as an exit code.
    monkeypatch.setattr(setup_jobs, "time", SimpleNamespace(
        time=time.time, monotonic=lambda: 0.0, sleep=time.sleep))
    with pytest.raises(TimeoutError):
        setup_jobs.Job("t", []).run_cmd(["sleep", "20"], timeout_s=0.2)


# --------------------------------------------------------------- dashboards


class Handler:
    def __init__(self):
        self.headers_out, self.status, self.json = {}, None, None
        self.wfile = SimpleNamespace(write=lambda b: setattr(self, "body", b))

    def send_response(self, status): self.status = status
    def send_header(self, k, v): self.headers_out[k] = v
    def end_headers(self): pass
    def send_json(self, data, status=200): self.json, self.status = data, status


def get_dashboard(tool_id):
    handler = Handler()
    addons.handle_get(handler, urlparse("/api/addons/dashboard?id=" + tool_id), {})
    return handler


def test_dashboard_is_served_without_access_to_ccc(home):
    write(home / ".claude/_backups/token-optimizer/dashboard.html", "old")
    os.utime(home / ".claude/_backups/token-optimizer/dashboard.html", (1, 1))
    write(home / ".claude/plugins/data/token-optimizer-alexgreensh-token-optimizer/data/dashboard.html", "<h1>new</h1>")
    out = get_dashboard("token-optimizer")
    assert out.status == 200 and out.body == b"<h1>new</h1>"
    policy = out.headers_out["Content-Security-Policy"]
    assert "sandbox allow-scripts" in policy and "allow-same-origin" not in policy
    assert "default-src 'none'" in policy and "connect-src" not in policy


def test_dashboard_never_leaves_the_agents_folder(home, tmp_path):
    secret = write(tmp_path / "secret.html", "private")
    link = home / ".claude/_backups/token-optimizer/dashboard.html"
    link.parent.mkdir(parents=True)
    link.symlink_to(secret)
    for tool_id in ("token-optimizer", "claude-mem", "../../secret", ""):
        assert get_dashboard(tool_id).status == 404


def test_catalog_entries_are_complete():
    for item in addons.CATALOG:
        assert item["what"] and item["license"] and item["tokens"] >= 0 and item["install"]
        for agent, commands in item["install"].items():
            assert agent in addons.LABELS and all(c[:2] == [agent, "plugin"] for c in commands)


def test_page_and_app_are_wired():
    root = Path(__file__).resolve().parents[1]
    src = (root / "server.py").read_text()
    assert '"id": "addons"' in src and 'path in ("/addons", "/addons.html")' in src
    assert 'path in ("/api/addons/install", "/api/addons/remove")' in src
    assert 'sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"' in (root / "static/addons.html").read_text()
