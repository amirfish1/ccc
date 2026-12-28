// CCC-975: sessions can be moved into On autopilot, and back, by hand.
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
const exposed = app.replace(marker, `
  window.sectionTest = { seed(count = 3, grouping = 'time') {
    renderArchiveList = () => renderConversationList(conversationsData);
    window.__CCC_FLAGS__ = { idea_tickets: true };
    window.CCCNavigation.setTab('alltickets');
    localStorage.setItem('ccc-archived-grouping', grouping);
    localStorage.setItem('ccc-archive-window', 'all');
    const now = Date.now() / 1000;
    const rows = Array.from({ length: count }, (_, i) => ({ id: 'topic-' + i, session_id: 'topic-' + i,
      source: 'interactive', engine: 'claude', display_name: 'Topic ' + i, modified: now - 60 - i,
      last_event_type: 'assistant', state: 'working', cwd: '/workspace/project', folder_path: '/workspace/project',
      folder_label_chip: 'Example Project', idea_ticket: { ref: 'IDEAS-' + i, queue: 'IDEAS' } }));
    conversationsData = rows; archiveData = rows; archiveLoaded = true; archiveDataWindow = 'all';
    renderConversationList(rows);
  } };
` + marker);
const shots = process.env.CCC_SESSION_FAMILY_SCREENSHOTS;

async function open(browser, viewport) {
  const page = await browser.newPage();
  await page.setViewport(viewport);
  await page.evaluateOnNewDocument(theme => {
    localStorage.setItem('ccc-conv-list-collapsed', '0');
    localStorage.setItem('ccc-ui-mode', 'advanced');
    localStorage.setItem('ccc-theme', theme);
  }, viewport.theme || 'light');
  const store = { sections: {}, posts: [], fail: false };
  await page.setRequestInterception(true);
  page.on('request', async r => {
    const url = new URL(r.url());
    const json = (body, status = 200) => r.respond({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (r.isNavigationRequest()) return r.respond({ contentType: 'text/html', body: fs.readFileSync(require.resolve('../static/index.html'), 'utf8') });
    if (respondConversationAsset(r)) return;
    if (respondConversationAsset.respondPatchedApp(r, () => exposed)) return;
    if (/^\/static\/[\w.-]+\.(css|js)$/.test(url.pathname)) {
      const file = path.join(__dirname, '..', url.pathname);
      if (fs.existsSync(file)) return r.respond({ contentType: file.endsWith('.css') ? 'text/css' : 'application/javascript', body: fs.readFileSync(file, 'utf8') });
    }
    if (url.pathname === '/api/session-sections') {
      if (r.method() === 'POST') {
        if (store.fail) {
          // Long enough for the optimistic move to be seen first.
          await new Promise(resolve => setTimeout(resolve, 600));
          return json({ ok: false, error: 'disk full' }, 500);
        }
        const picks = JSON.parse(r.postData() ?? await r.fetchPostData()).sections;
        store.posts.push(picks);
        for (const [sid, section] of Object.entries(picks)) {
          if (section) store.sections[sid] = { section, at: Date.now() / 1000 }; else delete store.sections[sid];
        }
      }
      return json({ ok: true, sections: store.sections });
    }
    return json([]);
  });
  await page.goto('http://ccc-sections.test/', { waitUntil: 'load' });
  await page.waitForFunction(() => !!window.sectionTest);
  await page.waitForNetworkIdle({ idleTime: 200 });
  return { page, store };
}
const row = (section, n) => `[data-session-section="${section}"] .conv-item[data-session-id="topic-${n}"]`;
const strip = '.session-section-drop > span';
const centre = (page, selector) => page.$eval(selector, el => {
  const r = el.getBoundingClientRect();
  return [r.x + r.width / 2, r.y + r.height / 2];
});
// Headless Chrome stops sending dragover after a few plain mouse moves, so the
// held drag is steered with Chrome's drag command, which hit-tests the page too.
async function lift(page, selector) {
  page.drag ||= await page.createCDPSession();
  const [x, y] = await centre(page, selector);
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 6, y + 6, { steps: 3 });
  await page.waitForSelector(strip, { timeout: 5000 });
}
async function drag(page, type, x, y) {
  await page.drag.send('Input.dispatchDragEvent', { type, x, y,
    data: { items: [{ mimeType: 'text/plain', data: '' }], dragOperationsMask: 16 } });
}
async function hover(page, selector) {
  const [x, y] = await centre(page, selector);
  await drag(page, 'dragEnter', x, y);
  await drag(page, 'dragOver', x, y);
  return [x, y];
}
// The DOM moves optimistically, before the intercepted POST has even been
// read. Wait for the save before checking the store or closing the browser.
async function savedMove(page, gesture) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'POST' &&
      new URL(r.url()).pathname === '/api/session-sections'),
    gesture(),
  ]);
  assert.equal(response.status(), 200);
}
async function dropOn(page, selector) {
  const at = await hover(page, selector);
  await page.waitForSelector('.is-section-drop', { timeout: 5000 });
  if (shots) await page.screenshot({ path: shots + '/drag-' + Date.now() + '.png' });
  await savedMove(page, async () => {
    await drag(page, 'drop', ...at);
    await page.mouse.up();
  });
}

