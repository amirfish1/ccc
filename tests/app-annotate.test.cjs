const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

const root = path.resolve(__dirname, '..');
const annotateJs = fs.readFileSync(path.join(root, 'static/app-annotate.js'), 'utf8');

const fixture = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Annotate fixture</title><style>
body{margin:0;font-family:system-ui,sans-serif;background:#f6f7f9;color:#17202a}main{max-width:820px;margin:0 auto;padding:28px}.tabs{display:flex;gap:8px;margin-bottom:18px}.tabs button{padding:10px 14px}.card{padding:18px;border:1px solid #ccd3dd;border-radius:12px;background:white}.primary{min-height:42px;padding:0 16px;border:0;border-radius:8px;background:#1663d9;color:white;font-weight:700}.ccck-frames{position:fixed;right:12px;bottom:12px;width:330px;height:160px}.ccck-frames iframe{width:100%;height:100%;border:1px solid #999;background:white}#convInput{width:95%;height:100px}
</style><script src="/static/app-annotate.js" defer></script></head><body><main>
<h1>Operations dashboard</h1>
<div class="tabs" role="tablist"><button role="tab" aria-selected="true">Details</button><button role="tab" aria-selected="false">History</button></div>
<details open><summary>Open payment item</summary><p>details body</p></details>
<section class="card" id="card" data-row-name="Alpha row"><h2>Client card</h2><p>Supporting copy</p><span class="action-wrap"><button class="primary" data-testid="save-main" onclick="window.fixtureClicks=(window.fixtureClicks||0)+1">Save changes for this important workflow</button></span><button data-testid="long-copy">This button has deliberately long visible copy that must be clipped before it reaches the composer text field</button></section>
<div class="ccck-frames"><iframe title="composer fixture" src="/frame.html"></iframe></div>
</main></body></html>`;

const frameFixture = '<!doctype html><html><body><textarea id="convInput" aria-label="composer"></textarea></body></html>';
const parentFixture = `<!doctype html><html><body><textarea id="convInput" aria-label="parent composer"></textarea><iframe title="app fixture" src="/?noframe=1" style="width:800px;height:600px;border:0"></iframe><script>window.cccWorkspaceContext=()=>({input:document.getElementById('convInput')});</script></body></html>`;

let server;
let browser;
let baseUrl;
let posts;
let uploads;

test.before(async () => {
  posts = [];
  uploads = [];
  server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://fixture.test');
    if (req.method === 'POST') {
      posts.push(url.pathname);
      if (url.pathname === '/api/upload-image') {
        const chunks = [];
        req.on('data', (chunk) => chunks.push(chunk));
        req.on('end', () => {
          uploads.push(Buffer.concat(chunks));
          res.writeHead(200, { 'content-type': 'application/json' });
          res.end(JSON.stringify({ ok: true, path: '/tmp/ccc-annotate-shot.png', name: 'ccc-annotate-shot.png' }));
        });
        return;
      }
      res.writeHead(404).end();
      return;
    }
    if (url.pathname === '/static/app-kit.js') {
      res.writeHead(200, { 'content-type': 'application/javascript' });
      return res.end(fs.readFileSync(path.join(root, 'static/app-kit.js')));
    }
    if (url.pathname === '/static/app-annotate.js') {
      res.writeHead(200, { 'content-type': 'application/javascript' });
      res.end(annotateJs);
    } else if (url.pathname === '/frame.html') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(frameFixture);
    } else if (url.pathname === '/parent') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(parentFixture);
    } else if (url.pathname === '/') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(url.searchParams.has('noframe') ? fixture.replace(/<div class="ccck-frames">[\s\S]*?<\/iframe><\/div>/, '') : fixture);
    } else {
      res.writeHead(404).end();
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  baseUrl = `http://127.0.0.1:${server.address().port}`;
  browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
});

test.after(async () => {
  if (browser) await browser.close();
  if (server) server.close();
});

