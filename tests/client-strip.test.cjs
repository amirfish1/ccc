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
const view = { icon: () => '', time: () => '1h', working: sid => sid === 'w1', selected: 'w2' };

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
    closest: sel => sel === '[data-' + key + ']' ? { dataset: value } : null } }, repaint);
  let painted = 0, opened = '';
  ctx.cccOpenSession = sid => { opened = sid; };
  click('client-more', { clientMore: 'demo' }, () => painted++);
  html = s.relatedHtml('demo', view);
  assert.equal(count(html), 5);
  assert.match(html, /aria-expanded="true">Show fewer · latest 5 of 40</);
  click('client-session', { clientSession: 'w3' }, () => painted++);
  assert.deepEqual([opened, painted], ['w3', 1]);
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
