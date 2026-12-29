const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

test('short landscape sessions reclaim the nav and reader rows until Controls is tapped', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    const phone = {width: 812, height: 375, hasTouch: true, isMobile: true};
    await page.setViewport(phone);
    const html = fs.readFileSync(require.resolve('../static/index.html'), 'utf8');
    const [toggle] = html.match(/<label class="landscape-controls">[^]*?<\/label>/);
    await page.setContent(`<meta name="viewport" content="width=device-width,initial-scale=1">
      <body class="has-mobile-bottom-nav mobile-show-main">
        <nav class="mobile-bottom-nav">Navigation</nav>
        <main class="main">
          <div id="convToolbar"><span id="mobileConvTitle">Session</span>${toggle}</div>
          <div class="conv-pane is-active">
            <div class="conv-last-written">Time</div>
            <div class="conv-presentation-toolbar is-reader-only">Playback</div>
            <div id="convInputContext" class="conv-input-context" style="display:flex">Model</div>
          </div>
        </main>`);
    await page.addStyleTag({path: require.resolve('../static/app.css')});
    const { functionSource } = require('./conversation-source.cjs');
    await page.addScriptTag({content: functionSource('installLandscapeControls') + '\ninstallLandscapeControls();'});
    const layout = () => page.evaluate(() => ['.landscape-controls', '.mobile-bottom-nav',
      '.conv-last-written', '.conv-presentation-toolbar', '.conv-input-context']
      .map(selector => getComputedStyle(document.querySelector(selector)).display !== 'none'));
    const compact = [true, false, false, false, false];
    assert.deepEqual(await layout(), compact);
    assert.equal(await page.$eval('.main', el => el.offsetHeight), phone.height);
    await page.tap('.landscape-controls');
    assert.deepEqual(await layout(), [true, true, true, true, true]);
    await page.tap('.landscape-controls');
    assert.deepEqual(await layout(), compact);
    await page.$eval('#convInputContext', el => el.classList.add('is-new-session'));
    assert.deepEqual((await layout()).slice(0, 2), [false, true]);
    await page.$eval('#convInputContext', el => el.classList.remove('is-new-session'));
    assert.deepEqual(await layout(), compact);
    await page.setViewport({...phone, width: 375, height: 812});
    assert.deepEqual(await layout(), [false, true, true, true, true]);
    await page.setViewport(phone);
    await page.evaluate(() => document.body.classList.remove('mobile-show-main'));
    assert.deepEqual((await layout()).slice(0, 2), [false, true]);
  } finally {
    await browser.close();
  }
});
