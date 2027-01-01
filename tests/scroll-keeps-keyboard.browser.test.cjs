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
 window.sendTest={seed(){
 window.CCCNavigation.setTab('sessions');
 currentConversation='send-test';
 currentSession={id:'send-test',source:'claude',cwd:'/workspace/example',cwdExists:true};
 conversationsData=[{id:'send-test',session_id:'send-test',source:'claude',is_live:true}];
 updateInputBar();
 }};
` + marker);

// Scrolling a conversation either way must not close the phone keyboard: that
// ends a dictation keyboard's recording. Dragging the composer down closes it.
async function openPhone(run) {
  const viewport = { width: 390, height: 844, isMobile: true, hasTouch: true };
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport(viewport);
    await page.evaluateOnNewDocument(() => {
      localStorage.setItem('ccc-ui-mode', 'advanced');
      localStorage.setItem('ccc-tour-done', '1');
      localStorage.setItem('ccc-engines-first-run-done', '1');
    });
    const sent = [];
    await page.setRequestInterception(true);
    page.on('request', r => {
      const url = new URL(r.url());
      if (r.isNavigationRequest()) return r.respond({ status: 200, contentType: 'text/html', body: fs.readFileSync(require.resolve('../static/index.html'), 'utf8') });
      if (respondConversationAsset(r)) return;
      if (url.pathname === '/static/app.js') return r.respond({ status: 200, contentType: 'application/javascript', body: exposed });
      if (url.pathname.startsWith('/static/')) {
        const file = path.join(__dirname, '..', url.pathname);
        if (fs.existsSync(file)) return r.respond({ status: 200, contentType: url.pathname.endsWith('.css') ? 'text/css' : 'application/javascript', body: fs.readFileSync(file, 'utf8') });
      }
      if (r.method() === 'POST') {
        sent.push(url.pathname);
        return r.respond({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, delivered: true }) });
      }
      return r.respond({ status: 200, contentType: 'application/json', body: '[]' });
    });
    await page.goto('http://ccc-send.test/', { waitUntil: 'load' });
    await page.waitForFunction(() => !!window.sendTest);
    await page.waitForNetworkIdle({ idleTime: 200 });
    await page.evaluate(() => sendTest.seed());
    return await run(page);
  } finally { await browser.close(); }
}

async function dragDown(page, x, y, step = 10) {
  await page.touchscreen.touchStart(x, y);
  for (let d = 10; d <= 80; d += 10) await page.touchscreen.touchMove(x, y + d * step / 10);
  await page.touchscreen.touchEnd();
}
const dragUp = (page, x, y) => dragDown(page, x, y, -10);
const focused = page => page.$eval('#convInput', el => document.activeElement === el);

test('scrolling keeps the keyboard and makes room; dragging the composer closes it', async () => {
  await openPhone(async page => {
    await page.evaluate(() => {
      document.body.classList.add('mobile-show-main');
      document.documentElement.classList.add('ccc-software-keyboard-open');
      document.getElementById('convInput').focus();
    });
    const reading = () => page.evaluate(() => ({
      on: document.documentElement.classList.contains('ccc-keyboard-reading'),
      toolbar: document.getElementById('convToolbar').getBoundingClientRect().height > 0,
      height: document.getElementById('conversationsView').getBoundingClientRect().height,
    }));
    const before = await reading();
    assert.equal(before.on, false);
    assert.equal(await focused(page), true, 'composer starts focused');
    const points = await page.evaluate(() => {
      const interactive = 'textarea, input, button, a, select, [contenteditable], [role="button"]';
      const bar = document.getElementById('convInput').closest('.conv-input-bar');
      const found = {};
      for (let y = innerHeight - 2; y > 0; y -= 3) for (let x = 2; x < innerWidth; x += 4) {
        const el = document.elementFromPoint(x, y);
        if (!el) continue;
        if (!found.chrome && bar.contains(el) && !el.closest(interactive)) found.chrome = [x, y];
        if (!found.transcript && y < innerHeight / 2 && el.closest('#conversationsView')) found.transcript = [x, y];
      }
      return found;
    });
    assert.ok(points.transcript && points.chrome, JSON.stringify(points));
    await dragUp(page, ...points.transcript);
    assert.equal(await focused(page), true, 'dragging up keeps focus');
    const during = await reading();
    assert.equal(during.on, true, 'scrolling enters reading');
    assert.equal(during.toolbar, false, 'title bar hidden');
    assert.ok(during.height > before.height, JSON.stringify([before, during]));
    const [x, y] = await page.$eval('#convInput', el => { const r = el.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; });
    await page.touchscreen.tap(x, y);
    assert.equal((await reading()).on, false, 'tapping the draft restores the bars');
    assert.equal(await focused(page), true, 'and keeps the keyboard');
    await dragDown(page, ...points.chrome);
    assert.equal(await focused(page), false, 'composer drag drops focus');
    await page.evaluate(() => document.getElementById('convInput').focus());
    // Finger down is how older messages are read, possibly mid-dictation with
    // the draft still empty.
    await dragDown(page, ...points.transcript);
    assert.equal(await focused(page), true, 'dragging the transcript down keeps the keyboard');
    assert.equal((await reading()).on, true, 'and makes room to read');
    // While reading back, the one-line draft itself is the handle.
    const [dx, dy] = await page.$eval('#convInput', el => { const r = el.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; });
    await dragDown(page, dx, dy);
    assert.equal(await focused(page), false, 'dragging the draft closes the keyboard');
    assert.equal((await reading()).on, false, 'and restores the bars');
  });
});
