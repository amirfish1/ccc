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
