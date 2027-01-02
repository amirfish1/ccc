"""A sidebar read that failed because the page had no connection is marked
offline and left out of steady stats; a server stall never is (CCC-1126).

Times copy the real case: a 45 s read with no response whose report arrived
485 s later, while the server kept answering everyone else.
"""

import collections
import json
import sys
from pathlib import Path

import pytest

import server  # noqa: F401 -- resolves ccc_server.core's _core proxy
from ccc_server import cpu_accounting
from ccc_server import perf_events as pe

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import perf_gate  # noqa: E402

NOW = 1_798_822_698.6
LAG = 485.5
LOST = {"status": "threw", "wall_ms": 45008, "ttfb_ms": None, "server_ms": None}


@pytest.fixture
def sink(tmp_path, monkeypatch):
    path = tmp_path / "perf-events.jsonl"
    monkeypatch.setattr(pe, "_events_path", lambda: path)
    monkeypatch.setattr(pe, "_PAGE_LAGS", collections.OrderedDict())
    monkeypatch.setattr(pe, "_machine_load", lambda: (1.0, 16))
    monkeypatch.setattr(pe, "_PROCESS_STARTED_AT", NOW - 9000)
    monkeypatch.setattr(pe.time, "time", lambda: clock["now"])
    clock = {"now": NOW}

    def answers(times):
        monkeypatch.setattr(cpu_accounting, "_answers", collections.deque(times))

    def send(now, lag, skew=0.0, detail=None, proto="h2", kind="list_read", ms=45008, boot="b1"):
        clock["now"] = now
        pe.record_event(kind, ms, boot_id=boot, detail=detail or dict(LOST),
                        sent_at=(now - lag + skew) * 1000, page_proto=proto)
        return json.loads(path.read_text().splitlines()[-1])

    answers([NOW - 700 + 20 * i for i in range(36)])
    return send, answers


def _baseline(send, **kw):
    send(NOW - 540, 0.1, detail={"status": 304, "ttfb_ms": 290, "wall_ms": 293}, ms=293, **kw)


def test_disconnected_page_is_left_out_everywhere(sink):
    send, _ = sink
    _baseline(send)
    row = send(NOW, LAG)
    assert row["offline"] is True
    assert 484_000 < row["report_delay_ms"] < 486_000
    assert pe._exclusion_reason(row) == perf_gate._steady_reason(row) == "offline"
    assert pe._alert_rows([row]) == []
    assert pe.evaluate_breach_pattern([row]) is None


def test_background_refresh_timed_out_offline_is_left_out(sink):
    """CCC-1131: a 3 s poll timeout from the same outage, reported 419 s late.
    One whose report was held only 6 s is unproven and still counts."""
    send, _ = sink
    timed_out = {"status": "poll_timeout", "wall_ms": 3003, "ttfb_ms": None, "server_ms": None}
    _baseline(send)
    unproven = send(NOW - 500, 6.3, detail=timed_out, kind="list_poll", ms=3008)
    assert "offline" not in unproven and perf_gate._steady_reason(unproven) == ""
    lost = send(NOW, 419.5, detail=timed_out, kind="list_poll", ms=3003)
    assert lost["offline"] is True and perf_gate._steady_reason(lost) == "offline"


def test_clock_difference_neither_hides_nor_invents_a_delay(sink):
    send, _ = sink
    _baseline(send, skew=-3600)
    assert "offline" not in send(NOW, 0.1, skew=-3600)
    assert send(NOW, LAG, skew=-3600)["offline"] is True


def test_server_that_stopped_answering_still_counts(sink):
    send, answers = sink
    _baseline(send)
    answers([NOW - 700 + 20 * i for i in range(10)] + [NOW - 1])
    row = send(NOW, LAG)
    assert "offline" not in row
    assert pe._exclusion_reason(row) == ""
    assert pe.evaluate_breach_pattern([row])["kind"] == "list_read"


@pytest.mark.parametrize("change", [
    {"lag": 5.0},                                             # report came promptly
    {"proto": "http/1.1"},                                    # may be out of connections
    {"proto": ""},                                            # page does not say
    {"boot": "never-seen"},                                   # nothing to compare with
    {"detail": dict(LOST, ttfb_ms=40000)},                    # the server did answer
    {"detail": dict(LOST, status=200)},
    {"kind": "conv_open"},
])
def test_unproven_cases_count_as_slow(sink, change):
    send, _ = sink
    _baseline(send)
    args = {"lag": LAG, **change}
    assert "offline" not in send(NOW, args.pop("lag"), **args)


def test_no_record_of_answers_back_to_the_start_proves_nothing(monkeypatch):
    monkeypatch.setattr(cpu_accounting, "_answers", collections.deque())
    assert not cpu_accounting.answered_throughout(0, 100, 30)
    monkeypatch.setattr(cpu_accounting, "_answers", collections.deque([50, 75, 99]))
    assert not cpu_accounting.answered_throughout(0, 100, 30)
    monkeypatch.setattr(cpu_accounting, "_answers", collections.deque([0, 25, 50, 75, 99]))
    assert cpu_accounting.answered_throughout(1, 100, 30)


def test_slow_requests_are_not_proof_of_answering(monkeypatch):
    monkeypatch.setattr(cpu_accounting, "_answers", collections.deque())
    cpu_accounting.record("/api/health", 0.0, 20.0)
    assert not cpu_accounting._answers
    cpu_accounting.record("/api/health", 0.0, 0.01)
    assert len(cpu_accounting._answers) == 1
