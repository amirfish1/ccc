"""Sub-agents live in the session list, not in tabs inside a conversation."""

import pathlib
import unittest

STATIC = pathlib.Path(__file__).resolve().parents[1] / "static"


class TestSubagentNoPaneTabs(unittest.TestCase):
    def test_no_pane_tab_strip(self):
        for name in ("conversation-core.js", "conversation-events.js", "conversation-selection.js"):
            source = (STATIC / name).read_text()
            self.assertNotIn("conv-tab-strip", source, name)
            self.assertNotIn("_convPane" + "EnsureSubagentTab", source, name)

    def test_subagent_stream_stays_out_of_parent_pane(self):
        core = (STATIC / "conversation-core.js").read_text()
        start = core.index("function ensureStreamingBubble(")
        head = core[start:start + 600]
        self.assertIn("if (opts && opts.parentToolUseId) return null;", head)

    def test_background_command_card_has_no_transcript_button(self):
        text = (STATIC / "conversation-text.js").read_text()
        self.assertIn(r"!/^Background command\b/.test(n.summary || '')", text)


if __name__ == "__main__":
    unittest.main()
