"""CCC-701: fallback list reads holding the reader's token are relayed to it."""
import http.server
import io
import threading
import unittest

from ccc_server import list_reader


class _Reader(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    status = 200
    body = b'{"delta": true}'
    seen = []

    def do_GET(self):
        type(self).seen.append((self.path, dict(self.headers)))
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("ETag", '"d-abc"')
        self.send_header("Server-Timing", "app;dur=12")
        self.send_header("Access-Control-Allow-Origin", "http://x")
        if self.status == 304:
            self.end_headers()
            return
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


class _Handler:
    """The parts of a dashboard handler relay() uses."""

    def __init__(self, path, headers):
        self.path = path
        self.headers = headers
        self.wfile = io.BytesIO()
        self.status = None
        self.sent = []

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.sent.append((name, value))

    def end_headers(self):
        pass


class RelayTest(unittest.TestCase):
    def setUp(self):
        _Reader.status, _Reader.body, _Reader.seen = 200, b'{"delta": true}', []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Reader)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()

    def test_history_tokens_wait_longer_for_headers(self):
        # CCC-744: only the reader holds an All-window history manifest.
        self.assertEqual(list_reader.relay_headers_s("ab12cd34.history.ff00"),
                         list_reader.RELAY_HISTORY_HEADERS_S)
        self.assertEqual(list_reader.relay_headers_s("ab12cd34.7"), list_reader.RELAY_HEADERS_S)
        self.assertGreater(list_reader.RELAY_HISTORY_HEADERS_S, list_reader.RELAY_HEADERS_S)

    def test_history_layer_tokens_wait_longer_for_headers(self):
        # CCC-762: layer tokens got the 3 s default; the dashboard then
        # rebuilt All itself whenever the reader took just over 3 s.
        from ccc_server import archive_history_layer as layer
        for prefix in ("layer-base.", layer.REBASED_TOKEN_PREFIX, layer.VIEW_TOKEN_PREFIX):
            self.assertIn(prefix, list_reader.HISTORY_LAYER_TOKEN_PREFIXES)
            self.assertEqual(list_reader.relay_headers_s(prefix + "0" * 32),
                             list_reader.RELAY_HISTORY_HEADERS_S)
        self.assertTrue(list_reader.foreign_token("layer-base." + "0" * 32, "bbbb"))

    def test_foreign_token(self):
        self.assertTrue(list_reader.foreign_token("aaaa.5.ctx.0", "bbbb"))
        self.assertFalse(list_reader.foreign_token("bbbb.5.ctx.0", "bbbb"))
        self.assertFalse(list_reader.foreign_token("", "bbbb"))

    def test_relays_reader_delta_with_its_headers(self):
        path = "/api/conversations/list?window=1d&stale_ok=1&since=aaaa.5.c.0"
        handler = _Handler(path, {"Accept-Encoding": "gzip", "If-None-Match": '"x"',
                                  "Cookie": "secret", "Origin": "http://x"})
        self.assertTrue(list_reader.relay(handler, self.port))
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.wfile.getvalue(), b'{"delta": true}')
        names = {name.lower(): value for name, value in handler.sent}
        self.assertEqual(names["etag"], '"d-abc"')
        self.assertEqual(names["server-timing"], "app;dur=12")
        self.assertEqual(names["content-length"], str(len(b'{"delta": true}')))
        self.assertEqual(names["x-ccc-list-relay"], "reader")
        self.assertNotIn("access-control-allow-origin", names)
        relayed_path, relayed_headers = _Reader.seen[0]
        self.assertEqual(relayed_path, path)
        self.assertEqual(relayed_headers.get("Accept-Encoding"), "gzip")
        self.assertEqual(relayed_headers.get("If-None-Match"), '"x"')
        # Same-origin dashboard response: no browser cookies or Origin go on.
        self.assertNotIn("Cookie", relayed_headers)
        self.assertNotIn("Origin", relayed_headers)

    def test_relays_reply_that_closes_the_connection(self):
        _Reader.protocol_version = "HTTP/1.0"
        try:
            handler = _Handler("/api/conversations/list?since=aaaa.5.c.0", {})
            self.assertTrue(list_reader.relay(handler, self.port))
            self.assertEqual(handler.wfile.getvalue(), b'{"delta": true}')
        finally:
            _Reader.protocol_version = "HTTP/1.1"

    def test_relays_not_modified_without_body(self):
        _Reader.status = 304
        handler = _Handler("/api/conversations/list?since=aaaa.5.c.0", {})
        self.assertTrue(list_reader.relay(handler, self.port))
        self.assertEqual(handler.status, 304)
        self.assertEqual(handler.wfile.getvalue(), b"")
        self.assertNotIn("content-length", {name.lower() for name, _ in handler.sent})

    def test_declined_read_falls_back_without_sending(self):
        _Reader.status = 503
        handler = _Handler("/api/conversations/list?since=aaaa.5.c.0", {})
        self.assertFalse(list_reader.relay(handler, self.port))
        self.assertIsNone(handler.status)
        self.assertEqual(handler.sent, [])

    def test_unreachable_reader_falls_back(self):
        self.server.shutdown()
        self.server.server_close()
        self.server = None
        handler = _Handler("/api/conversations/list?since=aaaa.5.c.0", {})
        self.assertFalse(list_reader.relay(handler, self.port))
        self.assertIsNone(handler.status)

    def test_slow_reader_falls_back_before_headers(self):
        gate = threading.Event()
        original = _Reader.do_GET

        def slow(handler):
            gate.wait(2)
            original(handler)

        _Reader.do_GET = slow
        try:
            handler = _Handler("/api/conversations/list?since=aaaa.5.c.0", {})
            self.assertFalse(list_reader.relay(handler, self.port, headers_s=0.2))
            self.assertIsNone(handler.status)
        finally:
            gate.set()
            _Reader.do_GET = original


