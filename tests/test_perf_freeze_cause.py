"""CCC-926: app freeze alerts say what held the page."""
import unittest

import server  # noqa: F401 -- resolves the core proxy before perf_events imports
from ccc_server import perf_events as pe


def row(ms, **detail):
    return {"kind": "app_freeze", "ms": ms, "ts": "t", "detail": {"app": "a", **detail}}


class FreezeCause(unittest.TestCase):
    def cause(self, r):
        return pe._worst_rows([r])[0]["cause"]

    def test_old_tab_without_attribution(self):
        self.assertIn("reload", self.cause(row(46378, at_s=8809, framed=False)))

    def test_suspended_machine(self):
        self.assertIn("suspended", self.cause(row(3000, observer="longtask", busy_ms=0, wall_ms=90000)))

    def test_script_held_thread(self):
        c = self.cause(row(3000, observer="longtask", busy_ms=2500, wall_ms=3000,
                           script="app.js:render", in_pane=True))
        self.assertEqual(c, "script held the thread 2500ms in the agent pane (app.js:render)")

    def test_browser_did_not_run_page(self):
        self.assertIn("did not run", self.cause(row(3000, observer="longtask", busy_ms=0, wall_ms=3000)))

    def test_no_observer_support(self):
        self.assertEqual(self.cause(row(3000, observer="none", busy_ms=None)), "browser lists no long tasks")

    def test_other_kinds_have_no_cause(self):
        self.assertEqual(pe._worst_rows([{"kind": "conv_open", "ms": 9000}])[0]["cause"], "")


def real(ms, busy, wall=None, observer="longtask,long-animation-frame"):
    """Shaped like the CCC-985 samples (remote Mac browser, idle server)."""
    return {"kind": "app_freeze", "ms": ms, "ts": "2026-12-21T21:03:17Z", "threshold_ms": 2000,
            "breach": ms >= 2000, "warmup": False, "up_s": 48173, "load1": 5.9, "ncpu": 16,
            "detail": {"app": "gut-harmony-migration", "framed": True, "focused": False,
                       "wall_ms": wall if wall is not None else ms, "observer": observer, "busy_ms": busy}}


class BrowserStarvedFreezes(unittest.TestCase):
    """CCC-985: a stall the page's thread did not cause never files alone."""

    def test_real_unlock_stall_does_not_file(self):
        rows = [real(6655, 146), real(1256, None, observer="none"), real(1088, 1222)]
        self.assertIsNone(pe.evaluate_breach_pattern(rows))
        kept, excluded, reasons = pe._steady_split(rows)
        self.assertEqual(reasons, {"client": 1})
        self.assertEqual([r["ms"] for r in kept], [1256, 1088])

    def test_two_starved_breaches_do_not_file(self):
        self.assertIsNone(pe.evaluate_breach_pattern([real(4000, 0), real(5000, 300)]))

    def test_suspended_machine_does_not_file(self):
        self.assertIsNone(pe.evaluate_breach_pattern([real(7000, 0, wall=90000)]))

    def test_script_hang_still_files(self):
        found = pe.evaluate_breach_pattern([real(6655, 6600)])
        self.assertEqual(found and found["kind"], "app_freeze")
        self.assertEqual(pe._exclusion_reason(real(6655, 6600)), "")

    def test_unattributed_freezes_still_count(self):
        # No longtask support (WebKit) or an old tab: unknown, fail toward filing.
        self.assertEqual(pe._exclusion_reason(real(3000, None, observer="none")), "")
        self.assertIsNotNone(pe.evaluate_breach_pattern([real(3000, None, observer="none")] * 2))

    def test_note_names_the_exclusion(self):
        note = pe._build_note({"kind": "app_freeze", "count": 1, "p50": 1, "p95": 1, "max": 1,
                               "excluded_reasons": {"client": 2}}, {})
        self.assertIn("browser-not-running=2", note)


if __name__ == "__main__":
    unittest.main()
