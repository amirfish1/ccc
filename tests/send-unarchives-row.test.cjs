// CCC-956: messaging an archived ticket session files its row under Active
// at once; the row must stop calling itself archived, or the Active row's
// menu offers "Move to Active".
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

test('a sent message unarchives the row before the next list read', async () => {
  const staticDir = path.join(__dirname, '../static');
  const app = fs.readFileSync(path.join(staticDir, 'app.js'), 'utf8');
  const marker = '\n})();\n\n/* === Hero: Fleet Pulse === */';
  assert.ok(app.includes(marker));
  const exposed = app.replace(marker, `
    window.sendArchiveTest = {
      markSessionSending, clearSessionSending, ticketSessionSection, applyOptimisticOverrides, renderConversationList, setOptimisticOverride,
      setRows: rows => { conversationsData = rows; },
    };
  ` + marker);
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setRequestInterception(true);
    page.on('request', request => {
      const { pathname } = new URL(request.url());
      if (request.isNavigationRequest()) return request.respond({
        contentType: 'text/html', body: fs.readFileSync(path.join(staticDir, 'index.html'), 'utf8'),
      });
      if (pathname === '/static/app.js') return request.respond({
        contentType: 'application/javascript', body: exposed,
      });
      if (/^\/static\/[\w.-]+\.js$/.test(pathname)) {
        const file = path.join(staticDir, path.basename(pathname));
        if (fs.existsSync(file)) return request.respond({
          contentType: 'application/javascript', body: fs.readFileSync(file, 'utf8'),
        });
      }
      return request.respond({ contentType: 'application/json', body: '[]' });
    });
    await page.goto('http://ccc-send-archive.test/', { waitUntil: 'load' });
    await page.waitForFunction(() => !!window.sendArchiveTest);
    const result = await page.evaluate(() => {
      const h = window.sendArchiveTest;
      const sid = 'cf8101e9-0000-4000-8000-000000000956';
      const archivedRow = () => ({
        id: sid, session_id: sid, source: 'claude', archived: true, explicitly_archived: true, trashed: false,
        first_message: 'Fix the name', modified: Date.now() / 1000 - 600, last_event_type: 'assistant',
        idea_ticket: { ref: 'SMALL-BUGS-227:fix-name', queue: 'SMALL-BUGS', closed: true, explicitly_archived: true },
      });
      const row = archivedRow();
      h.setRows([row]);
      const before = h.ticketSessionSection(row);
      h.markSessionSending(sid);
      const after = { section: h.ticketSessionSection(row), archived: row.archived, explicit: row.explicitly_archived };
      // A poll that started before the server unarchived still says archived.
      const stale = archivedRow();
      h.applyOptimisticOverrides([stale]);
      h.clearSessionSending(sid);
      // CCC-1061: archiving a row that is still "sending" moves it at once.
      h.markSessionSending(sid);
      row.archived = row.explicitly_archived = true;
      h.setOptimisticOverride(sid, { archived: true, explicitly_archived: true });
      const archivedWhileSending = h.ticketSessionSection(row);
      h.clearSessionSending(sid);
      return { before, after, archivedWhileSending,
        stale: { archived: stale.archived, explicit: stale.explicitly_archived } };
    });
    assert.equal(result.before, 'archived');
    assert.deepEqual(result.after, { section: 'active', archived: false, explicit: false });
    assert.deepEqual(result.stale, { archived: false, explicit: false });
    assert.equal(result.archivedWhileSending, 'archived');
  } finally {
    await browser.close();
  }
});
