"""Optional per-machine command rules (docs/command-rules.md, CCC-1028): the
Claude and the Codex/Kimi hook refuse the same commands with the rule's reason,
and no file or a broken rule never blocks anything."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HOOKS = os.path.join(os.path.dirname(__file__), "..", "hooks")
RULE = {
    "match": [r"(?:^|[\s;|&(])ssh\s[^\n;|&]*\bbuild-box\b", r"\bmake\s+release\b"],
    "unless": r"\bsafe-release\b",
    "reason": "Use safe-release.",
}
RAW = "cat > run.sh <<'E'\nmake release\nE\ntar cf - run.sh | ssh -o ConnectTimeout=8 build-box 'bash run.sh'"


class HostRulesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name

    def write(self, text):
        folder = os.path.join(self.home, ".claude", "command-center")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "command-rules.json"), "w") as f:
            f.write(text)

    def reasons(self, command, tool="Bash"):
        """(Claude hook's deny reason, Codex hook's), "" when it may run."""
        out = []
        for hook in ("pre-tool-use.py", "pre-tool-use-codex.py"):
            run = subprocess.run(
                [sys.executable, os.path.join(HOOKS, hook)], capture_output=True, text=True, timeout=30,
                input=json.dumps({"tool_name": tool, "tool_input": {"command": command}}),
                env=dict(os.environ, HOME=self.home))
            if hook == "pre-tool-use.py":
                self.assertEqual(run.returncode, 0)
                out.append(json.loads(run.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
                           if run.stdout else "")
            else:
                self.assertEqual(run.returncode, 2 if run.stderr else 0)
                out.append(run.stderr.strip())
        return tuple(out)

    def test_no_file_means_no_rules(self):
        self.assertEqual(self.reasons(RAW), ("", ""))

    def test_refuses_only_when_every_match_is_found_and_unless_is_not(self):
        self.write(json.dumps([RULE]))
        want = "Blocked by a rule on this machine: Use safe-release."
        self.assertEqual(self.reasons(RAW), (want, want))
        self.assertEqual(self.reasons(RAW, tool="Monitor"), (want, want))
        for allowed in ("make release", "ssh build-box uptime", "ssh build-box 'safe-release make release'"):
            self.assertEqual(self.reasons(allowed), ("", ""), allowed)

    def test_broken_rules_are_skipped_and_the_rest_still_apply(self):
        for text in ("not json", "{}", '["x"]'):
            self.write(text)
            self.assertEqual(self.reasons(RAW), ("", ""), text)
        self.write(json.dumps([{"match": "(", "reason": "x"}, {"match": [], "reason": "x"},
                               {"match": "ssh"}, 7, RULE]))
        self.assertIn("Use safe-release.", self.reasons(RAW)[0])


if __name__ == "__main__":
    unittest.main()
