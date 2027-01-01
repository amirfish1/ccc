// Run with: node tests/engine-usage-stale.test.cjs
// Settings > Engines follows the `ccc quota` rule for old readings.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const app = fs.readFileSync(require.resolve('../static/app.js'), 'utf8');
const start = app.indexOf('function _engHubUsage(');
const mid = app.indexOf('function _engHubRows(', start);
const pill = app.indexOf('function _engHubPill(', mid);
const end = app.indexOf('function _engHubCmd(', pill);
assert.ok(start > 0 && mid > start && pill > mid && end > pill);
const ctx = { escapeHtml: String };
vm.runInNewContext(app.slice(start, mid) + app.slice(pill, end), ctx);
const at = days => new Date(Date.now() + days * 86400000).toISOString();
const show = (engine, block) => {
  const usage = ctx._engHubUsage(engine, { ok: true, [engine]: block });
  return { usage, html: ctx._engHubUsageHtml({ installed: true, usage }) };
};

let r = show('kimi', { stale: true, session: { pct: 100, resets_at: at(-90) }, weekly: { pct: 80, resets_at: at(-90) } });
assert.equal(r.usage.weekly, null);
assert.equal(r.usage.worst, 0, 'an ended window cannot read as Limit reached');
assert.match(r.html, /Usage unknown/);
assert.match(r.html, /window that ended/);
assert.doesNotMatch(r.html, /\d%/);

r = show('kimi', { stale: true, session: { pct: 100, resets_at: at(-1) }, weekly: { pct: 80, resets_at: at(2) } });
assert.equal(r.usage.session, null);
assert.match(r.html, /20% left \(stale\)/);
assert.match(r.html, /resets in 2d/);

r = show('claude', { stale: false, five_hour: { pct: 10, resets_at: at(0.1) }, seven_day: { pct: 40, resets_at: at(3) } });
assert.match(r.html, /60% left</);
assert.doesNotMatch(r.html, /stale/);

assert.equal(show('kimi', { session: null, weekly: null, stale: false }).usage, null);
console.log('engine usage stale: ok');
