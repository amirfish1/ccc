const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { loadRowOutcomeView } = require('./row_outcome_view_harness.cjs');
const source = require('./legacy-dashboard-source.cjs');
function load(stubs = {}) {
  const start = source.indexOf('  function sessionOnAutopilot(');
  const end = source.indexOf('  // Completion and explicit archiving', start);
  const helpers = ['_archiveWindowTsSec', '_archiveWindowRowTs', '_ultraFreshTime', 'sidebarSessionWorking'].map(name => {
    const begin = source.indexOf('  function ' + name + '(');
    return source.slice(begin, source.indexOf('\n  }\n', begin) + 4);
  }).join('\n');
  return vm.runInNewContext(helpers + '\n' + source.slice(start, end) + '\n({ ticketSessionSection, stableTicketSessionGroups });', {
    _applyLiveOverlayToRow: c => c,
    _sessionSections: new Map(),
    _ultraFreshCurrent: c => c,
    sessionIsOptimisticallySending: () => false,
    rowOutcomeView: loadRowOutcomeView({ _applyLiveOverlayToRow: stubs._applyLiveOverlayToRow || (c => c) }),
    ...stubs,
  });
}
const row = (id, extra = {}) => ({ session_id: id, idea_ticket: { ref: 'TASK-' + id }, ...extra });
test('turn end, idle, offline and close recommendation remain Active', () => {
  const { ticketSessionSection: section } = load();
  for (const extra of [{ state: 'working' }, { state: 'idle' }, { is_live: false },
    { session_state: { completion: { version: 1, valid: true, ready_to_close: true } } }]) {
    assert.equal(section(row('a', extra)), 'active');
  }
  assert.equal(section(row('a', { archived: true })), 'finished');
  assert.equal(section(row('a', { idea_ticket: { closed: true } })), 'finished');
  assert.equal(section(row('a', { trashed: true, archived: true })), 'archived');
});
test('real questions need attention; stale previous-turn next steps do not', () => {
  const { ticketSessionSection: section } = load();
  assert.equal(section(row('a', { question_waiting: true })), 'needs-you');
  assert.equal(section(row('a', { needs_approval: true })), 'needs-you');
  const ask = { session_state: { next_step_user: 'Choose a region.' } };
  assert.equal(section(row('a', ask)), 'needs-you');
  assert.equal(section(row('a', { ...ask, last_event_type: 'user' })), 'active');
  assert.equal(section(row('a', { ...ask, state: 'working' })), 'active');
});
test('an older user overlay cannot keep a newer displayed decision in Active', () => {
  const { ticketSessionSection: section } = load({
    _applyLiveOverlayToRow: c => ({ ...c, last_event_type: 'user', last_event_ts: 10 }),
  });
  const decision = row('a', { modified: 20, last_event_type: 'assistant',
    session_state: { next_step_user: 'Choose a region.' } });
  assert.equal(section(decision), 'needs-you');
  const { ticketSessionSection: newerUser } = load({
    _applyLiveOverlayToRow: c => ({ ...c, last_event_type: 'user', last_event_ts: 30 }),
  });
  assert.equal(newerUser(decision), 'active');
});
test('new activity moves an existing row ahead of older sessions, even when selected', () => {
  const { stableTicketSessionGroups: groups } = load();
  const ids = g => Array.from(g.active, r => r.session_id);
  assert.deepEqual(ids(groups([row('a', { modified: 20 }), row('b', { modified: 10 })], 'features')), ['a', 'b']);
  assert.deepEqual(ids(groups([row('a', { modified: 20 }), row('b', { modified: 30 })], 'features', 'b')), ['b', 'a']);
  assert.deepEqual(ids(groups([row('c', { modified: 5 }), row('a', { modified: 20 }), row('b', { modified: 30 })], 'features')), ['b', 'a', 'c']);
});
test('equal timestamps have deterministic order across shuffled polls', () => {
  const { stableTicketSessionGroups: groups } = load();
  const ids = g => Array.from(g.active, r => r.session_id);
  const a = row('a', { modified: 20 }), b = row('b', { modified: 20 });
  assert.deepEqual(ids(groups([b, a], 'features')), ['a', 'b']);
  assert.deepEqual(ids(groups([a, b], 'features')), ['a', 'b']);
});
test('Finished also sorts newest first and honors timestamp units and interaction recency', () => {
  const { stableTicketSessionGroups: groups } = load();
  const items = [row('old', { archived: true, modified: 1700000000000 }),
    row('recent', { archived: true, modified: 1700000020 }),
    row('touched', { archived: true, modified: 1700000000, last_interacted: 1700000030 })];
  assert.deepEqual(Array.from(groups(items, 'bugs').finished, r => r.session_id), ['touched', 'recent', 'old']);
});
test('selected row follows current attention state; explicit close moves immediately', () => {
  const { stableTicketSessionGroups: groups } = load();
  groups([row('a')], 'features');
  const question = row('a', { question_waiting: true });
  assert.equal(groups([question], 'features', 'a')['needs-you'].length, 1);
  assert.equal(groups([question], 'features', 'b')['needs-you'].length, 1);
  assert.equal(groups([row('a', { archived: true })], 'features', 'a').finished.length, 1);
});
test('ticket identity survives a new representative session and categories stay independent', () => {
  const { stableTicketSessionGroups: groups } = load();
  groups([row('a'), row('b')], 'features');
  const continuation = row('new', { idea_ticket: { ref: 'TASK-a' } });
  assert.equal(groups([row('b'), continuation], 'features').active[0].session_id, 'new');
  const question = row('b', { question_waiting: true });
  groups([row('b')], 'features');
  assert.equal(groups([question], 'features', 'b')['needs-you'].length, 1);
  assert.equal(groups([question], 'bugs', 'b')['needs-you'].length, 1);
});
test('a closed ticket does not hide a current continuation decision or work', () => {
  const { ticketSessionSection: section } = load();
  const closed = { idea_ticket: { ref: 'TASK-a', closed: true } };
  assert.equal(section(row('a', { ...closed, session_state: { next_step_user: 'Choose a region.' } })), 'needs-you');
  assert.equal(section(row('a', { ...closed, state: 'working' })), 'active');
  assert.equal(section(row('a', { ...closed, needs_approval: true })), 'needs-you');
  assert.equal(section(row('a', { ...closed, archived: true })), 'finished');
});
test('selected session leaves Needs you as soon as work resumes', () => {
  const { stableTicketSessionGroups: groups } = load();
  const ask = { session_state: { next_step_user: 'Choose a region.' } };
  assert.equal(groups([row('a', ask)], 'features', 'a')['needs-you'].length, 1);
  assert.equal(groups([row('a', { ...ask, state: 'working' })], 'features', 'a').active.length, 1);
});
test('section membership uses the same fresh state as the rendered status', () => {
  const { ticketSessionSection: section } = load({
    _ultraFreshCurrent: c => ({ ...c, state: 'working', last_event_type: 'user', session_state: null }),
  });
  assert.equal(section(row('a', { session_state: { next_step_user: 'Choose a region.' } })), 'active');
});
test('new owner input reopens a finished session, including archived completion rows', () => {
  const { ticketSessionSection: section } = load();
  for (const extra of [{ last_event_type: 'user' }, { state: 'working' }, { codex_state: 'working' }]) {
    assert.equal(section(row('a', { archived: true, ...extra })), 'active');
  }
});
test('explicit Archive has its own category and a deliberate send resumes it', () => {
  const item = row('a', { archived: true, idea_ticket: { ref: 'TASK-a', closed: true, explicitly_archived: true } });
  assert.equal(load().ticketSessionSection(item), 'archived');
  assert.equal(load({ sessionIsOptimisticallySending: () => true }).ticketSessionSection(item), 'active');
});

