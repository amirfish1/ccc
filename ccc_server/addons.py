# Copyright (c) 2026 Amir Fish. All rights reserved.
# SPDX-License-Identifier: FSL-1.1-MIT
"""Add-ons: a short hand-picked list of popular skills and plugins for coding
agents, with one-click install and removal (the /addons page).

Installs run the agent's own installer (`claude plugin ...`, `codex plugin
...`, `agy plugin ...`) with fixed arguments from CATALOG. A request can name
a catalog id and an agent, never a repository or a command. CCC does not
review the add-ons' code; the page says so and links each source.

What is installed is read from the agents' own files, never by starting their
CLIs, so a page view costs a few file reads. Use counts come from the session
index (ccc_server/skill_uses.py).

Stdlib-only leaf module: server.py passes in the agent binary lookups.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import socket
import sqlite3
import textwrap
import threading
import time
from pathlib import Path

from ccc_server import setup_jobs, skill_uses

AGENTS = (("claude", "Claude"), ("codex", "Codex"), ("agy", "Antigravity"))
LABELS = dict(AGENTS)
INSTALL_TIMEOUT_S = 300
# Fewer days than this and "not used" says more about the calendar.
MIN_DAYS_TO_JUDGE = 14
MAX_DASHBOARD_BYTES = 30 * 1024 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,100}(?:@[A-Za-z0-9][\w.-]{0,100})?$")


def _claude(plugin, marketplace=None):
    add = [["claude", "plugin", "marketplace", "add", marketplace]] if marketplace else []
    return add + [["claude", "plugin", "install", plugin]]


def _codex(plugin, marketplace):
    return [["codex", "plugin", "marketplace", "add", marketplace],
            ["codex", "plugin", "add", plugin]]


def _agy(url):
    return [["agy", "plugin", "install", url]]


# `tokens` is Claude Code's own always-on figure (`claude plugin details`),
# measured with `stars` in December 2026. `automatic` marks tools that work
# from hooks or the status line, where a use count says nothing.
CATALOG = (
    {
        "id": "token-optimizer", "name": "Token Optimizer", "plugin": "token-optimizer",
        "repo": "alexgreensh/token-optimizer", "stars": 3400,
        "license": "PolyForm Noncommercial", "tokens": 401, "automatic": True, "hooks": True,
        "what": "Shows where your tokens go and trims the waste.",
        "notes": ["Free for noncommercial use and very small businesses. Source available, not open source."],
        "after": {"codex": {"text": "Codex needs one more command to turn on its automatic part.",
                            "url": "https://github.com/alexgreensh/token-optimizer/blob/main/docs/codex.md"}},
        "dashboard": {"kind": "file"},
        "install": {
            "claude": _claude("token-optimizer@alexgreensh-token-optimizer", "alexgreensh/token-optimizer"),
            "codex": _codex("token-optimizer@alexgreensh-token-optimizer", "alexgreensh/token-optimizer"),
        },
    },
    {
        "id": "claude-mem", "name": "claude-mem", "plugin": "claude-mem",
        "repo": "thedotmack/claude-mem", "stars": 124000, "license": "Apache-2.0",
        "tokens": 2547, "automatic": True, "hooks": True, "mcp": True,
        "what": "Remembers past sessions and brings the relevant parts into new ones.",
        "notes": ["Sends usage analytics. To stop that, run: npx claude-mem telemetry disable"],
        "dashboard": {"kind": "local"},
        "install": {
            "claude": _claude("claude-mem@thedotmack", "thedotmack/claude-mem"),
            "codex": _codex("claude-mem@claude-mem-local", "thedotmack/claude-mem"),
        },
    },
    {
        "id": "superpowers", "name": "Superpowers", "plugin": "superpowers",
        "repo": "obra/superpowers", "stars": 343000, "license": "MIT", "tokens": 706, "hooks": True,
        "what": "A full working method: brainstorm, plan, test first, review.",
        "install": {
            "claude": _claude("superpowers@claude-plugins-official"),
            "codex": _codex("superpowers@superpowers-dev", "obra/superpowers"),
            "agy": _agy("https://github.com/obra/superpowers"),
        },
    },
    {
        "id": "mattpocock-skills", "name": "Matt Pocock's skills", "plugin": "mattpocock-skills",
        "repo": "mattpocock/skills", "stars": 357000, "license": "MIT", "tokens": 1169,
        "what": "Small engineering skills: question a plan, write specs, split tickets, test first, debug.",
        "install": {
            "claude": _claude("mattpocock-skills@claude-plugins-official"),
            "codex": _codex("mattpocock-skills@mattpocock", "mattpocock/skills"),
            "agy": _agy("https://github.com/mattpocock/skills"),
        },
    },
    {
        "id": "context7", "name": "Context7", "plugin": "context7",
        "repo": "upstash/context7", "stars": 67000, "license": "MIT", "tokens": 0, "mcp": True,
        "what": "Gives the agent current library docs, so it doesn't guess from memory.",
        "notes": ["Questions go to Context7's hosted service."],
        "dashboard": {"kind": "web", "url": "https://context7.com/dashboard"},
        "install": {
            "claude": _claude("context7@claude-plugins-official"),
            "codex": _codex("context7@context7-marketplace", "upstash/context7"),
        },
    },
    {
        "id": "agent-skills", "name": "Agent Skills", "plugin": "agent-skills",
        "repo": "addyosmani/agent-skills", "stars": 127000, "license": "MIT", "tokens": 3384,
        "what": "Addy Osmani's skills for specs, testing, performance, accessibility and shipping.",
        "install": {
            "claude": _claude("agent-skills@addy-agent-skills", "addyosmani/agent-skills"),
            "codex": _codex("agent-skills@agent-skills", "addyosmani/agent-skills"),
            "agy": _agy("https://github.com/addyosmani/agent-skills"),
        },
    },
    {
        "id": "taste-skill", "name": "Taste Skill", "plugin": "taste-skill",
        "repo": "Leonxlnx/taste-skill", "stars": 133000, "license": "MIT", "tokens": 150,
        "what": "Makes generated web pages look designed instead of generic.",
        "install": {
            "claude": _claude("taste-skill@taste-skill", "Leonxlnx/taste-skill"),
            "codex": _codex("taste-skill@taste-skill", "Leonxlnx/taste-skill"),
            "agy": _agy("https://github.com/Leonxlnx/taste-skill"),
        },
    },
    {
        "id": "claude-hud", "name": "Claude HUD", "plugin": "claude-hud",
        "repo": "jarrodwatts/claude-hud", "stars": 29000, "license": "MIT", "tokens": 66, "automatic": True,
        "what": "Shows context, tools and progress in Claude Code's status line.",
        "after": {"claude": {"text": "To turn it on, type /claude-hud:hud in a Claude session."}},
        "install": {"claude": _claude("claude-hud@claude-hud", "jarrodwatts/claude-hud")},
    },
)
_BY_ID = {tool["id"]: tool for tool in CATALOG}


# ------------------------------------------------------- what is installed


def _home(agent: str) -> Path:
    if agent == "claude":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    if agent == "codex":
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return Path.home() / ".gemini"


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _iso(value) -> float:
    return skill_uses._ts(value) if value else 0.0


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _claude_installed() -> list[dict]:
    home = _home("claude")
    enabled = _read_json(home / "settings.json").get("enabledPlugins")
    enabled = enabled if isinstance(enabled, dict) else {}
    plugins = _read_json(home / "plugins" / "installed_plugins.json").get("plugins")
    out = []
    for pid, entries in (plugins if isinstance(plugins, dict) else {}).items():
        for entry in entries if isinstance(entries, list) else []:
            # Project-scoped installs belong to that repository, not this list.
            if isinstance(entry, dict) and entry.get("scope", "user") == "user" and _ID_RE.match(pid):
                out.append({"id": pid, "on": enabled.get(pid) is not False,
                            "version": str(entry.get("version") or ""),
                            "path": str(entry.get("installPath") or ""),
                            "installed_at": _iso(entry.get("installedAt"))})
                break
    return out


_TOML_PLUGIN_RE = re.compile(r'^\s*\[plugins\."([^"\n]+)"\]\s*(?:#.*)?$')


def _codex_installed() -> list[dict]:
    # tomllib needs Python 3.11; this file's plugin tables have one flag.
    try:
        lines = (_home("codex") / "config.toml").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    out, current = [], None
    for line in lines:
        table = _TOML_PLUGIN_RE.match(line)
        if table:
            pid = table.group(1)
            current = None
            if _ID_RE.match(pid) and "@" in pid:
                name, market = pid.split("@", 1)
                if market.startswith("openai-"):
                    continue  # ships with Codex
                root = _home("codex") / "plugins" / "cache" / market / name
                try:
                    versions = sorted((p for p in root.iterdir() if p.is_dir()), key=_mtime)
                except OSError:
                    versions = []
                folder = versions[-1] if versions else root
                current = {"id": pid, "on": True, "version": folder.name if versions else "",
                           "path": str(folder), "installed_at": _mtime(folder)}
                out.append(current)
        elif line.lstrip().startswith("["):
            current = None
        elif current is not None and re.match(r"^\s*enabled\s*=\s*false\b", line):
            current["on"] = False
    return out


def _agy_installed() -> list[dict]:
    root = _home("agy") / "config" / "plugins"
    try:
        folders = sorted(p for p in root.iterdir() if p.is_dir() and _ID_RE.match(p.name))
    except OSError:
        return []
    return [{"id": p.name, "on": True, "version": str(_manifest(p).get("version") or ""),
             "path": str(p), "installed_at": _mtime(p)} for p in folders]


_READERS = {"claude": _claude_installed, "codex": _codex_installed, "agy": _agy_installed}


def installed() -> dict[str, list[dict]]:
    return {agent: read() for agent, read in _READERS.items()}


def _plugin_name(plugin_id: str) -> str:
    return plugin_id.split("@", 1)[0]


# --------------------------------------------- what a plugin adds to a session

_inspect_lock = threading.Lock()
_inspected: dict[tuple, dict] = {}


def _manifest(root: Path) -> dict:
    for rel in (".claude-plugin/plugin.json", "plugin.json", ".codex-plugin/plugin.json"):
        data = _read_json(root / rel)
        if data:
            return data
    return {}


def _frontmatter(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            text = stream.read(20000)
    except OSError:
        return {}
    block = re.match(r"\ufeff?---\s*\n(.*?)\n---", text, re.S)
    out, key = {}, None
    for line in block.group(1).split("\n") if block else ():
        pair = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if pair:
            key, value = pair.group(1), pair.group(2).strip()
            out[key] = "" if value in ("|", ">", "|-", ">-") else value.strip("\"'")
        elif key and line[:1] in (" ", "\t"):
            out[key] = (out[key] + " " + line.strip()).strip()
    return out


def _entries(root: Path, manifest: dict) -> list[Path]:
    """The skill, command and agent files a plugin loads, inside `root` only."""
    base = root.resolve()

    def listed(field):
        value = manifest.get(field)
        items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
        for item in items:
            path = (root / str(item)).resolve()
            if path == base or base in path.parents:
                yield path

    found: dict[Path, None] = {}
    for folder in [base, base / "skills", *listed("skills")]:
        found.update(dict.fromkeys([folder / "SKILL.md"] if (folder / "SKILL.md").is_file() else []))
        if folder != base:
            found.update(dict.fromkeys(sorted(folder.glob("*/SKILL.md"))))
    for field in ("commands", "agents"):
        for path in [base / field, *listed(field)]:
            found.update(dict.fromkeys([path] if path.suffix == ".md" else sorted(path.glob("**/*.md"))))
    return list(found)[:500]


def inspect(folder: str) -> dict:
    """What one installed plugin adds, from its files. Cached per version."""
    root = Path(folder)
    key = (folder, _mtime(root))
    with _inspect_lock:
        if key in _inspected:
            return _inspected[key]
    manifest = _manifest(root)
    chars = 0
    for path in _entries(root, manifest):
        meta = _frontmatter(path)
        # The agent never sees these until you type the command yourself.
        if meta.get("disable-model-invocation", "").lower() == "true":
            continue
        name = meta.get("name") or (path.parent.name if path.name == "SKILL.md" else path.stem)
        chars += len(name) + len(meta.get("description", "")) + len(meta.get("when_to_use", "")) + 4
    hooks = manifest.get("hooks")
    if not isinstance(hooks, dict):
        hooks = _read_json(root / (hooks if isinstance(hooks, str) else "hooks/hooks.json"))
    events = hooks.get("hooks") if isinstance(hooks.get("hooks"), dict) else hooks
    events = sorted(str(k) for k in events if k != "description")
    out = {
        # 3.8 characters per token is within 10% of `claude plugin details`
        # on every catalog entry. MCP tool lists load at runtime: not counted.
        "tokens": round(chars / 3.8),
        "hooks": bool(events),
        "automatic": any(e not in ("SessionStart", "Setup") for e in events),
        "mcp": bool(manifest.get("mcpServers")) or (root / ".mcp.json").is_file(),
        "what": textwrap.shorten(str(manifest.get("description") or ""), 160, placeholder="…"),
        "url": next((u for u in (manifest.get("homepage"), manifest.get("repository"))
                     if isinstance(u, str) and u.startswith("https://")), ""),
    }
    with _inspect_lock:
        if len(_inspected) > 200:
            _inspected.clear()
        _inspected[key] = out
    return out


# ------------------------------------------------------------ worth keeping


class _Usage:
    """Use counts and session totals for the last 30 days, read once per view."""

    def __init__(self, now: float):
        self.now = now
        from ccc_server import session_fts
        self.rows, self.since, self.sessions = skill_uses.read(session_fts._get_db_path(), now)

    def of(self, plugin: str, places: list[tuple[str, dict]]) -> dict:
        """Uses of `plugin` since it was installed in each (agent, entry)."""
        count = used_in = total = 0
        last = 0.0
        start = self.now
        for agent, entry in places:
            begin = max(self.since or self.now, entry["installed_at"])
            start = min(start, begin)
            mtimes = self.sessions.get(agent, [])
            total += len(mtimes) - bisect.bisect_left(mtimes, begin)
            seen = {}
            for name, sessions in self.rows.get(agent, {}).items():
                if (name.startswith(plugin + ":") or name.startswith(f"mcp:plugin_{plugin}_")
                        or name in (plugin, "mcp:" + plugin)):
                    for sid, (n, ts) in sessions.items():
                        if ts >= begin:
                            count += n
                            last = max(last, ts)
                            seen[sid] = 1
            used_in += len(seen)
        return {"count": count, "used_in": used_in, "sessions": max(total, used_in),
                "last_ts": last or None, "since": start}


def verdict(uses: dict, automatic: bool, now: float) -> str:
    """in_use | automatic | early | unused"""
    if uses["count"]:
        return "in_use"
    if automatic:
        return "automatic"
    if now - uses["since"] < MIN_DAYS_TO_JUDGE * skill_uses.DAY_S:
        return "early"
    return "unused"


# --------------------------------------------------------------- dashboards


def dashboard_file(tool_id: str) -> Path | None:
    """The page an add-on writes to disk. Fixed locations inside the agents'
    own folders; the newest one wins."""
    if (_BY_ID.get(tool_id) or {}).get("dashboard", {}).get("kind") != "file":
        return None
    plugin = _BY_ID[tool_id]["plugin"]
    found = []
    for agent in ("claude", "codex"):
        home = _home(agent)
        for path in [home / "_backups" / plugin / "dashboard.html",
                     *home.glob(f"plugins/data/{plugin}-*/data/dashboard.html")]:
            try:
                real = path.resolve(strict=True)
                if home.resolve() in real.parents and real.is_file():
                    found.append((real.stat().st_mtime, real))
            except OSError:
                continue
    return max(found)[1] if found else None


def _claude_mem_port() -> int:
    # Same order as claude-mem: its setting, else 37700 plus the user id.
    settings = _read_json(Path.home() / ".claude-mem" / "settings.json")
    try:
        port = int(settings.get("CLAUDE_MEM_WORKER_PORT") or 0)
    except (TypeError, ValueError):
        port = 0
    if 1024 <= port <= 65535:
        return port
    return 37700 + (os.getuid() % 100 if hasattr(os, "getuid") else 77)


def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            return True
    except OSError:
        return False


def _dashboard(tool: dict) -> dict | None:
    spec = tool.get("dashboard")
    if not spec:
        return None
    if spec["kind"] == "web":
        return {"kind": "web", "url": spec["url"], "ready": True}
    if spec["kind"] == "local":
        port = _claude_mem_port()
        return {"kind": "local", "url": f"http://localhost:{port}/viewer", "ready": _listening(port)}
    path = dashboard_file(tool["id"])
    return {"kind": "file", "url": f"/api/addons/dashboard?id={tool['id']}", "ready": path is not None,
            "updated_at": _mtime(path) if path else None}


# Third-party page: its own origin, no network, no access to CCC's API.
DASHBOARD_CSP = ("sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; "
                 "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                 "img-src data:; font-src data:; base-uri 'none'; form-action 'none'; "
                 "frame-ancestors 'self'")


# ---------------------------------------------------------------- payload

_job_lock = threading.Lock()
_job_id: str | None = None


def _running_job() -> str | None:
    job = setup_jobs.get_job(_job_id) if _job_id else None
    return _job_id if job is not None and job.status == "running" else None


def payload(have_agents: set[str]) -> dict:
    now = time.time()
    on_disk = installed()
    usage = _Usage(now)
    claimed = set()

    def facts(plugin, places, automatic):
        uses = usage.of(plugin, places)
        # Before the first index pass there is nothing to count from.
        return {"uses": uses, "verdict": verdict(uses, automatic, now) if usage.since else "early"}

    tools = []
    for tool in CATALOG:
        agents, places, seen = {}, [], None
        for agent, _label in AGENTS:
            entry = next((e for e in on_disk[agent] if _plugin_name(e["id"]) == tool["plugin"]), None)
            if entry:
                claimed.add((agent, entry["id"]))
                places.append((agent, entry))
                seen = seen or inspect(entry["path"])
            elif agent not in tool["install"]:
                continue
            agents[agent] = {
                "state": "installed" if entry else "available" if agent in have_agents else "no_agent",
                "on": entry["on"] if entry else None,
                "version": entry["version"] if entry else None,
                "commands": [" ".join(argv) for argv in tool["install"].get(agent, [])],
                "after": tool.get("after", {}).get(agent),
            }
        row = {key: tool.get(key) for key in ("id", "name", "repo", "stars", "license", "what")}
        row.update({
            "url": "https://github.com/" + tool["repo"], "agents": agents,
            "installed": bool(places), "notes": tool.get("notes", []),
            "tokens": seen["tokens"] if seen and seen["tokens"] else tool["tokens"],
            "hooks": bool(tool.get("hooks")), "mcp": bool(tool.get("mcp")),
            "dashboard": _dashboard(tool) if places else (
                {"kind": tool["dashboard"]["kind"], "ready": False} if tool.get("dashboard") else None),
        })
        if places:
            row.update(facts(tool["plugin"], places, bool(tool.get("automatic"))))
        tools.append(row)

    others = []
    for agent, label in AGENTS:
        for entry in on_disk[agent]:
            if (agent, entry["id"]) in claimed:
                continue
            seen = inspect(entry["path"])
            others.append({
                "plugin": entry["id"], "name": _plugin_name(entry["id"]), "what": seen["what"],
                "url": seen["url"], "tokens": seen["tokens"], "hooks": seen["hooks"], "mcp": seen["mcp"],
                "installed": True, "notes": [], "dashboard": None,
                "agents": {agent: {"state": "installed", "on": entry["on"], "version": entry["version"],
                                   "commands": [], "after": None}},
                **facts(_plugin_name(entry["id"]), [(agent, entry)], seen["automatic"]),
            })
    return {"agents": [{"id": a, "label": label, "installed": a in have_agents} for a, label in AGENTS],
            "tools": tools, "others": others, "counting_since": usage.since,
            "job": _running_job(), "host": socket.gethostname()}


# --------------------------------------------------------- install / remove


class RequestError(ValueError):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def _start(title, steps) -> str:
    """One installer at a time: they share the agents' config files."""
    global _job_id
    with _job_lock:
        running = _running_job()
        if running:
            raise RequestError("Another add-on is being installed or removed", 409, job_id=running)
        _job_id = setup_jobs.start_job(title, steps, kind="addon")
        return _job_id


