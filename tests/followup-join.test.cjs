const respondConversationAsset = require('./conversation-assets.cjs');
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');
const app = fs.readFileSync(require.resolve('../static/app.js'), 'utf8');
const marker = '\n})();\n\n/* === Hero: Fleet Pulse === */';
assert.ok(app.includes(marker));
const exposed = app.replace(marker, '\nwindow.followUpTest={setConvViewMode,renderConversationEvents,activePaneId,getConvViewForPane,_syncThinkingRuns,_prependConversationEvents};' + marker);

// CCC-984: a notice that wakes the agent after its report folds to one line,
// with the work behind it, and the new reply joins the report.
test('later updates fold and their reply joins the report above', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setRequestInterception(true);
    page.on('request', request => {
      const url = new URL(request.url());
      if (request.isNavigationRequest()) return request.respond({ status: 200, contentType: 'text/html',
        body: fs.readFileSync(require.resolve('../static/index.html'), 'utf8') });
      if (respondConversationAsset(request)) return;
      if (url.pathname === '/static/app.js') return request.respond({ status: 200, contentType: 'application/javascript', body: exposed });
      if (url.pathname === '/static/app.css') return request.respond({ status: 200, contentType: 'text/css',
        body: fs.readFileSync(require.resolve('../static/app.css'), 'utf8') });
      const staticFile = /^\/static\/[\w.-]+\.js$/.test(url.pathname) && path.join(__dirname, '..', url.pathname);
      if (staticFile && fs.existsSync(staticFile)) return request.respond({ status: 200, contentType: 'application/javascript', body: fs.readFileSync(staticFile, 'utf8') });
      return request.respond({ status: 200, contentType: 'application/json', body: '[]' });
    });
    await page.goto('http://ccc-followup.test/', { waitUntil: 'load' });
    await page.waitForFunction(() => !!window.followUpTest);
    for (const width of [1280, 390]) for (const merged of [false, true]) for (const mode of ['compact', 'normal', 'verbose']) {
      await page.setViewport({ width, height: 850 });
      await page.evaluate(() => window.cccMobileNav.show());
      await page.waitForFunction(() => !document.querySelector('.main').getAnimations().some(a => a.playState === 'running'));
      const got = await page.evaluate(({ merged, mode }) => {
        const h = window.followUpTest, paneId = h.activePaneId(), view = h.getConvViewForPane(paneId);
        const pane = view.closest('.conv-pane');
        pane.classList.toggle('is-webui-session', merged);
        pane.classList.toggle('is-codex-session', merged);
        pane.classList.add('has-conv-bg');
        pane.dataset.convBg = 'stitch';
        h.setConvViewMode(mode);
        view.style.cssText = 'display:block;position:fixed;inset:60px 16px 100px;overflow:auto;z-index:9999;background:var(--bg)';
        view.replaceChildren();
        let line = 980000;
        const render = (...events) => h.renderConversationEvents(events.map(e => ({ line: ++line, ts: '2026-12-21T13:00:00Z', ...e })), paneId, { initialLoad: true });
        const say = text => ({ type: 'assistant', blocks: [{ kind: 'text', text }] });
        const run = (id, extra) => ({ type: 'assistant', blocks: [{ kind: 'tool_use', name: 'Bash', id, detail: 'check ' + id, ...extra }] });
        const peer = (name, text) => ({ type: 'user_text', text, peer: { name, from: '', from_mode: '', msg_id: name + line },
          attribution: { author: { kind: 'service', id: name, name_at_send: name }, basis: 'claimed', relay: [] }, attribution_local: true });
        const seen = text => [...view.querySelectorAll('.assistant-text, .user-msg, .activity-run-note')]
          .some(el => el.textContent.includes(text) && el.checkVisibility());
        const lines = () => [...view.querySelectorAll('.followup-line')].filter(el => el.checkVisibility()).map(el => el.textContent);
        const gap = (a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().bottom;
        const out = {};

        render({ type: 'user_text', text: 'Owner ask' }, run('a1'), say('**Report** is done.'));
        out.noLineYet = lines().length;
        render(peer('wt:notify', '[watchtower] SITE-64:remove-class closed — Removed the class.\n\n- detail'), run('b1'), say('Interim note here.'), run('b2'));
        out.working = { lines: lines(), notice: seen('Removed the class'), activity: [...view.querySelectorAll('.activity-run')].at(-1).checkVisibility() };
        render(say('**SITE-64** is confirmed.'));
        out.done = { lines: lines(), report: seen('is done'), reply: seen('is confirmed'), notice: seen('Removed the class'), note: seen('Interim note') };
        if (mode !== 'verbose') {
          const row = view.querySelector('.followup-line');
          // Merged turns keep the reply's time and buttons in a strip under it.
          const text = view.querySelector('.followup-report'), meta = text.nextElementSibling;
          const report = meta?.matches('.kimi-answer-meta') && meta.getBoundingClientRect().height ? meta : text;
          const reply = view.querySelector('.followup-reply-event');
          out.gaps = [gap(report, row), gap(row, reply)].map(Math.round);
          out.rowHeight = Math.round(row.getBoundingClientRect().height);
          row.click();
          // One click shows the work, not a second closed fold (CCC-1052).
          const revealed = [...view.querySelectorAll('.activity-run.followup-open')];
          out.runsOpen = revealed.length > 0 && revealed.every(el => el.classList.contains('is-expanded'));
          out.opened = { notice: seen('Removed the class'), reply: seen('is confirmed'), expanded: row.getAttribute('aria-expanded') };
          row.click();
          out.closedAgain = seen('Removed the class');
        }
        const html = view.innerHTML;
        h._syncThinkingRuns(view);
        out.idempotent = html === view.innerHTML;
        // Two notices before one reply share a line, and it joins the last reply.
        render(peer('other-session', 'First ping'), run('c1'), peer('third-session', 'Second ping'), run('c2'), say('Both **handled**.'));
        out.chain = { lines: lines(), previous: seen('is confirmed'), reply: seen('Both handled') };
        // A question to the owner stays on screen even inside a folded update.
        render(peer('wt:notify', '[watchtower] SITE-65 needs input'), run('q1', { name: 'AskUserQuestion', detail: 'Which price?' }), say('Waiting on **you**.'));
        out.question = [...view.querySelectorAll('.tool-call, .kimi-tool')].at(-1).checkVisibility();
        // The owner's own message is never folded and starts a new report.
        render({ type: 'user_text', text: 'Owner follow up' }, say('Owner **answer**.'));
        out.owner = seen('Owner follow up') && !view.querySelector('.followup-line:last-child');
        // A notice that lands while the owner's question is being worked on folds
        // alone; the work around it and the answer stay (CCC-999).
        const eve = n => peer('chat-activity', 'Announced from: chat-activity\n\n[Bot] FYI only. New activity ' + n + '.\nDo not reply in the chat.');
        const hook = () => ({ type: 'attachment', name: 'UserPromptSubmit', hook_event: 'UserPromptSubmit', text: 'short footer', content: 'short footer' });
        view.replaceChildren();
        render(eve(0));
        out.opening = [lines().length, seen('New activity 0')];
        view.replaceChildren();
        render({ type: 'user_text', text: 'Owner question' }, run('m1'), eve(1), hook(), eve(2), hook(), run('m2'));
        out.midWorking = { lines: lines(), notice: seen('New activity 1'), hooks: [...view.querySelectorAll('.attachment-event')].map(el => el.checkVisibility()), activity: [...view.querySelectorAll('.activity-run')].at(-1).checkVisibility() };
        render(eve(3), run('m3'), say('Here is the **answer**.'));
        out.mid = { lines: lines(), notice: seen('New activity'), ask: seen('Owner question'), answer: seen('Here is the answer'),
          activity: [...view.querySelectorAll('.activity-run')].filter(el => el.checkVisibility()).length };
        if (mode !== 'verbose') {
          const row = view.querySelector('.followup-line');
          row.click();
          out.midOpened = [seen('New activity 1'), seen('New activity 2'), seen('New activity 3')];
          row.click();
        }
        out.overflow = view.scrollWidth > view.clientWidth + 1;
        // An update whose report is on an earlier page joins it once loaded.
        view.replaceChildren();
        render(peer('wt:notify', '[watchtower] SITE-66 closed'), run('d1'), say('Paged **reply**.'));
        const before = lines().length;
        h._prependConversationEvents([{ line: 1, ...say('Older **report**.') }], paneId);
        out.paged = [before, lines().length];
        return out;
      }, { merged, mode });
      if (process.env.SHOT) await page.screenshot({ path: `/tmp/fu-${width}-${merged}-${mode}.png` });
      const label = JSON.stringify({ width, merged, mode, got });
      const verbose = mode === 'verbose';
      assert.equal(got.noLineYet, 0, label);
      assert.equal(got.idempotent, true, label);
      assert.equal(got.overflow, false, label);
      assert.equal(got.question, true, label);
      assert.equal(got.owner, true, label);
      assert.deepEqual(got.opening, [0, true], label);
      assert.ok(got.mid.ask && got.mid.answer, label);
      assert.ok(got.done.report && got.done.reply && got.chain.previous && got.chain.reply, label);
      if (verbose) {
        assert.deepEqual([got.mid.lines, got.mid.notice], [[], true], label);
        assert.deepEqual([got.done.lines, got.done.notice, got.done.note, got.paged], [[], true, true, [0, 0]], label);
        continue;
      }
      assert.deepEqual(got.working, { lines: ['SITE-64 closed — Removed the class.'], notice: false, activity: true }, label);
      assert.deepEqual(got.done, { lines: ['SITE-64 closed — Removed the class.2 actions'], report: true, reply: true, notice: false, note: false }, label);
      assert.ok(got.gaps.every(px => Math.abs(px) <= 1), label);
      assert.ok(got.rowHeight <= 45, label);
      assert.deepEqual(got.opened, { notice: true, reply: true, expanded: 'true' }, label);
      assert.equal(got.closedAgain, false, label);
      assert.equal(got.runsOpen, true, label);
      assert.deepEqual(got.chain.lines.slice(1), ['other-session: First ping (+1 more)2 actions'], label);
      const bot = n => 'chat-activity: [Bot] FYI only. New activity ' + n + '.';
      assert.deepEqual(got.midWorking, { lines: [bot(1) + ' (+1 more)'], notice: false, hooks: [false, false], activity: true }, label);
      assert.deepEqual([got.mid.lines, got.mid.notice], [[bot(1) + ' (+1 more)', bot(3)], false], label);
      assert.equal(got.mid.activity, 3, label);
      assert.deepEqual(got.midOpened, [true, true, false], label);
      assert.deepEqual(got.paged, [0, 1], label);
    }
  } finally { await browser.close(); }
});
