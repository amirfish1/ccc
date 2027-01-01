const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function harness({embedded = true, enabled = true, master = true, complete = false, dashboard = false, settled = false,
  switchedOff = true, installed = true} = {}) {
  const events = new EventTarget(), timers = [], frames = [];
  const requests = [];
  const store = new Map([['ccc-browser-voice', enabled ? '1' : '0'], ['ccc-tts-enabled', master ? '1' : '0']]);
  if (!enabled && switchedOff) store.set('ccc-browser-voice-switched-off', '1');
  let contexts = 0;
  const window = Object.assign(events, {
    AudioContext: class {
      constructor() {
        contexts++;
        this.audioWorklet = {addModule: () => new Promise(() => {})};
      }
    },
    AudioWorkletNode: class {}, isSecureContext: true, __cccArchiveSettled: settled,
  });
  window.parent = embedded ? {} : window;
  const context = vm.createContext({
    window, URLSearchParams, Event, CustomEvent: class extends Event {},
    location: {search: embedded ? '?conv=test-session&embed=app' : ''},
    document: {getElementById: id => dashboard && id === 'convList' ? {} : null, readyState: complete ? 'complete' : 'loading'},
    localStorage: {getItem: key => store.has(key) ? store.get(key) : null,
      setItem: (key, value) => store.set(key, String(value)), removeItem: key => store.delete(key)},
    fetch: url => { requests.push(url); return Promise.resolve({ok: true, json: () => Promise.resolve({installed})}); },
    setTimeout: fn => { timers.push(fn); }, clearTimeout() {},
    requestAnimationFrame: fn => { frames.push(fn); },
  });
  vm.runInContext(fs.readFileSync('static/browser-voice.js', 'utf8'), context);
  return {window, store, requests, get contexts() { return contexts; },
    emit: name => events.dispatchEvent(new Event(name)),
    frame: () => { const batch = frames.splice(0); batch.forEach(fn => fn()); },
    flush: () => { while (timers.length) timers.shift()(); }};
}

test('embedded automatic voice setup waits for real content and the following task', () => {
  const h = harness();
  h.emit('load'); h.flush();
  assert.equal(h.contexts, 0, 'document load alone is not a drawn conversation');
  assert.equal(h.window.cccBrowserVoice.enabled, true);
  h.emit('ccc:conversation-drawn');
  assert.equal(h.contexts, 0, 'ready notification can reach the host before audio setup');
  h.flush();
  assert.equal(h.contexts, 1);
  h.emit('ccc:conversation-drawn'); h.flush();
  assert.equal(h.contexts, 1);
});

test('dashboard automatic voice setup waits for the complete archive and its paint', () => {
  const h = harness({embedded: false, dashboard: true});
  h.emit('load'); h.flush();
  assert.equal(h.contexts, 0);
  h.emit('ccc:archive-settled'); h.flush();
  h.frame(); h.flush();
  assert.equal(h.contexts, 0, 'the complete rows get a paint before audio setup');
  h.frame(); h.flush();
  assert.equal(h.contexts, 1);
});

test('late dashboard script observes settled state and explicit voice startup stays immediate', () => {
  const h = harness({embedded: false, dashboard: true, settled: true, complete: true});
  h.frame(); h.frame(); h.flush();
  assert.equal(h.contexts, 1);
  const explicit = harness({embedded: false, dashboard: true});
  explicit.window.cccBrowserVoice.warm();
  assert.equal(explicit.contexts, 1);
  explicit.emit('ccc:archive-settled'); explicit.frame(); explicit.frame(); explicit.flush();
  assert.equal(explicit.contexts, 1);
});

test('explicit warmup remains immediate while the initial conversation loads', () => {
  const h = harness();
  h.window.cccBrowserVoice.warm();
  assert.equal(h.contexts, 1);
  h.emit('ccc:conversation-drawn'); h.flush();
  assert.equal(h.contexts, 1, 'automatic warmup shares the in-flight initialization');
});

test('normal pages prepare after load, including dynamically loaded scripts', () => {
  for (const complete of [false, true]) {
    const h = harness({embedded: false, complete});
    assert.equal(h.contexts, 0);
    h.emit('load'); h.flush();
    assert.equal(h.contexts, 1);
  }
});

test('voice off and master TTS off do not initialize audio after first paint', () => {
  for (const settings of [{enabled: false}, {master: false}]) {
    const h = harness(settings);
    h.emit('ccc:conversation-drawn'); h.flush();
    assert.equal(h.contexts, 0);
  }
});

test('an off saved without the switch marker is dropped once the voice pack is found', async () => {
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const h = harness({enabled: false, switchedOff: false});
  await settle(); h.emit('ccc:conversation-drawn'); h.flush();
  assert.equal(h.window.cccBrowserVoice.enabled, true);
  assert.equal(h.store.has('ccc-browser-voice'), false, 'back to no stored choice');
  assert.equal(h.contexts, 1);

  const missing = harness({enabled: false, switchedOff: false, installed: false});
  await settle(); missing.emit('ccc:conversation-drawn'); missing.flush();
  assert.equal(missing.window.cccBrowserVoice.enabled, false, 'nothing downloads unasked');
  assert.equal(missing.store.get('ccc-browser-voice'), '0');
  assert.deepEqual(missing.requests, ['/api/browser-voice/status']);

  const chosen = harness({enabled: false});
  await settle(); chosen.emit('ccc:conversation-drawn'); chosen.flush();
  assert.equal(chosen.window.cccBrowserVoice.enabled, false);
  assert.deepEqual(chosen.requests, [], 'the switch is final');
});

test('the switch records a deliberate off, and wins over a running check', async () => {
  const h = harness({enabled: false, switchedOff: false});
  h.window.cccBrowserVoice.setEnabled(false);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.window.cccBrowserVoice.enabled, false);
  assert.equal(h.store.get('ccc-browser-voice'), '0');
  assert.equal(h.store.get('ccc-browser-voice-switched-off'), '1');
  h.window.cccBrowserVoice.setEnabled(true);
  assert.equal(h.store.has('ccc-browser-voice-switched-off'), false);
});
