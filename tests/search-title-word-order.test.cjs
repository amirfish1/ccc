const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { functions } = require('./conversation-source.cjs');

const context = { sharedState: { convAlphaSort: false } };
vm.runInNewContext(functions(['_conversationNameMatchesQuery', '_searchWordRank',
  '_conversationNameMatchRank', '_isRecallHistoryMatch', '_historyTsSeconds',
  '_prioritizeNameMatches', '_prioritizeSearchResultBands']), context);
const now = Date.now() / 1000;
const title = (id, display_name, daysOld = 0, extra) =>
  ({ id, display_name, modified: now - daysOld * 86400, ...extra });
const recall = { _historyMatch: true, _historySource: 'recall' };
// Same double pass as the sidebar renderers.
const order = (rows, q) => Array.from(
  context._prioritizeNameMatches(context._prioritizeSearchResultBands(rows, q), q), r => r.id);

test('a short name inside other words does not bury recent matches', () => {
  const rows = [
    title('inside', 'Restart the pipeline'),
    title('body', 'Unrelated'),
    title('recent', 'Read a transcript', 0, recall),
    title('prefix', 'Article check'),
    title('word', 'SITE-ART-1: demo'),
  ];
  assert.deepEqual(order(rows, 'art'), ['word', 'prefix', 'recent', 'inside', 'body']);
});

test('older titles come after recent matches, newest day first', () => {
  const rows = [
    title('quarter', 'WhatsApp setup', 90),
    title('week', 'WhatsApp bridge', 7),
    title('recent-text', 'Unrelated title', 1, recall),
    title('recent-title', 'WhatsApp groups', 0),
  ];
  for (const q of ['whats', 'whatsapp']) {
    assert.deepEqual(order(rows, q), ['recent-title', 'recent-text', 'week', 'quarter']);
  }
});

test('an exact old title still comes first', () => {
  const rows = [title('recent', 'Other', 0, recall), title('old', 'Fix search box', 60)];
  assert.deepEqual(order(rows, 'fix search box'), ['old', 'recent']);
});

test('rows from one day keep the incoming order', () => {
  const rows = [title('a', 'Search one', 10), title('b', 'Search two', 10), title('c', 'Search three', 10)];
  assert.deepEqual(order(rows, 'search'), ['a', 'b', 'c']);
});

test('punctuated and non-Latin queries keep substring title matches', () => {
  const rows = [title('recent', 'Other', 0, recall), title('ref', 'OPS#148: done'), title('he', 'שיחה בוואטסאפ')];
  assert.equal(order(rows, '#148')[0], 'ref');
  assert.equal(order(rows, 'וואטסאפ')[0], 'he');
});
