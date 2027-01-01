"""CCC-1122: the server remembers which composer sends it accepted."""
import pytest

from ccc_server import send_outcomes

KEY = "inject:0f1e2d3c-aaaa"


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "send-outcomes.json")


def test_accepted_send_survives_a_restart(path):
    send_outcomes.record(KEY, {"ok": True, "queued": True}, path=path)
    assert send_outcomes.accepted(KEY, path=path)
    assert not send_outcomes.accepted("inject:another-key", path=path)


def test_rejected_and_soft_blocked_sends_are_not_accepted(path):
    send_outcomes.record(KEY, {"ok": False, "soft_block": True}, path=path)
    send_outcomes.record("", {"ok": True}, path=path)
    assert not send_outcomes.accepted(KEY, path=path)
    assert not send_outcomes.accepted("", path=path)


def test_store_stays_small_and_expires(path):
    for n in range(send_outcomes.KEEP + 5):
        send_outcomes.record(f"inject:key-{n:04d}", {"ok": True}, now=1000 + n, path=path)
    assert not send_outcomes.accepted("inject:key-0000", now=2000, path=path)
    assert send_outcomes.accepted(f"inject:key-{send_outcomes.KEEP + 4:04d}", now=2000, path=path)
    assert not send_outcomes.accepted(
        f"inject:key-{send_outcomes.KEEP + 4:04d}", now=2000 + 2 * send_outcomes.KEEP_S, path=path)


def test_record_never_breaks_the_send(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    send_outcomes.record(KEY, {"ok": True}, path=str(blocker / "x" / "send-outcomes.json"))


def test_inject_endpoint_records_and_the_lookup_answers(monkeypatch, tmp_path):
    import json
    import threading
    import urllib.request

    import server

    monkeypatch.setattr(send_outcomes, "_default_path", lambda: str(tmp_path / "outcomes.json"))
    results = iter([{"ok": False, "soft_block": True, "code": "terminal_suspected"},
                    {"ok": True, "queued": True, "via": "terminal-queue"}])
    monkeypatch.setattr(server, "_inject_text_into_session", lambda *a, **k: next(results))
    httpd = server.http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.CommandCenterHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(path, body=None):
        request = urllib.request.Request(
            base + path, data=json.dumps(body).encode() if body else None,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    send = {"session_id": "send-outcome-test", "text": "hello", "source": "composer",
            "composer_form": "ccc-composer-v1", "idempotency_key": KEY}
    try:
        call("/api/inject-input", send)
        assert call(f"/api/send-outcome?key={KEY}") == {"ok": True, "accepted": False}
        call("/api/inject-input", send)
        assert call(f"/api/send-outcome?key={KEY}") == {"ok": True, "accepted": True}
    finally:
        httpd.shutdown()
        httpd.server_close()
