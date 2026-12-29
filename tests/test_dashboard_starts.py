import json

from scripts.dashboard_starts import classify_starts


def event(at, verb, pid=1, generation="a", reason="", invocation="service"):
    return at, verb, json.dumps(dict(invocation_id=invocation, pid=pid,
                                     generation=generation, reason=reason))


def test_concurrent_launch_does_not_count_as_restart():
    events = [
        event(0, "MEMORY_SAMPLE"),
        event(260, "START", 2, "b"),
        event(261, "STOP", 2, "b", "process-exit"),
        event(300, "MEMORY_SAMPLE"),
        event(505, "RESTART"),
        event(505, "START", 1, "c"),
        event(2310, "START", 1, "d"),
    ]
    assert classify_starts(events) == ([505, 2310], [260])
    # Without proof of continuity or clean exit the three-start alert stays.
    for replacement in [event(261, "STOP", 2, "b", "uncaught-error"),
                        event(261, "STOP", 2, "b", "process-exit", "other"),
                        (261, "STOP", "broken")]:
        assert classify_starts(events[:2] + [replacement] + events[3:]) == (
            [260, 505, 2310], [])
    assert classify_starts(events[1:]) == ([260, 505, 2310], [])


def test_fast_sequential_restarts_and_legacy_starts_remain_visible():
    events = [event(0, "MEMORY_SAMPLE"), event(1, "START", 2, "b"),
              event(2, "STOP", 2, "b", "process-exit"),
              event(3, "START", 1, "c"), event(4, "MEMORY_SAMPLE", 1, "c"),
              (5, "START", None)]
    assert classify_starts(events) == ([1, 3, 5], [])


def test_window_moves_past_service_identity_before_concurrent_launch():
    events = [
        event(0, "START"),
        event(30, "MEMORY"),
        event(6000, "MEMORY_SAMPLE", invocation=None),
        event(6260, "START", 2, "b"),
        event(6261, "STOP", 2, "b", "process-exit"),
        event(6300, "MEMORY_SAMPLE", invocation=None),
        event(6500, "RESTART"),
        event(6500, "START", 1, "c"),
        event(8310, "START", 1, "d"),
    ]
    expected = ([6500, 8310], [6260])
    assert classify_starts(events, since=5900) == expected
    assert classify_starts(events, since=6261) == ([6500, 8310], [])
    # A truncated log can still identify the generation from RESTART.
    assert classify_starts(events[2:]) == expected
    assert classify_starts(events[:6], since=6260) == ([], [6260])
    # Missing or conflicting identity must leave the alert intact.
    assert classify_starts(events[2:6]) == ([6260], [])
    conflict = event(31, "MEMORY", invocation="other")
    assert classify_starts([conflict] + events[2:], since=5900) == (
        [6260, 6500, 8310], [])
