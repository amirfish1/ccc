const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const app = (process.env.CCC_APP_SOURCE ? fs.readFileSync(process.env.CCC_APP_SOURCE, 'utf8') : require('./legacy-dashboard-source.cjs'));
function fn(name, indent = 2) {
  const start = app.indexOf('function ' + name + '(');
  assert.ok(start >= 0);
  return (app.slice(start - 6, start) === 'async ' ? 'async ' : '') + app.slice(start, app.indexOf('\n' + ' '.repeat(indent) + '}', start) + indent + 2);
}
function harness(split, options = {}) {
  const inputListeners = [];
  const input = { addEventListener(type, listener) { if (type === 'input') inputListeners.push(listener); }, value: 'Submitted message', style: {}, closest() { return {}; }, focus() {}, dispatchEvent() {} };
  const button = { disabled: false };
  const timers = [], outcomeChecks = [], windowListeners = {};
  const notices = [], removed = [], warnings = [], requests = [], restoredTapbacks = [];
  let resolve, reject;
  const response = new Promise((r, j) => { resolve = r; reject = j; });
  const store = options.store || new Map();
  const noop = () => {};
  const ctx = {
    console: { warn: (...args) => warnings.push(args) }, Event: class {},
    document: { querySelector: () => null },
    currentConversation: 'conversation', currentSession: { id: 'session', source: 'codex' },
    conversationsData: [], liveStatus: {}, _ttsActive: !!options.ttsError, stopTextToSpeech: async () => { throw Error('Audio stuck'); },
    $convInput: input, $convSendBtn: button, $convSteerBtn: null,
    $cpInput: input, $cpSendBtn: button,
    activePaneId: () => 'p1', setActivePaneById: noop, liveStatusMatchesOpenConv: () => false,
    guardComposerSend: () => true, announcedFromForPane: () => '',
    hideSlashCommandMenu: noop, rememberComposerCommand: noop,
    appendPendingSendEcho: () => ({ id: 'echo' }), announcedInjectionPreview: text => text,
    updateInputBar: noop, _autosizeTextareaLike: noop, clearInputDraftForConversation: noop,
    looksDormantNoProcess: () => false, durableActionId: () => 'test-action', tapbackTakePending: () => options.tapback || '',
    tapbackRestorePending: (...args) => restoredTapbacks.push(args),
    _showTerminalSuspectedDialog: async () => options.terminalChoice,
    fetch: (url, init) => {
      if (url.startsWith('/api/send-outcome')) {
        outcomeChecks.push(url);
        return Promise.resolve({ ok: true, json: async () => ({ ok: true, accepted: !!options.serverAccepted }) });
      }
      requests.push({ url, init });
      if (requests.length > 1 && options.retryDrops) return Promise.reject(new TypeError('Failed to fetch'));
      if (requests.length === 1 || !options.retryResponse) return response;
      return Promise.resolve(options.retryResponse);
    }, getConvViewForPane: () => null, getConvView: () => null,
    renderConvWakeOutcome: () => { if (options.uiError) throw Error('Status rendering failed'); },
    markPendingSendQueued: () => { if (split && options.uiError) throw Error('Status rendering failed'); },
    showOpToast: (...args) => notices.push(args), setTimeout: (fn, ms) => { if (options.retryResponse && ms <= 2000) fn(); else if (ms === 2500) timers.push(fn); }, requestAnimationFrame: noop, refreshConversationList: noop,
    removePendingSendEcho: pending => removed.push(pending),
    renderInlineWakeError: noop, formatInjectFailure: () => 'Rejected',
    isCursorUsageLimitFailure: () => false, repoNotAllowedToastAction: noop,
    moveInputCaretToEnd: noop, isTouchPrimary: () => false,
    bound: [], bindPendingSendDeliveryId: (pending, id) => ctx.bound.push([pending, id]),
  };
  ctx.localStorage = { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) };
  // Browser scripts publish helpers on `window` while their controllers start.
  ctx.window = ctx;
  ctx.addEventListener = (type, listener) => { windowListeners[type] = listener; };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync('static/conversation-core.js', 'utf8'), ctx);
  ctx.fetchInjectWithRetry = ctx.CCCConversationCore.createController({ state: ctx, helpers: ctx }).fetchInjectWithRetry;
  vm.runInContext(fs.readFileSync('static/conversation-input.js', 'utf8'), ctx);
  const inputController = ctx.CCCConversationInput.createController({ state: ctx, helpers: ctx });
  for (const name of ['composerUserEditRevision', 'clearAcceptedComposerInput', 'clearInputDraftForConversation', 'trackComposerSend']) ctx[name] = inputController[name];
  if (split) vm.runInContext(fn('sendToSplitTerminal', 4), ctx);
  else {
    vm.runInContext(fs.readFileSync('static/conversation-composer.js', 'utf8'), ctx);
    ctx.sendToTerminal = ctx.CCCConversationComposer.createComposer({ state: ctx, helpers: ctx }).sendToTerminal;
  }
  const send = split ? ctx.sendToSplitTerminal : ctx.sendToTerminal;
  return { ctx, outcomeChecks, draft: id => inputController.inputDraftForConversation(id),
    saved: () => JSON.parse(store.get('ccc-unconfirmed-sends-v1') || '[]'),
    closePage() { windowListeners.pagehide(); },
    async runChecks() { for (const check of timers.splice(0)) await check(); },
    input, store, inputController, drop() { reject(new TypeError('Failed to fetch')); }, requests, restoredTapbacks, bound: ctx.bound, edit(value) { input.value = value; inputListeners.forEach(listener => listener({ isTrusted: true })); }, switchConversation() { ctx.currentConversation = 'other'; }, button, notices, removed, warnings, send, respond(data, ok = true, status = ok ? 200 : 500) { resolve({ ok, status, json: async () => data }); } };
}
for (const split of [false, true]) {
  const label = split ? 'split composer' : 'pane composer';
  test(label + ': queued acceptance clears the submitted message', async () => {
    const h = harness(split);
    const sending = h.send();
    assert.equal(h.input.value, '');
    h.respond({ ok: true, queued: true, via: 'codex-app-queued', delivery_id: 'inject:one' });
    await sending;
    assert.equal(h.input.value, '');
    assert.equal(h.removed.length, 0);
    assert.equal(h.warnings.length, 0);
    assert.equal(h.button.disabled, false);
    // The server's id for this send lands on the echo it already painted.
    assert.deepEqual(h.bound, [[{ id: 'echo' }, 'inject:one']]);
  });
  test(label + ': accepted message stays cleared even if status rendering fails', async () => {
    const h = harness(split, { uiError: true });
    const sending = h.send();
    assert.equal(h.input.value, '');
    h.respond({ ok: true, queued: true, via: 'codex-app-queued' });
    await sending;
    assert.equal(h.input.value, '');
    assert.equal(h.removed.length, 0);
    assert.equal(h.warnings.length, 1);
    assert.match(h.notices[0][0], /Message accepted/);
    assert.equal(h.button.disabled, false);
  });
  test(label + ': delayed accepted response preserves the next draft', async () => {
    const h = harness(split, { uiError: true });
    const sending = h.send();
    h.input.value = 'Next message';
    h.respond({ ok: true, queued: true, via: 'codex-app-queued' });
    await sending;
    assert.equal(h.input.value, 'Next message');
    assert.equal(h.removed.length, 0);
  });
  test(label + ': acceptance retires a restored copy of the submitted draft', async () => {
    const h = harness(split);
    const sending = h.send();
    h.input.value = 'Submitted message';
    h.respond({ ok: true, via: 'acp-prompt' });
    await sending;
    assert.equal(h.input.value, '');
  });
  test(label + ': acceptance preserves an identical message typed again', async () => {
    const h = harness(split);
    const sending = h.send();
    h.edit('Submitted message');
    h.respond({ ok: true, via: 'acp-prompt' });
    await sending;
    assert.equal(h.input.value, 'Submitted message');
  });
  test(label + ': acceptance preserves a different conversation composer', async () => {
    const h = harness(split);
    const sending = h.send();
    h.switchConversation();
    h.input.value = 'Submitted message';
    h.respond({ ok: true, via: 'acp-prompt' });
    await sending;
    assert.equal(h.input.value, 'Submitted message');
  });
  test(label + ': rejected message is restored for retry', async () => {
    const h = harness(split);
    const sending = h.send();
    h.respond({ ok: false, error: 'Rejected' }, false);
    await sending;
    assert.equal(h.input.value, 'Submitted message');
    assert.equal(h.removed.length, 1);
  });
  test(label + ': a 502 automatically recovers without restoring or duplicating the message', async () => {
    const h = harness(split, { retryResponse: { ok: true, status: 200, json: async () => ({ ok: true, via: 'acp-prompt' }) } });
    const sending = h.send();
    h.respond({}, false, 502);
    await sending;
    assert.equal(h.requests.length, 2);
    assert.equal(h.requests[0].init.body, h.requests[1].init.body);
    assert.ok(JSON.parse(h.requests[0].init.body).idempotency_key);
    assert.equal(h.input.value, '');
    assert.equal(h.removed.length, 0);
    assert.equal(h.button.disabled, false);
  });
  test(label + ': persistent 502 stops retrying and restores the message', async () => {
    const h = harness(split, { retryResponse: { ok: false, status: 502, json: async () => ({}) } });
    const sending = h.send();
    h.respond({}, false, 502);
    await sending;
    assert.equal(h.requests.length, 3);
    assert.equal(h.input.value, 'Submitted message');
    assert.equal(h.removed.length, 1);
    assert.equal(h.button.disabled, false);
  });
  test(label + ': rejection keeps both the message and the next draft', async () => {
    const h = harness(split);
    const sending = h.send();
    h.input.value = 'Next message';
    h.respond({ ok: false, error: 'Rejected' }, false);
    await sending;
    assert.equal(h.input.value, 'Submitted message\n\nNext message');
    assert.equal(h.draft('conversation'), h.input.value);
  });
}

