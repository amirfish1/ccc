const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
require('../static/conversation-text.js');
const audit = require('../static/row-audit.js');
const render = text => globalThis.CCCConversationText.createRenderer({
  sessionCompletionDetails: () => ({ reasons: [], axes: [] }), sessionQuickActions: () => [],
}).renderMarkdown(text);

test('an unchanged footer draws no second card', () => {
  for (const text of ['Nothing new.\n\n<session-state>UNCHANGED</session-state>',
    'Nothing new.\n\n<session-state>\nUNCHANGED\n</session-state>',
    'Nothing new.\n\n<session-state>\nUNCHANGED\nDID: Read a log\n</session-state>']) {
    const html = render(text);
    assert.match(html, /Nothing new/);
    assert.doesNotMatch(html, /session-state|UNCHANGED/);
  }
});

test('a changed ask draws only that ask', () => {
  const html = render('<session-state>\nUNCHANGED\nNEXT_STEP_USER: Approve the new price\n</session-state>');
  assert.match(html, /ssb-partial/);
  assert.match(html, /Approve the new price/);
  assert.doesNotMatch(html, /UNCHANGED/);
});

test('a footer that shares a line with its tags still draws a card', () => {
  const assessment = 'COMPLETION: {"version":1,"scope":{"goal":"Ship the example"}}';
  for (const text of [`Done.\n\n<session-state>UNCHANGED\n${assessment}\n</session-state>`,
    `Done.\n\n<session-state>\nUNCHANGED\n${assessment}</session-state>`,
    `Done.\n\n<session-state>DID: Shipped it\n${assessment}\n</session-state>`]) {
    const html = render(text + '\n\nAfter.');
    assert.match(html, /session-state-block/);
    assert.doesNotMatch(html, /&lt;\/?session-state|UNCHANGED|"version"/);
    assert.match(html, /After\./, 'text after the footer still shows');
  }
  assert.match(render('<session-state> is the tag agents end with.'), /is the tag agents end with/);
});

test('the live row keeps its last state', () => {
  const src = fs.readFileSync(require.resolve('../static/conversation-core.js'), 'utf8');
  const start = src.indexOf('  function _ultraFreshCarryState');
  const carry = vm.runInNewContext(src.slice(start, src.indexOf('\n  }\n', start) + 5) + '\n_ultraFreshCarryState;');
  const prev = { did: 'a', next_step_user: 'Choose', next_actions: [1, 2] };
  const same = carry('<session-state>UNCHANGED</session-state>', null, prev);
  assert.equal(same.next_step_user, 'Choose');
  assert.equal(same.next_actions.length, 2);
  const next = carry('<session-state>\nUNCHANGED\nNEXT_STEP_USER: None.\n</session-state>',
    { did: null, next_step_user: 'None.' }, prev);
  assert.deepEqual([next.did, next.next_step_user, next.next_actions], ['a', 'None.', undefined]);
  assert.equal(carry('plain', null, prev), null);
});

test('row audit reads through unchanged footers', () => {
  const ev = text => ({ type: 'assistant', blocks: [{ kind: 'text', text }] });
  const got = audit.latest([ev('<session-state>\nDID: x\nNEXT_STEP_USER: Choose\n</session-state>'),
    ev('Same.\n<session-state>UNCHANGED</session-state>')]);
  assert.equal(got.fields.NEXT_STEP_USER, 'Choose');
  assert.equal(got.prose, 'Same.');
});
