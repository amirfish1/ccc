const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const code = fs.readFileSync(require.resolve('../static/client-strip.js'), 'utf8');

function load() {
  const ctx = { fetch: async () => ({ ok: false }), confirm: () => true };
  ctx.window = ctx;
  vm.runInNewContext(code.replace(/\}\)\(window\);\s*$/, '})(this);'), ctx);
  return ctx.CCCClientStrip;
}

const data = {
  conv: {
    rows: [
      { session_id: 's1', chat: 'g1@g.us', contact: 'alias', client: 'Tal' },
      { session_id: 's2', chat: 'g2@g.us', contact: null, client: 'Stranger' },
      { session_id: 's3', chat: 'unregistered', contact: 'neda', client: 'Neda' },
    ],
    contacts: [
      { id: 'alias', status_contact: 'tal', name: 'Tal alias' },
      { id: 'tal', status_contact: 'tal', name: 'Tal Hayat', stage: 'trial', next_step: 'Follow up' },
      { id: 'neda', status_contact: 'neda', name: 'Neda', stage: 'paying' },
    ],
  },
  clients: [
    { client: 'tal', name: 'Tal', routes: [{ address: 'g1@g.us' }], owner_send_live: true },
    { client: 'neda-client', contact: 'neda', name: 'Neda', routes: [{ address: 'other' }], owner_send_live: false },
  ],
};

test('maps a session to its client by chat and follows the status contact', () => {
  const r = load()._resolve(data, 's1');
  assert.equal(r.client.client, 'tal');
  assert.equal(r.contact.id, 'tal');
  assert.equal(r.contact.stage, 'trial');
});

test('falls back to the contact link when the chat is not registered', () => {
  const r = load()._resolve(data, 's3');
  assert.equal(r.client.client, 'neda-client');
  assert.equal(r.contact.stage, 'paying');
});

test('unknown chats resolve without a client or contact, and unknown sessions to null', () => {
  const s = load();
  const r = s._resolve(data, 's2');
  assert.equal(r.client, null);
  assert.equal(r.contact, null);
  assert.equal(s._resolve(data, 'missing'), null);
});

test('waiting replies are isolated to the registered client, chat and channel', () => {
  const { _waiting } = load();
  const info = { row: { chat: 'room' }, client: { client: 'demo', routes: [{ address: 'room', channel: 'chat' }] } };
  const pending = { client: 'demo', address: 'room', channel: 'chat', status: 'pending' };
  assert.deepEqual(_waiting(info, [pending, { ...pending, status: 'approved' }, { ...pending, client: 'other' },
    { ...pending, address: 'other' }, { ...pending, channel: 'other' }]), [pending]);
  assert.equal(_waiting({ ...info, row: { chat: 'unregistered' } }, [pending]).length, 0);
});

test('shows every waiting draft, oldest first, each with its own send button', () => {
  const { _draftMarkup } = load();
  const html = _draftMarkup({ client: { client: 'demo' } }, [
    { id: 77, revision: 1, text: 'Third' },
    { id: 73, revision: 2, text: 'First' },
    { id: 74, revision: 1, text: 'Second' },
  ]);
  assert.match(html, /class="ccs-draft" data-id="73" data-rev="2"/);
  assert.match(html, /3 drafts waiting/);
  assert.equal(html.match(/data-act="approve">Send</g).length, 3);
  assert.ok(html.indexOf('First') < html.indexOf('Second') && html.indexOf('Second') < html.indexOf('Third'));
});

test('a message with several images is one draft with one Send and every image', () => {
  const media = ['a', 'b', 'c'].map(c => ({ sha256: c.repeat(64), name: c + '.png', mediaType: 'image/png' }));
  const html = load()._draftMarkup({ client: { client: 'demo' } },
    [{ id: 3, revision: 1, text: 'Hello', has_media: 1, media }]);
  assert.match(html, /1 draft waiting/);
  assert.equal(html.match(/<img /g).length, 3);
  assert.match(html, /<img alt="a\.png"[^>]*api\/draft-media\?sha=a{64}/);
  assert.match(html, new RegExp('data-media="' + media.map(m => m.sha256).join(',') + '"'));
  assert.equal(html.match(/data-act="approve">Send</g).length, 1);
  assert.match(html, /<textarea class="ccs-body"[^>]*>Hello<\/textarea>/);
  assert.match(html, /data-act="edit">Save edit</);
  assert.match(html, /data-act="reject">Reject</);
});

