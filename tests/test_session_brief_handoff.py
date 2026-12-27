"""Continuation handoff fields of `ccc brief`: the newest ask is kept in
full, footer JSON does not eat the last-reply budget, and the footer's
unfinished work is listed as open items."""

import json

import ccc_server.session_brief as session_brief

SEP = "\n---\n"


def _reply_with_footer(body, next_step="None.", actions=()):
    completion = {"version": 1, "remaining_actions": [
        {"text": t, "confidence": 0.9, "downside": 0.1, "reversible": True, "within_scope": True}
        for t in actions]}
    return (body + "\n<session-state>\nDID: x\nINSIGHT: y\nNEXT_STEP_USER: " + next_step
            + "\n<!--\nNEXT_ACTION: null\nCOMPLETION: " + json.dumps(completion) + "\n-->\n</session-state>")


def test_newest_ask_is_kept_far_past_the_old_150_char_stub():
    newest = "Okay yeah, I really like the plan. " + "We must check the API for the release. " * 20
    asks = session_brief._last_user_asks(SEP.join(["older ask " * 80, newest]))
    assert len(asks) == 2
    assert "check the API" in asks[-1]
    assert len(asks[-1]) > 600
    assert len(asks[0]) <= session_brief.ASK_CHARS + 1


def test_open_items_lists_remaining_actions_and_user_step():
    report = SEP.join(["earlier", _reply_with_footer(
        "Draft is ready.", next_step="Approve sending the Tony recap draft.",
        actions=["Send Tony recap draft (Gmail draft r-123)", "Port number after A2P approval"])])
    items = session_brief._open_items(report)
    assert items[0].startswith("user: Approve sending the Tony recap draft")
    assert "Send Tony recap draft (Gmail draft r-123)" in items
    assert "Port number after A2P approval" in items


def test_open_items_empty_without_footer_or_when_nothing_pending():
    assert session_brief._open_items("plain reply, no footer") == []
    assert session_brief._open_items(_reply_with_footer("done", actions=())) == []


def test_last_reply_drops_footer_json_but_keeps_visible_lines():
    body = "The fix is live. " * 10
    reply = session_brief._last_reply(_reply_with_footer(body, actions=["a" * 3000]))
    assert "COMPLETION" not in reply
    assert "NEXT_ACTION" not in reply
    assert "The fix is live." in reply
    assert "NEXT_STEP_USER: None." in reply


BOILER = ("You are continuing a task from an earlier Claude session, which ran long.\n\n"
          "Origin session id: 1ecf209c-75d4-4e01-b61d-60d208be6756\nnote\n  ls x\n\n"
          "Task: {task}\n\nRetrieve context SELECTIVELY. Never open or Read the whole transcript")


def test_continuation_boilerplate_is_reduced_to_the_users_request():
    prompts = SEP.join([BOILER.format(task="show used and week-elapsed as two separate bars"),
                        "looks good", "ship it"])
    assert session_brief._first_user_ask(prompts) == "show used and week-elapsed as two separate bars"
    asks = session_brief._last_user_asks(SEP.join([BOILER.format(task="check the robinhood mcp"), "ok"]))
    assert asks == ["check the robinhood mcp", "ok"]


def test_first_ask_skips_injected_messages():
    prompts = SEP.join(["[watchtower] BECKY-1:run queued", "build the analytics page"])
    assert session_brief._first_user_ask(prompts) == "build the analytics page"


def test_next_step_survives_an_unchanged_footer():
    report = SEP.join([_reply_with_footer("Asked.", next_step="Answer [Q7:colour]."),
                       "Noted. <session-state>UNCHANGED</session-state>"])
    assert session_brief._next_step(report, "sid") == "Answer [Q7:colour]."
    assert session_brief._next_step("plain reply", "sid") == ""


def test_owner_limits_keeps_the_users_own_sentences():
    prompts = SEP.join([
        "Build the page. Don't send anything to customers.",
        "[watchtower] never mind this injected line",
        "looks good <pasted_content id=1>never from a paste</pasted_content id=1>",
    ])
    assert session_brief._owner_limits(prompts) == ["Don't send anything to customers."]


def test_open_questions_are_the_sessions_own_unanswered_tags(monkeypatch):
    def q(tag, sid, answered=False):
        return {"tag": tag, "answered": answered,
                "first": {"sid": sid, "text": f"intro\n## {tag} Which colour?\nmore"}}

    monkeypatch.setattr(session_brief._qtags, "payload", lambda tickets=None: {"questions": [
        q("[Q1:a]", "me"), q("[Q2:b]", "me", answered=True), q("[Q3:c]", "other")]})
    assert session_brief._open_questions({"me"}) == [
        {"tag": "[Q1:a]", "question": "[Q1:a] Which colour?", "ticket": "",
         "text": "more"}]


def test_open_questions_carry_the_explanation_for_the_newest_only(monkeypatch):
    def q(n):
        tag = f"[Q{n}:x]"
        return {"tag": tag, "answered": False, "first": {"sid": "me", "text": (
            f"intro\n## {tag} Principle\n> the rule\n<!-- Q_ACTION: [] -->\nwhat stays yours\n"
            "<session-state>\nDID: x\n</session-state>")}}

    monkeypatch.setattr(session_brief._qtags, "payload",
                        lambda tickets=None: {"questions": [q(n) for n in range(1, 6)]})
    texts = [o["text"] for o in session_brief._open_questions({"me"})]
    assert texts[:2] == ["", ""]
    assert all("the rule" in t and "what stays yours" in t for t in texts[2:])
    assert not any("Q_ACTION" in t or "DID" in t or "intro" in t for t in texts)


def test_branch_prefers_the_transcript_tail(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text('{"gitBranch":"old"}\n{"gitBranch":"feat/x"}\n')
    assert session_brief._branch(str(path), {}) == "feat/x"
    assert session_brief._branch("", {"abc": {"branch": "main"}}) == "main"


def test_owner_limits_skips_talk_and_worker_dispatch_prompts():
    prompts = SEP.join(["Run `wt claim -q X`. Never force push.", "I don't understand. Why don't we do this?"])
    assert session_brief._owner_limits(prompts) == []
