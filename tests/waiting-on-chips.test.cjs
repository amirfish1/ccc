// CCC-996: "Waiting on" takes one line, naming each wait in a word or two;
// a tap opens the full rows, which stay inside a phone's width.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

test('Waiting on is one line of chips on a phone and opens to rows that fit', async () => {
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
    await page.setViewport({ width: 375, height: 812, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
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
    await page.goto('http://ccc-waiting-chips.test/', { waitUntil: 'load' });
    await page.waitForFunction(() => !!window.waitingOnTest && !!window.cccSessionTasks);
    const result = await page.evaluate(() => {
      const h = window.waitingOnTest;
      const pane = Object.assign(window.CCCConversationState.createPane('p1'),
        { conversationId: 's1', currentSession: { id: 's1', source: 'claude' } });
      Object.assign(h.splitState, { orientation: 'single', panes: [pane], activeIndex: 0 });
      h.renderSplitLayout();
      const view = h.getConvViewForPane(pane.id);
      // Only the pane under test: lift it over the rest of the app shell.
      const paneEl = view.closest('.conv-pane');
      document.body.appendChild(paneEl);
      Object.assign(paneEl.style, { position: 'fixed', inset: '80px 0 auto 0', height: '420px', zIndex: 99999, display: 'flex' });
      Object.assign(view.style, { padding: '0 24px', background: 'var(--bg)' });
      const started = Date.now() / 1000 - 3600;
      h.setStatus({ forSessionId: 's1', live: true, ticketWaits: [
        { ref: 'BECKY-5300', title: 'Messages: chats copied from Weave show the wrong time', status: 'in_progress', started_at: started },
        { ref: 'GUT-325', title: 'staff-access-all: Give all active staff access to Messages', status: 'open', started_at: started },
        { ref: 'GUT-327', title: '[bug] URGENT: /tmp/shots/a.png Messages blocking replies', status: 'in_progress', started_at: started },
        { ref: 'GUT-322', title: "Answer the owner's question on privacy", status: 'awaiting_answer', started_at: started },
        { ref: 'GUT-330', title: '', status: 'open', started_at: started },
      ] });
      let line = 10;
      const render = () => h.renderConversationEvents([{ type: 'assistant', line: ++line, text: 'Update' }], pane.id);
      render();
      const strip = () => view.querySelector(':scope > .conv-live-lane-strip');
      const state = () => ({
        rows: strip().querySelectorAll('.clls-row').length,
        height: Math.round(strip().getBoundingClientRect().height),
        expanded: strip().querySelector('[data-strip-toggle]').getAttribute('aria-expanded'),
        overflow: [...strip().querySelectorAll('.clls-row > *, .clls-head > *')]
          .filter(el => el.getBoundingClientRect().right > strip().getBoundingClientRect().right + 0.5).length,
      });
      const box = strip().querySelector('.clls-chips').getBoundingClientRect();
      const chips = [...strip().querySelectorAll('.clls-chip')];
      const closed = Object.assign(state(), {
        label: strip().querySelector('.clls-label').textContent,
        chips: chips.map(el => el.textContent),
        first: chips[0].classList.contains('is-ask'),
        visible: chips.filter(el => el.getBoundingClientRect().bottom <= box.bottom + 0.5).length,
      });
      strip().querySelector('.clls-chip').click();
      const open = state();
      const titles = [...strip().querySelectorAll('.clls-row.is-ticket .clls-text')].map(el => el.getBoundingClientRect().width > 100);
      render(); // a status redraw keeps the owner's choice
      const kept = state().expanded;
      strip().querySelector('[data-strip-toggle]').click();
      window.__openStrip = () => strip().querySelector('[data-strip-toggle]').click();
      strip().scrollIntoView({ block: 'end' });
      return { closed, open, titles, kept, again: state().expanded };
    });
    if (process.env.CCC_SHOT_DIR) {
      for (const theme of ['dark', 'light']) {
        await page.evaluate(t => { document.documentElement.dataset.theme = t; document.body.dataset.theme = t; }, theme);
        await page.screenshot({ path: path.join(process.env.CCC_SHOT_DIR, theme + '-closed.png'), clip: { x: 0, y: 80, width: 375, height: 420 } });
        await page.evaluate(() => window.__openStrip());
        await page.screenshot({ path: path.join(process.env.CCC_SHOT_DIR, theme + '-open.png'), clip: { x: 0, y: 80, width: 375, height: 420 } });
        await page.evaluate(() => window.__openStrip());
      }
    }
    assert.equal(result.closed.label, 'Waiting on 5');
    assert.deepEqual(result.closed.chips,
      ['Answer owner\'s', 'Messages chats', 'Give active', 'Messages blocking', 'GUT-330']);
    assert.equal(result.closed.first, true, 'the ticket that needs an answer comes first');
    assert.ok(result.closed.visible >= 2, 'visible chips ' + result.closed.visible);
    assert.equal(result.closed.rows, 0);
    assert.ok(result.closed.height <= 26, 'closed height ' + result.closed.height);
    assert.equal(result.closed.overflow, 0);
    assert.equal(result.open.rows, 5);
    assert.equal(result.open.expanded, 'true');
    assert.equal(result.open.overflow, 0, 'open rows stay inside the block');
    assert.ok(result.titles.every(Boolean), 'every titled row shows its title');
    assert.equal(result.kept, 'true');
    assert.equal(result.again, 'false');
  } finally {
    await browser.close();
  }
});