function loadShape() {
  const start = source.indexOf('    const shaped = rows.map(c => {');
  const end = source.indexOf('}).map(_applyLiveOverlayToRow);', start);
  assert.ok(start >= 0 && end > start);
  return vm.runInNewContext('(rows) => {\n' + source.slice(start, end)
    + '}); return shaped; }', { _hashHue: () => 0 });
}
test('fresh list rows keep unticketed archives separate from finished tickets', () => {
  const shape = loadShape();
  const { ticketSessionSection: section } = load();
  const rows = shape([
    { session_id: 'standalone', archived: true },
    row('complete', { archived: true, idea_ticket: { closed: true, explicitly_archived: false } }),
    row('put-away', { archived: true, idea_ticket: { closed: true, explicitly_archived: true } }),
    { session_id: 'restored', archived: false },
  ]);
  assert.deepEqual(Array.from(rows, section), ['archived', 'finished', 'archived', 'active']);
});


test('an agent-owned pending step stays active without becoming a user decision', () => {
  const { ticketSessionSection: section } = load();
  const pending = { session_state: {
    did: 'Reviewed the prior milestone.', next_step_user: 'None.',
    completion: { valid: true, ready_to_close: false,
      remaining_actions: [{ owner: 'agent', text: 'Review the pending screenshots.' }] },
  } };
  for (const retained of [{}, { idea_ticket: { closed: true } },
    { archived: true, idea_ticket: { closed: true } }]) {
    assert.equal(section(row('pending', { ...pending, ...retained })), 'active');
  }
  assert.equal(section(row('pending', { ...pending, archived: true, explicitly_archived: true })), 'archived');
  assert.equal(section(row('pending', { ...pending, archived: true, trashed: true })), 'archived');
});

