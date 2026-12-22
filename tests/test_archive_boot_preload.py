"""CCC-958: the persisted archive cache loads at boot, before any thread races it."""

import inspect
import unittest
from unittest import mock

import server


class ArchiveBootPreloadTest(unittest.TestCase):
    def test_main_preloads_before_starting_threads(self):
        source = inspect.getsource(server.main)
        preload = source.index("_preload_archive_response_cache()")
        first_thread = source.index("threading.Thread(")
        self.assertLess(preload, first_thread)
        self.assertLess(preload, source.index("_conv_reader.start("))

    def test_bulk_loads_run_before_any_thread_or_helper(self):
        # CCC-1000: decoded after the boot threads started, metadata shared
        # the GIL with them and took 2-3.5 s instead of ~1 s. It precedes the
        # archive so a cold archive is read from disk meanwhile (CCC-987).
        source = inspect.getsource(server.main)
        steps = ["_start_boot_store_prefetch()", "_load_boot_metadata()", "_load_boot_session_graph()",
                 "_preload_archive_response_cache()", "threading.Thread("]
        for step in steps[:-1]:
            self.assertEqual(source.count(step), 1)
        at = [source.index(step) for step in steps]
        self.assertEqual(at, sorted(at))
        self.assertLess(at[3], source.index("_conv_reader.start("))

    def test_prefetch_order_follows_the_load_order(self):
        from ccc_server import boot_prefetch
        with mock.patch.object(boot_prefetch, "start") as start:
            server._start_boot_store_prefetch()
        meta, archive = server._boot_store_paths()
        start.assert_called_once_with(meta + archive)

    def test_session_graph_failure_never_blocks_boot(self):
        with mock.patch.object(server, "_session_graph_build_from_all_sources", side_effect=OSError("disk")), \
                mock.patch.object(server._session_graph, "load"):
            server._load_boot_session_graph()  # must not raise

    def test_preload_runs_the_single_flight_loader(self):
        with mock.patch.object(server, "_load_archive_response_cache") as load:
            server._preload_archive_response_cache()
        load.assert_called_once_with()

    def test_preload_failure_never_blocks_boot(self):
        with mock.patch.object(server, "_load_archive_response_cache", side_effect=OSError("disk")):
            server._preload_archive_response_cache()  # must not raise

    def test_main_preloads_list_overlay_inputs_before_threads(self):
        # CCC-961: the auto-title scan and repo list ran cold against ~20
        # busy boot threads and made the first sidebar read take 12 s.
        source = inspect.getsource(server.main)
        preload = source.index("_preload_list_overlay_inputs()")
        self.assertLess(preload, source.index("threading.Thread("))
        self.assertLess(preload, source.index("_conv_reader.start("))

    def test_list_overlay_preload_survives_a_failing_step(self):
        with mock.patch.object(server, "_auto_titled_session_ids", side_effect=OSError("disk")), \
                mock.patch.object(server, "_load_custom_repos") as repos:
            server._preload_list_overlay_inputs()  # must not raise
        repos.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
