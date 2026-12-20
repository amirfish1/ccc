// A scrolled phone Workers list must keep its position when the ticket rows
// are refreshed in place (CCC-967). On iOS WebKit, replacing the rows block's
// children with innerHTML moved the scrolled #convList to the top, even though
// the new rows were just as tall. Chrome keeps the position, so this test
// emulates the WebKit behavior: any innerHTML write inside #convList resets
// the list to scrollTop 0, as measured in the iOS Simulator.
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

const app = fs.readFileSync(require.resolve('../static/app.js'), 'utf8');
const slice = (from, to) => {
  const start = app.indexOf(from), end = app.indexOf(to, start);
  assert.ok(start >= 0 && end > start, 'missing source slice: ' + from);
  return app.slice(start, end);
};
const helper = slice('  function _swapKeepingAncestorScroll(', '  function _uxqRenderRecentWork(');
const recentWork = slice('  function _uxqRenderRecentWork(', '  function _uxqBindWorkingStrip(');

test('the in-place Workers refreshes go through the scroll-keeping swap', () => {
  assert.match(recentWork, /_swapKeepingAncestorScroll\(\$rows, \(\) => \{\s*\$rows\.innerHTML = html;/);
  assert.match(recentWork, /_swapKeepingAncestorScroll\(\$awaiting,/);
});

test('a scrolled list keeps its position through a WebKit-style reset on swap', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 390, height: 700, isMobile: true, hasTouch: true });
    await page.setContent('<html><body style="margin:0"><div id="convList" style="height:600px;overflow-y:auto;display:flex;flex-direction:column">'
      + '<div class="conv-archived-section"><div class="fq-recent-rows"></div></div></div></body></html>');
    const result = await page.evaluate((helperSource) => {
      // eslint-disable-next-line no-new-func
      const swap = new Function(helperSource + '\nreturn _swapKeepingAncestorScroll;')();
      const list = document.getElementById('convList');
      const rows = list.querySelector('.fq-recent-rows');
      const html = Array.from({ length: 120 }, (_, i) => '<div style="height:40px">Ticket ' + i + '</div>').join('');
      rows.innerHTML = html;
      // Emulate iOS WebKit: replacing a block inside the scrolled list moves
      // the list to the top in the same task.
      const desc = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
      Object.defineProperty(Element.prototype, 'innerHTML', {
        configurable: true,
        get() { return desc.get.call(this); },
        set(value) { desc.set.call(this, value); if (list.contains(this) && this !== list) list.scrollTop = 0; },
      });
      list.scrollTop = 900;
      const before = list.scrollTop;
      rows.innerHTML = html + '<!--plain-->';
      const plain = list.scrollTop;
      list.scrollTop = 900;
      swap(rows, () => { rows.innerHTML = html + '<!--kept-->'; });
      const kept = list.scrollTop;
      list.scrollTop = 0;
      let readsAtTop = 0;
      const top = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop');
      Object.defineProperty(list, 'scrollTop', { configurable: true,
        get() { readsAtTop++; return top.get.call(this); }, set(v) { top.set.call(this, v); } });
      swap(rows, () => { rows.innerHTML = html; });
      return { before, plain, kept, readsAtTop };
    }, helper);
    assert.equal(result.before, 900, 'fixture scrolls the list');
    assert.equal(result.plain, 0, 'the emulation resets a plain swap, as iOS did');
    assert.equal(result.kept, 900, 'the scroll-keeping swap restores the position before paint');
    assert.equal(result.readsAtTop, 1, 'an unscrolled list costs one read and no write');
  } finally { await browser.close(); }
});