test('rows drag into On autopilot and back to Active', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const { page, store } = await open(browser, { width: 1440, height: 900 });
    await page.evaluate(() => sectionTest.seed());
    assert.equal(await page.$('[data-session-section="autopilot"]'), null);
    // The section does not exist yet, so the strip is the way in.
    const before = await centre(page, row('active', 0));
    await lift(page, row('active', 1));
    assert.deepEqual(await centre(page, row('active', 0)), before, 'the strip must not shift rows');
    await dropOn(page, strip);
    await page.waitForSelector(row('autopilot', 1));
    assert.equal(await page.$(strip), null);
    assert.deepEqual(store.posts.at(-1), { 'topic-1': 'autopilot' });
    assert.deepEqual(await page.$$eval('#convList [data-session-section]', els => els.map(el => el.dataset.sessionSection).slice(0, 2)),
      ['autopilot', 'active']);
    // Onto a row of the other section: moves, never attaches as a sub-session.
    await lift(page, row('active', 2));
    await dropOn(page, row('autopilot', 1));
    await page.waitForSelector(row('autopilot', 2));
    await lift(page, row('autopilot', 1));
    await dropOn(page, row('active', 0));
    await page.waitForSelector(row('active', 1));
    assert.deepEqual(store.posts.at(-1), { 'topic-1': '' }, 'Active is where it belongs, so the pick is dropped');
    assert.deepEqual(Object.keys(store.sections), ['topic-2']);
    // Within a section the existing sub-session gesture keeps working.
    await lift(page, row('active', 0));
    await hover(page, row('active', 1));
    await page.waitForSelector(row('active', 1) + '.drop-attach');
    assert.equal(await page.$('.is-section-drop'), null);
    await page.mouse.up();
    assert.equal(await page.$(strip), null);
    // A failed save puts the row back.
    store.fail = true;
    await page.evaluate(() => sectionTest.seed());
    await page.$eval(row('active', 0) + ' [data-role="move-section"]', el => el.click());
    await page.waitForSelector(row('autopilot', 0));
    await page.waitForSelector(row('active', 0));
  } finally { await browser.close(); }
});

test('the strip stays reachable from far down a long list, in the dark theme too', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const { page } = await open(browser, { width: 1440, height: 900, theme: 'dark' });
    await page.evaluate(() => sectionTest.seed(40));
    await page.$eval(row('active', 30), el => el.scrollIntoView({ block: 'center' }));
    await lift(page, row('active', 30));
    assert.equal(await page.$eval(strip, el => {
      const r = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    }), true);
    await dropOn(page, strip);
    await page.waitForSelector(row('autopilot', 30));
  } finally { await browser.close(); }
});

test('working rows offer Autopilot directly and reporting in the actions menu', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const { page, store } = await open(browser, { width: 1440, height: 900 });
    await page.evaluate(() => sectionTest.seed());
    const item = row('active', 1);
    assert.equal(await page.$(item + ' .conv-row-end > [data-role="report-decision"]'), null);
    await page.hover(item);
    await page.click(item + ' .conv-kebab-btn');
    await page.click(item + ' .conv-row-actions [data-role="report-decision"]');
    await page.waitForSelector('#rowReportNote', {visible: true});
    await page.click('[data-report-cancel]');
    await savedMove(page, () => page.click(item + ' .conv-row-end > .conv-autopilot-btn'));
    await page.waitForSelector(row('autopilot', 1));
    assert.deepEqual(store.posts, [{'topic-1': 'autopilot'}]);
  } finally { await browser.close(); }
});

test('the phone row sheet moves a session; project folders offer no move', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const { page } = await open(browser, { width: 390, height: 844, isMobile: true, hasTouch: true });
    await page.evaluate(() => { window.cccMobileNav.back(); sectionTest.seed(); });
    const more = async selector => {
      const [x, y] = await centre(page, selector);
      await page.touchscreen.touchStart(x + 60, y);
      for (let i = 1; i <= 6; i++) await page.touchscreen.touchMove(x + 60 - i * 15, y);
      await page.touchscreen.touchEnd();
      await page.waitForSelector('.conv-swipe-tray');
      await page.evaluate(() => [...document.querySelectorAll('.conv-swipe-tray button')].find(b => /More/.test(b.textContent)).click());
      await page.waitForSelector('.row-action-sheet');
      if (shots) { await new Promise(r => setTimeout(r, 400)); await page.screenshot({ path: shots + '/sheet-' + Date.now() + '.png' }); }
    };
    const pick = label => savedMove(page, () => page.evaluate(text => {
      const btn = [...document.querySelectorAll('.row-action-sheet button')].find(b => b.textContent.includes(text));
      btn.click();
    }, label));
    await savedMove(page, () => page.tap(row('active', 1) + ' .wa-line1 .conv-autopilot-btn'));
    await page.waitForSelector(row('autopilot', 1));
    await more(row('autopilot', 1));
    await pick('Move to Active');
    await page.waitForSelector(row('active', 1));
    await page.waitForFunction(() => !document.querySelector('.row-action-sheet'));
    await more(row('active', 1));
    await pick('Move to Autopilot');
    await page.waitForSelector(row('autopilot', 1));
    await page.waitForFunction(() => !document.querySelector('.row-action-sheet'));
    await more(row('autopilot', 1));
    await pick('Move to Active');
    await page.waitForSelector(row('active', 1));
    await page.evaluate(() => sectionTest.seed(3, 'project'));
    assert.ok(await page.$('#convList .conv-item[data-session-id="topic-1"]'));
    assert.equal(await page.$('#convList [data-role="move-section"]'), null);
  } finally { await browser.close(); }
});