const MIN = 60;
const ago = minutes => Date.now() / 1000 - minutes * MIN;
test('a turn joins On autopilot only after it outlasts the owner exchange', () => {
  const { ticketSessionSection: section } = load();
  const working = (extra) => row('w', { state: 'working', last_event_type: 'assistant', ...extra });
  const typed = minutes => ({ last_owner_input_at: ago(minutes), turn_driver: { kind: 'human', at: ago(minutes) } });
  assert.equal(section(working(typed(3))), 'active');
  assert.equal(section(working(typed(11))), 'autopilot');
  assert.equal(section(working()), 'active', 'an unknown owner time is not evidence');
  assert.equal(section(working({ ...typed(11), needs_approval: true })), 'needs-you');
  assert.equal(section(working({ ...typed(90), _ownerInputAt: Date.now() - 1000 })), 'active');
});
test('a turn started by a ticket or another session is On autopilot unless the owner owes an answer', () => {
  const { ticketSessionSection: section } = load();
  const woken = { state: 'working', last_event_type: 'user', modified: ago(1),
    last_owner_input_at: ago(5), turn_driver: { kind: 'service', at: ago(1) } };
  assert.equal(section(row('a', woken)), 'autopilot');
  assert.equal(section(row('a', { ...woken, last_event_type: 'assistant',
    session_state: { next_step_user: 'Choose a region.' } })), 'active');
  assert.equal(section(row('a', { ...woken, last_owner_input_at: ago(0.2) })), 'active');
});
test('server list rows keep the turn facts On autopilot sorts by', () => {
  const { ticketSessionSection: section } = load();
  const server = (minutes, driver) => row('s', { state: 'working', is_live: true, last_event_type: 'assistant',
    last_owner_input_at: ago(minutes), turn_driver: driver });
  const rows = loadShape()([
    server(3, { kind: 'human', at: ago(3) }), server(11, { kind: 'human', at: ago(11) }),
    server(3, { kind: 'service', at: ago(1) }), server(3, null)]);
  assert.deepEqual(Array.from(rows, section), ['active', 'autopilot', 'autopilot', 'active']);
});
test('a new live prompt counts as the owner until the row attributes it', () => {
  const at = ago(0.1);
  const { ticketSessionSection: section } = load({
    _applyLiveOverlayToRow: c => ({ ...c, state: 'working', last_event_type: 'user', last_event_ts: at }),
  });
  const base = { modified: ago(30), last_owner_input_at: ago(60) };
  assert.equal(section(row('a', { ...base, turn_driver: { kind: 'service', at: ago(30) } })), 'active');
  assert.equal(section(row('a', { ...base, turn_driver: { kind: 'service', at } })), 'autopilot');
});
test('a session that stopped working is back in Active, whatever it waits for', () => {
  const { ticketSessionSection: section, stableTicketSessionGroups: groups } = load();
  const plan = (text, next = 'None.') => row('p', { state: 'idle', last_event_type: 'assistant', session_state: {
    next_step_user: next, completion: { valid: true, ready_to_close: false, remaining_actions: [{ text }] } } });
  const waiting = plan('Agent: when TASK-7 closes, check the result');
  assert.equal(section(waiting), 'active');
  assert.equal(section(plan('External: vendor sends the file')), 'active');
  assert.equal(section(plan('Agent: build the importer')), 'active');
  assert.equal(section(plan('Agent: when TASK-7 closes, check', 'Choose a region.')), 'needs-you');
  assert.equal(section({ ...waiting, last_event_type: 'user' }), 'active');
  assert.equal(section({ ...waiting, explicitly_archived: true }), 'archived');
  assert.deepEqual(Array.from(groups([waiting]).active, r => r.session_id), ['p']);
  const { ticketSessionSection: handed } = load({ rowOutcomeView: () => ({ kind: 'handoff' }) });
  assert.equal(handed(row('h', { state: 'idle' })), 'active');
});

