// A popout opened from a bare ?conv= link has a synthetic row with no folder,
// so "Continue in a new session" was rejected: "repo_path is required".
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = name => fs.readFileSync(path.join(__dirname, '..', 'static', name), 'utf8');
const core = read('conversation-core.js');
const controls = read('conversation-controls.js');
const app = read('app.js');

function fn(source, name) {
  const start = source.indexOf('function ' + name + '(');
  assert.ok(start >= 0, name);
  const end = source.indexOf('\n  }', start) + 4;
  return (source.slice(start - 6, start) === 'async ' ? 'async ' : '') + source.slice(start, end);
}

const SID = '11111111-2222-4333-8444-555555555555';
const OWN_ROW = { id: SID, session_id: SID, display_name: 'Fix the parser',
  session_cwd: '/work/demo', source: 'codex', engine: 'codex', latest_input_tokens: 154000 };

// Runs the real f2RunContinue, f2ResolveSpawnCwd and refreshReaderPopoutRow
// against a fake server, and returns what they requested and spawned.
async function continueFrom(row, { popout = true, serverRow = OWN_ROW, onRowRead } = {}) {
  const requests = [], cards = [], failures = [];
  const json = (status, body) => ({ ok: status < 400, status, json: async () => body });
  const state = {
    READER_ONLY_POPOUT: popout,
    currentConversation: SID,
    conversationsData: [row],
    pendingSpawns: new Map(),
    f2ManualPanes: new Map(),
    composerInputForPane: () => ({ value: 'go on' }),
    guardComposerSend: () => true,
    f2PaneKey: () => 'main',
    f2ComposerText: () => 'go on',
    sidebarRowDisplayTitle: title => title,
    F2_ENGINE_ALIASES: { interactive: 'claude' },
    F2_ENGINE_CACHE: { claude: {}, codex: {} },
    adoptPendingSpawnPid: () => ({}),
    f2RecordContinuationLineage() {},
    chasePendingSpawn() {},
    _failPendingSpawnCard: (_pid, message) => failures.push(message),
  };
  const ctx = {
    sharedState: state, encodeURIComponent, Date, setTimeout() {},
    hostServices: { insertPendingSpawnCard: (_pid, name, _source, _log, extra) => cards.push({ name, ...extra }) },
    f2RetrievalPrompt: (_ctx, gate) => gate.sourceEngine + ' ' + gate.tokens,
    f2ClearComposer() {},
    buildSpawnBody: o => ({ prompt: o.prompt, engine: o.engine, name: o.name, cwd: o.cwd, repo_path: o.repoPath }),
    fetch: async (url, init) => {
      const body = init && init.body ? JSON.parse(init.body) : null;
      requests.push({ url, body });
      if (url.endsWith('/row') && onRowRead) onRowRead(state);
      if (url.endsWith('/row')) return serverRow ? json(200, { conversation: serverRow }) : json(404, {});
      return body.repo_path ? json(200, { ok: true, session_id: 'new' })
        : json(400, { ok: false, error: 'repo_path is required for this endpoint' });
    },
  };
  vm.createContext(ctx);
  const shared = ['f2ResolveSpawnCwd', 'refreshReaderPopoutRow', 'f2ManualGate'];
  vm.runInContext([...[...shared, '_contextFieldsFromRow', 'f2EngineKey', 'f2SourceEngine'].map(n => fn(core, n)),
    fn(controls, 'f2RunContinue')].join('\n'), ctx);
  for (const name of shared) state[name] = ctx[name];
  const btn = { disabled: false };
  const pane = { sid: SID, launch: { engine: 'claude' }, gate: { sourceEngine: 'claude', tokens: 0 },
    ctx: { sid: SID, row, session: { id: SID, source: 'interactive' } } };
  await ctx.f2RunContinue(null, pane, btn);
  assert.equal(btn.disabled, false);
  return { urls: requests.map(r => r.url), spawn: requests.at(-1).body, card: cards[0], failures };
}

const bareRow = () => ({ id: SID, session_id: SID, display_name: '', session_cwd: '', repo_path: '' });

test('a bare popout reads its own row, then spawns in that folder with its title', async () => {
  const { urls, spawn, card, failures } = await continueFrom(bareRow());
  assert.deepEqual(urls, ['/api/conversations/' + SID + '/row', '/api/sessions/spawn']);
  assert.equal(spawn.repo_path, '/work/demo');
  assert.equal(spawn.cwd, '/work/demo');
  assert.equal(spawn.name, 'Fix the parser');
  assert.equal(spawn.parent_session_id, SID);
  assert.equal(spawn.prompt, 'codex 154000', 'the prompt describes the real origin');
  assert.equal(spawn.engine, 'claude', 'the launch engine the user saw is kept');
  assert.equal(card.spawn_body.repo_path, '/work/demo', 'Retry replays the folder too');
  assert.deepEqual(failures, []);
});

test('a popout that already knows its folder makes no extra request', async () => {
  const { urls, spawn } = await continueFrom({ ...bareRow(), session_cwd: '/work/known' });
  assert.deepEqual(urls, ['/api/sessions/spawn']);
  assert.equal(spawn.repo_path, '/work/known');
  assert.equal(spawn.prompt, 'claude 0');
});

test('the dashboard never takes the popout row lookup', async () => {
  const { urls } = await continueFrom(bareRow(), { popout: false });
  assert.deepEqual(urls, ['/api/sessions/spawn']);
});

test('opening another conversation during the lookup cancels the spawn', async () => {
  const { urls, card } = await continueFrom(bareRow(), { onRowRead: s => { s.currentConversation = 'other'; } });
  assert.deepEqual(urls, ['/api/conversations/' + SID + '/row']);
  assert.equal(card, undefined);
});

test('a session the server has no row for still fails visibly', async () => {
  const { failures } = await continueFrom(bareRow(), { serverRow: null });
  assert.deepEqual(failures, ['Spawn failed: repo_path is required for this endpoint']);
});

test('the dashboard entry shares the popout lookup with the controls', () => {
  const start = app.indexOf('CCCConversationControls.createController(');
  assert.ok(start >= 0);
  const wiring = app.slice(start, app.indexOf('\n    },', start));
  for (const name of ['refreshReaderPopoutRow', 'f2ManualGate', 'READER_ONLY_POPOUT']) {
    assert.ok(wiring.includes('get ' + name + '()'), name);
  }
});
