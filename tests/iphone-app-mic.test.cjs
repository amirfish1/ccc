const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const source = fs.readFileSync(require.resolve('../static/conversation-controls.js'), 'utf8');
const start = source.indexOf('  function nativeSpeechPlugin() {');
const body = source.slice(start, source.indexOf('  async function toggleNativeSpeechRecognition', start));
const find = (window, userAgent = 'Mobile/15E148  CCC-iOS') =>
  new Function('window', 'navigator', `${body}; return nativeSpeechPlugin();`)(window, { userAgent });
const plugin = {};
const app = { Capacitor: { Plugins: { SpeechRecognition: plugin } } };

test('the iPhone app speech plugin is found from the page or an embedded frame', () => {
  assert.equal(find(app), plugin);
  assert.equal(find({ top: app }), plugin);
  assert.equal(find({ get top() { throw new Error('cross-origin'); } }), null);
  assert.equal(find({ top: {} }), null);
  assert.equal(find(app, 'Safari/604.1'), null);
});

test('a blocked mic in the iPhone app does not mention a browser URL bar', () => {
  const handler = source.slice(source.indexOf('_sttRecognition.onerror'));
  const first = handler.slice(0, handler.indexOf('} else if'));
  assert.match(first, /CCC-iOS/);
  assert.match(first, /iPhone Settings/);
  assert.doesNotMatch(first, /URL bar/);
});
