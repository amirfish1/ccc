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

    def test_preload_runs_the_single_flight_loader(self):
        with mock.patch.object(server, "_load_archive_response_cache") as load:
            server._preload_archive_response_cache()
        load.assert_called_once_with()

    def test_preload_failure_never_blocks_boot(self):
        with mock.patch.object(server, "_load_archive_response_cache", side_effect=OSError("disk")):
            server._preload_archive_response_cache()  # must not raise


if __name__ == "__main__":
    unittest.main()
