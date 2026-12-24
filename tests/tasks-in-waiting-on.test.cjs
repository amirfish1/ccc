// CCC-955: the session task list joins the "Waiting on" block's head line
// while the transcript shows one, and returns above the composer otherwise:
// outside the composer's own box (CCC-1034).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

test('Tasks ride in the Waiting on head and move back to the composer', async () => {
  const staticDir = path.join(__dirname, '../static');
  const app = fs.readFileSync(path.join(staticDir, 'app.js'), 'utf8');
  const marker = '\n})();\n\n/* === Hero: Fleet Pulse === */';
  assert.ok(app.includes(marker));
  const exposed = app.replace(marker, `
    window.waitingOnTest = {
      splitState, renderSplitLayout, renderConversationEvents, getConvViewForPane,
      setRows: rows => { conversationsData = rows; },
      setStatus: status => { liveStatus = status; },
    };
  ` + marker);
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 1440, height: 900 });
    await page.setRequestInterception(true);
    page.on('request', request => {
      const { pathname } = new URL(request.url());
      if (request.isNavigationRequest()) return request.respond({
        contentType: 'text/html', body: fs.readFileSync(path.join(staticDir, 'index.html'), 'utf8'),
      });
      if (pathname === '/static/app.js') return request.respond({
        contentType: 'application/javascript', body: exposed,
      });
      if (/^\/static\/[\w.-]+\.(js|css)$/.test(pathname)) {
        const file = path.join(staticDir, path.basename(pathname));
        if (fs.existsSync(file)) return request.respond({
          contentType: pathname.endsWith('.css') ? 'text/css' : 'application/javascript',
          body: fs.readFileSync(file, 'utf8'),
        });
      }
      return request.respond({ contentType: 'application/json', body: '[]' });
    });
    await page.goto('http://ccc-tasks-waiting.test/', { waitUntil: 'load' });
    await page.waitForFunction(() => !!window.waitingOnTest && !!window.cccSessionTasks);
    const result = await page.evaluate(async () => {
      const h = window.waitingOnTest;
      const pane = Object.assign(window.CCCConversationState.createPane('p1'),
        { conversationId: 's1', currentSession: { id: 's1', source: 'claude' } });
      Object.assign(h.splitState, { orientation: 'single', panes: [pane], activeIndex: 0 });
      h.renderSplitLayout();
      const view = h.getConvViewForPane(pane.id);
      const paneEl = view.closest('.conv-pane');
      let line = 10;
      const render = () => h.renderConversationEvents(
        [{ type: 'assistant', line: ++line, text: 'Transcript update' }], pane.id);
      const where = () => {
        const all = paneEl.querySelectorAll('.session-tasks');
        const el = all[0];
        return {
          count: all.length,
          host: !el ? null : el.parentElement.classList.contains('clls-head') ? 'waiting-on'
            : el.parentElement === paneEl && el.compareDocumentPosition(paneEl.querySelector('.conv-input-bar')) & 4 ? 'above-composer' : 'other',
          afterLabel: !!el && !!el.previousElementSibling
            && el.previousElementSibling.classList.contains('clls-label'),
          summary: el ? el.querySelector('summary').textContent : '',
          open: !!el && el.open,
        };
      };
      window.dispatchEvent(new CustomEvent('ccc:conversation-selected', {
        detail: { threadId: 's1', paneId: pane.id, paneEl },
      }));
      window.dispatchEvent(new CustomEvent('ccc:session-tasks', { detail: {
        session_id: 's1', ok: true, total: 2, done: 1, next: 'Second',
        tasks: [{ id: 1, text: 'First', done: true }, { id: 2, text: 'Second', done: false }],
      } }));
      const alone = where();
      // CCC-1038: tasks being worked on are named and marked.
      window.dispatchEvent(new CustomEvent('ccc:session-tasks', { detail: {
        session_id: 's1', ok: true, total: 3, done: 1, next: 'Second', doing: ['Second', 'Third'],
        tasks: [{ id: 1, text: 'First', done: true }, { id: 2, text: 'Second', done: false, doing: true },
          { id: 3, text: 'Third', done: false, doing: true }],
      } }));
      const working = { summary: where().summary,
        marks: [...paneEl.querySelectorAll('.session-tasks-mark')].map(el => el.textContent).join('') };
      window.dispatchEvent(new CustomEvent('ccc:session-tasks', { detail: {
        session_id: 's1', ok: true, total: 2, done: 1, next: 'Second', doing: [],
        tasks: [{ id: 1, text: 'First', done: true }, { id: 2, text: 'Second', done: false }],
      } }));
      h.setStatus({ forSessionId: 's1', live: true, ticketWaits: [{ ref: 'GUT-252', title: 'Set up' }] });
      render();
      const merged = where();
      const stripHeight = view.querySelector('.conv-live-lane-strip').getBoundingClientRect().height;
      paneEl.querySelector('.session-tasks > summary').click();
      // A redraw of the strip (new ticket) keeps the list in it, still open.
      h.setStatus({ forSessionId: 's1', live: true,
        ticketWaits: [{ ref: 'GUT-252', title: 'Set up' }, { ref: 'GUT-253', title: 'Send' }] });
      render();
      const redrawn = where();
      h.setStatus({ forSessionId: 's1', live: true, ticketWaits: [] });
      render();
      const back = where();
      // CCC-976: a finished list leaves once the owner writes again.
      const finished = { session_id: 's1', ok: true, total: 1, done: 1, next: null, retired: false,
        tasks: [{ id: 1, text: 'First', done: true }] };
      window.dispatchEvent(new CustomEvent('ccc:session-tasks', { detail: finished }));
      const done = where();
      const realFetch = window.fetch;
      let reads = 0;
      window.fetch = (url, init) => {
        if (!String(url).endsWith('/api/session/s1/tasks')) return realFetch(url, init);
        reads += 1;
        return Promise.resolve(new Response(JSON.stringify(Object.assign({}, finished, { retired: true }))));
      };
      render();
      const readsAfterReply = reads;
      h.renderConversationEvents([{ type: 'user_text', line: ++line, text: 'A new topic' }], pane.id);
      await new Promise(resolve => setTimeout(resolve, 200));
      const retired = where();
      window.fetch = realFetch;
      return { alone, working, merged, redrawn, back, stripHeight, done, retired, reads, readsAfterReply };
    });
    const summary = 'Tasks 1 of 2 · next: Second';
    assert.deepEqual(result.alone, { count: 1, host: 'above-composer', afterLabel: false, summary, open: false });
    assert.deepEqual(result.working, { summary: 'Tasks 1 of 3 · now: Second +1', marks: '✓●●' });
    assert.deepEqual(result.merged, { count: 1, host: 'waiting-on', afterLabel: true, summary, open: false });
    assert.deepEqual(result.redrawn, { count: 1, host: 'waiting-on', afterLabel: true, summary, open: true });
    assert.deepEqual(result.back, { count: 1, host: 'above-composer', afterLabel: false, summary, open: true });
    assert.equal(result.done.summary, 'Tasks 1 of 1 · all done');
    assert.equal(result.readsAfterReply, 0);
    assert.equal(result.reads, 1);
    assert.equal(result.retired.count, 0);
    // Closed, the block is one line even with the task list in it.
    assert.ok(result.stripHeight < 30, 'strip height ' + result.stripHeight);
  } finally {
    await browser.close();
  }
});
