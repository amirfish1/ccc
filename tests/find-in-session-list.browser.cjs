// SMALL-BUGS-151: the header's "Find in session list" button.
// Self-contained: boots the real index.html from disk; every request is
// intercepted, so no dashboard server is needed.  node tests/<this file>
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');
const root = path.resolve(__dirname, '..');
const origin = 'http://ccc.test';
const now = Math.floor(Date.now() / 1000);
const row = (n, extra) => {
  const id = `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
  return { id, session_id: id, source: 'interactive', display_name: 'Fixture session ' + n,
    first_message: 'Fixture session ' + n, last_interacted: now - n * 60, modified: now - n * 60,
    folder_path: '/tmp/fixture', folder_label: 'fixture', ...extra };
};
const rows = Array.from({ length: 40 }, (_, i) => row(i + 1));
// Three same-titled neighbours fold into one collapsible repeat group.
for (const i of [33, 34, 35]) Object.assign(rows[i], { display_name: 'Nightly check', first_message: 'Nightly check' });
const target = rows[34];

async function openDashboard(browser, viewport) {
  const page = await browser.newPage();
  await page.setViewport(viewport);
  await page.evaluateOnNewDocument(() => {
    localStorage.setItem('ccc-tour-done', '1');
    localStorage.setItem('ccc-engines-first-run-done', '1');
    localStorage.setItem('ccc-ui-mode', 'advanced');
    window.EventSource = class { addEventListener() {} removeEventListener() {} close() {} };
  });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.setRequestInterception(true);
  page.on('request', request => {
    const url = new URL(request.url());
    const name = url.pathname === '/' ? '/static/index.html' : url.pathname;
    if (url.origin === origin && name.startsWith('/static/')) {
      const file = path.join(root, name);
      if (!fs.existsSync(file)) return request.respond({ status: 404, body: '' });
      const type = { '.html': 'text/html', '.css': 'text/css', '.js': 'application/javascript', '.svg': 'image/svg+xml' }[path.extname(file)];
      return request.respond({ contentType: type || 'application/octet-stream', body: fs.readFileSync(file) });
    }
    let data = {};
    if (url.pathname === '/api/conversations/list' || url.pathname === '/api/sessions') data = url.pathname === '/api/sessions' ? rows : { conversations: rows };
    else if (/\/events|\/conversation\//.test(url.pathname)) data = { events: [] };
    request.respond({ contentType: 'application/json', body: JSON.stringify(data) });
  });
  await page.goto(origin + '/', { waitUntil: 'domcontentloaded' });
  return { page, errors };
}

const rowSelector = `#convList .conv-item[data-id="${target.id}"]`;
const inView = selector => {
  const el = document.querySelector(selector);
  if (!el || !el.getClientRects().length) return false;
  const box = el.getBoundingClientRect();
  return box.top >= 0 && box.bottom <= innerHeight && box.left >= 0 && box.right <= innerWidth;
};

(async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    for (const [label, viewport, button] of [
      ['desktop', { width: 1440, height: 800 }, '.conv-pane-locate'],
      ['phone', { width: 390, height: 844, isMobile: true, hasTouch: true }, '.mobile-conv-locate'],
    ]) {
      const { page, errors } = await openDashboard(browser, viewport);
      await page.waitForSelector(rowSelector);
      await page.$eval(rowSelector, el => { el.scrollIntoView(); el.click(); });
      await page.waitForFunction(s => document.querySelector(s)?.getClientRects().length, { timeout: 15000 }, button);
      // The phone panel slides in, so press only once the button is under the pointer.
      const press = async () => {
        await page.waitForFunction(s => {
          const el = document.querySelector(s), box = el?.getBoundingClientRect();
          return !!box?.width && el.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
        }, { polling: 100 }, button);
        await new Promise(resolve => setTimeout(resolve, 500));
        if (viewport.hasTouch) await page.tap(button); else await page.click(button);
      };
      // Collapsed group: fold the group holding the open session, then find it.
      const toggle = '#convList [data-role="repeat-row-group"] [data-role="repeat-row-group-toggle"]';
      await page.waitForSelector(toggle);
      // A repaint reopens the open session's group, so fold and check in one step.
      await page.waitForFunction((button, s) => {
        const el = document.querySelector(button);
        if (el?.getAttribute('aria-expanded') === 'true') el.click();
        return !document.querySelector(s)?.getClientRects().length;
      }, { polling: 250 }, toggle, rowSelector);
      await page.$eval('#convList', el => { el.scrollTop = 0; });
      await press();
      await page.waitForSelector(rowSelector + '.session-locate-highlight', { visible: true });
      await page.waitForFunction(inView, {}, rowSelector);
      await page.waitForSelector(rowSelector + ':not(.session-locate-highlight)');
      // On a phone the list now covers the session, so open it again.
      await page.$eval(rowSelector, el => el.click());
      // Hide the row behind a filter and move the list away from it.
      await page.evaluate(() => {
        const search = document.getElementById('convSearch');
        search.value = 'no such session';
        search.dispatchEvent(new Event('input', { bubbles: true }));
        document.getElementById('convList').scrollTop = 0;
      });
      await page.waitForFunction(s => !document.querySelector(s)?.getClientRects().length, {}, rowSelector);
      await press();
      await page.waitForSelector(rowSelector + '.session-locate-highlight', { visible: true });
      await page.waitForFunction(inView, {}, rowSelector);
      assert.deepEqual(errors, [], label);
      console.log('PASS', label);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
