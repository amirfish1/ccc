# Add-ons

**Add-ons** (`/addons`) is a short, hand-picked list of popular skills and
plugins for coding agents. Install puts one into every agent you have that
supports it. The small agent buttons add it to just one. Remove takes it out.

## What you see on a card

- **Tokens added to every session.** Before you install, this is Claude Code's
  own figure for that add-on. Afterwards CCC works it out from the installed
  files, within about 10% of that figure. Tool lists that load over MCP aren't
  included, and the card says so.
- **Use.** "Used in 4 of 120 sessions since Dec 5." After at least 14 days
  without a use, the card suggests removing it. Before that it says it is too
  early to tell.
- **Runs by itself.** Some add-ons work in the background. Your transcripts
  don't show that, so CCC doesn't count uses for them or suggest removing them.
- **Dashboard.** If an add-on has its own dashboard, its name and the **Open
  dashboard** button open it.

Plugins you installed some other way are listed too, with the same facts.
Plugins installed for a single project are not.

## What installing does

CCC runs the agent's own installer, for example:

```bash
claude plugin marketplace add addyosmani/agent-skills
claude plugin install agent-skills@addy-agent-skills
```

**What Install runs** on each card shows the exact commands. You get the
author's current version. **CCC doesn't review add-on code**, and an add-on
runs with the same access as your agent, so read its source if you have doubts.

New sessions pick up the change. Sessions that are already open don't.
Removing a Claude plugin keeps the data it saved, so installing it again
continues where it left off.

## How uses are counted

CCC counts uses while it indexes your sessions for search, all on your
computer. A use is:

| Agent | Counted as a use |
|---|---|
| Claude | a skill call, a typed `/command`, or one of the plugin's agents or MCP tools |
| Codex | opening the skill's `SKILL.md`, or calling the plugin's MCP tools |
| Antigravity | opening the skill's `SKILL.md` |

Subagent transcripts aren't counted. When you first update to a version with
this page, CCC reads up to 512 MB of your newest sessions from the last 30
days. The card shows the date counting starts from.

## Dashboards

- **Token Optimizer** writes a page to disk after a session ends. CCC shows it
  in a sandbox: it can't call CCC, read your CCC data or use the network.
- **claude-mem** runs its own local server. The link works in a browser on the
  same computer. From anywhere else, the card names the computer and address.
- **Context7** opens on its website.

## API

- `GET /api/addons`: the list, what is installed, and use counts.
- `POST /api/addons/install` with `{"id": "superpowers", "agents": ["claude"]}`.
  Leave out `agents` for all of them. Returns a `job_id`; follow it at
  `GET /api/setup/jobs/<job_id>`.
- `POST /api/addons/remove` with an `id` from the list, or `{"plugin":
  "name@marketplace"}` for another installed plugin.
- `GET /api/addons/dashboard?id=token-optimizer`: the sandboxed page.

A request can only name an add-on from the list. It can't pass a repository or
a command. The list is `CATALOG` in `ccc_server/addons.py`.
