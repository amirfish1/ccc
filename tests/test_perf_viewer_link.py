"""CCC-988: a phone waking its VPN is not a slow app."""
import unittest

import server  # noqa: F401 -- resolves the core proxy before perf_events imports
from ccc_server import perf_events as pe


def row(ms, link=None, load1=6.0):
    """Shaped like the CCC-988 sample: 4785 ms before the app page began."""
    timing = None if link is None else {"link_ms": link, "server_ms": 60}
    return {"kind": "app_ready", "ms": ms, "ts": "2026-12-22T00:23:27Z", "threshold_ms": 1000,
            "breach": ms >= 1000, "warmup": False, "up_s": 40000, "load1": load1, "ncpu": 16,
            "detail": {"app": "example", "shell_lead_ms": 4785, "shell_timing": timing}}


class SlowViewerLink(unittest.TestCase):
    def test_link_only_overrun_does_not_file(self):
        rows = [row(4988, 4600), row(3900, 3500), row(250)]
        self.assertIsNone(pe.evaluate_breach_pattern(rows))
        kept, excluded, reasons = pe._steady_split(rows)
        self.assertEqual(reasons, {"link": 2})
        self.assertEqual([r["ms"] for r in kept], [250])

    def test_slow_app_on_a_slow_link_still_files(self):
        self.assertEqual(pe._exclusion_reason(row(4988, 3000)), "")
        self.assertIsNotNone(pe.evaluate_breach_pattern([row(4988, 3000)]))

    def test_unattributed_or_malformed_samples_still_file(self):
        for link in (None, "x", 0, -5, 9000):
            self.assertEqual(pe._exclusion_reason(row(4988, link)), "", link)
            self.assertIsNotNone(pe.evaluate_breach_pattern([row(4988, link)]), link)

    def test_saturated_machine_is_never_blamed_on_the_link(self):
        self.assertIsNotNone(pe.evaluate_breach_pattern([row(4988, 4600, load1=40.0)]))

    def test_samples_within_budget_stay_in_the_statistics(self):
        self.assertEqual(pe._exclusion_reason(row(900, 700)), "")

    def test_note_names_the_exclusion(self):
        note = pe._build_note({"kind": "app_ready", "count": 1, "p50": 1, "p95": 1, "max": 1,
                               "excluded_reasons": {"link": 2}}, {})
        self.assertIn("slow-viewer-link=2", note)

    # A tap in an open dashboard: only the app page's own request can wait.
    def tap(self, ms=1778, lead=20, load1=11.7, **nav):
        r = row(ms, load1=load1)
        r["detail"].update(shell_lead_ms=lead, page_timing={"navigation": {
            "requestStart": 1, "responseStart": 1009, "responseEnd": 1710,
            "server": {"app": 269, "req_wait": 6}, **nav}})
        return r

    def test_slow_page_download_after_a_tap_does_not_file(self):
        self.assertEqual(pe._viewer_link_ms(self.tap()), 1434)
        self.assertEqual(pe._exclusion_reason(self.tap()), "link")
        self.assertIsNone(pe.evaluate_breach_pattern([self.tap(), self.tap()]))

    def test_slow_server_or_app_after_a_tap_still_files(self):
        for r in (self.tap(server={"app": 1200}), self.tap(ms=3200)):
            self.assertEqual(pe._exclusion_reason(r), "")
        self.assertFalse(pe._slow_viewer_link(self.tap(load1=40.0)))

    def test_wait_before_the_request_counts_unless_it_was_connecting(self):
        late = dict(ms=3999, lead=40, requestStart=2672, responseStart=3073, responseEnd=3882,
                    server={"app": 25, "req_wait": 1})
        self.assertEqual(pe._viewer_link_ms(self.tap(**late)), 1184)
        self.assertIsNotNone(pe.evaluate_breach_pattern([self.tap(**late)]))
        # A reused connection reports connectStart == connectEnd: nothing proven.
        self.assertEqual(pe._exclusion_reason(self.tap(**late, connectStart=5, connectEnd=5)), "")
        self.assertEqual(pe._exclusion_reason(self.tap(**late, connectStart=5, connectEnd=2670)), "link")

    def test_link_time_stops_when_the_app_was_ready(self):
        self.assertEqual(pe._viewer_link_ms(self.tap(responseEnd=9000)), 1758 - 1 - 275)

    def test_unknown_page_timing_is_not_credited(self):
        for nav in ({"server": None}, {"server": {}}, {"responseStart": 0}, {"responseEnd": "x"},
                    {"requestStart": None}, {"requestStart": 1500}):
            self.assertEqual(pe._viewer_link_ms(self.tap(**nav)), 0, nav)

    def test_both_requests_add_up_on_a_link_to_an_app(self):
        r = self.tap(ms=3000, lead=1242)
        r["detail"]["shell_timing"] = {"link_ms": 900}
        self.assertEqual(pe._viewer_link_ms(r), 900 + 1434)
        self.assertEqual(pe._exclusion_reason(r), "link")


if __name__ == "__main__":
    unittest.main()
