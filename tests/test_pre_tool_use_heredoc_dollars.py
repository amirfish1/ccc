"""In bypass mode the PreToolUse hook refuses the one command shape that still
makes Claude Code open a permission prompt: `$$` in a heredoc body next to
other commands (CCC-1041)."""

import importlib.util
import json
import os
import subprocess
import sys
import unittest

HOOK = os.path.join(os.path.dirname(__file__), "..", "hooks", "pre-tool-use.py")

# The shape that stalled a session: write a browser script, then run it.
STALLED = (
    "cd /tmp/demo\n"
    "cat > check.cjs <<'EOF'\n"
    "console.log((await f.$$('.go')).length);\n"
    "EOF\n"
    'timeout 90 node check.cjs "file://$PWD/index.html" | tail -2'
)


def _load():
    spec = importlib.util.spec_from_file_location("pre_tool_use_hook", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(command, **extra):
    payload = {"session_id": "", "tool_name": "Bash",
               "tool_input": {"command": command}, **extra}
    return subprocess.run(
        [sys.executable, HOOK], input=json.dumps(payload),
        capture_output=True, text=True, timeout=10,
    ).stdout


class UnparseableHeredocTest(unittest.TestCase):
    def setUp(self):
        self.f = _load().unparseable_heredoc

    def test_flags_dollars_in_a_heredoc_next_to_other_commands(self):
        for cmd in [
            STALLED,
            "python3 - <<'EOF'\ns = '`$${amount}`'\nEOF\ngit diff --stat",
            'U=$(echo hi)\ncat > a.js <<EOF\np.$$(".x")\nEOF',
            "cat > a <<'A'\nplain\nA\ncat > b <<-\"B\"\n\tDO $$\n\tB\necho done",
        ]:
            self.assertTrue(self.f(cmd), cmd)

    def test_allows_commands_that_run_without_a_prompt(self):
        for cmd in [
            "cat > a.js <<'EOF'\np.$$('.go')\nEOF",      # a lone heredoc
            "cat > a.js <<'EOF'\np.$$('.go')\nEOF\n\n",  # trailing blank lines
            "cat > a.js <<'EOF'\np.$eval('.go')\nEOF\nnode a.js",
            "echo $$ > pid\ncat > a <<'EOF'\nplain\nEOF",  # `$$` outside the body
            "echo \"pid $$\"\nls",
            "",
            None,
        ]:
            self.assertFalse(self.f(cmd), cmd)

    def test_hook_refuses_only_in_bypass_mode_and_names_the_fix(self):
        decision = json.loads(_run(STALLED, permission_mode="bypassPermissions"))["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("Write tool", decision["permissionDecisionReason"])
        # Elsewhere a prompt is what the user asked for.
        self.assertEqual(_run(STALLED, permission_mode="default"), "")
        self.assertEqual(_run(STALLED), "")


if __name__ == "__main__":
    unittest.main()
