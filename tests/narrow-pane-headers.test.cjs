const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

test('split session and preview headers fit narrow desktop columns', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 1440, height: 800 });
    const read = name => fs.readFileSync(require.resolve('../static/' + name), 'utf8');
    const html = read('index.html');
    const fragment = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));
    await page.setContent(`
      <div id="convSplit" class="conv-split" data-orientation="vertical" style="display:flex">
        <div class="conv-pane is-active" style="flex:none;width:323px">
          ${fragment('<div class="conv-pane-header"', '<!-- Client-only transcript')}
        </div>
        <div style="width:298px">
          ${fragment('<div class="file-viewer-header"', '<form class="file-viewer-address"')}
        </div>
      </div>`);
    for (const file of ['app.css', 'workspace-pane-order.css']) await page.addStyleTag({ content: read(file) });
    await page.evaluate(() => {
      const get = selector => document.querySelector(selector);
      get('.conv-pane-category').innerHTML = '<span class="conv-pane-cat-icon">C</span>';
      Object.assign(get('.conv-pane-ticket'), { hidden: false, textContent: 'BUG-527' });
      Object.assign(get('.conv-pane-session-id'), { hidden: false, textContent: '(12345678)' });
      get('.conv-pane-close').style.display = '';
      get('.conv-pane-title').textContent = 'Investigate cancelled hosting subscription and document recovery options and next steps';
      get('#fileViewerFullscreenBtn').hidden = false;
      get('.file-viewer-title').textContent = 'Web preview';
      get('.file-viewer-filename').textContent = 'View the complete example document';
      get('.file-viewer-title-group').insertAdjacentHTML('afterend',
        '<button class="file-viewer-refresh workspace-swap-panes">Swap panes</button>');
    });
    const measure = () => page.evaluate(() => {
      const box = selector => document.querySelector(selector).getBoundingClientRect();
      return {
        width: box('.conv-pane-title').width,
        height: box('.conv-pane-header').height,
        previewFits: document.querySelector('.file-viewer-title').scrollWidth <= box('.file-viewer-title').width + 1,
        ticketFits: document.querySelector('.conv-pane-ticket').scrollWidth <= document.querySelector('.conv-pane-ticket').clientWidth,
        controlsFit: ['.conv-pane-header', '.file-viewer-header'].every(selector =>
          [...document.querySelector(selector).children].every(el => el.getBoundingClientRect().right <= box(selector).right + 1)),
      };
    });
    const collapsed = await measure();
    await page.$eval('.conv-pane-title', el => el.classList.add('is-expanded'));
    const expanded = await measure();
    assert.ok(collapsed.width >= 140 && collapsed.height < 100, JSON.stringify(collapsed));
    assert.ok(expanded.width >= 250 && expanded.height > collapsed.height && expanded.height < 200, JSON.stringify(expanded));
    assert.ok(expanded.previewFits && expanded.ticketFits && expanded.controlsFit);
    await page.$eval('.conv-pane', el => el.style.width = '850px');
    await page.$eval('.conv-pane-title', el => el.classList.remove('is-expanded'));
    assert.ok((await measure()).height < 60);
  } finally {
    await browser.close();
  }
});
