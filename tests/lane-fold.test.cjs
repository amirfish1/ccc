// CCC-1055: a large family shows the lanes that matter and folds the rest.
const assert = require('node:assert/strict');
const { test } = require('node:test');
const vm = require('node:vm');
const app = require('./legacy-dashboard-source.cjs');

const start = app.indexOf('  function _finishedLaneFold(');
const fold = vm.runInNewContext(app.slice(start, app.indexOf('\n  }', start) + 4) + '\n_finishedLaneFold;');
const lane = (id, modified, depth = 1) => ({ card: { id, modified }, depth });
const ids = items => Array.from(items, it => it.card.id);

test('keeps running lanes and the newest few in order, folds the rest', () => {
  const items = Array.from({ length: 12 }, (_, i) => lane('c' + i, 100 - i));
  const out = fold(items, card => card.id === 'c10');
  assert.deepEqual(ids(out.shown), ['c0', 'c1', 'c2', 'c3', 'c4', 'c10']);
  assert.equal(out.hidden.length, 6);
});

test('a kept grandchild keeps its ancestors and not its cousins', () => {
  const items = [lane('a', 1), lane('a1', 1, 2), lane('a11', 1, 3), lane('a2', 1, 2),
    lane('b', 1), lane('b1', 1, 2)];
  const out = fold(items, card => card.id === 'a11', 0);
  assert.deepEqual(ids(out.shown), ['a', 'a1', 'a11']);
});

test('folding fewer than three rows is not worth a line', () => {
  const items = Array.from({ length: 7 }, (_, i) => lane('c' + i, i));
  assert.equal(fold(items, () => false).hidden.length, 0);
  assert.equal(fold(items, () => false).shown.length, 7);
});