test('an image with no words shows an empty optional caption, never stand-in text', () => {
  const html = load()._draftMarkup({ client: { client: 'demo' } }, [{ id: 4, revision: 1, text: '', has_media: 1,
    media: [{ sha256: 'd'.repeat(64), name: 'slide-2.png', mediaType: 'image/png' }] }]);
  assert.match(html, /placeholder="Caption \(optional\)"><\/textarea>/);
  assert.doesNotMatch(html, /attachment only/);
});

test('drafts render no hints, labels, scores or links out, whatever state the backend reports', () => {
  const html = load()._draftMarkup({ client: { client: 'demo' } }, [
    { id: 1, revision: 1, text: 'One', review: 'failed', note: 'Could not combine drafts. Originals are saved. Review separately.',
      goal: 'Becky started this message', goal_score: null, concern_score: null, merged: 1, merge_target: 9,
      ticket: 'DEMO-1, DEMO-2', auto_send: 1, has_media: 1, channel: 'whatsapp', address: 'room@g.us' },
    { id: 2, revision: 1, text: 'Two', review: 'stale', note: 'The attachment no longer matches.', has_media: 1 },
  ]);
  const shown = html.replace(/<textarea[^>]*>[^<]*<\/textarea>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  assert.equal(shown, '2 drafts waiting Send Save edit Reject Send Save edit Reject');
  assert.doesNotMatch(html, /Could not combine|no longer matches|Becky started|Goal|Concern| of 2|Includes|Combin|Check|Auto-send|DEMO-1|room@g\.us|ccs-open|href=/);
  assert.doesNotMatch(html, /disabled/);
});

test('the strip no longer groups drafts itself or links to a separate inbox', () => {
  assert.doesNotMatch(code, /groupDrafts|ATTACH_ONLY|attachment only|Details|client-inbox\/|view\/client/);
});

test('each draft says who wrote it and when it reached the inbox', () => {
  const html = load()._draftMarkup({ client: { client: 'demo' } }, [
    { id: 5, revision: 1, text: 'Hi', created: 1797696019, drafted_by: 'eve-pilot:deliver', source: 'client-comms-gate' },
    { id: 6, revision: 1, text: 'Yo', created: 1797696019, source: 'client-comms-gate' },
    { id: 7, revision: 1, text: 'Hey', created: 1797696019, drafted_by: 'ops-1798-proof' },
  ]);
  assert.match(html, /class="ccs-meta" title="eve-pilot:deliver">Drafted by Becky · ticket update · <time datetime="2026-12-19T[0-9:.]+Z">/);
  assert.match(html, /<div class="ccs-meta">Drafted · <time/);
  assert.match(html, /Drafted by ops-1798-proof · <time/);
  assert.doesNotMatch(html, /client-comms-gate/);
});

const sessions = n => Array.from({ length: n }, (_, i) => ({ session_id: 'w' + i, title: 'Task ' + i, engine: 'claude', modified: 100 - i }));
const view = { icon: () => '', time: () => '1h', working: sid => sid === 'w1', shown: sid => sid === 'w2', chat: 'a1' };

async function loadWithSessions(answer) {
  const ctx = { document: { hidden: false }, fetch: async () => ({ ok: true, json: async () => answer }) };
  ctx.window = ctx;
  vm.runInNewContext(code.replace(/\}\)\(window\);\s*$/, '})(this);'), ctx);
  await new Promise(done => ctx.CCCClientStrip.loadRelated(done));
  return ctx;
}

