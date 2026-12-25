import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from ccc_server import decision_chat_answers as chat
from ccc_server import decision_extraction
from ccc_server.decision_registry import DecisionRegistry
from ccc_server.decision_requests import read_requests
from ccc_server.decision_sessions import SessionQuestions

SESSION = '20000000-0000-4000-8000-000000000001'


def _iso(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _typed(text, minutes=5, **extra):
    return dict(type='user', uuid=str(uuid.uuid4()), timestamp=_iso(minutes),
                promptSource='sdk', message=dict(role='user', content=text), **extra)


def _mid_turn(text, **attachment):
    return dict(type='attachment', uuid=str(uuid.uuid4()), timestamp=_iso(5),
                attachment=dict(dict(type='queued_command', commandMode='prompt',
                                     source_uuid=str(uuid.uuid4()),
                                     prompt=[dict(type='text', text=text)]), **attachment))


@pytest.fixture
def world(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    transcript = projects / 'repo' / (SESSION + '.jsonl')
    transcript.parent.mkdir(parents=True)
    transcript.write_text('')
    monkeypatch.setattr(decision_extraction, '_get_projects_dir', lambda: projects)
    monkeypatch.setattr(decision_extraction, '_get_codex_dir', lambda: tmp_path / 'codex')
    database = tmp_path / 'decision-inbox' / 'requests.sqlite3'
    questions = SessionQuestions(DecisionRegistry(database))

    def ask(tag):
        base = dict(session_id=SESSION)
        made = questions.apply(dict(base, event_id=str(uuid.uuid4()), operation='create',
            question_id=str(uuid.uuid4()), generation=str(uuid.uuid4()), title=tag + ' ok?',
            body=tag + ' ok?', aliases=[tag]))
        questions.apply(dict(base, event_id=str(uuid.uuid4()), operation='promote',
            request_id=made['request_id'], expected_revision=1, reason='owner'))
        return made['request_id']

    def say(*entries):
        with transcript.open('a') as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + '\n')

    def open_ids():
        return {r['request_id'] for r in read_requests(database) if r['needs_answer']}

    return tmp_path, ask, say, open_ids


def test_answers_typed_mid_turn_settle_each_question_once(world):
    root, ask, say, open_ids = world
    first, second = ask('[Q11:retire]'), ask('[Q12:nudge]')
    other = ask('[Q13:later]')
    assert chat.run_once(root, now=0) == []
    say(_mid_turn('[Q11:retire] Yes, send the draft. [Q12:nudge] Yes, send the nudge.'))
    assert {r['answer'] for r in chat.run_once(root)} == {'Yes, send the draft', 'Yes, send the nudge'}
    assert open_ids() == {other}
    assert first and second and chat.run_once(root) == []


@pytest.mark.parametrize('entry', [
    _typed('[Q11:retire] what does this cancel?'),
    _typed('[Q11:retire] not sure, explain first'),
    _typed('[Q11:retire] yes, but wait until Friday'),
    _typed('did you see [Q11:retire] yes or no'),
    _typed('[Q11:other-question] yes'),
    _typed('[Q110:retire] yes'),
    _typed('[Q11:retire] yes', minutes=-60),
    _typed('[Q11:retire] Yes', origin=dict(kind='peer')),
    _typed('[sender: helper (session) · msg x]\n[Q11:retire] Yes'),
    _mid_turn('[Q11:retire] Yes', origin=dict(kind='peer')),
    _mid_turn('[Q11:retire] Yes', commandMode='task-notification'),
    dict(type='assistant', timestamp=_iso(5), message=dict(content='[Q11:retire] Yes')),
])
def test_anything_but_a_clear_owner_reply_stays_open(world, entry):
    root, ask, say, open_ids = world
    request = ask('[Q11:retire]')
    chat.run_once(root, now=0)
    say(entry)
    assert chat.run_once(root) == []
    assert open_ids() == {request}


def test_backlog_is_listed_but_only_settled_on_request(world):
    root, ask, say, open_ids = world
    request = ask('[Q11:retire]')
    say(_typed('q11 yes'))
    chat.run_once(root, now=4102444800)  # first run after the answer
    assert open_ids() == {request}
    assert [r['request_id'] for r in chat.candidates(root)] == [request]
    assert open_ids() == {request}


def test_later_hesitation_cancels_an_earlier_yes(world):
    root, ask, say, _ = world
    ask('[Q11:retire]')
    say(_typed('[Q11:retire] yes'), _typed('[Q11:retire] hold that', minutes=6))
    assert chat.candidates(root) == []
