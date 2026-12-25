"""Settle session questions the owner answered by tag in the originating chat.

Only a turn a person typed in the origin session counts, and only when it opens
with the question's tag and states a clear verdict. Anything else stays open.
Settling records the existing ``answer_local`` event: nothing is sent to the
session. The automatic pass only trusts answers typed after it first ran; older
rows are listed by ``python3 -m ccc_server.decision_chat_answers`` for review
and settled one by one with ``--apply REQUEST_ID``.
"""
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

from ccc_server import decision_extraction as extraction
from ccc_server import decision_inbox
from ccc_server.decision_registry import DecisionRegistry
from ccc_server.decision_requests import read_requests
from ccc_server.decision_sessions import SessionQuestionConflict, SessionQuestions

INTERVAL_S = 60

_ALIAS_RE = re.compile(r'\[Q(\d+):([a-z0-9-]+)\]')
_TAG = r'(?:\[Q\d+(?::[\w-]+)?\]|\bQ\d{2,}\b)'
_TAG_PARTS_RE = re.compile(r'\[?Q(\d+)(?::([\w-]+))?\]?', re.I)
# A tag opens a reply at the start of the message, or after the previous reply's
# sentence or line ends. A tag inside a sentence is only a mention.
_OPENING_RE = re.compile(r'^\s*(?:(?:on|re)\s+)?(' + _TAG + r')', re.I)
_NEXT_RE = re.compile(r'(?:(?<=[.!;])\s+|\n\s*)(' + _TAG + r')', re.I)
_VERDICT_RE = re.compile(
    r'(?:\([a-z]\)|[a-z]:|option\s+\w+\b|(?:yes|yep|yeah|no|nope|ok|okay|sure|approved?|go|do|don\'?t'
    r'|send|ship|release|skip|stop|keep|use|apply|turn|merge|copy|leave|add|remove|fix|activate'
    r'|enable|disable|save|automate|build|publish|neither|extend|fully)\b)', re.I)
_UNSURE_RE = re.compile(
    r'\?|\bnot (?:sure|yet)\b|\bconfus|\b(?:don\'?t|do not) (?:understand|get it|know|follow)\b'
    r'|\bwhat do you mean\b|\bexplain\b|\b(?:show|tell|remind|send) me\b|\bmore (?:info|detail|context)'
    r'|\blet me (?:think|check|see)\b|\blater\b|\bwait\b|\bhold\b|\b(?:can|could) you (?:tell|show|explain)\b'
    r'|\bi need\b', re.I)
_SEGMENT_MAX = 600


def reply_segments(text):
    """[(number, slug or '', answer)] for each tag-led reply in one message."""
    text = extraction._CCC_PREFIX_RE.sub('', text or '')
    text = extraction._SYSTEM_BLOCK_RE.sub(' ', text)
    first = _OPENING_RE.match(text)
    if not first:
        return []
    marks = [first] + list(_NEXT_RE.finditer(text, first.end()))
    result = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        number, slug = _TAG_PARTS_RE.match(mark.group(1)).groups()
        result.append((number, (slug or '').lower(), text[mark.end():end].strip(' \t\n,:.-\u2013\u2014')))
    return result


def is_answer(segment):
    return bool(segment and len(segment) <= _SEGMENT_MAX
                and _VERDICT_RE.match(segment) and not _UNSURE_RE.search(segment))


def owner_turn(entry):
    """(text, message id) when a person typed this transcript entry, else None."""
    attachment = entry.get('attachment') or {}
    if entry.get('type') == 'attachment':
        # Typed while the session was mid-turn.
        origin = attachment.get('origin') or {}
        if (entry.get('isSidechain') or attachment.get('type') != 'queued_command'
                or attachment.get('commandMode') != 'prompt' or attachment.get('isMeta')
                or origin.get('kind') not in (None, 'human')):
            return None
        content = attachment.get('prompt')
        if isinstance(content, list):
            content = '\n'.join(c.get('text', '') for c in content
                                if isinstance(c, dict) and c.get('type') == 'text')
        text = (content or '').strip()
        message_id = attachment.get('source_uuid') or entry.get('uuid')
    elif entry.get('type') == 'response_item':
        text = extraction._codex_user_text(entry)
        message_id = (entry.get('payload') or {}).get('id') or 'codex:' + str(entry.get('timestamp'))
    else:
        origin = entry.get('origin')
        if isinstance(origin, dict) and origin.get('kind') not in (None, 'human'):
            return None
        text = extraction._genuine_user_text(entry)
        message_id = entry.get('uuid')
    if not text or not message_id or not extraction._written_by_person(text):
        return None
    return text, str(message_id)


def _transcript(session_id):
    for path in extraction._get_projects_dir().glob('*/' + session_id + '.jsonl'):
        return path
    for path in extraction._get_codex_dir().glob('*/*/*/rollout-*' + session_id + '.jsonl'):
        return path
    return None


def _open_rows(database):
    """{session_id: [row]} for unanswered, tagged session questions."""
    sessions = {}
    for row in read_requests(database):
        tags = [m.groups() for m in map(_ALIAS_RE.fullmatch, row['aliases']) if m]
        if row['adapter'] != 'session-question' or not row['needs_answer'] or not tags:
            continue
        try:
            session_id = str(uuid.UUID(row['session_id']))
        except (ValueError, TypeError):
            continue
        row['tags'] = dict(tags)
        sessions.setdefault(session_id, []).append(row)
    return sessions