test('coding sessions show once per client, under its newest listed chat', async () => {
  const { CCCClientStrip: s } = await loadWithSessions({
    chats: { a1: 'demo', a2: 'demo', a3: 'demo', b1: 'quiet' }, clients: { demo: { total: 1, sessions: sessions(1) } } });
  const leads = s.relatedLeads([{ id: 'a1', modified: 5 }, { session_id: 'a2', modified: 9 },
    { id: 'a3', modified: 20, trashed: true }, { id: 'b1', modified: 7 }, { id: 'other', modified: 50 }]);
  assert.equal(JSON.stringify([...leads]), '[["a2","demo"]]');
  assert.equal(s.relatedHtml('quiet', view), '');
  assert.equal([...load().relatedLeads([{ id: 'a1' }])].length, 0);
});

test('a client shows three sessions until expanded, and titles are escaped', async () => {
  const list = sessions(5);
  list[0].title = '<img src=x>';
  const ctx = await loadWithSessions({ chats: {}, clients: { demo: { total: 40, sessions: list }, few: { total: 3, sessions: sessions(3) } } });
  const s = ctx.CCCClientStrip, count = html => html.match(/data-client-session=/g).length;
  let html = s.relatedHtml('demo', view);
  assert.equal(count(html), 3);
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /is-working" data-client-session="w1"/);
  assert.match(html, /is-selected" data-client-session="w2"/);
  assert.match(html, /aria-expanded="false">Show more</);
  assert.doesNotMatch(s.relatedHtml('few', view), /data-client-more/);

  const click = (key, value, repaint) => s.relatedClick({ stopPropagation() {}, target: {
    closest: sel => sel === '[data-' + key + ']' ? { dataset: value, closest: () => ({ dataset: { clientChat: 'a1' } }) } : null } }, repaint);
  let painted = 0, opened = '';
  ctx.cccOpenSession = sid => { opened = sid; };
  click('client-more', { clientMore: 'demo' }, () => painted++);
  html = s.relatedHtml('demo', view);
  assert.equal(count(html), 5);
  assert.match(html, /View all 40 sessions/);
  assert.match(html, /aria-expanded="true">Show fewer · latest 5 of 40</);
  click('client-session', { clientSession: 'w3' }, () => painted++);
  assert.deepEqual([opened, painted], ['w3', 1]);
  ctx.cccOpenClientSession = (chat, sid) => { opened = chat + '+' + sid; return true; };
  click('client-session', { clientSession: 'w1' });
  assert.equal(opened, 'a1+w1');
});

test('a failed coding-sessions request retries without waiting for a repaint', async () => {
  let repaints = 0;
  const waits = [], answers = [{ ok: false }, { ok: true, json: async () => ({ chats: {}, clients: {} }) }];
  const ctx = { document: { hidden: false }, setTimeout: (fn, ms) => { waits.push(ms);
      ctx.CCCClientStrip.loadRelated(() => repaints++); // a repaint meanwhile starts no second chain
      setImmediate(fn); },
    fetch: async () => answers.shift() };
  ctx.window = ctx;
  vm.runInNewContext(code.replace(/\}\)\(window\);\s*$/, '})(this);'), ctx);
  await new Promise(done => ctx.CCCClientStrip.loadRelated(done));
  assert.deepEqual([waits, repaints], [[5000], 0]);
  assert.equal(answers.length, 0);
});

