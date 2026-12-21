"""Local, manual task lists. Never repurpose an existing user queue."""
import re
from pathlib import Path

from . import queue_submit, settings_transactions as transactions


def _manual(conf, repo):
    return (isinstance(conf, dict) and conf.get('ccc_task_list') is True
            and conf.get('repo_path') == repo and conf.get('backend') == 'file'
            and conf.get('auto_drain') is False and not conf.get('archived')
            and not conf.get('github_repo') and not conf.get('offer_workers'))


def _destination(core, repo):
    # Check the original file including archived names. The options picker
    # deliberately omits those and is not authoritative for creation.
    path = core._wt_config_path()
    config = transactions.object_value(transactions.snapshot(path))
    for name, conf in config.items():
        if _manual(conf, repo):
            return name, []
    # WT parses a hyphen followed by a numeric segment as the ticket
    # number, even in the middle of a longer ref. Keep digits unambiguous.
    leaf = re.sub('[^A-Z0-9]+', '_', Path(repo).name.upper())[:42].strip('_') or 'LOCAL'
    base = leaf + '-TASKS'
    names = {key.strip().upper() for key in config}
    name = base
    n = 2
    while name in names:
        name = f'{base}{n}'
        n += 1
    payload = {'queue': name, 'repo_path': repo, 'backend': 'file',
               'auto_drain': False, 'desired_workers': 1}
    normalized = core._queue_config_from_payload(payload)
    normalized['config']['ccc_task_list'] = True
    try:
        *_, warnings = transactions.save_queue_form(core, payload, normalized, '', create_only=True)
    except transactions.Stale:
        # Two simultaneous first submissions may initialize the same list.
        current = transactions.object_value(transactions.snapshot(path))
        if not _manual(current.get(name), repo):
            raise
        return name, []
    try:
        core._wt_log_queue_config_change(name, 'Manual project tasks', action='created')
    except Exception:
        warnings.append('Task list created. Activity log unavailable.')
    return name, warnings


def save(core, payload):
    note = str(payload.get('note') or '').strip()
    key = payload.get('idempotency_key')
    if not note or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', key):
        raise ValueError('A task description and submission key are required.')
    repo = core.require_repo_context({'repo_path': payload.get('repo_path')}, allow_session=False)['repo_path']
    name, warnings = _destination(core, repo)
    if not _manual(core._wt_read_config().get(name), repo) or core._q._github_backend_for_project(name) is not None:
        raise ValueError('The task list changed. Reopen the task and check the project.')
    # Use the normal durable receipt path, but never dispatch a saved task.
    item = queue_submit.enqueue(core._q, {
        'project': name, 'repo_path': repo, 'note': note, 'idempotency_key': key,
    }, core.COMMAND_CENTER_STATE_DIR / 'ticket-submissions.sqlite3')
    return {'ok': True, 'item': item, 'warnings': warnings}


def check_request(core, ref, repo, cancel):
    """A stale receipt must not reopen a closed task or run a different project."""
    name = ref.rpartition('-')[0]
    if not _manual(core._wt_read_config().get(name), repo):
        raise ValueError('The task list changed. Check its settings in Queues.')
    item = core._q.get(ref)
    if not item or item.get('project') != name or item.get('status') != 'open':
        raise ValueError('The task changed. Check its current status.')
    if bool(item.get('run_requested')) != cancel:
        raise ValueError('The run request changed. Check the task before retrying.')