if __name__ == "__main__":
    unittest.main()


def test_dashboard_keeps_a_locally_minted_all_view(monkeypatch):
    import server

    local = "layer-view." + "0" * 32
    foreign = "layer-view." + "1" * 32
    relay_calls = []
    monkeypatch.setitem(server._ARCHIVE_HISTORY_STATE, "views", {local: object()})
    monkeypatch.setattr(server._conv_reader, "is_child", lambda: False)
    monkeypatch.setattr(server._conv_reader, "status", lambda: {"ready": True, "http_port": 19081})
    monkeypatch.setattr(list_reader, "enabled", lambda: True)
    monkeypatch.setattr(list_reader, "relay", lambda handler, port, **kwargs: relay_calls.append(port) or True)
    handler = object.__new__(server.CommandCenterHandler)
    handler.server = type("Server", (), {"server_address": ("127.0.0.1", 9081)})()

    assert not handler._list_reader_relay(local)
    assert relay_calls == []
    assert handler._list_reader_relay(foreign)
    assert relay_calls == [19081]


def _dashboard_handler(monkeypatch, status, headers=None, reply=True):
    import server

    calls = []
    monkeypatch.setattr(server._conv_reader, "is_child", lambda: False)
    monkeypatch.setattr(server._conv_reader, "status", lambda: status)
    monkeypatch.setattr(list_reader, "enabled", lambda: True)
    monkeypatch.setattr(list_reader, "relay",
                        lambda handler, port, **kwargs: calls.append(port) or reply)
    handler = object.__new__(server.CommandCenterHandler)
    handler.server = type("Server", (), {"server_address": ("127.0.0.1", 9081)})()
    handler.headers = headers or {}
    return handler, calls


def test_previous_reader_answers_until_the_new_one_is_ready(monkeypatch):
    # CCC-1001: the new reader takes up to ~17 s to hydrate after a restart.
    handoff = {"ready": False, "handoff": True, "http_port": 19081}
    handler, calls = _dashboard_handler(monkeypatch, handoff)
    assert handler._list_preview_reader_relay("")
    assert handler._list_reader_relay("layer-view." + "1" * 32)
    assert calls == [19081, 19081]


def test_no_relay_to_a_crashed_reader_or_with_credentials_in_handoff(monkeypatch):
    handler, calls = _dashboard_handler(
        monkeypatch, {"ready": False, "handoff": False, "http_port": 19081})
    assert not handler._list_preview_reader_relay("")
    for name in ("X-CCC-Proxy-Secret", "Authorization"):
        handler, calls = _dashboard_handler(
            monkeypatch, {"ready": False, "handoff": True, "http_port": 19081}, {name: "x"})
        assert not handler._list_preview_reader_relay("")
        assert calls == []


def test_all_preview_read_is_relayed_instead_of_built(monkeypatch):
    import server

    handler, calls = _dashboard_handler(monkeypatch, {"ready": True, "http_port": 19081})
    handler.path = "/api/conversations/list?window=all&stale_ok=1&initial=1&preview_delta=1"
    handler.client_address = ("127.0.0.1", 1)
    built, diags = [], []
    monkeypatch.setattr(server, "_archive_list_indexed_initial_encoded",
                        lambda *args, **kwargs: built.append(1))
    monkeypatch.setattr(server, "record_diag", lambda kind, ms, detail=None: diags.append((kind, detail)))
    handler._do_GET()
    assert calls == [19081]
    assert built == []
    assert [(k, d["status"], d["initial"]) for k, d in diags if k == "list_server"] == [
        ("list_server", "relayed", True)]


def test_preview_relay_outwaits_a_reader_rebuild(monkeypatch):
    handler, _ = _dashboard_handler(monkeypatch, {"ready": True, "http_port": 19081})
    waits = []
    monkeypatch.setattr(list_reader, "relay",
                        lambda handler, port, headers_s=None: waits.append(headers_s) or True)
    assert handler._list_preview_reader_relay("")
    assert waits == [list_reader.RELAY_HISTORY_HEADERS_S]


def test_own_preview_token_stays_on_the_dashboard(monkeypatch):
    import server

    handler, calls = _dashboard_handler(monkeypatch, {"ready": True, "http_port": 19081})
    assert not handler._list_preview_reader_relay(server._ARCHIVE_DELTA_NONCE + ".history.ff")
    assert calls == []


def test_handoff_ends_when_the_first_reader_is_ready(monkeypatch, tmp_path):
    from ccc_server import conv_reader

    class Done(Exception):
        pass

    class Child:
        pid, returncode = 1, 0

        def poll(self):
            return None

        def wait(self):
            seen.append(conv_reader.status())
            raise Done

    seen = []
    sock = tmp_path / "reader.sock"
    sock.touch()
    monkeypatch.setattr(conv_reader, "_state", dict(conv_reader._state, handoff=True, ready=False))
    monkeypatch.setattr(conv_reader, "socket_path", lambda: sock)
    monkeypatch.setattr(conv_reader, "_spawn", lambda path: Child())
    try:
        conv_reader._supervise()
    except Done:
        pass
    assert seen[0]["ready"] and not seen[0]["handoff"]
