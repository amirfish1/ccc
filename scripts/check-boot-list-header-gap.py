#!/usr/bin/env python3
"""Boot sidebar list first byte stays near the handler, on deployed telemetry.

CCC-893: token-holding boots that stayed on the page connection saw the
browser's first byte about 4.5s after the handler returned. The boot read
now asks the reader first. Score boot list_read ttfb on builds that contain
the fix. Missing samples stay pending.

CCC-929: the first failure was not the page connection. A reader child whose
first store load hit 'database is locked' during a restart declined every
list read (503) for its whole life, so boots fell back to 1.3-3.9 s dashboard
reads. The reader gate fails on any list read the reader still declines
READER_GRACE_S after the dashboard started, on builds containing
--reader-commit (the retry fix).

CCC-1009: a boot that stayed hidden throughout has nobody waiting on it, and
its throttled timers can stop the saved-list read and backup request from
working as they do on screen. The other sidebar gates already leave these out
(perf_gate._fully_hidden); here they are reported but not scored. A boot
visible for any part of the read still counts, and so does a reader 503.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import perf_gate

BUDGET_MS = 1500
MINIMUM = 5
READER_GRACE_S = 600


def _reader_declined(row):
    detail = row.get('detail') if isinstance(row.get('detail'), dict) else {}
    leg = detail.get('direct_leg') if isinstance(detail.get('direct_leg'), dict) else {}
    up_s = row.get('up_s')
    return (leg.get('end') == 'status-503' and isinstance(up_s, (int, float))
            and up_s >= READER_GRACE_S)


def check(events, repo, commit, reader_commit=None):
    deployed = perf_gate._Deployed(repo, commit)
    reader_deployed = perf_gate._Deployed(repo, reader_commit) if reader_commit else None
    values = []
    hidden = []
    declined = []
    rows = perf_gate._read_rows(events, datetime.now(timezone.utc) - timedelta(hours=24),
                                'list_read')
    for row in rows:
        if row.get('kind') != 'list_read':
            continue
        # CCC-973: probe pages (scripted browsers, local probe proxies and the
        # boots they started) measure the rig, not a user's boot. Ask directly:
        # warmup boots count here, and _steady_reason says 'warmup' for a probe
        # of a server that just started (CCC-1119).
        if perf_gate._is_automated(row):
            continue
        if reader_deployed is not None and reader_deployed(row) and _reader_declined(row):
            declined.append(row)
        if not deployed(row):
            continue
        detail = row.get('detail') if isinstance(row.get('detail'), dict) else {}
        boot = detail.get('boot')
        if not isinstance(boot, dict):
            continue
        ttfb = detail.get('ttfb_ms')
        if not isinstance(ttfb, (int, float)):
            continue
        (hidden if perf_gate._fully_hidden(row) else values).append(float(ttfb))
    p95 = perf_gate._percentile(values, 95) if values else None
    status = 'pending' if len(values) < MINIMUM else 'pass' if p95 <= BUDGET_MS else 'fail'
    if declined:
        status = 'fail'
    return {
        'status': status,
        'real_data': bool(values) or bool(declined),
        'evidence': {
            'commit': commit,
            'events': str(events),
            'window_hours': 24,
            'budget_ms': BUDGET_MS,
            'samples': len(values),
            'minimum': MINIMUM,
            'p95_ttfb_ms': p95,
            'hidden_samples': len(hidden),
            'hidden_max_ttfb_ms': max(hidden, default=None),
            'reader_commit': reader_commit,
            'reader_grace_s': READER_GRACE_S,
            'reader_declined': len(declined),
            'reader_declined_first': min((str(r.get('ts')) for r in declined), default=None),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--reader-commit', default=None,
                        help='score reader 503s on builds containing this commit (CCC-929)')
    parser.add_argument('--repo', default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument('--events', default=str(perf_gate.DEFAULT_EVENTS))
    args = parser.parse_args()
    print(json.dumps(check(args.events, args.repo, args.commit, args.reader_commit)))


if __name__ == '__main__':
    main()