// SMALL-BUGS-23: the response is lost (network drop, reload mid-send) although
// the server delivers the message.
const said = (text, ts = new Date().toISOString()) => [{ text, ts }];
for (const split of [false, true]) {
  const label = split ? 'split composer' : 'pane composer';
  const dropped = async () => {
    const h = harness(split);
    const sending = h.send();
    h.drop();
    await sending;
    return h;
  };
  test(label + ': a lost response keeps the text until the transcript shows it', async () => {
    const h = await dropped();
    assert.equal(h.input.value, 'Submitted message');
    h.inputController.noteDeliveredMessages('conversation', said('Submitted  message'));
    assert.equal(h.input.value, '');
  });
  test(label + ': a draft restored by a reload is cleared once delivery shows', async () => {
    const first = await dropped();
    first.store.set('ccc-input-drafts-v1', JSON.stringify({ 'conv:conversation': { text: 'Submitted message' } }));
    const reloaded = harness(split, { store: first.store });
    assert.equal(reloaded.inputController.inputDraftForConversation('conversation'), 'Submitted message');
    reloaded.inputController.noteDeliveredMessages('conversation', said('Submitted message'));
    assert.equal(reloaded.inputController.inputDraftForConversation('conversation'), '');
    assert.equal(reloaded.input.value, '');
  });
  test(label + ': older, different or other-conversation messages prove nothing', async () => {
    const h = await dropped();
    h.inputController.noteDeliveredMessages('conversation', said('Submitted message', '2020-01-01T00:00:00Z'));
    h.inputController.noteDeliveredMessages('conversation', said('Something else'));
    h.inputController.noteDeliveredMessages('other', said('Submitted message'));
    assert.equal(h.input.value, 'Submitted message');
  });
  test(label + ': late delivery proof preserves edited text', async () => {
    const h = await dropped();
    h.edit('Submitted message, plus more');
    h.inputController.noteDeliveredMessages('conversation', said('Submitted message'));
    assert.equal(h.input.value, 'Submitted message, plus more');
  });
  test(label + ': delivery shown before the response is lost still clears', async () => {
    const h = harness(split);
    const sending = h.send();
    h.inputController.noteDeliveredMessages('conversation', said('Submitted message'));
    h.drop();
    await sending;
    assert.equal(h.input.value, '');
    assert.equal(h.notices.length, 0);
  });
  test(label + ': a definite rejection is never cleared by an identical message', async () => {
    const h = harness(split);
    const sending = h.send();
    h.respond({ ok: false, error: 'Rejected' }, false);
    await sending;
    h.inputController.noteDeliveredMessages('conversation', said('Submitted message'));
    assert.equal(h.input.value, 'Submitted message');
  });
}

