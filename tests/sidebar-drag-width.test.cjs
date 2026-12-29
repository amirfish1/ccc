'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');
const app = require('./legacy-dashboard-source.cjs');

function between(source, start, end) {
  const from = source.indexOf(start);
  const to = source.indexOf(end, from);
  assert.ok(from >= 0 && to > from);
  return source.slice(from, to);
}

const sidebarDrag = between(app, '// ── Sidebar resizer ──', '// ── Split resizer ──');
const views = readFileSync(require.resolve('../static/conversation-views.js'), 'utf8');
const sidebarFit = between(views, 'const RAIL_AUTO_HIDE_CONV_MIN', 'if ($statusRail && $statusRailResizer) {\n      const orderKey');

test('a desktop sidebar drag holds at mouseup and reload, adapting to smaller windows', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 1300, height: 800 });
    await page.setRequestInterception(true);
    page.on('request', request => request.respond({
      contentType: 'text/html',
      body: `<style>
        body { display: flex; margin: 0; height: 100vh; }
        .sidebar { width: 300px; min-width: 240px; flex: none; }
        #sidebarResizer { width: 6px; }
        .main { flex: 1; }
        #statusRail { width: 400px; }
        .status-rail-collapsed #statusRail { display: none; }
      </style>
      <body class="status-pos-right">
        <aside class="sidebar"></aside><div id="sidebarResizer"></div>
        <main class="main"><div class="conv-pane"><aside id="statusRail"></aside></div></main>
        <script>
          const $statusRail = document.querySelector('#statusRail');
          const $statusRailClose = null;
          const $statusRailRestore = null;
          const $statusRailResizer = null;
          const fileViewerPreviousRailWidth = null;
          const _savedStatusRailWidth = () => 400;
          const _setStatusRailCollapsed = collapsed => document.body.classList.toggle('status-rail-collapsed', collapsed);
          const _preserveReadersAcross = mutate => mutate();
          const preserveConvReadersAcross = _preserveReadersAcross;
          ${sidebarDrag}
          ${sidebarFit}
        </script>
      </body>`,
    }));
    await page.goto('http://sidebar-width.test/');
    const readWidth = () => page.$eval('.sidebar', el => el.getBoundingClientRect().width);
    const settleFit = () => page.evaluate(async () => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      window._cccFitStatusRailToWindow();
    });
    assert.equal(await readWidth(), 300);
    await page.mouse.move(303, 120);
    await page.mouse.down();
    await page.mouse.move(403, 120);
    assert.equal(await readWidth(), 400);
    await page.mouse.up();
    await settleFit();
    assert.equal(await readWidth(), 400);
    assert.equal(await page.evaluate(() => localStorage.getItem('ccc-sidebar-width')), '400');
    await page.reload();
    await settleFit();
    assert.equal(await readWidth(), 400);

    await page.setViewport({ width: 1200, height: 800 });
    await settleFit();
    assert.equal(await readWidth(), 300);
    await page.setViewport({ width: 1300, height: 800 });
    await settleFit();
    assert.equal(await readWidth(), 400);
  } finally {
    await browser.close();
  }
});

test('a sidebar drag that ends over an embedded app does not keep following the pointer', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 1300, height: 800 });
    await page.setRequestInterception(true);
    page.on('request', request => request.respond({
      contentType: 'text/html',
      body: `<style>
        body { display: flex; margin: 0; height: 100vh; }
        .sidebar { width: 300px; min-width: 240px; flex: none; }
        #sidebarResizer { width: 6px; }
        iframe { position: fixed; left: 520px; top: 0; width: 700px; height: 800px; border: 0; }
      </style>
      <body>
        <aside class="sidebar"></aside><div id="sidebarResizer"></div>
        <iframe src="about:blank"></iframe>
        <script>
          const preserveConvReadersAcross = mutate => mutate();
          ${sidebarDrag}
        </script>
      </body>`,
    }));
    await page.goto('http://sidebar-width.test/release');
    const readWidth = () => page.$eval('.sidebar', el => Math.round(el.getBoundingClientRect().width));
    assert.equal(await readWidth(), 300);
    await page.mouse.move(303, 80);
    await page.mouse.down();
    await page.mouse.move(420, 80);
    assert.equal(await readWidth(), 417);
    // Release over the iframe, the way a drag into "Back to CCC" ends.
    await page.mouse.move(700, 80);
    await page.mouse.up();
    const released = await readWidth();
    await page.mouse.move(303, 200);
    await page.mouse.move(460, 200);
    assert.equal(await readWidth(), released);
    assert.equal(await page.evaluate(() => document.body.classList.contains('resizing')), false);
    // A later move with the button up, including one the capture missed, stays put.
    await page.evaluate(() => {
      const el = document.getElementById('sidebarResizer');
      el.dispatchEvent(new PointerEvent('pointermove', {
        pointerId: 1, buttons: 0, clientX: 600, clientY: 200, bubbles: true, isPrimary: true,
      }));
    });
    assert.equal(await readWidth(), released);
  } finally {
    await browser.close();
  }
});

test('a side-by-side split fits the sidebar in one pass at either pane ratio', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 1800, height: 800 });
    await page.setContent(`<style>
      body, .conv-split { display: flex; margin: 0; }
      .sidebar { flex: none; width: 400px; }
      .conv-split { flex: 1; }
      #statusRail { width: 240px; }
      .status-rail-collapsed #statusRail { display: none; }
    </style>
    <body class="status-pos-right">
      <aside class="sidebar"></aside>
      <main class="conv-split" data-orientation="vertical">
        <div class="conv-pane" style="flex: .5 1 0"><aside id="statusRail"></aside></div>
        <div class="conv-pane" style="flex: .5 1 0"></div>
      </main>
    </body>`);
    const widths = await page.evaluate(source => {
      const $statusRail = document.querySelector('#statusRail');
      const $statusRailClose = null, $statusRailRestore = null, $statusRailResizer = null;
      const fileViewerPreviousRailWidth = null;
      const localStorage = { getItem: () => null };
      const _savedStatusRailWidth = () => 240;
      const _setStatusRailCollapsed = collapsed => document.body.classList.toggle('status-rail-collapsed', collapsed);
      const _preserveReadersAcross = mutate => mutate();
      eval(source);
      const fit = () => {
        window._cccFitStatusRailToWindow();
        return [document.querySelector('.sidebar').offsetWidth, $statusRail.offsetWidth];
      };
      const panes = document.querySelectorAll('.conv-pane');
      const results = [fit(), fit()];
      panes[0].style.flexGrow = '.6';
      panes[1].style.flexGrow = '.4';
      panes[1].append($statusRail);
      results.push(fit());
      // Even at the sidebar minimum the second pane has only 508px
      // beside the rail, below the 520px threshold for reopening.
      document.body.style.width = '2110px';
      results.push(fit());
      document.body.style.width = '2210px';
      results.push(fit(), fit());
      return results;
    }, sidebarFit);
    assert.deepEqual(widths, [[300, 240], [300, 240], [300, 0], [300, 0], [335, 240], [335, 240]]);
  } finally {
    await browser.close();
  }
});
