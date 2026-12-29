const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

const app = require('./legacy-dashboard-source.cjs');
const css = fs.readFileSync(require.resolve('../static/app.css'), 'utf8');
const lightbox = app.slice(app.indexOf('  let _imgLightbox = null;'), app.indexOf('  // Inline-code paths in conversation messages'));
const coreNavigation = app.slice(app.indexOf('  function cccSwitchCoreApp(id, opts)'), app.indexOf('  // ── Simple-mode slim header'));
const image = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="2400" height="1200"><rect width="2400" height="1200" fill="#fff"/><text x="50" y="100" font-size="48">Image detail at actual size</text><text x="1300" y="900" font-size="48">Lower right detail</text></svg>');

test('Image viewer zooms and pans on phones and desktops, and resets for the next image', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({width: 390, height: 844, hasTouch: true});
    await page.setRequestInterception(true);
    // Fulfil only the page itself. Chrome 158+ also intercepts the video's
    // about:blank load, and fulfilling that with HTML wedges every later
    // DOM.* call (element handles, $eval) until protocolTimeout (CCC-717).
    page.on('request', req => /^https?:/.test(req.url()) ? req.respond({status: 200, contentType: 'text/html', body:
      `<meta name="viewport" content="width=device-width,initial-scale=1"><style>${css}</style>`}) : req.continue());
    await page.goto('http://ccc-image.test/');
    await page.addScriptTag({content: `function escapeAttr(s) { return s; }
      function isImeKey() { return false; }
      ${lightbox}`});
    const geometry = () => page.evaluate(() => {
      const stage = document.querySelector('.img-lightbox-stage');
      const img = stage.querySelector('img');
      return {width: img.getBoundingClientRect().width, height: img.getBoundingClientRect().height,
        stageWidth: stage.clientWidth, stageHeight: stage.clientHeight,
        scrollWidth: stage.scrollWidth, scrollHeight: stage.scrollHeight,
        scale: Number(img.dataset.scale)};
    });
    for (const width of [390, 1440]) {
      await page.setViewport({width, height: 844, hasTouch: true});
      await page.evaluate(src => openMediaLightbox(src, {title: 'wide-image.png'}), image);
      await page.waitForFunction(() => document.querySelector('.img-lightbox-stage img').dataset.scale);
      let fit = await geometry();
      assert.ok(fit.width <= fit.stageWidth && fit.height <= fit.stageHeight, JSON.stringify(fit));
      assert.equal(await page.$eval('[data-image-zoom="out"]', el => el.disabled), true);
      if (width === 390) {
        const client = await page.createCDPSession();
        const pinch = async (start, end) => {
          const send = (type, radius) => client.send('Input.dispatchTouchEvent', {
            type, touchPoints: radius ? [145 - radius, 145 + radius].map((x, id) => ({x, y: 480, id})) : [],
          });
          await send('touchStart', start);
          await send('touchMove', end);
          await send('touchEnd', 0);
        };
        const focus = () => page.$eval('.img-lightbox-stage img', img => {
          const rect = img.getBoundingClientRect();
          return (145 - rect.left) / rect.width;
        });
        const before = await focus();
        await pinch(40, 100);
        const enlarged = await geometry();
        assert.ok(Math.abs(enlarged.width / fit.width - 2.5) < 0.02, 'spread enlarges the image');
        assert.ok(Math.abs(await focus() - before) < 0.005, 'pinch keeps the detail under the fingers');
        assert.equal(await page.$eval('[data-image-zoom="actual"]', el => el.textContent),
          Math.round(enlarged.scale * 100) + '%');
        assert.equal(await page.evaluate(() => visualViewport.scale), 1);
        await pinch(110, 30);
        assert.ok(Math.abs((await geometry()).width - fit.width) < 1, 'pinch stops at fit');
      }
      await page.click('[data-image-zoom="in"]');
      assert.ok((await geometry()).width > fit.width, 'Zoom in enlarges');
      await page.click('[data-image-zoom="out"]');
      assert.ok(Math.abs((await geometry()).width - fit.width) < 1, 'Zoom out restores fit');
      await page.click('[data-image-zoom="actual"]');
      const actual = await geometry();
      assert.equal(actual.width, 2400);
      assert.equal(actual.height, 1200);
      assert.ok(actual.scrollWidth > actual.stageWidth && actual.scrollHeight > actual.stageHeight);
      await page.$eval('.img-lightbox-stage', el => {el.scrollLeft = 500; el.scrollTop = 300;});
      assert.ok(await page.$eval('.img-lightbox-stage', el => el.scrollLeft > 0 && el.scrollTop > 0), 'both axes pan');
      await page.click('.img-lightbox-stage img');
      assert.equal(await page.$eval('.img-lightbox', el => el.classList.contains('open')), true, 'image interaction keeps viewer open');
      if (process.env.IMAGE_ZOOM_SCREENSHOT_PREFIX) await page.screenshot({path: `${process.env.IMAGE_ZOOM_SCREENSHOT_PREFIX}-${width}.png`});
      await page.click('[data-image-zoom="fit"]');
      assert.ok(Math.abs((await geometry()).width - fit.width) < 1);
      await page.click('[data-image-zoom="in"]');
      await page.evaluate(src => openMediaLightbox(src, {title: 'next-image.png'}), image);
      await page.waitForFunction(() => document.querySelector('.img-lightbox-stage img').dataset.scale);
      assert.ok(Math.abs((await geometry()).width - fit.width) < 1, 'next image starts fitted');
    }
    await page.setViewport({width: 390, height: 700, hasTouch: true});
    // The viewer refits from the window resize event, which Chrome dispatches
    // on the next frame, so measuring right after setViewport races it.
    await page.waitForFunction(() => {
      const stage = document.querySelector('.img-lightbox-stage');
      const box = stage.querySelector('img').getBoundingClientRect();
      return box.width <= 390 && box.height <= stage.clientHeight;
    }, {timeout: 5000}).catch(() => {});
    const resized = await geometry();
    assert.ok(resized.width <= 390 && resized.height <= resized.stageHeight, 'fit follows resize: ' + JSON.stringify(resized));
    for (const kind of ['video', 'frame']) {
      await page.evaluate(kind => openMediaLightbox('about:blank', {kind}), kind);
      assert.equal(await page.$eval('.img-lightbox-zoom', el => el.hidden), true, `${kind} has no image controls`);
    }
    await page.click('[data-lightbox-close]');
    assert.equal(await page.$eval('.img-lightbox', el => el.classList.contains('open')), false);
  } finally { await browser.close(); }
});

