"""Lost-reply recovery uses the real isolated WatchTower store."""
import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import server
from ccc_server import queue_submit


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "queue-config.json").write_text("{}")
    monkeypatch.setenv("WATCHTOWER_DATA_DIR", str(data_dir))
    monkeypatch.setenv("WATCHTOWER_ACTIVITY_LOG", str(tmp_path / "activity.log"))
    monkeypatch.setenv("WATCHTOWER_HOME", str(tmp_path / "wt"))
    monkeypatch.setenv("WATCHTOWER_STORE", str(tmp_path / "queue.json"))
    monkeypatch.setattr(server._q, "_resolve_store_path", lambda: tmp_path / "queue.json")
    monkeypatch.setattr(server._q, "_resolve_activity_log_path", lambda: tmp_path / "activity.log")
    return server._q, tmp_path / "receipts.sqlite3"


def test_saved_ticket_survives_crash_before_receipt_and_process_reload(isolated):
    queue, receipts = isolated
    payload = dict(note="Fix the test button", project="DEMO", idempotency_key="test-submission-key-1")
    # Terminate a separate process after the queue write commits, before the
    # receipt is written. A finally/exception handler cannot rescue this case.
    child = subprocess.run([sys.executable, "-c", """
import json, os, sys
from pathlib import Path
from watchtower import queue
from ccc_server import queue_submit
real_enqueue = queue.enqueue
def die_after_save(**kwargs):
    real_enqueue(**kwargs)
    os._exit(17)
queue.enqueue = die_after_save
queue_submit.enqueue(queue, json.loads(sys.argv[1]), Path(sys.argv[2]))
""", json.dumps(payload), str(receipts)], capture_output=True, timeout=15)
    assert child.returncode == 17, child.stderr.decode()
    recovered = queue_submit.enqueue(queue, payload, receipts)
    assert recovered["ref"] == "DEMO-1"
    assert len(queue.list_items(project="DEMO")) == 1
    assert queue_submit.enqueue(queue, payload, receipts)["ref"] == "DEMO-1"
    with pytest.raises(ValueError, match="different ticket"):
        queue_submit.enqueue(queue, dict(payload, note="Different"), receipts)


def test_concurrent_retries_create_one_ticket(isolated):
    queue, receipts = isolated
    payload = dict(note="One ticket", project="DEMO", idempotency_key="test-submission-key-2")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: queue_submit.enqueue(queue, payload, receipts), range(4)))
    assert {r["ref"] for r in results} == {"DEMO-1"}
    assert len(queue.list_items(project="DEMO")) == 1


def test_slow_save_returns_pending_and_retries_share_the_write(isolated, monkeypatch):
    queue, receipts = isolated
    payload = dict(note="One slow ticket", project="DEMO", idempotency_key="test-slow-submission")
    began, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_enqueue = queue.enqueue
    calls = []

    def slow_enqueue(**kwargs):
        calls.append(kwargs)
        began.set()
        assert release.wait(5)
        return real_enqueue(**kwargs)

    monkeypatch.setattr(queue, "enqueue", slow_enqueue)
    monkeypatch.setattr(queue_submit, "_confirmation_wait", 0.02)
    try:
        for _ in range(3):
            with pytest.raises(queue_submit.PendingSubmission, match="still running"):
                queue_submit.enqueue(queue, payload, receipts)
        assert began.is_set() and len(calls) == 1
        with pytest.raises(ValueError, match="different ticket"):
            queue_submit.enqueue(queue, dict(payload, note="Changed"), receipts)
        with queue_submit._inflight_lock:
            finished = next(iter(queue_submit._inflight.values()))["done"]
    finally:
        release.set()
        assert finished.wait(5)
    assert queue_submit.enqueue(queue, payload, receipts)["ref"] == "DEMO-1"
    assert len(calls) == 1


def test_existing_unkeyed_clients_and_invalid_keys(isolated):
    queue, receipts = isolated
    for invalid in ("", "short", 12, "bad key with spaces"):
        with pytest.raises(ValueError, match="idempotency_key"):
            queue_submit.enqueue(queue, dict(note="One ticket", project="DEMO",
                                            idempotency_key=invalid), receipts)
    assert queue.list_items(project="DEMO") == []
    assert queue_submit.enqueue(queue, dict(note="One ticket", project="DEMO"), receipts)["ref"] == "DEMO-1"


def test_remote_pending_receipt_never_repeats_unknown_write(isolated, monkeypatch):
    queue, receipts = isolated
    # Exercise the guard using a durable pending receipt; no remote service calls.
    payload = dict(note="One ticket", project="DEMO", idempotency_key="test-submission-key-3")
    queue_submit.enqueue(queue, payload, receipts)
    with sqlite3.connect(receipts) as db:
        db.execute("UPDATE submissions SET item = NULL")
    monkeypatch.setattr(queue, "_github_backend_for_project", lambda _: object())
    with pytest.raises(queue_submit.PendingSubmission):
        queue_submit.enqueue(queue, payload, receipts)