// Two clients; the fake dashboard has one pane showing an unrelated session.
async function pairSetup({ fits = true, railOpen = false, review = null } = {}) {
  const heard = {}, store = {};
  const related = { chats: { a1: 'demo', a2: 'demo', b1: 'other', c1: 'none' }, clients: {
    demo: { total: 2, sessions: sessions(2) }, other: { total: 1, sessions: [{ session_id: 'x0' }] } } };
  const ctx = { document: { hidden: false }, localStorage: { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
    addEventListener: (name, fn) => { heard[name] = fn; },
    fetch: async url => ({ ok: true, json: async () => url.includes('client-review?') ? (typeof review === 'function' ? review() : review) : related }) };
  ctx.window = ctx;
  vm.runInNewContext(code.replace(/\}\)\(window\);\s*$/, '})(this);'), ctx);
  const ui = { panes: [{ id: 'p1', conversationId: 'plain' }], active: 'p1', trashed: [], rail: railOpen, selects: [] };
  const select = async (id, pane) => {
    ui.selects.push(id);
    ui.panes.find(p => p.id === pane).conversationId = id;
    ui.active = pane;
    heard['ccc:conversation-selected']({ detail: { threadId: id } });
    await null;
  };
  const pair = ctx.CCCClientStrip.pairing({
    panes: () => ui.panes, active: () => ui.panes.find(p => p.id === ui.active).conversationId,
    fits: () => fits, isClient: id => /^[abc]\d$/.test(id), trashed: id => ui.trashed.includes(id),
    select, focus: id => { ui.active = id; }, sideBySide() {}, repaint() {},
    openBeside: sid => { ui.rail = false; ui.panes.push({ id: 'p2', conversationId: '' }); return select(sid, 'p2'); },
    close: id => { ui.panes = ui.panes.filter(p => p.id !== id); ui.active = 'p1'; },
    railOpen: () => ui.rail, openRail: () => { ui.rail = true; },
  });
  const settle = () => new Promise(done => setTimeout(done, 5));
  const shown = () => ui.panes.map(p => p.conversationId).join('|') + ' @' + ui.active;
  return { ui, pair, related, settle, shown, select, open: async id => { const taken = pair.open(id); await settle(); return taken; } };
}

test('a client row opens its chat beside the coding session shown last', async () => {
  const t = await pairSetup();
  assert.equal(await t.open('a1'), true);
  assert.equal(t.shown(), 'a1|w0 @p1', 'the newest session until one was shown');
  assert.equal(t.pair.openSession('a1', 'w1'), true);
  await t.settle();
  assert.equal(t.shown(), 'a1|w1 @p2', 'a picked session opens on the right');
  await t.open('b1');
  assert.equal(t.shown(), 'b1|x0 @p1');
  await t.open('a2');
  assert.equal(t.shown(), 'a2|w1 @p1', 'every chat of the client brings back the last one');
  t.pair.openSession('a1', 'w0');
  await t.settle();
  assert.equal(t.shown(), 'a2|w0 @p2', 'the open chat of the same client stays');
  t.ui.selects.length = 0;
  await t.open('a2');
  assert.deepEqual([t.shown(), t.ui.selects], ['a2|w0 @p1', []], 'a complete pair reloads nothing');
  t.ui.trashed.push('w0');
  await t.open('b1');
  await t.open('a1');
  assert.equal(t.shown(), 'a1|w0 @p1', 'the listed newest is used when the last one is trashed');
});

test('a session opened before the client list loaded counts as shown', async () => {
  const t = await pairSetup();
  await t.select('w1', 'p1');
  await t.open('a1');
  assert.equal(t.shown(), 'a1|w1 @p1');
});

test('a session two clients share does not replace the other client\'s last one', async () => {
  const t = await pairSetup();
  t.related.clients.other.sessions.unshift({ session_id: 'w0' });
  await t.open('a1');
  t.pair.openSession('a1', 'w1');
  await t.settle();
  await t.open('b1');
  assert.equal(t.shown(), 'b1|w0 @p1');
  await t.open('a1');
  assert.equal(t.shown(), 'a1|w1 @p1');
});

test('leaving the client goes back to one pane and restores the side rail', async () => {
  const t = await pairSetup({ railOpen: true });
  await t.open('a1');
  assert.equal(t.ui.rail, false);
  assert.equal(t.pair.incomplete('a1'), false);
  assert.equal(await t.open('plain'), false, 'an ordinary row opens the usual way');
  assert.deepEqual([t.ui.panes.length, t.ui.rail], [1, true]);
  await t.select('a1', 'p1');
  assert.equal(t.pair.incomplete('a1'), true);
  await t.open('a1');
  await t.open('c1');
  assert.equal(t.shown(), 'c1 @p1', 'a client without sessions keeps no stale neighbour');
  assert.equal(t.pair.incomplete('c1'), false);
});

