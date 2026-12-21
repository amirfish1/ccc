// Error toasts passed as 'err' rendered a green success check
// ("✓ Could not change BECKY-OPUS: ..."). showOpToast must map the
// 'err' / 'warn' / 'success' aliases onto its real kinds.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const src = fs.readFileSync(path.join(__dirname, '..', 'static', 'conversation-core.js'), 'utf8');
const start = src.indexOf('  function showOpToast(msg, kind, action) {');
assert.ok(start > 0, 'showOpToast not found');
const end = src.indexOf('\n  }\n', start);
const fnSrc = src.slice(start, end + 4);

function el() {
  return {
    style: {}, dataset: {}, children: [], className: '', innerHTML: '', textContent: '',
    setAttribute() {}, appendChild(c) { this.children.push(c); return c; }, addEventListener() {}, remove() {},
  };
}

function render(kind) {
  const appended = [];
  const ctx = {
    sharedState: { debugModeEnabled: () => true },
    document: { createElement: el, body: { appendChild: (n) => appended.push(n) } },
    bugErrorAction: () => el(),
    setTimeout: () => 0, clearTimeout() {}, requestAnimationFrame: (f) => f(),
  };
  vm.createContext(ctx);
  vm.runInContext(fnSrc + '\nthis.showOpToast = showOpToast;', ctx);
  ctx.showOpToast('Could not change X: locked', kind);
  return appended[0].children[0].innerHTML;
}

test('err alias renders the error mark, not a success check', () => {
  const html = render('err');
  assert.match(html, /var\(--red\)">!<\/span>/);
  assert.doesNotMatch(html, /\u2713/);
});

test('warn alias renders the warning mark', () => {
  assert.match(render('warn'), />!<\/span>/);
});

test('success alias still renders a check', () => {
  assert.match(render('success'), /\u2713/);
});

test('locked queue engine select is disabled up front', () => {
  const app = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
  const s = app.indexOf('  function aoQueueRow(q, readyEngines) {');
  const e = app.indexOf('\n  }\n', s);
  const ctx = {
    ENGINE_HUB_WORKER_ENGINES: ['claude'], ENGINE_HUB_META: {}, _agentsOverviewQueues: { worker_default: {} },
    escapeHtml: (v) => String(v), aoEngineLabel: (v) => v || '', aoQueueChipsHtml: () => '',
  };
  vm.createContext(ctx);
  vm.runInContext(app.slice(s, e + 4) + '\nthis.aoQueueRow = aoQueueRow;', ctx);
  const row = (locked) => {
    // Stub any other render helpers the row calls; only the select matters.
    for (let i = 0; i < 20; i++) {
      try {
        return ctx.aoQueueRow({ queue: 'Q', engine: 'claude', pins: { engine: 'claude' }, worker_routing_locked: locked }, ['claude']);
      } catch (err) {
        const m = /^(\w+) is not defined$/.exec(err.message);
        if (!m) throw err;
        ctx[m[1]] = () => '';
      }
    }
    throw new Error('too many missing helpers');
  };
  assert.match(row(true), /data-ao-queue-engine="Q"[^>]* disabled title="Routing is locked/);
  assert.doesNotMatch(row(false), / disabled/);
});
