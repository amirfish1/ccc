// CCC-971: the in-session Claude model menu listed every BYOK provider preset
// (byok/<provider>/<model>) as a raw id even with no key saved. Rows the
// catalog marks available:false must stay out; keyed BYOK rows use their label.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(path.join(__dirname, '..', 'static', 'conversation-core.js'), 'utf8');
function slice(startMarker, endMarker) {
  const a = src.indexOf(startMarker);
  const b = src.indexOf(endMarker, a);
  assert.ok(a >= 0 && b > a, 'markers found: ' + startMarker);
  return src.slice(a, b);
}
const code = slice('  function _claudeFriendlyModelName(id)', '  function _reasoningSectionHtml(');

function load(options) {
  const sharedState = { MODEL_OPTIONS_BY_ENGINE: { claude: options } };
  const _normalizeModelId = (v) => String(v || '').replace(/^claude-/, '');
  // eslint-disable-next-line no-new-func
  return new Function('sharedState', '_normalizeModelId', code + '\nreturn _claudeModelMenuOptions;')(sharedState, _normalizeModelId)();
}

test('unavailable BYOK presets are hidden and numbering stays contiguous', () => {
  const rows = load([
    { id: 'fable-5-2', available: true, oneM: true },
    { id: 'opus-5-5', available: true, oneM: true },
    { id: 'sonnet-5-5' },
    { id: 'byok/glm-intl/glm-4.7', available: false, label: 'GLM (Z.AI) · International · glm-4.7 (paid)' },
    { id: 'byok/kimi-cn/kimi-k3', available: false, label: 'Kimi (Moonshot) · China · kimi-k3 (paid)' },
    { id: 'haiku-5-5' },
  ]);
  assert.deepEqual(rows.map(r => r.id), ['fable-5-2', 'opus-5-5', 'sonnet-5-5', 'haiku-5-5']);
  assert.deepEqual(rows.map(r => r.num), ['1', '2', '3', '4']);
  assert.deepEqual(rows.map(r => r.label), ['Fable 5.2', 'Opus 5.5', 'Sonnet 5.5', 'Haiku 5.5']);
});

test('a BYOK preset with a saved key shows its readable label', () => {
  const rows = load([
    { id: 'opus-5-5', available: true },
    { id: 'byok/deepseek/deepseek-flash', available: true, label: 'DeepSeek · International and China · deepseek-flash (paid)' },
  ]);
  assert.equal(rows[1].label, 'DeepSeek · International and China · deepseek-flash (paid)');
});
