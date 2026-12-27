"""CCC-1068: listed Devin CLI rows pick up new activity times."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import server


class DevinRowRestampTest(unittest.TestCase):
    def test_stamp_is_coarse_while_writing_then_exact(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "sessions.db"
            with mock.patch.dict(server._devin_cli_db_change_stamp.__globals__,
                                 {"_devin_cli_db_paths": lambda: [db]}):
                self.assertIsNone(server._devin_cli_db_change_stamp())
                db.write_bytes(b"")
                stamp = server._devin_cli_db_change_stamp
                os.utime(db, (6001, 6001))
                first = stamp(now=6002)
                os.utime(db, (6030, 6030))
                self.assertEqual(stamp(now=6031), first)
                self.assertEqual(stamp(now=6200), 6030 * 10**9)

    def test_only_moved_cli_rows_change(self):
        rows = [
            {"session_id": "devincli-a", "source": "devin-cli", "modified": 1, "title": "keep"},
            {"session_id": "devincli-b", "source": "devin-cli", "modified": 5},
            {"session_id": "cloud", "source": "devin", "modified": 1},
        ]
        fresh = [{"session_id": sid, "modified": 5, "mtime": 5, "modified_human": "x"}
                 for sid in ("devincli-a", "devincli-b", "cloud")]
        out = server._devin_cli_restamp_rows(rows, fresh)
        self.assertEqual((out[0]["modified"], out[0]["title"]), (5, "keep"))
        self.assertIs(out[1], rows[1])
        self.assertIs(out[2], rows[2])
        self.assertEqual(rows[0]["modified"], 1)

    def test_db_change_refreshes_devin_rows_only(self):
        key = server._ARCHIVE_DEVIN_CLI_EXTRA_KEY
        with server._archive_sig_lock:
            server._ARCHIVE_STATMAP_BY_SIG["devin-old"] = ({}, {key: 1})
            server._ARCHIVE_STATMAP_BY_SIG["devin-new"] = ({}, {key: 2})
        self.assertEqual(server._archive_signature_delta("devin-old", "devin-new"),
                         ([], [], {"devin"}))


if __name__ == "__main__":
    unittest.main()
