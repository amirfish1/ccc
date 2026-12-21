"""Resuming a long transcript stream must not re-read what the client has."""
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server
from ccc_server import stream_resume


class SkipLinesTests(unittest.TestCase):
    def _skip(self, data, count, chunk=1 << 20):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "t.jsonl")
            path.write_bytes(data)
            with mock.patch.object(stream_resume, "_CHUNK", chunk):
                return stream_resume.skip_lines(path, count)

    def test_matches_line_by_line_reading_at_every_chunk_size(self):
        data = "a\n\nccc\né\nlast\n".encode()
        lines = data.splitlines(keepends=True)
        for chunk in range(1, len(data) + 2):
            for count in range(len(lines) + 3):
                kept = min(count, len(lines))
                want = (len(b"".join(lines[:kept])), kept)
                self.assertEqual(self._skip(data, count, chunk), want, (chunk, count))

    def test_half_written_last_line_is_left_for_the_caller(self):
        for chunk in (1, 3, 100):
            self.assertEqual(self._skip(b"a\nb\nhalf", 3, chunk), (4, 2))


class ClientGoneTests(unittest.TestCase):
    def test_reports_only_a_closed_peer(self):
        ours, peer = socket.socketpair()
        self.addCleanup(ours.close)
        self.assertFalse(stream_resume.client_gone(ours))
        peer.sendall(b"x")
        self.assertFalse(stream_resume.client_gone(ours))
        self.assertEqual(ours.recv(1), b"x")
        peer.close()
        self.assertTrue(stream_resume.client_gone(ours))

    def test_no_connection_is_not_gone(self):
        self.assertFalse(stream_resume.client_gone(None))


class ClaudeStreamResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name, "session.jsonl")
        self.path.write_text("".join(
            json.dumps({"type": "user", "uuid": f"u{i}",
                        "message": {"role": "user", "content": f"message {i}"}}) + "\n"
            for i in range(1, 6)))
        self.parsed = []

        def parse(raw, line_num, *args, **kwargs):
            self.parsed.append(line_num)
            return server._parse_conversation_event(raw, line_num, *args, **kwargs)

        patches = [
            mock.patch.object(server, "_resolve_conversation_reader", return_value=(self.path, parse)),
            mock.patch.object(server, "_get_queued_events_for_session", return_value=[]),
            mock.patch.object(server.time, "sleep", side_effect=BrokenPipeError()),
        ]
        for name in ("_is_hermes_session", "_is_eve_session", "_is_devin_session",
                     "_is_devin_cli_session", "_is_gemini_session", "_is_antigravity_session",
                     "_is_grok_session", "_session_acp_harness"):
            patches.append(mock.patch.object(server, name, return_value=False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _stream(self, after_line, connection=None):
        handler = server.CommandCenterHandler.__new__(server.CommandCenterHandler)
        handler.wfile = io.BytesIO()
        handler.connection = connection
        handler.send_response = lambda *args: None
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        handler._stream_conversation("session-1", after_line)
        chunks = [c for c in handler.wfile.getvalue().decode().split("\n\n") if c.startswith("data: ")]
        return [e for c in chunks for e in json.loads(c[len("data: "):])["events"]]

    def test_resume_sends_and_reads_only_later_rows(self):
        events = self._stream(3)
        self.assertEqual([e["line"] for e in events], [4, 5])
        self.assertEqual(self.parsed, [4, 5])

    def test_start_of_file_sends_everything(self):
        self.assertEqual([e["line"] for e in self._stream(0)], [1, 2, 3, 4, 5])

    def test_scan_stops_when_the_browser_has_left(self):
        ours, peer = socket.socketpair()
        self.addCleanup(ours.close)
        peer.close()
        self.assertEqual(self._stream(0, ours), [])
        self.assertEqual(self.parsed, [])


if __name__ == "__main__":
    unittest.main()
