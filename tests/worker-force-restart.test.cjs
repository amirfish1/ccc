const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { functionSource } = require('./conversation-source.cjs');

test('only an explicit, confirmed retry can interrupt worker turns', async () => {
  const calls = [];
  const prompts = [];
  let confirm = true;
  let button;
  let message;
  let code = 'codex_restart_in_progress';
  const restart = vm.runInNewContext('(' + functionSource('sysRestartWorker') + ')', {
    sharedState: {
      SYS_ROWS: { worker: { result: 'sysWorkerResult' } },
      WORKER_RESTART_CONFIRM: 'Restart?',
      sysRowSay(_, text) { message = text; button = null; },
      sysSay() {},
    },
    window: { confirm(text) { prompts.push(text); return confirm; } },
    document: {
      getElementById(id) {
        assert.equal(id, 'sysWorkerResult');
        return { append(_, child) { button = child; } };
      },
      createElement() { return { addEventListener(event, fn) { this[event] = fn; } }; },
    },
    sysSetRestartInFlight() {},
    sysClearRestartInFlight() {},
    sysRefresh() {},
    async fetch(url, options) {
      assert.equal(url, '/api/restart/worker');
      calls.push(options.body);
      if (options.body) return Response.json({ ok: true, worker_reachable: true });
      return Response.json({ code, error: 'Busy. Pass allow_codex_interrupt=true to restart anyway.' },
        { status: 409 });
    },
  });
  await restart();
  assert.equal(button, null);
  for (code of ['codex_turns_running', 'acp_turns_running', 'codex_state_unavailable', 'codex_gate_unsupported']) {
    confirm = true;
    await restart();
    assert.equal(message, 'Busy.');
    assert.equal(button.textContent, 'Force restart');
    confirm = false;
    const count = calls.length;
    await button.click();
    assert.match(prompts.at(-1), /interrupt/);
    assert.equal(calls.length, count);
    assert.equal(calls.at(-1), undefined);
    confirm = true;
    await button.click();
    assert.deepEqual(JSON.parse(calls.at(-1)), { allow_codex_interrupt: true });
    assert.equal(button, null);
    assert.equal(message, 'Worker restarted.');
  }
});