def _scan(path, offset, rows, since):
    """Latest owner reply per row in the transcript bytes after offset.

    The last turn naming a tag decides: a later hesitation cancels an earlier
    yes. Returns ({request_id: found}, {request_id mentioned}, new offset).
    """
    found, mentioned = {}, set()
    numbers = {number for row in rows for number in row['tags']}
    needles = [prefix + n.encode() for n in numbers for prefix in (b'Q', b'q')]
    with open(path, 'rb') as handle:
        handle.seek(offset)
        for raw in handle:
            if not raw.endswith(b'\n'):
                break  # still being written
            offset += len(raw)
            if not any(needle in raw for needle in needles):
                continue
            try:
                entry = json.loads(raw)
                turn = owner_turn(entry) if isinstance(entry, dict) else None
            except (ValueError, AttributeError, TypeError):
                continue
            if not turn:
                continue
            text, message_id = turn
            when = extraction._ts(entry.get('timestamp'))
            segments = reply_segments(text)
            for row in rows:
                asked = extraction._ts(row['observed_at']) or 0
                if when is None or when <= max(asked, since):
                    continue
                for number, slug in row['tags'].items():
                    if not re.search(r'(?<![\w-])\[?Q' + number + r'(?!\d)', text, re.I):
                        continue
                    request_id = row['request_id']
                    mentioned.add(request_id)
                    found.pop(request_id, None)
                    for got_number, got_slug, answer in segments:
                        if got_number == number and got_slug in ('', slug) and is_answer(answer):
                            found[request_id] = dict(
                                request_id=request_id, revision=row['revision'],
                                session_id=row['session_id'], tag=f'[Q{number}:{slug}]',
                                answer=answer, text=text, source_message_id=message_id,
                                at=entry.get('timestamp'), transcript=str(path))
    return found, mentioned, offset


def settle(registry, found):
    """Record one reply as the question's local answer. False if it changed."""
    event_id = uuid.uuid5(uuid.NAMESPACE_URL, 'ccc-chat-answer:%s:%s:%s' % (
        found['request_id'], found['revision'], found['source_message_id']))
    try:
        SessionQuestions(registry).apply(dict(
            event_id=str(event_id), operation='answer_local', session_id=found['session_id'],
            request_id=found['request_id'], expected_revision=found['revision'],
            text=found['text'], source_message_id=found['source_message_id'][:200]))
    except SessionQuestionConflict:
        return False
    return True


def _paths(state_root):
    root = Path(state_root) if state_root else decision_inbox._state_root()
    return root / 'decision-inbox' / 'requests.sqlite3', root / 'decision-inbox' / 'chat-answers.json'


def candidates(state_root=None):
    """Read-only full pass over every open row, for the reviewed backlog."""
    database, _ = _paths(state_root)
    result = []
    for session_id, rows in _open_rows(database).items():
        path = _transcript(session_id)
        if path:
            result.extend(_scan(path, 0, rows, 0)[0].values())
    return sorted(result, key=lambda f: str(f['at']))


def run_once(state_root=None, *, now=None):
    """Settle new replies, reading only bytes not yet seen. Returns them."""
    database, state_path = _paths(state_root)
    if not database.exists():
        return []
    try:
        state = json.loads(state_path.read_text())
        since, offsets = float(state['since']), dict(state['offsets'])
    except (OSError, ValueError, KeyError, TypeError):
        since, offsets = time.time() if now is None else now, {}
    settled, registry = [], None
    for session_id, rows in _open_rows(database).items():
        known = offsets.get(session_id)
        path = Path(known[0]) if known else _transcript(session_id)
        if not path:
            continue
        try:
            size = path.stat().st_size
            offset = known[1] if known and known[1] <= size else 0
            if known and size == offset:
                continue
            found, _, offset = _scan(path, offset, rows, since)
        except OSError:
            offsets.pop(session_id, None)
            continue
        for reply in found.values():
            registry = registry or DecisionRegistry(database, timeout=1)
            if settle(registry, reply):
                settled.append(reply)
        offsets[session_id] = [str(path), offset]
    temporary = state_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(dict(since=since, offsets=offsets)))
    os.replace(temporary, state_path)
    return settled


def loop(initial_delay_s=90):
    """Daemon thread target; a failed pass just waits for the next one."""
    time.sleep(initial_delay_s)
    while True:
        try:
            for reply in run_once():
                print(f"[decision-chat-answers] settled {reply['tag']} from {reply['source_message_id']}",
                      flush=True)
        except Exception as error:  # never let one bad row end the loop
            print(f'[decision-chat-answers] pass failed: {error}', file=sys.stderr, flush=True)
        time.sleep(INTERVAL_S)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Questions already answered in their session chat.')
    parser.add_argument('--apply', nargs='+', metavar='REQUEST_ID', default=[],
                        help='settle these reviewed rows (default: list only)')
    args = parser.parse_args(argv)
    replies = candidates()
    if not args.apply:
        for reply in replies:
            print(json.dumps({k: reply[k] for k in ('request_id', 'tag', 'at', 'answer')}))
        print(f'{len(replies)} open question(s) have an answer in chat. Nothing changed.', file=sys.stderr)
        return 0
    chosen = [r for r in replies if r['request_id'] in args.apply]
    database, _ = _paths(None)
    registry = DecisionRegistry(database, timeout=10)
    done = sum(settle(registry, reply) for reply in chosen)
    print(f'settled {done} of {len(args.apply)} requested')
    return 0 if done == len(args.apply) else 1


if __name__ == '__main__':
    sys.exit(main())
