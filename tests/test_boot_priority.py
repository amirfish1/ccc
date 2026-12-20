"""CCC-961: a page-boot sidebar read runs ahead of the reconnect storm."""
import threading
import time
import unittest

from ccc_server.boot_priority import BootPriority, is_priority_read


class BootPriorityTest(unittest.TestCase):
    def test_others_wait_while_priority_read_runs(self):
        gate = BootPriority(window_s=60, max_wait_s=5)
        entered, release, waited = threading.Event(), threading.Event(), []

        def list_read():
            with gate.priority():
                entered.set()
                release.wait(5)

        t = threading.Thread(target=list_read)
        t.start()
        entered.wait(5)
        other = threading.Thread(target=lambda: waited.append(gate.wait_turn()))
        other.start()
        time.sleep(0.2)
        self.assertEqual(waited, [])
        release.set()
        other.join(5)
        t.join(5)
        self.assertGreater(waited[0], 0.1)
        self.assertLess(waited[0], 5)

    def test_wait_is_bounded(self):
        gate = BootPriority(window_s=60, max_wait_s=0.2)
        with gate.priority():
            started = time.monotonic()
            gate.wait_turn()
            self.assertLess(time.monotonic() - started, 1.0)

    def test_no_wait_outside_window_or_without_priority(self):
        now = [0.0]
        gate = BootPriority(window_s=10, max_wait_s=5, clock=lambda: now[0])
        self.assertEqual(gate.wait_turn(), 0.0)
        now[0] = 11.0
        with gate.priority():
            self.assertEqual(gate.wait_turn(), 0.0)
        self.assertFalse(BootPriority(window_s=0).active())

    def test_only_initial_list_reads_get_priority(self):
        self.assertTrue(is_priority_read("/api/conversations/list", "window=7d&stale_ok=1&initial=1"))
        self.assertFalse(is_priority_read("/api/conversations/list", "window=7d&stale_ok=1"))
        self.assertFalse(is_priority_read("/api/sessions", "initial=1"))


if __name__ == "__main__":
    unittest.main()
