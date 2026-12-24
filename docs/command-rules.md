# Command rules for one machine

CCC's PreToolUse hooks can refuse shell commands you never want an agent to run
on a particular machine, and tell the agent what to do instead. The rules live
in an optional file. Without it, nothing changes.

Create `~/.claude/command-center/command-rules.json`:

```json
[
  {
    "match": ["(?:^|[\\s;|&])ssh\\s[^\\n;|&]*\\bbuild-box\\b", "\\bmake\\s+release\\b"],
    "unless": "\\bsafe-release\\b",
    "reason": "Release on build-box only through ~/bin/safe-release."
  }
]
```

- `match`: one Python regular expression, or a list that must all be found.
- `unless` (optional): a regular expression that lets the command run.
- `reason`: what the agent reads when the command is refused. Name the safe way.

Patterns search the whole command text, including heredoc bodies and quoted
remote commands. Rules are read on every call, so edits apply immediately. They
cover the agents whose CCC PreToolUse hook is installed (Claude Code, Codex,
Kimi Code and Grok).

This is a guard against accidents, not a security boundary. It sees only the
command text: a script written earlier and run by name is not inspected. A
missing or invalid file, and any rule with a bad pattern or no `reason`, is
ignored and the command runs, so test a new rule:

```bash
echo '{"tool_name":"Bash","tool_input":{"command":"ssh build-box make release"}}' \
  | python3 ~/.claude/command-center/hooks/pre-tool-use-codex.py; echo "exit $?"
```

Exit status 2 with your reason means the rule works.
