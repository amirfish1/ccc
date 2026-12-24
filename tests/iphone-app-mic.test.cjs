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

test('one tap starts one recording owned by the open conversation; the next tap stops it', async () => {
  const from = source.indexOf('  function nativeSpeechPlugin() {');
  const code = source.slice(from, source.indexOf('  function toggleSpeechRecognition(', from));
  const calls = [], listeners = {};
  const SR = {
    available: async () => ({ available: true }),
    requestPermissions: async () => ({ speechRecognition: 'granted' }),
    addListener: async (name, fn) => { listeners[name] = fn; return { remove() { delete listeners[name]; } }; },
    start: async () => { calls.push('start'); },
    stop: async () => { calls.push('stop'); },
  };
  const input = { value: 'Hi', selectionStart: 2, selectionEnd: 2, dispatchEvent() {} };
  const state = {
    currentConversation: 'conv-a', _sttRecording: false, _sttActiveConvId: null,
    composerInputForPane: () => input, showOpToast: m => assert.fail(m), updateMicButtonsState() {},
    stopSpeechRecognition() { state._nativeSttListener.stop(); state._nativeSttListener.remove(); state._nativeSttListener = null; state._sttRecording = false; },
  };
  const toggle = new Function('window', 'navigator', 'sharedState', `${code}; return toggleNativeSpeechRecognition;`)(
    { Capacitor: { Plugins: { SpeechRecognition: SR } } }, { userAgent: 'CCC-iOS' }, state);
  await Promise.all([toggle('p1'), toggle('p1')]);
  assert.deepEqual(calls, ['start']);
  assert.equal(state._sttActiveConvId, 'conv-a');
  listeners.partialResults({ matches: ['there'] });
  assert.equal(input.value, 'Hi there');
  await toggle('p1');
  assert.deepEqual(calls, ['start', 'stop']);
  assert.equal(state._sttRecording, false);
  assert.deepEqual(Object.keys(listeners), []);
  await toggle('p1');
  listeners.listeningState({ status: 'stopped' });
  assert.equal(state._sttRecording, false, 'the phone ending it updates the button');
});
