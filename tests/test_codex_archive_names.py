"""CCC-1017: unchanged Codex prompts are not reread on every archive refresh."""
import sqlite3
import time

import pytest

import server
from ccc_server import codex, codex_accounts, session_graph

PROMPT = "Fix the flaky importer. " + "Context line. " * 200 + "End."
WORKER_PROMPT = "Drain the DEMO WatchTower queue and keep it empty. " + "Rule. " * 300 + "End."

pytestmark = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 43), reason="octet_length needs SQLite 3.43",
)


@pytest.fixture
def threads(monkeypatch, tmp_path):
    home = tmp_path / "codex"
    home.mkdir()
    db = home / "state_5.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT, first_user_message TEXT,"
        " agent_nickname TEXT, agent_role TEXT, agent_path TEXT)")
    con.executemany("INSERT INTO threads VALUES (?, ?, ?, '', '', '')", [
        ("copied", PROMPT, PROMPT),
        ("worker", WORKER_PROMPT, WORKER_PROMPT),
        ("summary", "Fix importer", PROMPT),
        ("short", "hello", "hello"),
    ])
    con.commit()
    monkeypatch.setattr(codex_accounts, "homes", lambda: [home])
    monkeypatch.setattr(server, "_codex_home", lambda: home)
    monkeypatch.setattr(codex, "_codex_state_db_candidates", lambda *args: [db])
    monkeypatch.setattr(server, "_codex_deleted_thread_ids", lambda: set())
    monkeypatch.setattr(server, "_ARCHIVE_RESPONSE_CACHE_FILE", tmp_path / "archive.json")
    monkeypatch.setattr(session_graph, "_auto_title_enabled", lambda: True)
    monkeypatch.setattr(session_graph, "_auto_title_marker_path", lambda sid: tmp_path / f"{sid}_titled")
    yield con
    con.close()


def _read(age_days=30):
    ids = {"copied", "worker", "summary", "short"}
    codex._CODEX_THREADS_CACHE.clear()
    return codex._codex_archive_titles(ids, dict.fromkeys(ids, time.time() - age_days * 86400))


def test_only_long_copied_prompts_are_remembered(threads):
    first = _read()
    assert first["copied"]["first_user_message"] == PROMPT
    second = _read()
    name = server._codex_display_name({}, title=PROMPT.strip(), first_message=PROMPT)
    assert second["copied"] == {"remembered_name": name}
    assert set(second["worker"]) == {"remembered_name"}
    assert second["summary"] == first["summary"]
    assert second["short"] == first["short"]


@pytest.mark.parametrize("title", ["Importer fixed", PROMPT + "More."])
def test_a_changed_title_is_read_again(threads, title):
    _read()
    _read()
    threads.execute("UPDATE threads SET title = ? WHERE id = 'copied'", (title,))
    threads.commit()
    assert _read()["copied"]["title"] == title


def test_a_recent_untitled_session_keeps_its_prompt_for_the_titler(threads, tmp_path):
    _read(age_days=0)
    second = _read(age_days=0)
    assert second["copied"]["first_user_message"] == PROMPT
    # Queue workers are never titled, so their prompt is not needed.
    assert set(second["worker"]) == {"remembered_name"}
    (tmp_path / "copied_titled").touch()
    assert set(_read(age_days=0)["copied"]) == {"remembered_name"}


def test_a_damaged_name_file_reads_everything(threads):
    _read()
    codex._codex_archive_names_file().write_text('{"version": 1, "names": {"copied": [1]}}')
    assert _read()["copied"]["first_user_message"] == PROMPT


def test_sqlite_without_octet_length_reads_everything(threads, monkeypatch):
    _read()
    connect = sqlite3.connect

    def without_function(*args, **kwargs):
        con = connect(*args, **kwargs)
        con.set_authorizer(lambda action, a, b, *rest: (
            sqlite3.SQLITE_DENY if b == "octet_length" else sqlite3.SQLITE_OK))
        return con

    monkeypatch.setattr(codex.sqlite3, "connect", without_function)
    assert _read()["copied"]["first_user_message"] == PROMPT


def test_remembered_name_replaces_a_stale_cached_title(threads, monkeypatch):
    _read()
    monkeypatch.setattr(server, "_WT_DISPLAY_SNAPSHOT_ONLY", True)
    monkeypatch.setattr(server, "_load_session_name_overrides", lambda: {})
    codex._CODEX_THREADS_CACHE.clear()
    row, = server._rehydrate_archive_cached_rows([{
        "session_id": "copied", "id": "copied", "engine": "codex", "mtime": 100,
        "display_name": "Old name", "ai_title": "Old title", "first_message": PROMPT[:200],
    }], preselected=True)
    assert row["display_name"].startswith("Fix the flaky importer.")
    assert row["ai_title"] is None
