"""scripts/perf_gate.py: the cmd: acceptance gate over perf-events.jsonl."""

import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "perf_gate", Path(__file__).resolve().parent.parent / "scripts" / "perf_gate.py")
perf_gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(perf_gate)


def _iso(minutes_ago):
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return t.isoformat().replace("+00:00", "Z")


class PerfGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "perf-events.jsonl"

    def _write(self, rows):
        with open(self.path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def _run(self, *args):
        return perf_gate.main(["--events", str(self.path), "--commit", "", *args])

    def test_passes_when_p95_within_budget(self):
        self._write([{"ts": _iso(5), "kind": "conv_open", "ms": 300 + i} for i in range(20)])
        self.assertEqual(self._run("--kind", "conv_open", "--p95-ms", "1000"), 0)

    def test_fails_when_p95_over_budget(self):
        rows = [{"ts": _iso(5), "kind": "conv_open", "ms": 300} for _ in range(18)]
        rows += [{"ts": _iso(5), "kind": "conv_open", "ms": 9000} for _ in range(2)]
        self._write(rows)
        self.assertEqual(self._run("--kind", "conv_open", "--p95-ms", "1000"), 1)

    def test_fails_without_enough_samples(self):
        self._write([{"ts": _iso(5), "kind": "conv_open", "ms": 100}])
        self.assertEqual(self._run("--kind", "conv_open", "--p95-ms", "1000"), 1)

    def test_ignores_other_kinds_old_rows_and_excluded_status(self):
        rows = [{"ts": _iso(5), "kind": "list_read", "ms": 50,
                 "detail": {"status": 200}} for _ in range(20)]
        rows += [{"ts": _iso(5), "kind": "list_read", "ms": 1,
                  "detail": {"status": 304}} for _ in range(100)]
        rows += [{"ts": _iso(60 * 48), "kind": "list_read", "ms": 99999} for _ in range(50)]
        rows += [{"ts": _iso(5), "kind": "conv_open", "ms": 99999} for _ in range(50)]
        self._write(rows)
        self.assertEqual(self._run("--kind", "list_read", "--p95-ms", "100",
                                   "--exclude-status", "304"), 0)
        # 304s excluded => exactly the 20 real reads count
        self.assertEqual(self._run("--kind", "list_read", "--p95-ms", "100",
                                   "--exclude-status", "304", "--min-samples", "21"), 1)

    def test_where_scores_one_detail_slice(self):
        # CCC-144: prepared speaker starts are gated apart from cold ones,
        # and selection reads count in neither.
        rows = [{"ts": _iso(5), "kind": "tts_start", "ms": 30,
                 "detail": {"head": "ready", "target": "turn"}} for _ in range(20)]
        rows += [{"ts": _iso(5), "kind": "tts_start", "ms": 1500,
                  "detail": {"head": h, "target": "turn"}} for h in ("none", "generating") * 10]
        rows += [{"ts": _iso(5), "kind": "tts_start", "ms": 9000,
                  "detail": {"head": "none", "target": "selection"}} for _ in range(5)]
        self._write(rows)
        prepared = ("--kind", "tts_start", "--where", "head=ready", "--where", "target!=selection")
        cold = ("--kind", "tts_start", "--where", "head=none,generating", "--where", "target!=selection")
        self.assertEqual(self._run(*prepared, "--p95-ms", "300", "--min-samples", "20"), 0)
        self.assertEqual(self._run(*cold, "--p95-ms", "2000", "--min-samples", "20"), 0)
        self.assertEqual(self._run(*cold, "--p95-ms", "300", "--min-samples", "20"), 1)
        # unfiltered, the selection reads blow the budget
        self.assertEqual(self._run("--kind", "tts_start", "--p95-ms", "2000"), 1)
        with self.assertRaises(SystemExit):
            self._run("--kind", "tts_start", "--p95-ms", "1", "--where", "head")

    def test_unknown_commit_counts_no_samples(self):
        self._write([{"ts": _iso(5), "kind": "conv_open", "ms": 100, "build": "deadbeef"}
                     for _ in range(20)])
        rc = perf_gate.main(["--events", str(self.path), "--commit", "0" * 40,
                             "--repo", self._tmp.name, "--kind", "conv_open",
                             "--p95-ms", "1000"])
        self.assertEqual(rc, 1)


class SteadyStateTest(PerfGateTest):
    """--steady-state: warmup=false, load1<=ncpu, >=30 min after boot (Q968)."""

    def _row(self, ms, **over):
        r = {"ts": _iso(5), "kind": "list_read", "ms": ms, "warmup": False,
             "load1": 2.0, "ncpu": 16, "up_s": 7200}
        r.update(over)
        return r

    def test_excludes_warmup_load_and_boot_samples(self):
        calm = [self._row(300) for _ in range(5)]
        bad = ([self._row(9000, warmup=True)] + [self._row(9000, load1=30.0)]
               + [self._row(9000, up_s=60)])
        self._write(calm + bad)
        self.assertEqual(self._run("--kind", "list_read", "--p95-ms", "1000",
                                   "--min-samples", "5", "--steady-state"), 0)
        self.assertEqual(self._run("--kind", "list_read", "--p95-ms", "1000",
                                   "--min-samples", "5"), 1)

    def test_filtering_alone_does_not_pass(self):
        self._write([self._row(300)] + [self._row(9000, load1=30.0) for _ in range(9)])
        self.assertEqual(self._run("--kind", "list_read", "--p95-ms", "1000",
                                   "--min-samples", "5", "--steady-state"), 1)

    def test_reports_included_and_excluded_counts(self):
        import contextlib, io
        self._write([self._row(300) for _ in range(3)] + [self._row(9, warmup=True)])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self._run("--kind", "list_read", "--p95-ms", "1000", "--min-samples", "1",
                      "--steady-state")
        self.assertIn("steady-state: 3 included, 1 excluded", buf.getvalue())
        self.assertIn("warmup=1", buf.getvalue())


if __name__ == "__main__":
    unittest.main()


def test_rows_beyond_a_tail_window_are_still_counted(tmp_path):
    # CCC-144: a fixed tail window hid every tts sample behind other kinds.
    import json, importlib.util, pathlib
    spec = importlib.util.spec_from_file_location(
        "perf_gate_mod", pathlib.Path(__file__).resolve().parent.parent / "scripts" / "perf_gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    f = tmp_path / "ev.jsonl"
    lines = [json.dumps({"ts": "2026-11-11T00:00:00Z", "kind": "tts_start", "ms": 5})]
    lines += [json.dumps({"ts": "2026-11-11T01:00:00Z", "kind": "list_read", "ms": 1,
                          "pad": "x" * 1000}) for _ in range(20000)]
    f.write_text("\n".join(lines) + "\n")
    rows = mod._read_rows(str(f), __import__("datetime").datetime(2020, 1, 1, tzinfo=__import__("datetime").timezone.utc), "tts_start")
    assert len(rows) == 1


def test_multi_kind_window_keeps_boundary_and_out_of_order_rows(tmp_path):
    since = datetime(2026, 1, 2, 9, 0, 0, 500000, tzinfo=timezone.utc)
    events = tmp_path / "events.jsonl"
    rows = [
        {"ts": "2026-01-02T09:00:02Z", "kind": "live_build", "ms": 1},
        {"ts": "2026-01-02T08:59:59Z", "kind": "list_read", "ms": 2},
        {"ts": "2026-01-02T09:00:00.499999Z", "kind": "list_read", "ms": 3},
        {"ts": "2026-01-02T09:00:00.500000Z", "kind": "list_read", "ms": 4},
        {"ts": "2026-01-02T08:00:01-01:00", "kind": "archive_load", "ms": 5},
        {"kind": "list_read", "ts": "2026-01-02T09:00:01Z", "ms": 6},
        {"ts": "2026-01-02T09:00:01Z", "kind": "conv_open", "ms": 7},
    ]
    events.write_text("\n".join(map(json.dumps, rows)) + "\n")

    selected = perf_gate._read_rows_for_kinds(
        events, since, ("live_build", "list_read", "archive_load"))

    assert [row["ms"] for row in selected] == [1, 4, 5, 6]


def test_rows_older_than_the_fix_commit_skip_the_git_ancestry_check():
    # A sample logged before the fix was committed cannot come from a build
    # containing it; answering without git keeps 7-day windows fast (CCC-691).
    repo = str(Path(__file__).resolve().parent.parent)
    head = perf_gate._git(repo, "rev-parse", "HEAD")[1].strip()
    deployed = perf_gate._Deployed(repo, head)
    assert deployed.commit_time is not None
    before = {"build": head, "_ts": deployed.commit_time - timedelta(seconds=1)}
    after = {"build": head, "_ts": deployed.commit_time + timedelta(seconds=1)}
    assert deployed(before) is False and deployed.cache == {}
    assert deployed(after) is True and deployed.cache == {head: "contains"}


def test_samples_from_pages_loaded_before_the_fix_do_not_count():
    # CCC-735: a desktop tab loaded days before the fix kept running its old
    # scripts while the server build "contained" the fix; 38 of 57 list_read
    # gate samples were that one tab. The page's load time decides.
    repo = str(Path(__file__).resolve().parent.parent)
    head = perf_gate._git(repo, "rev-parse", "HEAD")[1].strip()
    deployed = perf_gate._Deployed(repo, head)
    fix = deployed.commit_time
    later = fix + timedelta(hours=3)

    def row(detail, kind="list_read", ms=500):
        return {"kind": kind, "ms": ms, "build": head, "_ts": later, "detail": detail}

    old_t0 = (fix - timedelta(days=3)).timestamp() * 1000
    new_t0 = (fix + timedelta(minutes=5)).timestamp() * 1000
    assert deployed(row({"page_t0": old_t0})) is False
    assert deployed(row({"page_t0": new_t0})) is True
    # Within the clock-skew allowance the page already had the edited files.
    near_t0 = (fix - timedelta(seconds=30)).timestamp() * 1000
    assert deployed(row({"page_t0": near_t0})) is True
    # Older list beacons: start_nav_ms (+ wall time) before the row time.
    three_days_ms = 3 * 86400 * 1000
    assert deployed(row({"start_nav_ms": three_days_ms + 3 * 3600 * 1000, "wall_ms": 900})) is False
    assert deployed(row({"start_nav_ms": 60_000, "wall_ms": 900})) is True
    # start_nav_ms only means navigation-relative on list beacons; rows with
    # no page information keep the build-only verdict.
    assert deployed(row({"start_nav_ms": three_days_ms * 2}, kind="conv_open")) is True
    assert deployed(row(None)) is True
    assert deployed(row({"page_t0": True})) is True


def test_page_loaded_at_prefers_page_t0_and_never_predates_the_read():
    ts = datetime(2026, 11, 28, 16, 0, tzinfo=timezone.utc)
    t0 = datetime(2026, 11, 25, 1, 0, tzinfo=timezone.utc)
    assert perf_gate.page_loaded_at(
        {"kind": "list_read", "_ts": ts, "detail": {"page_t0": t0.timestamp() * 1000,
                                                    "start_nav_ms": 5}}) == t0
    got = perf_gate.page_loaded_at(
        {"kind": "list_poll", "_ts": ts, "ms": 400, "detail": {"start_nav_ms": 1000}})
    assert got == ts - timedelta(milliseconds=1400)
    assert perf_gate.page_loaded_at({"kind": "list_read", "_ts": ts, "detail": {}}) is None
    assert perf_gate.page_loaded_at({"kind": "list_read", "_ts": ts, "detail": "x"}) is None


def _writer_row(ts, kind="live_build", ms=1, pad=""):
    # Same leading layout as ccc_server/perf_events.record_event.
    return json.dumps({"ts": ts.isoformat().replace("+00:00", "Z"), "kind": kind,
                       "ms": ms, "detail": {"pad": pad}})


def test_window_read_seeks_past_history_without_dropping_rows(tmp_path):
    # CCC-736: a 428 MB unrotated sink was read from byte 0 by every check, and
    # three checks at once passed WatchTower's 30 s deadline. The reader now
    # bisects to the window; it must keep exactly what a full scan keeps,
    # including rows appended a little out of order near the boundary.
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    lines = [_writer_row(start + timedelta(seconds=10 * i), ms=i, pad="x" * 200)
             for i in range(20000)]
    since = start + timedelta(seconds=10 * 15000)
    # A row stamped inside the window but appended 2 s late, behind older rows.
    lines.insert(15003, _writer_row(since + timedelta(seconds=5), ms=-1))
    events = tmp_path / "events.jsonl"
    events.write_text("\n".join(lines) + "\n")

    with open(events, "rb") as f:
        offset = perf_gate._window_start_offset(f, since - perf_gate.SEEK_MARGIN)
    assert offset > events.stat().st_size // 2  # History skipped, not scanned.

    seeked = perf_gate._read_rows_for_kinds(events, since, ("live_build",))
    original = perf_gate._window_start_offset
    try:
        perf_gate._window_start_offset = lambda f, target: 0
        full = perf_gate._read_rows_for_kinds(events, since, ("live_build",))
    finally:
        perf_gate._window_start_offset = original
    assert seeked == full
    assert -1 in [row["ms"] for row in seeked]
    assert len(seeked) == 5001


def test_window_seek_starts_at_zero_when_window_covers_the_file(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    events = tmp_path / "events.jsonl"
    events.write_text("\n".join(
        _writer_row(start + timedelta(seconds=i), pad="y" * 300) for i in range(3000)) + "\n")
    with open(events, "rb") as f:
        assert perf_gate._window_start_offset(f, start - timedelta(days=1)) == 0
    rows = perf_gate._read_rows_for_kinds(events, start, ())
    assert len(rows) == 3000


def test_rows_from_a_probe_proxy_boot_are_automated(tmp_path):
    # CCC-973: an SSH-tunnelled iOS Simulator behind a local probe proxy sent
    # an uncompressed dashboard document (caught on dash_boot by CCC-968) and
    # an untagged 1538 ms boot list_read that failed the ccc893 gate alone.
    events = tmp_path / "perf-events.jsonl"
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    rows = [
        # Probe boot starts just before the window: still marks its rows.
        {"ts": (since - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
         "kind": "dash_boot", "ms": 7282, "boot_id": "probe1",
         "detail": {"html_kb": 417, "client": "ios"}},
        {"ts": _iso(30), "kind": "list_read", "ms": 1541, "boot_id": "probe1",
         "detail": {"ttfb_ms": 1538, "direct": False, "boot": {}}},
        {"ts": _iso(29), "kind": "dash_boot", "ms": 900, "boot_id": "real1",
         "detail": {"html_kb": 70, "html_decoded_kb": 420}},
        {"ts": _iso(29), "kind": "list_read", "ms": 200, "boot_id": "real1",
         "detail": {"ttfb_ms": 190, "direct": True, "boot": {}}},
        {"ts": _iso(28), "kind": "list_read", "ms": 210, "boot_id": "tagged",
         "automated_by": "loopback-proxy", "detail": {}},
    ]
    events.write_text("\n".join(map(json.dumps, rows)) + "\n")

    selected = perf_gate._read_rows(events, since, "list_read")

    by_boot = {row["boot_id"]: row for row in selected}
    assert set(by_boot) == {"probe1", "real1", "tagged"}
    assert perf_gate._steady_reason(by_boot["probe1"]) == "automated"
    assert by_boot["probe1"]["automated_by"] == "probe-boot"
    assert by_boot["tagged"]["automated_by"] == "loopback-proxy"
    assert "automated_by" not in by_boot["real1"]


def test_boot_list_header_gate_ignores_probe_boots(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "check_boot_list_header_gap",
        Path(__file__).resolve().parent.parent / "scripts" / "check-boot-list-header-gap.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    events = tmp_path / "perf-events.jsonl"
    rows = [{"ts": _iso(40), "kind": "dash_boot", "ms": 7000, "boot_id": "probe1",
             "detail": {"html_kb": 417}},
            {"ts": _iso(39), "kind": "list_read", "ms": 1541, "boot_id": "probe1",
             "detail": {"ttfb_ms": 1538, "boot": {}}},
            {"ts": _iso(38), "kind": "list_read", "ms": 1541, "boot_id": "bot",
             "automated": True, "detail": {"ttfb_ms": 4000, "boot": {}}}]
    rows += [{"ts": _iso(30 - i), "kind": "list_read", "ms": 200, "boot_id": f"real{i}",
              "detail": {"ttfb_ms": 200 + i, "boot": {}}} for i in range(5)]
    events.write_text("\n".join(map(json.dumps, rows)) + "\n")

    result = gate.check(str(events), str(Path(__file__).resolve().parent.parent), "")

    assert result["evidence"]["samples"] == 5
    assert result["status"] == "pass"


def test_boot_list_header_gate_ignores_probes_of_a_warming_server(tmp_path, monkeypatch):
    # CCC-1119: a scripted browser on a throwaway server 12 s after it started.
    # _steady_reason called the row 'warmup', so the probe filter kept it.
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "check_boot_list_header_gap", scripts / "check-boot-list-header-gap.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    events = tmp_path / "perf-events.jsonl"
    slow = {"ts": _iso(20), "kind": "list_read", "ms": 2987, "boot_id": "restart",
            "warmup": True, "up_s": 12, "detail": {"ttfb_ms": 2953, "boot": {}}}

    def score(row):
        rows = [{"ts": _iso(30 - i), "kind": "list_read", "ms": 200, "boot_id": f"real{i}",
                 "detail": {"ttfb_ms": 200 + i, "boot": {}}} for i in range(5)]
        events.write_text("\n".join(map(json.dumps, [*rows, row])) + "\n")
        return gate.check(str(events), str(scripts.parent), "")

    result = score({**slow, "automated": True})
    assert result["status"] == "pass"
    assert result["evidence"]["samples"] == 5
    # A person opening the page right after a restart still counts (CCC-972).
    assert score(slow)["status"] == "fail"


def test_boot_list_header_gate_reports_but_does_not_score_hidden_boots(tmp_path, monkeypatch):
    # CCC-1009: one iPhone boot that never came on screen failed the gate alone.
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "check_boot_list_header_gap", scripts / "check-boot-list-header-gap.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    events = tmp_path / "perf-events.jsonl"
    repo = str(scripts.parent)

    def score(*extra):
        rows = [{"ts": _iso(30 - i), "kind": "list_read", "ms": 200, "boot_id": f"real{i}",
                 "detail": {"ttfb_ms": 200 + i, "hidden_ms": 0, "boot": {}}} for i in range(5)]
        events.write_text("\n".join(map(json.dumps, [*rows, *extra])) + "\n")
        return gate.check(str(events), repo, "", reader)

    reader = None
    hidden = {"ts": _iso(20), "kind": "list_read", "ms": 0, "boot_id": "bg",
              "detail": {"ttfb_ms": 1605, "wall_ms": 1678, "hidden_ms": 1678, "boot": {}}}
    result = score(hidden)
    assert result["status"] == "pass"
    assert result["evidence"]["samples"] == 5
    assert result["evidence"]["hidden_samples"] == 1
    assert result["evidence"]["hidden_max_ttfb_ms"] == 1605

    # On screen for part of the read: someone waited, so it still fails.
    partly = {**hidden, "ms": 900, "detail": {**hidden["detail"], "hidden_ms": 778}}
    assert score(partly)["status"] == "fail"

    # A reader that declines reads is broken whether or not the page is visible.
    reader = perf_gate._git(repo, "rev-parse", "HEAD")[1].strip()
    declined = {**hidden, "up_s": 900, "build": reader,
                "ts": (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat().replace("+00:00", "Z"),
                "detail": {**hidden["detail"], "direct_leg": {"end": "status-503"}}}
    result = score(declined)
    assert result["status"] == "fail"
    assert result["evidence"]["reader_declined"] == 1