for (const choice of ['terminal', 'headless']) {
  test('pane composer: a chosen ' + choice + ' retry preserves payload and delivery identity', async () => {
    const h = harness(false, { terminalChoice: choice, tapback: 'Quoted context',
      retryResponse: { ok: true, json: async () => ({ ok: true, via: 'acp-prompt', delivery_id: 'inject:retry' }) } });
    const sending = h.send();
    h.respond({ ok: true, soft_block: true, code: 'terminal_suspected' });
    await sending;
    assert.equal(h.requests.length, 2);
    const original = JSON.parse(h.requests[0].init.body), retry = JSON.parse(h.requests[1].init.body);
    assert.equal(retry['force_' + choice], true);
    delete retry['force_' + choice];
    assert.deepEqual(retry, original);
    assert.equal(retry.text, 'Quoted context\nSubmitted message');
    assert.deepEqual(h.bound, [[{ id: 'echo' }, 'inject:retry']]);
    assert.equal(h.input.value, '');
    assert.equal(h.button.disabled, false);
  });
}

test('pane composer: failed delivery restores the consumed tapback context', async () => {
  const h = harness(false, { tapback: 'Quoted context' });
  const sending = h.send();
  h.respond({ ok: false, error: 'Rejected' }, false);
  await sending;
  assert.deepEqual(h.restoredTapbacks, [['session', 'Quoted context']]);
});

