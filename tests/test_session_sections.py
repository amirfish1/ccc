import json
import threading
import urllib.error
import urllib.request

import pytest

import server
from ccc_server import session_sections
from ccc_server.events import DashboardEventHub


def test_pick_round_trip_and_clear(tmp_path):
    path = tmp_path / "session-sections.json"
    assert session_sections.load(path) == {}
    picks = session_sections.set_sections(path, {"a": "autopilot", "b": "active"}, now=1000.0)
    assert picks == {"a": {"section": "autopilot", "at": 1000.0}, "b": {"section": "active", "at": 1000.0}}
    assert session_sections.load(path, now=1001.0) == picks
    assert set(session_sections.set_sections(path, {"a": ""}, now=1002.0)) == {"b"}


def test_old_and_bad_entries_are_dropped(tmp_path):
    path = tmp_path / "session-sections.json"
    now = 2 * session_sections.KEEP_SECONDS
    good = {"section": "active", "at": float(now - 5)}
    path.write_text(json.dumps({
        "old": {"section": "active", "at": 1}, "new": good, "bad": "x", "odd": {"section": "finished", "at": now}}))
    assert session_sections.load(path, now=now) == {"new": good}
    path.write_text("[1]")
    assert session_sections.load(path) == {}


@pytest.mark.parametrize("sections", [None, {}, [], {" ": "active"}, {"a": "finished"}, {"a": None}])
def test_invalid_picks_are_rejected(tmp_path, sections):
    with pytest.raises(ValueError):
        session_sections.set_sections(tmp_path / "s.json", sections)


@pytest.fixture
def api_server(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "SESSION_SECTIONS_FILE", tmp_path / "session-sections.json")
    hub = DashboardEventHub(capacity=16, boot_id="session-sections-test")
    monkeypatch.setattr(server, "_dashboard_events", hub)
    httpd = server.http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.CommandCenterHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", hub
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def _req(base, method, body=None):
    request = urllib.request.Request(
        base + "/api/session-sections",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def test_endpoint_saves_publishes_and_lists(api_server):
    base, hub = api_server
    posted = _req(base, "POST", {"sections": {"sess-a": "autopilot"}})
    assert posted["ok"] and posted["sections"]["sess-a"]["section"] == "autopilot"
    assert _req(base, "GET")["sections"] == posted["sections"]
    event = list(hub.snapshot_since(0, boot_id=hub.boot_id).events)[-1]
    assert event["topic"] == "session-sections.patch"
    assert event["patch"]["sections"] == posted["sections"]
    assert _req(base, "POST", {"sections": {"sess-a": ""}})["sections"] == {}
    with pytest.raises(urllib.error.HTTPError) as err:
        _req(base, "POST", {"sections": {"sess-a": "archived"}})
    assert err.value.code == 400