def _find(agent: str, plugin: str) -> dict | None:
    return next((e for e in _READERS[agent]() if _plugin_name(e["id"]) == plugin), None)


def _runner(agent, commands, binary, failures):
    def step(job):
        for argv in commands:
            before = len(job.lines)
            try:
                code = job.run_cmd([binary, *argv[1:]], env={"GIT_TERMINAL_PROMPT": "0"},
                                   cwd=Path.home(), timeout_s=INSTALL_TIMEOUT_S)
                reason = "" if code == 0 else (list(job.lines)[-1] if len(job.lines) > before else "")
            except TimeoutError as exc:
                code, reason = 1, str(exc)
            if code:
                # Keep going: one agent's failure should not block the others.
                failures[agent] = reason[:300] or f"exit code {code}"
                return False
        return None
    return step


def _verifier(plugin, agents, want, failures):
    def step(_job):
        # Trust the agents' own files, not the exit codes.
        wrong = [a for a in agents if (_find(a, plugin) is not None) != want]
        if wrong:
            raise RuntimeError("; ".join(
                f"{LABELS[a]}: {failures.get(a) or 'the installer finished but nothing changed'}" for a in wrong))
    return step


def _agent_list(value, allowed) -> list[str]:
    chosen = [value] if isinstance(value, str) else value
    if not isinstance(chosen, list) or not chosen or any(a not in allowed for a in chosen):
        raise RequestError("Pick one of: " + ", ".join(LABELS[a] for a in allowed) if allowed
                           else "No supported agent is installed on this computer")
    return list(dict.fromkeys(chosen))


