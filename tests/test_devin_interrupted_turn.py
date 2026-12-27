import json

import server
from ccc_server import devin


def _row(role, content, mid):
    return json.dumps({"message_id": mid, "role": role, "content": content,
                       "metadata": {"created_at": "2026-12-27T16:38:47Z"}})


def test_stop_marker_ends_the_turn():
    ev = devin._devin_cli_parse_message_row(
        _row("system", "[Work stopped by user]", "m1"), 0, set(), "")
    assert ev["type"] == "result" and ev["subtype"] == "interrupted"


def test_marker_dropped_when_acp_already_recorded_the_end(monkeypatch):
    marker = devin._devin_cli_parse_message_row(
        _row("system", "[Work stopped by user]", "m1"), 0, set(), "")
    marker["line"] = 1
    monkeypatch.setattr(devin, "_devin_acp_result_rows", lambda _: [
        {"type": "result", "subtype": "cancelled", "line": 7,
         "ts": "2026-12-27T16:38:48.100000Z"}])
    merged = devin._merge_devin_acp_result_events("x", [marker])
    assert [e["subtype"] for e in merged] == ["cancelled"]
