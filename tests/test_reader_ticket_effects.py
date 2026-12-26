"""The sidebar reader process must keep running ticket processing."""

import server


def test_reader_child_runs_ticket_sweep_and_autopilot(monkeypatch):
    monkeypatch.setenv("CCC_CONV_READER_CHILD", "1")
    assert server._conv_reader.is_child()
    calls = []
    monkeypatch.setattr(server._idea_tickets, "sweep_rows",
                        lambda rows, **kw: calls.append(("sweep", rows, kw)))
    monkeypatch.setattr(server._idea_tickets, "autopilot_rows",
                        lambda rows, **kw: calls.append(("autopilot", rows, kw)))
    monkeypatch.setattr(server._idea_tickets, "relabel_continued_once", lambda: None)
    rows, state = [{"session_id": "s1"}], {"sessions": {}}
    server._archive_list_ticket_effects(rows, state=state)
    assert calls == [("sweep", rows, {"data": state}), ("autopilot", rows, {"data": state})]
