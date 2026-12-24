const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { functions } = require('./conversation-source.cjs');

const context = {};
vm.runInNewContext(functions(['_conversationNameMatchesQuery', '_searchWordRank',
  '_conversationNameMatchRank', '_isRecallHistoryMatch', '_prioritizeNameMatches',
  '_prioritizeSearchResultBands']), context);
const title = (id, display_name, extra) => ({ id, display_name, ...extra });
const recall = { _historyMatch: true, _historySource: 'recall' };
const order = (rows, q) => Array.from(
  context._prioritizeNameMatches(context._prioritizeSearchResultBands(rows, q), q), r => r.id);

test('a short name inside other words does not bury recent matches', () => {
  const rows = [
    title('inside', 'Restart the pipeline'),
    title('body', 'Unrelated'),
    title('recent', 'Read a transcript', recall),
    title('prefix', 'Article check'),
    title('word', 'SITE-ART-1: demo'),
  ];
  assert.deepEqual(order(rows, 'art'), ['word', 'prefix', 'recent', 'inside', 'body']);
});

test('partly typed words and multi-word queries still put titles first', () => {
  const rows = [title('recent', 'Other', recall), title('app', 'Fix WhatsApp search')];
  for (const q of ['whats', 'whatsapp', 'search fix']) assert.deepEqual(order(rows, q), ['app', 'recent']);
});

test('punctuated and non-Latin queries keep substring title matches', () => {
  const rows = [title('recent', 'Other', recall), title('ref', 'OPS#148: done'), title('he', 'שיחה בוואטסאפ')];
  assert.equal(order(rows, '#148')[0], 'ref');
  assert.equal(order(rows, 'וואטסאפ')[0], 'he');
});
