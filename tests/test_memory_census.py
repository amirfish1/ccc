import types
import unittest

from ccc_server import memory_census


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


if __name__ == "__main__":
    unittest.main()
