"""CCC-962: stored prompt text is cut to head and tail so boot decodes less."""
import json
import sqlite3

from ccc_server import conv_meta_store as store
from ccc_server import session_graph as graph

VERDICT = "Assess this supplied digest. Return ONLY a JSON object with your verdict."


def _verdict_meta(prompt):
    return {"last_assistant_text": '{"ok": true}', "last_prompt": prompt,
            "last_event_type": "assistant", "last_assistant_stop_reason": "end_turn",
            "turn_has_tools": False}


def test_long_prompt_keeps_head_tail_and_is_idempotent():
    text = "H" * 3000 + "middle" + "T" * 3000
    meta = {"last_prompt": text, "first_message": "short", "mtime": 1}
    small = store.compacted(meta)
    assert small is not meta and meta["last_prompt"] == text  # caller's dict untouched
    cut = small["last_prompt"]
    half = store.TEXT_FIELD_CAP // 2
    assert cut.startswith(text[:half]) and cut.endswith(text[-half:])
    assert store.is_compacted_text(cut)
    assert store.compacted(small) is small  # already compacted: no recut, flag kept
    assert small["first_message"] == "short"


def test_verdict_survives_a_cut_that_drops_the_instruction():
    prompt = "x" * 2000 + " " + VERDICT + " " + "y" * 2000
    full = _verdict_meta(prompt)
    assert graph._session_state_from_tail_meta(full)
    small = store.compacted(full)
    assert VERDICT not in small["last_prompt"]
    assert graph._session_state_from_tail_meta(small)


def test_stale_flag_ignored_after_a_new_full_prompt():
    small = store.compacted(_verdict_meta("x" * 2000 + VERDICT + "y" * 2000))
    small["last_prompt"] = "a new plain prompt"  # tail parser replaced it
    assert graph._session_state_from_tail_meta(small) is None


def test_save_and_compact_stored_shrink_rows(tmp_path):
    legacy = tmp_path / "conv_meta_cache.json"
    long_meta = {"last_prompt": "p" * 9000, "first_message": "f" * 9000, "mtime": 2}
    store.save(legacy, 17, {"/a.jsonl": {"last_prompt": "ok", "mtime": 1}})
    db = store.database_path(legacy)
    with sqlite3.connect(db) as conn:  # a row written before the cap existed
        conn.execute("INSERT OR REPLACE INTO metadata VALUES(17, '/b.jsonl', ?)", (json.dumps(long_meta),))
    assert store.compact_stored(legacy, 17) == 1
    assert store.compact_stored(legacy, 17) == 0
    with sqlite3.connect(db) as conn:
        body = conn.execute("SELECT body FROM metadata WHERE path='/b.jsonl'").fetchone()[0]
    stored = json.loads(body)
    assert len(stored["last_prompt"]) < 1300 and len(stored["first_message"]) < 1300
    assert stored["last_prompt_json_verdict"] is False and stored["mtime"] == 2
    store.save(legacy, 17, {"/c.jsonl": long_meta})
    with sqlite3.connect(db) as conn:
        body = conn.execute("SELECT body FROM metadata WHERE path='/c.jsonl'").fetchone()[0]
    assert len(json.loads(body)["last_prompt"]) < 1300
