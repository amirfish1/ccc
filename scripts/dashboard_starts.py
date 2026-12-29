"""Classify dashboard launch records for restart-rate reports."""

import json


def classify_starts(events, *, since=None):
    """Return counted and concurrent START timestamps in activity-log order.

    START precedes argument validation and duplicate detection. Only set
    aside a clean side launch if another process in the same invocation
    demonstrably continued through its entire lifetime. Keep crashes,
    incomplete records and exec restarts (which can reuse a PID).
    """
    # Keep pre-window evidence even when its START is too old to count.
    # Compact memory samples omit invocation_id. Resolve them only when
    # the PID and generation identify a single service invocation.
    identities = {}
    samples = {}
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
        if key:
            identities.setdefault((pid, generation), set()).add(invocation)
        elif (verb == "MEMORY_SAMPLE" and invocation is None
              and isinstance(pid, int) and isinstance(generation, str) and generation):
            first, _ = samples.get((pid, generation), (index, index))
            samples[pid, generation] = first, index
        if verb == "START" and (since is None or at >= since):
            launches.append((index, at, key))
        elif key and verb in ("MEMORY", "MEMORY_SAMPLE", "RESTART"):
            first, _ = spans.get(key, (index, index))
            spans[key] = first, index
        elif key and verb == "STOP" and data.get("reason") == "process-exit":
            exits[key] = index

    for identity, (first, last) in samples.items():
        known = identities.get(identity, set())
        if len(known) == 1:
            key = (next(iter(known)), *identity)
            start, end = spans.get(key, (first, last))
            spans[key] = min(first, start), max(last, end)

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
