const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('static/queue-ticket-submit.js', 'utf8');
test('a project task shows the result without mistaking a requested run for completion', () => {
  const app = fs.readFileSync('static/app.js', 'utf8');
  const start = app.indexOf('function projectTaskStatus(');
  const end = app.indexOf('\n  }', start);
  assert.ok(start > 0 && end > start);
  const status = vm.runInNewContext('(' + app.slice(start, end + 4) + ')');
  const task = {status:'open', run_requested:true};
  assert.match(status(task, 'Missing engine'), /Waiting for a worker. Missing engine/);
  assert.match(status({...task, run_requested:false}), /Saved for later/);
  assert.match(status({...task, status:'in_progress'}), /Claimed/);
  assert.match(status({...task, needs_input:true}), /Needs your answer/);
  assert.match(status({...task, status:'in_review', resolution:'Patch attached'}), /Ready for review · Patch attached/);
  assert.equal(status({...task, status:'closed', resolution:{summary:'Tests passed'}}), 'Closed · Tests passed');
  assert.ok(status({status:'closed', resolution:{summary:'x'.repeat(999)}}).length < 300);
});
const reply = (status, data) => ({ok: status >= 200 && status < 300, status, json: async () => data});
function fixture(fetch, storage = new Map(), expireRequests = false) {
  const calls = [], retries = [];
  const ctx = vm.createContext({AbortController, crypto: require('node:crypto').webcrypto,
    sessionStorage: {getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v)},
    fetch: async (url, opts) => {calls.push({url, opts}); return fetch(calls.length, opts);},
    setTimeout: (fn, ms) => {if (ms < 10000 || expireRequests) queueMicrotask(fn); return 1;}, clearTimeout: () => {},
  });
  ctx.window = ctx;
  vm.runInContext(source, ctx);
  return {submit: payload => ctx.cccSubmitQueueTicket(payload, s => retries.push(s)),
    task: payload => ctx.cccSubmitQueueTicket(payload, {projectTask:true}), calls, retries, storage};
}
test('a project task retries only the manual save, independently of queue submissions', async () => {
  const payload = {repo_path:'/demo', note:'Fix the link'};
  const h = fixture(async () => reply(502, null));
  await assert.rejects(h.task(payload), e => e.pending);
  assert.ok(h.calls.every(c => c.url === '/api/queue/task'));
  const reload = fixture(async () => reply(200, {ok:true, item:{ref:'DEMO-TASKS-1'}}), h.storage);
  await reload.submit(payload);
  await reload.task(payload);
  assert.equal(reload.calls[0].url, '/api/ux-fixes/enqueue');
  assert.notEqual(reload.calls[0].opts.body, h.calls[0].opts.body);
  assert.equal(reload.calls[1].opts.body, h.calls[0].opts.body);
});
for (const lost of ['502', 'timeout', 'empty', 'pending']) {
  test(`lost ${lost} confirmation retries the exact same key and returns the saved ref`, async () => {
    const h = fixture(async n => {
      if (n > 1) return reply(200, {ok:true, item:{ref:'TEST-1'}});
      if (lost === 'timeout') throw Error('The operation was aborted');
      return reply(lost === '502' ? 502 : lost === 'pending' ? 202 : 200,
        lost === 'pending' ? {ok:false, pending:true} : null);
    });
    assert.equal((await h.submit({note:'Fix it', project:'TEST'})).item.ref, 'TEST-1');
    assert.equal(h.calls.length, 2);
    assert.equal(h.calls[0].opts.body, h.calls[1].opts.body);
    assert.equal(h.calls[0].opts.cccRetryHandled, true, 'dedicated helper owns write recovery');
    assert.match(JSON.parse(h.calls[0].opts.body).idempotency_key, /^[a-f0-9-]{36}$/);
    assert.equal(h.retries.length, 0, 'automatic retries must not notify the user');
  });
}
test('persistent outage remains pending and a retry after reload reuses the saved key', async () => {
  const h = fixture(async () => reply(502, null));
  await assert.rejects(h.submit({note:'Fix it'}), e => e.pending === true);
  assert.equal(h.calls.length, 4);
  const reload = fixture(async () => reply(200, {ok:true, item:{ref:'TEST-1'}}), h.storage);
  await reload.submit({note:'Fix it'});
  assert.equal(h.calls[0].opts.body, reload.calls[0].opts.body);
  await reload.submit({note:'Fix it'});
  assert.notEqual(reload.calls[0].opts.body, reload.calls[1].opts.body, 'intentional second ticket gets a new key');
});
test('explicit validation failure is rejected immediately', async () => {
  const h = fixture(async () => reply(400, {ok:false, error:'note required'}));
  await assert.rejects(h.submit({note:''}), e => e.rejected && !e.pending);
  assert.equal(h.calls.length, 1);
});
test('browser timeout wording becomes a contextual, actionable confirmation warning', async () => {
  const h = fixture(async () => { throw new TypeError('signal is aborted without reason'); }, new Map(), true);
  await assert.rejects(h.submit({note:'Fix the button', project:'TEST'}), error => {
    assert.equal(error.pending, true);
    assert.match(error.message, /Ticket confirmation pending in TEST.*Fix the button.*after \d+s/);
    assert.match(error.message, /No confirmation within 10 seconds/);
    assert.match(error.message, /Check the queue or retry this same ticket safely/);
    assert.doesNotMatch(error.message, /aborted without reason/);
    return true;
  });
  assert.equal(h.calls.length, 4);
  assert.equal(new Set(h.calls.map(c => c.opts.body)).size, 1);
  assert.equal(h.retries.length, 0, 'timeouts retry silently');
});
test('an empty success reply explains the missing confirmation instead of calling HTTP 200 a failure', async () => {
  const h = fixture(async () => reply(200, {}));
  await assert.rejects(h.submit({note:'x'.repeat(90), project:'TEST'}), error => {
    assert.match(error.message, /x{80}…/);
    assert.match(error.message, /Server reply did not include a ticket reference/);
    assert.doesNotMatch(error.message, /HTTP 200/);
    return true;
  });
});
test('slow acknowledged saves keep checking silently until confirmed', async () => {
  const h = fixture(async n => n < 7
    ? reply(202, {ok:false, pending:true, error:'Ticket save is still running'})
    : reply(200, {ok:true, item:{ref:'TEST-2'}}));
  assert.equal((await h.submit({note:'Fix the button', project:'TEST'})).item.ref, 'TEST-2');
  assert.equal(h.calls.length, 7);
  assert.equal(new Set(h.calls.map(c => c.opts.body)).size, 1);
  assert.equal(h.retries.length, 0, 'pending save checks must not produce warning toasts');
});
test('HTTP pages without randomUUID can still submit with corrupt saved state', async () => {
  const ctx = vm.createContext({AbortController, crypto: {},
    sessionStorage: {getItem: () => 'null', setItem: () => {}},
    setTimeout: () => 1, clearTimeout: () => {},
    fetch: async (_, opts) => {
      assert.match(JSON.parse(opts.body).idempotency_key, /^ticket-[a-z0-9-]+$/);
      return reply(200, {ok:true, item:{ref:'TEST-1'}});
    },
  });
  ctx.window = ctx;
  vm.runInContext(source, ctx);
  assert.equal((await ctx.cccSubmitQueueTicket({note:'Fix it'})).item.ref, 'TEST-1');
});
