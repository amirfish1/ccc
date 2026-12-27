import json
import tempfile
import types
import unittest
from pathlib import Path

from ccc_server import memory_census, restart_audit


class MemoryCensusTest(unittest.TestCase):
    def test_ranks_globals_and_counts_shared_objects_once(self):
        mod = types.ModuleType("fake")
        payload = "x" * (3 << 20)
        mod.A_CACHE = {"k": [payload]}
        mod.B_ALIAS = {"k": payload}
        out = memory_census.census({"fake": mod})
        self.assertEqual([r["name"] for r in out["globals"]], ["fake.A_CACHE"])
        self.assertGreater(out["globals"][0]["bytes"], 3 << 20)
        self.assertNotIn("xxxx", repr(out))
        self.assertFalse(out["truncated"])

    def test_finds_data_held_by_a_closure(self):
        mod = types.ModuleType("fake")

        def make():
            held = ["y" * (2 << 20)]
            return lambda: held

        mod.getter = make()
        out = memory_census.census({"fake": mod})
        self.assertEqual(out["globals"][0]["name"], "fake.getter")

    def test_reports_the_small_object_allocator(self):
        found = memory_census.census({})["pymalloc"]
        self.assertGreater(found["arena_bytes"], found["used_bytes"])
        self.assertGreater(found["used_bytes"], 0)

    def test_dashboard_captures_once_per_growth_step(self):
        with tempfile.TemporaryDirectory() as state:
            audit = restart_audit.Audit(state)
            gib = 1024 ** 3
            self.assertIsNone(audit.census_due(100, 9 * gib))
            self.assertEqual(audit.census_due(7200, 2 * gib), "baseline")
            self.assertIsNone(audit.census_due(7500, 2 * gib + 5))
            self.assertEqual(audit.census_due(9000, 3 * gib), "grown-1g")
            self.assertIsNone(audit.census_due(9300, int(3.5 * gib)))
            self.assertEqual(audit.census_due(9600, 4 * gib), "grown-2g")
            self.assertIsNone(audit.census_due(9900, 6 * gib))
            audit.save_census("grown-2g", 9600)
            (saved,) = Path(state, "logs", "memory-census").iterdir()
            self.assertEqual(json.loads(saved.read_text())["label"], "grown-2g")


if __name__ == "__main__":
    unittest.main()
