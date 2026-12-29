"""Saved model pins follow new releases, once per release."""

import json

import server
from ccc_server.model_rollforward import roll_forward


def _row(model, **extra):
    return {"id": model, "sources": ["curated"], "available": True, **extra}


CATALOG = {
    "claude": {"models": [_row("sonnet-5-6"), _row("opus-5-6"),
                          _row("sonnet-9", sources=["transcript-cache"])]},
    "codex": {"models": [_row("gpt-6.3-astra"), _row("gpt-6.2-sol")]},
}
CONFIG = {
    "models": {"claude": "claude-sonnet-5-5", "codex": "gpt-6-astra", "cursor": "auto"},
    "worker_engine": "codex",
    "worker_model": "gpt-6.2-sol",
    "worker_fallback": {"enabled": True, "models": [
        {"engine": "claude", "model": "sonnet-5-5[1m]", "effort": "high"}]},
    "model_profiles": {"deep": {"models": [
        {"engine": "claude", "model": "claude-opus-5-5"},
        {"engine": "claude", "model": "opus-5-6"}]}},
    "unknown_key": 1,
}


def test_pins_move_to_newest_listed_version():
    after, seen, changes = roll_forward(CONFIG, CATALOG, {})
    assert after["models"] == {"claude": "claude-sonnet-5-6", "codex": "gpt-6.3-astra", "cursor": "auto"}
    assert after["worker_model"] == "gpt-6.2-sol"
    assert after["worker_fallback"]["models"][0]["model"] == "sonnet-5-6[1m]"
    assert [r["model"] for r in after["model_profiles"]["deep"]["models"]] == ["claude-opus-5-6"]
    assert after["unknown_key"] == 1
    assert seen["claude:sonnet"] == [5, 6]
    assert len(changes) == 4


def test_older_model_picked_after_the_release_stays():
    _, seen, _ = roll_forward(CONFIG, CATALOG, {})
    assert roll_forward(CONFIG, CATALOG, seen)[2] == []


def test_server_writes_the_saved_file(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "COMMAND_CENTER_STATE_DIR", tmp_path)
    monkeypatch.setattr(server, "SPAWN_DEFAULTS_FILE", tmp_path / "spawn-defaults.json")
    monkeypatch.setattr(server, "_build_engine_model_catalog", lambda: {"catalog": CATALOG})
    server.SPAWN_DEFAULTS_FILE.write_text(json.dumps(CONFIG))
    assert server._roll_forward_saved_models()
    saved = json.loads(server.SPAWN_DEFAULTS_FILE.read_text())
    assert saved["models"]["claude"] == "claude-sonnet-5-6"
    assert server._roll_forward_saved_models() == []