test('annotate mode blocks page clicks, collects two notes and inserts blocks without sending', async (t) => {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.setViewport({ width: 900, height: 700 });
  await page.goto(baseUrl + '/', { waitUntil: 'networkidle0' });
  await page.waitForSelector('.ccca-launch');
  await page.click('.ccca-launch');
  await page.waitForSelector('.ccca-overlay');

  await page.click('[data-testid="save-main"]');
  await page.waitForSelector('.ccca-editor textarea');
  assert.equal(await page.evaluate(() => window.fixtureClicks || 0), 0, 'page button must not fire');
  assert.match(await page.$eval('.ccca-target', (node) => node.textContent), /\[data-testid="save-main"\]/);

  await page.type('.ccca-editor textarea', 'First note: this action needs a clearer label.');
  await page.click('.ccca-editor [data-act=parent]');
  await page.waitForFunction(() => document.querySelector('.ccca-target')?.textContent === '#card');
  assert.equal(await page.$eval('.ccca-editor textarea', (node) => node.value), 'First note: this action needs a clearer label.');
  await page.click('.ccca-editor [data-act=save]');
  await page.waitForFunction(() => !document.querySelector('.ccca-editor'));
  await page.waitForFunction(() => document.querySelector('[data-k=count]')?.textContent === '1 note');

  await page.click('[data-testid="save-main"]');
  await page.waitForSelector('.ccca-editor textarea');
  await page.type('.ccca-editor textarea', 'Second note: include a cropped visual.');
  await page.click('.ccca-editor input[type=checkbox]');
  await page.click('.ccca-editor [data-act=save]');
  await page.waitForFunction(() => !document.querySelector('.ccca-editor'));
  await page.waitForFunction(() => document.querySelector('[data-k=count]')?.textContent === '2 notes');

  await page.click('[data-testid="long-copy"]');
  await page.waitForSelector('.ccca-editor textarea');
  await page.type('.ccca-editor textarea', 'Third note: long text is clipped.');
  await page.click('.ccca-editor [data-act=save]');
  await page.waitForFunction(() => document.querySelector('[data-k=count]')?.textContent === '3 notes');

  await page.click('.ccca-hud [data-act=insert]');
  await page.waitForFunction(() => {
    const frame = document.querySelector('.ccck-frames iframe');
    const box = frame && frame.contentDocument && frame.contentDocument.getElementById('convInput');
    return box && box.value.includes('3) comment:');
  });
  const inserted = await page.evaluate(() => document.querySelector('.ccck-frames iframe').contentDocument.getElementById('convInput').value);
  assert.equal((inserted.match(/^Page: /gm) || []).length, 1);
  assert.match(inserted, /1\) comment: First note: this action needs a clearer label\./);
  assert.match(inserted, /el: #card/);
  assert.match(inserted, /in: Client card › Alpha row/);
  assert.match(inserted, /2\) comment: Second note: include a cropped visual\./);
  assert.match(inserted, /el: \[data-testid="save-main"\]/);
  assert.match(inserted, /text: Save changes for this important workflow/);
  assert.match(inserted, /state: tab: Details; open: Open payment item; viewport: 900×700/);
  assert.match(inserted, /3\) comment: Third note: long text is clipped\./);
  const thirdComment = inserted.split('\n').findIndex((line) => line.startsWith('3) comment:'));
  const longText = inserted.split('\n')[thirdComment + 2].replace(/^   text: /, '');
  assert.equal(longText.length, 80);
  assert.match(longText, /…$/);
  assert.equal((inserted.match(/^   screenshot: /gm) || []).length, 1);
  assert.match(inserted, /screenshot: \/tmp\/ccc-annotate-shot\.png/);
  assert.equal(await page.evaluate(() => window.fixtureClicks || 0), 0, 'annotation taps never reach page controls');
  assert.equal(await page.evaluate(() => document.querySelector('.ccca-overlay')), null, 'annotate mode exits after insertion');
  assert.deepEqual(errors, []);
  assert.deepEqual(posts, ['/api/upload-image'], 'only the optional local screenshot upload is posted');
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].subarray(0, 8).toString('hex'), '89504e470d0a1a0a', 'cropped capture is a real PNG');
  assert.ok(uploads[0].length > 500, 'cropped capture has image bytes');
  assert.equal(await page.evaluate(() => sessionStorage.getItem('ccc-app-annotate-notes:/')), null);
  await page.screenshot({ path: path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'ccc-annotate-')), 'annotate.png'), fullPage: true });
  await page.close();
});

test('a framed app falls back to the parent session composer', async () => {
  posts.length = 0;
  uploads.length = 0;
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.setViewport({ width: 1000, height: 760 });
  await page.goto(baseUrl + '/parent', { waitUntil: 'networkidle0' });
  const child = page.frames().find((frame) => frame.url() === baseUrl + '/?noframe=1');
  assert.ok(child, 'child app frame');
  await child.waitForSelector('.ccca-launch');
  await child.click('.ccca-launch');
  await child.click('[data-testid="save-main"]');
  await child.waitForSelector('.ccca-editor textarea');
  await child.type('.ccca-editor textarea', 'Use the already open session draft.');
  await child.click('.ccca-editor [data-act=save]');
  await child.waitForFunction(() => !document.querySelector('.ccca-editor'));
  await child.click('.ccca-hud [data-act=insert]');
  await page.waitForFunction(() => document.getElementById('convInput').value.includes('Use the already open session draft.'));
  const value = await page.$eval('#convInput', (node) => node.value);
  assert.match(value, /^Page: http:\/\/127\.0\.0\.1:\d+\/\?noframe=1/m);
  assert.match(value, /1\) comment: Use the already open session draft\./);
  assert.deepEqual(posts, []);
  assert.deepEqual(errors, []);
  await page.close();
});


test('app shell docks Annotate above the panes in either script order', async () => {
  for (const kitFirst of [true, false]) {
    const page = await browser.newPage();
    try {
      await page.setViewport({ width: 1100, height: 800 });
      await page.goto(baseUrl + '/frame.html');
      const kit = '<script src="/static/app-kit.js" data-app="sample" defer></script>';
      const annotate = '<script src="/static/app-annotate.js" defer></script>';
      await page.setContent('<title>Sample</title>' + (kitFirst ? kit + annotate : annotate + kit)
        + '<main>App content</main>');
      const button = '.ccck-app-tools > .ccca-launch';
      await page.waitForSelector(button, { visible: true, timeout: 3000 });
      assert.equal(await page.evaluate(() => document.querySelectorAll('.ccca-launch').length), 1);
      assert.ok(await page.$eval(button, el => el.getBoundingClientRect().bottom <=
        document.querySelector('.ccck-side').getBoundingClientRect().top));
      await page.click(button);
      await page.waitForSelector('.ccca-hud', { visible: true });
      await page.keyboard.press('Escape');
      await page.setViewport({ width: 390, height: 800 });
      await page.waitForSelector('.ccck-action-menu .ccca-launch');
      await page.click('.ccck-actions-toggle');
      await page.click('.ccck-action-menu .ccca-launch');
      assert.equal(await page.evaluate(() => window.CCCAppAnnotate.isActive()), true);
    } finally {
      await page.close();
    }
  }
});
