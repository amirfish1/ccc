// CCC-1118: a subagent in a long silent command must name the command, never
// claim it stopped. One that really ended keeps the stopped banner.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');
const { functionSource, source } = require('./conversation-source.cjs');

const names = ['updateSessionOutcomeBanner', '_conversationIsQuiet', '_outcomeSessionId', '_renderAgentRunning',
  '_confirmSessionNotLiveThenRenderOutcomeBanner', '_renderOutcomeBanner', '_optimisticAgeLabel'];
const selector = source.match(/const outcomeBannerSelector = .*;/)[0];
const script = `${selector}\n${names.map(n => functionSource(n)).join('\n')}
  const updateLiveLaneStrip = () => {}, convScopeSignal = () => undefined;
  const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
  const sharedState = { INCOMPLETE_QUIET_MS: 90000, escapeHtml: esc, escapeAttr: esc, liveStatus: null,
    currentSession: null, get currentConversation() { return window.currentConversation; } };
  let reply = {}, calls = 0;
  window.fetch = async () => { calls++; if (reply === 'down') throw new Error('offline'); return { ok: true, json: async () => reply }; };
  const view = document.querySelector('.conversations-view');
  const run = (extra = {}) => ({ tool: 'Bash', tool_use_id: 't1', command: 'npm run typecheck <b>', description: 'Typecheck',
    started_at: Date.now() / 1000 - 240, ...extra });
  const paint = async () => { updateSessionOutcomeBanner(view); await new Promise(r => setTimeout(r, 20)); };
  const shown = () => [...view.querySelectorAll('.conv-outcome-banner')].map(b => b.innerText.replace(/\\s+/g, ' '));
  const sid = 'agent-abc';
  const poll = agentRun => { sharedState.liveStatus = { forSessionId: sid, live: false, agentRun }; reply = { live: false, agent_run: agentRun }; };`;

let browser;
test.before(async () => { browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] }); });
test.after(async () => { await browser?.close(); });

async function inPage(body, { ageMs = 300000 } = {}) {
  const page = await browser.newPage();
  try {
    await page.setContent(`<style>${fs.readFileSync('static/app.css', 'utf8')}</style><div class="conversations-view">
      <div class="tool-call-group" data-ts-epoch="${Date.now() - ageMs}"><span class="tcg-label">Ran npm run typecheck</span></div></div>`);
    return await page.evaluate(`(async () => { window.currentConversation = 'p:agent-abc'; ${script}\n${body} })()`);
  } finally { await page.close(); }
}

test('a running subagent names its command and time, then keeps one banner', async () => {
  const got = await inPage(`sharedState.currentSession = { id: sid }; poll(run()); await paint();
    const first = shown(), node = view.querySelector('.conv-outcome-banner');
    poll(run({ started_at: Date.now() / 1000 - 400 })); await paint();
    return { first, second: shown(), same: node === view.querySelector('.conv-outcome-banner') };`);
  assert.equal(got.first.length, 1);
  assert.match(got.first[0], /Running a command for 4m 0s Typecheck npm run typecheck <b>/);
  assert.doesNotMatch(got.first[0], /stopped|resume/i);
  assert.match(got.second[0], /for 6m 40s/);
  assert.ok(got.same);
});

test('a subagent that really ended replaces the running notice with the stopped banner', async () => {
  const got = await inPage(`sharedState.currentSession = { id: sid }; poll(run()); await paint();
    poll(null); await paint(); return shown();`);
  assert.equal(got.length, 1);
  assert.match(got[0], /This session stopped before finishing/);
});

test('before the first poll, and in a lane popout, the banner asks the server first', async () => {
  const got = await inPage(`reply = { live: false, agent_run: run() }; await paint(); const popout = shown();
    clearTimeout(view._agentRunTimer); reply = 'down'; await paint(); const offline = shown();
    clearTimeout(view._agentRunTimer); reply = { live: false }; await paint(); return { popout, offline, ended: shown(), calls };`);
  assert.match(got.popout[0], /Running a command/);
  assert.match(got.offline[0], /Running a command/);
  assert.match(got.ended.join(), /stopped before finishing/);
  assert.equal(got.calls, 3);
});

test('thinking between commands, or a fresh transcript, shows nothing', async () => {
  assert.deepEqual(await inPage(`sharedState.currentSession = { id: sid }; poll(run({ tool: '' })); await paint(); return shown();`), []);
  assert.deepEqual(await inPage(`sharedState.currentSession = { id: sid }; poll(run()); await paint(); return shown();`, { ageMs: 1000 }), []);
});

test('an ordinary stopped session keeps its banner', async () => {
  const got = await inPage(`window.currentConversation = 's1'; sharedState.currentSession = { id: 's1' }; reply = { live: false }; await paint(); return shown();`);
  assert.match(got.join(), /stopped before finishing/);
});

test('the read-only popout does not point at its missing message box', async () => {
  const ended = `reply = { live: false }; await paint(); return shown();`;
  const popout = await inPage(`document.body.classList.add('subagent-readonly'); ${ended}`);
  assert.match(popout[0], /No final response was produced\.$/);
  assert.match((await inPage(ended))[0], /type below to resume it\.$/);
});