def test_http_confirmation_does_not_wait_for_dispatch(isolated, monkeypatch):
    import urllib.error
    import urllib.request
    queue, receipts = isolated
    monkeypatch.setattr(server, "COMMAND_CENTER_STATE_DIR", receipts.parent)
    began, release = threading.Event(), threading.Event()

    class Workers:
        def dispatch_from_installed_code(self, project, ref):
            assert (project, ref) == ("DEMO", "DEMO-1")
            began.set()
            release.wait(5)

    monkeypatch.setattr(server, "_WT_WORKERS_AVAILABLE", True)
    monkeypatch.setattr(server, "_wt_workers", Workers())
    httpd = server.http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.CommandCenterHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        payload = dict(note="One ticket", project="DEMO", idempotency_key="test-submission-key-4")
        statuses = []
        def post(data):
            req = urllib.request.Request(
                f"http://127.0.0.1:{httpd.server_address[1]}/api/ux-fixes/enqueue",
                data=json.dumps(data).encode(), headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req, timeout=3) as response:
                statuses.append(response.status)
                return json.load(response)
        assert post(payload)["item"]["ref"] == "DEMO-1"
        assert began.wait(1) and not release.is_set()
        assert post(payload)["item"]["ref"] == "DEMO-1"
        assert len(queue.list_items(project="DEMO")) == 1
        with pytest.raises(urllib.error.HTTPError) as mismatch:
            post(dict(payload, note="Changed ticket"))
        assert mismatch.value.code == 400
        assert "different ticket" in json.load(mismatch.value)["error"]
        with sqlite3.connect(receipts.parent / "ticket-submissions.sqlite3") as db:
            db.execute("UPDATE submissions SET item = NULL")
        monkeypatch.setattr(queue, "_github_backend_for_project", lambda _: object())
        assert post(payload)["pending"] is True
        assert statuses == [200, 200, 202]
    finally:
        release.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


@pytest.fixture
def project_api(isolated, tmp_path, monkeypatch):
    """Use a disposable store, real local HTTP and no worker dispatch."""
    import urllib.request
    import urllib.error
    repo = tmp_path / 'shop'
    (repo / '.git').mkdir(parents=True)
    cfg = tmp_path / 'data' / 'queue-config.json'
    monkeypatch.setattr(server, 'COMMAND_CENTER_STATE_DIR', tmp_path)
    monkeypatch.setenv('WATCHTOWER_CONFIG_FILE', str(cfg))
    monkeypatch.setattr(server._wt_config, 'CONFIG_FILE', cfg)
    monkeypatch.setattr(server, '_known_repo_paths', lambda: [str(repo)])
    monkeypatch.setattr(server, '_record_recent_repo', lambda *_: None)
    monkeypatch.setattr(server, '_wt_log_queue_config_change', lambda *a, **kw: None)
    monkeypatch.setattr(server, '_WT_WORKERS_AVAILABLE', False)
    monkeypatch.setattr(server, '_ux_fixes_list_items_cached', lambda *a, **kw: [])
    httpd = server.http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.CommandCenterHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def call(route, payload=None):
        url = f'http://127.0.0.1:{httpd.server_address[1]}/api/' + route
        req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise
            return json.load(exc)

    try:
        yield call, cfg, dict(repo_path=str(repo), note='Fix link', idempotency_key='test-project-task-1')
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def test_project_task_manual_run_cancel_and_immediate_read(project_api):
    call, cfg, payload = project_api
    saved = call('queue/task', payload)
    assert saved['ok'], saved
    first = saved['item']
    assert not first.get('run_requested')
    assert call('queue/task', payload)['item']['ref'] == first['ref']
    second = call('queue/task', dict(payload, idempotency_key='test-project-task-2'))['item']
    assert first['project'] == second['project'] and first['ref'] != second['ref']
    assert len(server._q.list_items(project=first['project'])) == 2
    stored = json.loads(cfg.read_text())
    assert len(stored) == 1 and stored[first['project']]['auto_drain'] is False

    def read(ref):
        data = call('ux-fixes/item?ref=' + ref)
        assert data['ok'] and not data.get('stale')
        return data['item']

    request = dict(task_repo=payload['repo_path'], ref=first['ref'])
    assert read(first['ref'])['note'] == 'Fix link'
    assert call('ux-fixes/run', request)['queued']
    assert read(first['ref'])['run_requested']
    assert not read(second['ref']).get('run_requested')
    assert not call('ux-fixes/run', dict(request, cancel=True))['queued']
    assert not read(first['ref']).get('run_requested')
    assert json.loads(cfg.read_text()) == stored


def test_project_task_never_replaces_existing_routing(project_api):
    call, cfg, payload = project_api
    existing = {'SHOP-TASKS': dict(backend='github', auto_drain=True, repo_path=payload['repo_path']),
                'SHOP-TASKS2': dict(archived=True)}
    cfg.write_text(json.dumps(existing))
    item = call('queue/task', dict(payload, project='SHOP-TASKS'))['item']
    stored = json.loads(cfg.read_text())
    assert all(stored[name] == entry for name, entry in existing.items())
    assert item['project'] == 'SHOP-TASKS3'
    assert call('ux-fixes/item?ref=' + item['ref'])['item']['ref'] == item['ref']
    assert stored[item['project']]['backend'] == 'file'
    stored[item['project']]['auto_drain'] = True
    cfg.write_text(json.dumps(stored))
    result = call('ux-fixes/run', dict(task_repo=payload['repo_path'], ref=item['ref']))
    assert not result['ok']
    assert not server._q.get(item['ref']).get('run_requested')


def test_rejected_project_task_creates_nothing(project_api):
    call, cfg, payload = project_api
    for changes in [dict(repo_path='ALL'), dict(repo_path=''), dict(note='  '), dict(idempotency_key='bad')]:
        assert not call('queue/task', dict(payload, **changes))['ok']
    assert json.loads(cfg.read_text()) == {}


def test_numbered_project_round_trips_and_concurrent_first_use(project_api, tmp_path):
    call, cfg, payload = project_api
    repo = tmp_path / 'site-2026-preview'
    (repo / '.git').mkdir(parents=True)
    payload['repo_path'] = str(repo)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: call('queue/task', payload), range(2)))
    assert all(r['ok'] for r in results), results
    ref = results[0]['item']['ref']
    assert results[1]['item']['ref'] == ref
    assert call('ux-fixes/item?ref=' + ref)['item']['ref'] == ref
    assert len(json.loads(cfg.read_text())) == 1