test('a split the user arranged is left alone, and narrow screens stay single', async () => {
  const t = await pairSetup();
  t.ui.panes.push({ id: 'p2', conversationId: 'mine' });
  await t.open('plain');
  assert.equal(t.ui.panes.length, 2);
  const phone = await pairSetup({ fits: false });
  assert.equal(await phone.open('a1'), false);
  assert.equal(phone.pair.openSession('a1', 'w0'), false);
  assert.equal(phone.ui.panes.length, 1);
});

test('the later of two quick client clicks wins', async () => {
  const t = await pairSetup();
  t.pair.open('a1');
  await t.open('b1');
  assert.equal(t.shown(), 'b1|x0 @p1');
});

test('only a matching chat and client prefer the registered account manager', async () => {
  const review = { chat:'a1', client:'demo', manager:'w1', reviews:[] };
  const t = await pairSetup({ review });
  await t.open('a1');
  assert.equal(t.shown(), 'a1|w1 @p1');
  t.pair.openSession('a1','w0');
  await t.settle();
  assert.equal(t.shown(), 'a1|w0 @p2');
  await t.open('a1');
  assert.equal(t.shown(), 'a1|w1 @p1');
  await t.open('b1');
  assert.equal(t.shown(), 'b1|x0 @p1');
  const mismatch = await pairSetup({ review: {...review, client:'other'} });
  await mismatch.open('a1');
  assert.equal(mismatch.shown(), 'a1|w0 @p1');
});

test('review text and excerpts are inert', () => {
  const html = load()._reviewMarkup({status:'Current',reviews:[{rating:'Mixed',reason:'<script>',lesson:'<img>',excerpt:'<input>'}]});
  assert.doesNotMatch(html, /<(script|img|input)>/);
  assert.match(html, /&lt;input&gt;/);
});

test('a transient review failure retries before selecting a task and reuses only that chat', async () => {
  let calls = 0;
  const t = await pairSetup({ review: () => {
    if (++calls === 1) throw new Error('timeout');
    return {chat:'a1',client:'demo',manager:'w1',reviews:[]};
  } });
  await t.open('a1');
  assert.equal(t.shown(), 'a1|w1 @p1');
  await t.open('a1');
  assert.equal(calls, 2);
  await t.open('b1');
  assert.equal(calls, 3);
});

test('session search includes older work and pins only the exact chat manager once', () => {
  const rows = load()._sessionRows;
  const data = { chat: 'a', client: 'demo', sessions: sessions(40) };
  data.sessions[39].ref = 'WORK-42';
  const review = { chat: 'a', client: 'demo', manager: 'w39' };
  assert.equal(rows(data, review, '').length, 40);
  assert.equal(rows(data, review, '')[0].session_id, 'w39');
  assert.equal(rows(data, review, 'work-42')[0].manager, true);
  assert.equal(rows(data, {...review, manager:'extra'}, '').length, 41);
  assert.equal(rows(data, {...review, chat:'b'}, 'Account manager').length, 0);
  assert.equal(rows(data, {...review, client:'other'}, 'Account manager').length, 0);
  assert.equal(rows(data, null, 'w39').length, 1);
});

test('discussion retains the original rating, trace and inert private replies', () => {
  const strip = load();
  const data = {turns:[{at:'a',body:'<script>',steps:['Lookup','Ticket']}],
    reviews:[{at:'a',rating:'Strong',reason:'OK'}],threads:{a:[{question:'Why?',answer:'<img>'}]}};
  const html = strip._reviewMarkup(data,'a');
  assert.match(html,/Lookup → Ticket/);
  assert.match(html,/Strong/);
  assert.match(html,/Why\?/);
  assert.doesNotMatch(html,/<script>|<img>/);
  assert.match(strip._reviewMarkup(data),/Discuss rating/);
  assert.equal(strip.managerFor('other'),null);
});