test('Closing media consumes only its history entry and keeps the phone session open', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({width: 390, height: 844, hasTouch: true});
    await page.setRequestInterception(true);
    page.on('request', req => /^https?:/.test(req.url()) ? req.respond({status: 200, contentType: 'text/html', body:
      `<style>${css}</style><main id="session">Current session</main><textarea id="draft">Unsent draft</textarea>`}) : req.continue());
    await page.goto('http://ccc-image.test/');
    await page.addScriptTag({content: `
      function escapeAttr(s) { return s; }
      function isImeKey() { return false; }
      let _coreApp = 'sessions';
      const _sessionsDocumentTitle = 'CCC';
      function isMobile() { return true; }
      function mobileShowMain(on) { document.getElementById('session').hidden = !on; }
      ${lightbox}
      ${coreNavigation}
      window.historyEvents = 0;
      window.addEventListener('popstate', () => { window.historyEvents++; }, true);
      history.replaceState({cccCoreApp: 'sessions'}, '');
    `});
    for (const close of ['browser', 'toolbar', 'escape', 'backdrop']) {
      await page.evaluate(src => openMediaLightbox(src, {title: 'image.png'}), image);
      assert.equal(await page.evaluate(() => history.state.cccMediaLightbox), true);
      if (close === 'browser') await page.evaluate(() => history.back());
      if (close === 'toolbar') await page.click('[data-lightbox-close]');
      if (close === 'escape') await page.keyboard.press('Escape');
      if (close === 'backdrop') await page.$eval('.img-lightbox', el => el.click());
      await page.waitForFunction(() => !history.state?.cccMediaLightbox);
      assert.equal(await page.$eval('.img-lightbox', el => el.classList.contains('open')), false, close);
      assert.equal(await page.$eval('#session', el => el.hidden), false, `${close} keeps session visible`);
      assert.equal(await page.$eval('#draft', el => el.value), 'Unsent draft');
      assert.equal(await page.evaluate(() => window.historyEvents), 0, 'media popstate is consumed');
    }
    // Ordinary navigation still reaches the app handler after closing media.
    await page.evaluate(() => { history.pushState({cccCoreApp: 'queues'}, '', '/q2.html'); history.back(); });
    await page.waitForFunction(() => window.historyEvents === 1);
    assert.equal(await page.$eval('#session', el => el.hidden), true);
  } finally { await browser.close(); }
});