test('a section picked by hand holds until the owner writes or the work stops', () => {
  const pick = (id, section, minutes) => ({ _sessionSections: new Map([[id, { section, at: ago(minutes) }]]) });
  const { ticketSessionSection: moved } = load(pick('m', 'autopilot', 5));
  const idle = extra => row('m', { state: 'idle', last_event_type: 'assistant', last_event_ts: ago(8), ...extra });
  const busy = extra => idle({ state: 'working', ...extra });
  assert.equal(load().ticketSessionSection(busy()), 'active');
  assert.equal(moved(busy()), 'autopilot');
  assert.equal(moved(busy({ last_owner_input_at: ago(6) })), 'autopilot');
  assert.equal(moved(busy({ last_owner_input_at: ago(1) })), 'active');
  assert.equal(moved(busy({ _ownerInputAt: Date.now() })), 'active');
  assert.equal(moved(busy({ explicitly_archived: true })), 'archived');
  assert.equal(moved({ ...busy(), session_id: 'other' }), 'active');
  assert.equal(moved(idle()), 'active', 'stopped work leaves On autopilot, hand pick or not');
  assert.equal(moved(idle({ idea_ticket: { closed: true } })), 'finished');
  const running = row('m', { state: 'working', last_event_type: 'assistant', last_owner_input_at: ago(30) });
  assert.equal(load().ticketSessionSection(running), 'autopilot');
  assert.equal(load(pick('m', 'active', 5)).ticketSessionSection(running), 'active');
});

test('Active renders Needs You and working rows as one time-ordered list in every ticket tab', () => {
  const start = source.indexOf('const sectionHtml = (key, label, hint) => {');
  const body = source.slice(start, source.indexOf('if (!_sessionsByState)', start));
  assert.ok(start > 0 && body.includes('renderSectionRows(rows, {'));
  assert.ok(!body.includes("renderSectionRows(groups['needs-you'])"), 'Needs You must not be lifted above newer rows');
});

test('today stars count only when set after local midnight', () => {
  const start = source.indexOf('  function _localMidnightSec(');
  const end = source.indexOf('  function _applyTodayStars(', start);
  const ctx = { _todayStars: {} };
  const api = vm.runInNewContext('var _todayStars = {};' + source.slice(start, end)
    + '\n({ todayStarActive, set: s => { _todayStars = s; }, midnight: _localMidnightSec });', ctx);
  const midnight = api.midnight();
  api.set({ fresh: midnight + 60, stale: midnight - 60 });
  assert.equal(api.todayStarActive({ session_id: 'fresh' }), true);
  assert.equal(api.todayStarActive({ session_id: 'stale' }), false);
  assert.equal(api.todayStarActive({ session_id: 'none' }), false);
  assert.equal(api.todayStarActive(null), false);
});

test('Active puts today-starred clusters in a Today group', () => {
  const start = source.indexOf('const renderSectionRows = (rows, opts = {}) => {');
  const body = source.slice(start, source.indexOf('const renderClusterList', start));
  assert.ok(body.includes('todayStarActive(cl.rows[0] && cl.rows[0].card)'));
  assert.ok(source.includes("renderSectionRows(rows, { todayFirst: key === 'active' || key === 'autopilot' })"));
});

test('new turns surface in Active even with stale completion metadata', () => {
  const { ticketSessionSection: section } = load();
  const c = row('wake', { recently_unarchived: true, idea_ticket: { closed: true } });
  assert.equal(section(c), 'active');
  assert.equal(section({ ...c, explicitly_archived: true }), 'archived');
  assert.equal(section({ ...c, trashed: true }), 'archived');
  assert.equal(section({ ...c, needs_approval: true }), 'needs-you');
  assert.equal(section({ ...c, recently_unarchived: false }), 'finished');
});
