"""CCC-958: stacks are sampled while a slow archive read is still waiting."""

import threading
import time
import unittest

from ccc_server import slow_request_stacks as srs


class SlowRequestStacksTest(unittest.TestCase):
    def setUp(self):
        self._saved = (dict(srs._state), dict(srs._watched), srs.WATCH_AFTER_S, srs.MIN_GAP_S)
        srs._watched.clear()
        # No dumper: begin() must not start the background thread here.
        srs._state.update(thread=None, last_fire=None, dumper=None)

    def tearDown(self):
        state, watched, after, gap = self._saved
        srs._state.clear()
        srs._state.update(state)
        srs._watched.clear()
        srs._watched.update(watched)
        srs.WATCH_AFTER_S, srs.MIN_GAP_S = after, gap

    def test_only_bounded_archive_reads_are_watched(self):
        self.assertTrue(srs.watched("GET", "/api/conversations/list?window=7d&initial=1"))
        self.assertTrue(srs.watched("GET", "/api/archive/page?cursor=x"))
        self.assertFalse(srs.watched("POST", "/api/conversations/list"))
        self.assertFalse(srs.watched("GET", "/api/conversations/abc/stream"))
        self.assertFalse(srs.watched("GET", "/api/events"))

    def test_fires_once_for_the_oldest_slow_request_then_rate_limits(self):
        srs.begin("a", "GET", "/api/conversations/list?window=7d", ident=1, now=100.0)
        srs.begin("b", "GET", "/api/conversations/list?window=8h", ident=2, now=101.0)
        self.assertIsNone(srs.due(now=103.0))  # under the 4 s threshold
        entry = srs.due(now=105.5)
        self.assertEqual(entry["key"], "a")
        self.assertEqual(entry["others"], 1)
        self.assertAlmostEqual(entry["age_s"], 5.5)
        # Still slow, but inside the rate-limit gap: no second dump.
        self.assertIsNone(srs.due(now=110.0))
        self.assertIsNone(srs.due(now=105.5 + srs.MIN_GAP_S - 1))
        later = srs.due(now=105.5 + srs.MIN_GAP_S)
        self.assertEqual(later["key"], "b")  # "a" already fired

    def test_finished_request_never_fires_and_cancels_sampling(self):
        srs.begin("a", "GET", "/api/conversations/list", ident=1, now=0.0)
        srs.end("a")
        self.assertIsNone(srs.due(now=60.0))

        calls = []
        srs.begin("b", "GET", "/api/conversations/list", ident=0xABC, now=0.0)
        entry = srs.due(now=10.0)

        def dumper(reason, cancelled):
            calls.append((reason, cancelled()))
            srs.end("b")
            calls.append(("after-end", cancelled()))

        srs.set_dumper(dumper)
        srs.fire(entry)
        self.assertIn("thread=0xabc", calls[0][0])
        self.assertIn("GET /api/conversations/list", calls[0][0])
        self.assertEqual([c[1] for c in calls], [False, True])

    def test_background_thread_dumps_a_real_waiting_request(self):
        srs.WATCH_AFTER_S = 0.2
        fired = threading.Event()
        reasons = []

        def dumper(reason, cancelled):
            reasons.append(reason)
            fired.set()

        srs.set_dumper(dumper)
        srs.begin("live", "GET", "/api/conversations/list?initial=1")
        try:
            self.assertTrue(fired.wait(5.0))
        finally:
            srs.end("live")
        self.assertIn("/api/conversations/list?initial=1", reasons[0])
        # The idle watcher parks instead of spinning.
        time.sleep(srs.POLL_S * 2)
        self.assertEqual(len(reasons), 1)


if __name__ == "__main__":
    unittest.main()
