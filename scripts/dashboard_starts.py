"""Classify dashboard launch records for restart-rate reports."""

import json


def classify_starts(events):
    """Return counted and concurrent START timestamps in activity-log order.

    START precedes argument validation and duplicate detection. Only set
    aside a clean side launch if another process in the same invocation
    demonstrably continued through its entire lifetime. Keep crashes,
    incomplete records and exec restarts (which can reuse a PID).
    """
    spans = {}
    exits = {}
    launches = []
    for index, (at, verb, detail) in enumerate(events):
        try:
            data = json.loads(detail)
        except (ValueError, TypeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        key = (data.get("invocation_id"), data.get("pid"), data.get("generation"))
        invocation, pid, generation = key
        if not (isinstance(invocation, str) and invocation and isinstance(pid, int)
                and isinstance(generation, str) and generation):
            key = None
        if verb == "START":
            launches.append((index, at, key))
        elif key and verb in ("MEMORY", "MEMORY_SAMPLE", "RESTART"):
            first, _ = spans.get(key, (index, index))
            spans[key] = first, index
        elif key and verb == "STOP" and data.get("reason") == "process-exit":
            exits[key] = index

    counted, concurrent = [], []
    for index, at, key in launches:
        if key in exits and key not in spans and any(
            invocation == key[0] and pid != key[1] and first < index < exits[key] < last
            for (invocation, pid, _), (first, last) in spans.items()
        ):
            concurrent.append(at)
        else:
            counted.append(at)
    return counted, concurrent