// CCC-1122: text never disappears, and never lands in another conversation.
const failures = {
  'an explicit rejection': h => h.respond({ ok: false, error: 'Rejected' }, false),
  'a network failure': h => h.drop(),
};
for (const split of [false, true]) {
  const label = split ? 'split composer' : 'pane composer';
  for (const [name, fail] of Object.entries(failures)) {
    test(label + ': ' + name + ' after switching saves the text in its own conversation', async () => {
      const h = harness(split);
      const sending = h.send();
      h.switchConversation();
      h.input.value = 'Draft for other';
      fail(h);
      await sending;
      assert.equal(h.input.value, 'Draft for other');
      assert.equal(h.draft('conversation'), 'Submitted message');
      assert.equal(h.draft('other'), '');
      assert.match(h.notices.at(-1)[0], /saved in the conversation it was written for/);
    });
  }
  test(label + ': late proof removes only the delivered half of a combined draft', async () => {
    const h = harness(split);
    const sending = h.send();
    h.edit('Next message');
    h.drop();
    await sending;
    assert.equal(h.input.value, 'Submitted message\n\nNext message');
    h.inputController.noteDeliveredMessages('conversation', said('Submitted message'));
    assert.equal(h.input.value, 'Next message');
    assert.equal(h.draft('conversation'), 'Next message');
  });
  test(label + ': a queued or altered message is cleared once the server confirms it', async () => {
    const h = harness(split, { serverAccepted: true });
    const sending = h.send();
    h.drop();
    await sending;
    assert.equal(h.input.value, 'Submitted message');
    await h.runChecks();
    const key = JSON.parse(h.requests[0].init.body).idempotency_key;
    assert.deepEqual(h.outcomeChecks, ['/api/send-outcome?key=' + key]);
    assert.equal(h.input.value, '');
    assert.equal(h.draft('conversation'), '');
    assert.deepEqual(h.saved(), []);
  });
  test(label + ': text stays when the server never accepted it', async () => {
    const h = harness(split);
    const sending = h.send();
    h.drop();
    await sending;
    await h.runChecks();
    assert.equal(h.outcomeChecks.length, 1);
    assert.equal(h.input.value, 'Submitted message');
  });
  test(label + ': closing the page mid-send keeps the text for the next page', async () => {
    const h = harness(split);
    h.send();
    assert.equal(h.draft('conversation'), '');
    // Another open page must not take a send that is still running.
    assert.equal(harness(split, { store: h.store }).draft('conversation'), '');
    h.closePage();
    const next = harness(split, { store: h.store, serverAccepted: true });
    assert.equal(next.draft('conversation'), 'Submitted message');
    await next.runChecks();
    assert.equal(next.draft('conversation'), '');
  });
  test(label + ': an accepted send leaves no record behind', async () => {
    const h = harness(split);
    const sending = h.send();
    assert.equal(h.saved().length, 1);
    h.respond({ ok: true, via: 'acp-prompt' });
    await sending;
    assert.deepEqual(h.saved(), []);
  });
}

const softBlock = { ok: false, soft_block: true, code: 'terminal_suspected' };
for (const switched of [false, true]) {
  const where = switched ? ' after switching conversation' : '';
  const lands = h => {
    assert.equal(h.draft('conversation'), 'Submitted message');
    assert.equal(h.input.value, switched ? 'Draft for other' : 'Submitted message');
    assert.equal(h.draft('other'), '');
    assert.equal(h.removed.length, 1);
    assert.equal(h.button.disabled, false);
  };
  const run = async options => {
    const h = harness(false, options);
    const sending = h.send();
    if (switched) { h.switchConversation(); h.input.value = 'Draft for other'; }
    h.respond(softBlock);
    await sending;
    return h;
  };
  test('terminal dialog: Cancel returns the text' + where, async () => {
    const h = await run({ terminalChoice: null, tapback: 'Quoted context' });
    lands(h);
    assert.equal(h.requests.length, 1);
    assert.deepEqual(h.restoredTapbacks, [['session', 'Quoted context']]);
    assert.deepEqual(h.saved(), []);
  });
  for (const choice of ['terminal', 'headless']) {
    test('terminal dialog: a dropped ' + choice + ' resend returns the text' + where, async () => {
      const h = await run({ terminalChoice: choice, retryDrops: true });
      lands(h);
      assert.equal(h.requests.length, 2);
      // It may have arrived, so proof of delivery still clears it.
      h.inputController.noteDeliveredMessages('conversation', said('Submitted message'));
      assert.equal(h.draft('conversation'), '');
    });
    test('terminal dialog: a rejected ' + choice + ' resend returns the text' + where, async () => {
      lands(await run({ terminalChoice: choice,
        retryResponse: { ok: false, status: 500, json: async () => ({ ok: false, error: 'Rejected' }) } }));
    });
  }
}

test('pane composer: a failure before the request still returns the text', async () => {
  const h = harness(false, { ttsError: true });
  await h.send();
  assert.equal(h.requests.length, 0);
  assert.equal(h.input.value, 'Submitted message');
  assert.equal(h.button.disabled, false);
});
