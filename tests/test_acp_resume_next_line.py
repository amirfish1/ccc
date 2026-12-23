"""CCC-142: ACP state rehydration counts transcript lines under _ACP_LOCK.

Iterating text lines over ~135 MB of Devin transcripts held the global ACP
lock for 15s+ at boot under GIL load, stalling the sidebar list, live builds
and conversation opens. The count must stay exact, run in binary chunks, and
read each transcript once per load.
"""
import json

import server
from ccc_server import acp


def _point_at(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_ACP_TRANSCRIPT_DIR", tmp_path / "acp")
    monkeypatch.setattr(server, "COMMAND_CENTER_STATE_DIR", tmp_path)
    (tmp_path / "acp" / "h").mkdir(parents=True)
    return tmp_path / "acp" / "h"


def test_next_line_counts_terminated_unterminated_and_missing(tmp_path, monkeypatch):
    d = _point_at(tmp_path, monkeypatch)
    (d / "a.jsonl").write_bytes(b'{"line":1}\n{"line":2}\n')
    (d / "b.jsonl").write_bytes(b'{"line":1}\n{"line":2}')
    (d / "c.jsonl").write_bytes(b"")
    assert acp._acp_resume_next_line("h", "a") == 3
    assert acp._acp_resume_next_line("h", "b") == 3
    assert acp._acp_resume_next_line("h", "c") == 1
    assert acp._acp_resume_next_line("h", "missing") == 1


def test_next_line_spans_chunk_boundaries(tmp_path, monkeypatch):
    d = _point_at(tmp_path, monkeypatch)
    line = b"x" * 1000 + b"\n"
    (d / "big.jsonl").write_bytes(line * 3000)  # ~3 MB, several 1 MB chunks
    assert acp._acp_resume_next_line("h", "big") == 3001


def test_load_state_reads_each_transcript_once(tmp_path, monkeypatch):
    d = _point_at(tmp_path, monkeypatch)
    (d / "s1.jsonl").write_bytes(b"{}\n" * 5)
    (tmp_path / "acp-h-state.json").write_text(json.dumps(
        {"sessions": {"s1": {"cwd": "/tmp", "next_line": 2}}}))
    monkeypatch.setattr(server, "_ACP_SESSION_STATE", {})
    monkeypatch.setattr(server, "_ACP_STATE_LOADED", set())
    calls = []
    real = acp._acp_resume_next_line
    monkeypatch.setattr(acp, "_acp_resume_next_line",
                        lambda h, s: calls.append(s) or real(h, s))
    with server._ACP_LOCK:
        acp._acp_load_state("h")
    assert calls == ["s1"]
    assert server._ACP_SESSION_STATE["h"]["s1"]["next_line"] == 6


def test_a_new_process_only_reads_appended_transcript_bytes(tmp_path, monkeypatch):
    """CCC-1010: every archive refresh is a new process, and each one reread
    all Devin transcripts (230 MB) to refresh one unrelated session."""
    d = _point_at(tmp_path, monkeypatch)
    big = d / "s1.jsonl"
    big.write_bytes(b"x" * 1000 + b"\n" + (b"y" * 999 + b"\n") * 3000)
    (tmp_path / "acp-h-state.json").write_text(json.dumps({"sessions": {"s1": {}}}))
    read = []
    real_open = type(big).open

    class Counting:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()

        def seek(self, offset):
            return self.handle.seek(offset)

        def read(self, size):
            chunk = self.handle.read(size)
            read.append(len(chunk))
            return chunk

    monkeypatch.setattr(type(big), "open", lambda path, mode="r", *a, **k: (
        Counting(real_open(path, mode, *a, **k)) if path == big and mode == "rb"
        else real_open(path, mode, *a, **k)))

    def next_line_in_new_process():
        read.clear()
        monkeypatch.setattr(acp, "_ACP_LINE_COUNTS", {})
        monkeypatch.setattr(acp, "_acp_line_count_unsaved", {})
        monkeypatch.setattr(server, "_ACP_SESSION_STATE", {})
        monkeypatch.setattr(server, "_ACP_STATE_LOADED", set())
        with server._ACP_LOCK:
            acp._acp_load_state("h")
        return server._ACP_SESSION_STATE["h"]["s1"]["next_line"]

    assert next_line_in_new_process() == 3002
    assert sum(read) == big.stat().st_size
    assert next_line_in_new_process() == 3002
    assert read == []
    with big.open("ab") as f:
        f.write(b"{}\n{}")
    assert next_line_in_new_process() == 3004
    assert sum(read) < 200
    # Finishing the open line adds no line number.
    with big.open("ab") as f:
        f.write(b"\n")
    assert next_line_in_new_process() == 3004


def test_replaced_or_damaged_line_counts_are_recounted(tmp_path, monkeypatch):
    d = _point_at(tmp_path, monkeypatch)
    monkeypatch.setattr(acp, "_ACP_LINE_COUNTS", {})
    transcript = d / "a.jsonl"
    transcript.write_bytes(b"{}\n" * 4)
    assert acp._acp_resume_next_line("h", "a") == 5
    transcript.write_bytes(b"[1]\n" * 9)  # rewritten in place, and longer
    assert acp._acp_resume_next_line("h", "a") == 10
    transcript.write_bytes(b"{}\n")
    assert acp._acp_resume_next_line("h", "a") == 2
    good = acp._acp_line_counts("h")["a.jsonl"]
    for damaged in (None, [], good[:4], good[:3] + ["1", good[4]], good[:4] + ["zz"], good[:3] + [-1, good[4]]):
        acp._acp_line_counts("h")["a.jsonl"] = damaged
        assert acp._acp_resume_next_line("h", "a") == 2
