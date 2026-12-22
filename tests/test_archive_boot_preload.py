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

    def test_cold_archive_loads_metadata_during_the_disk_read(self):
        # CCC-987: boot idled ~2 s on the cold archive's disk read, then
        # decoded metadata and built the session graph. They overlap now;
        # a cached archive keeps the order that starts the readers sooner.
        source = inspect.getsource(server.main)
        cold = source.index("if archive_cold:")
        preload = source.index("_preload_archive_response_cache()")
        for step in ("_load_boot_metadata()", "_load_boot_session_graph()"):
            self.assertEqual(source.count(step), 2)
            self.assertLess(cold, source.index(step))
            self.assertLess(source.index(step), preload)
            self.assertLess(source.index("_conv_reader.start("), source.rindex(step))
        self.assertEqual(source.count("if not archive_cold:"), 2)

    def test_prefetch_order_follows_the_load_order(self):
        from ccc_server import boot_prefetch
        for share, first, cold in ((1.0, "conv_meta", True), (0.0, "archive", False), (None, "archive", False)):
            with mock.patch.object(boot_prefetch, "cold_share", return_value=share), \
                    mock.patch.object(boot_prefetch, "start") as start:
                self.assertIs(server._start_boot_store_prefetch(), cold)
            paths = start.call_args.args[0]
            self.assertEqual(len(paths), 4)
            self.assertIn(first, str(paths[0]).rsplit("/", 1)[1].replace("-", "_"))
        with mock.patch.object(boot_prefetch, "cold_share", return_value=1.0), \
                mock.patch.object(boot_prefetch, "start", return_value=None):
            self.assertIs(server._start_boot_store_prefetch(), False)  # CCC_BOOT_PREFETCH=0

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
