"""Images a Claude tool returns render from the transcript (CCC-1046).

The agent's copy of a picture often lives in a temp dir, so the path render
disappears once the file is cleaned up.
"""

import base64
import json
import urllib.request

import server
from tests.test_image_response_headers import live  # noqa: F401  (fixture)

PNG = b"\x89PNG\r\n\x1a\nfake"
SHOT = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                    "data": base64.b64encode(PNG).decode()}}
RESULT = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "toolu_1", "content": [SHOT]}]}}


def test_parser_refs_tool_result_image_without_inlining_it():
    ev = server._parse_conversation_event_unattributed(RESULT, 3)
    assert ev["images"] == [{"kind": "base64", "media_type": "image/png", "line": 3, "idx": 0}]


def test_conv_image_serves_tool_result_image(live, monkeypatch, tmp_path):  # noqa: F811
    srv, base = live
    transcript = tmp_path / "s.jsonl"
    transcript.write_text(json.dumps(RESULT) + "\n")
    monkeypatch.setattr(srv, "_resolve_conversation_path", lambda *a, **k: transcript)
    url = f"{base}/api/conv-image?conversation_id=s&line=1&idx=0"
    with urllib.request.urlopen(url, timeout=5) as r:
        assert r.read() == PNG