def install(data: dict, binaries: dict[str, str]) -> str:
    tool = _BY_ID.get(str(data.get("id") or ""))
    if tool is None:
        raise RequestError("Unknown add-on", 404)
    allowed = [a for a in tool["install"] if a in binaries]
    agents = _agent_list(data.get("agents") or allowed, allowed)
    failures: dict[str, str] = {}
    steps = [(a, f"Installing in {LABELS[a]}", _runner(a, tool["install"][a], binaries[a], failures))
             for a in agents]
    steps.append(("check", "Checking", _verifier(tool["plugin"], agents, True, failures)))
    return _start(f"Install {tool['name']}", steps)


def remove(data: dict, binaries: dict[str, str]) -> str:
    """Remove a catalog add-on, or any plugin the page lists, from its agents."""
    tool = _BY_ID.get(str(data.get("id") or ""))
    plugin = tool["plugin"] if tool else _plugin_name(str(data.get("plugin") or ""))
    entries = {a: e for a, entries in installed().items() for e in entries
               if (_plugin_name(e["id"]) == plugin if tool else e["id"] == data.get("plugin"))}
    if not entries:
        raise RequestError("That add-on is not installed", 404)
    allowed = [a for a in entries if a in binaries]
    agents = _agent_list(data.get("agents") or allowed, allowed)
    commands = {
        # Keep what the add-on saved, so installing it again picks up from there.
        "claude": lambda pid: ["claude", "plugin", "uninstall", pid, "--keep-data"],
        "codex": lambda pid: ["codex", "plugin", "remove", pid],
        "agy": lambda pid: ["agy", "plugin", "uninstall", pid],
    }
    failures: dict[str, str] = {}
    steps = [(a, f"Removing from {LABELS[a]}",
              _runner(a, [commands[a](entries[a]["id"])], binaries[a], failures)) for a in agents]
    steps.append(("check", "Checking", _verifier(plugin, agents, False, failures)))
    return _start(f"Remove {tool['name'] if tool else plugin}", steps)


# ------------------------------------------------------------------- http


def handle_get(handler, parsed, resolvers) -> None:
    from urllib.parse import parse_qs
    if parsed.path.rstrip("/") == "/api/addons":
        from ccc_server import session_fts
        # Same kick a search gives the index; it runs in the helper process.
        session_fts._start_background_sync()
        body = payload(set(_binaries(resolvers)))
        body["counting"] = session_fts.is_indexing()
        handler.send_json(body)
        return
    path = dashboard_file((parse_qs(parsed.query).get("id") or [""])[0])
    try:
        body = path.read_bytes() if path and path.stat().st_size <= MAX_DASHBOARD_BYTES else None
    except OSError:
        body = None
    if body is None:
        handler.send_json({"ok": False, "error": "This add-on has no dashboard yet"}, 404)
        return
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Security-Policy", DASHBOARD_CSP)
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _binaries(resolvers) -> dict[str, str]:
    out = {}
    for agent, resolve in resolvers.items():
        found = resolve()
        if found.get("available") and found.get("bin"):
            out[agent] = found["bin"]
    return out


def handle_post(handler, path, resolvers) -> None:
    length = int(handler.headers.get("Content-Length", "0") or 0)
    try:
        data = json.loads(handler.rfile.read(length)) if 0 < length <= 65536 else {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        handler.send_json({"ok": False, "error": "invalid JSON body"}, 400)
        return
    action = install if path.endswith("/install") else remove
    try:
        handler.send_json({"ok": True, "job_id": action(data, _binaries(resolvers))})
    except RequestError as exc:
        handler.send_json({"ok": False, "error": str(exc), **exc.extra}, exc.status)
