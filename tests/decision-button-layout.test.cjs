const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

test('phone decisions wrap long labels below the prompt without a pop-out', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    for (const width of [320, 390]) {
      await page.setViewport({ width, height: 844, isMobile: true, hasTouch: true });
      await page.setContent(`<meta name="viewport" content="width=device-width,initial-scale=1"><style>${fs.readFileSync('static/app.css', 'utf8')}
        body { display:block; } #convList { width:${width - 32}px; }
        .conv-item { padding:0; } #convList#convList .conv-item .conv-main-row { display:flex!important; width:100%; }
        </style><div id="convList"><div class="conv-item"><div class="conv-main-row has-inline-step">
        <div class="conv-outcome is-inline is-next is-next-step">
          <span class="conv-outcome-step" data-label="Decide">Restore the earlier session, or leave it archived.</span>
          <span class="conv-quick-action-slot is-decision"><button class="conv-quick-action">Leave the earlier session archived and keep all existing work</button><button class="conv-quick-action">Unarchive it</button></span>
          <button class="conv-row-popout" aria-label="Pop out session">↗</button>
        </div></div></div></div>`);
      const layout = await page.evaluate(() => {
        const prompt = document.querySelector('.conv-outcome-step').getBoundingClientRect();
        const slot = document.querySelector('.conv-quick-action-slot').getBoundingClientRect();
        return { promptBottom: prompt.bottom, buttonsTop: slot.top,
          buttons: [...document.querySelectorAll('.conv-quick-action')].map(button => ({
            text: button.textContent, width: button.clientWidth, contentWidth: button.scrollWidth,
            right: button.getBoundingClientRect().right, visible: !!button.getClientRects().length,
          })), viewport: innerWidth };
      });
      assert.equal(await page.$eval('.conv-row-popout',el=>getComputedStyle(el).display), 'none', 'phone decisions omit the pop-out');
      if (process.env.CCC_ROW_SCREENSHOT && width === 390) await page.screenshot({path:process.env.CCC_ROW_SCREENSHOT});
      assert.ok(layout.buttonsTop >= layout.promptBottom - 1, 'choices belong below the prompt');
      assert.deepEqual(layout.buttons.map(button => button.text), ['Leave the earlier session archived and keep all existing work', 'Unarchive it']);
      for (const button of layout.buttons) {
        assert.ok(button.visible && button.width > 0);
        assert.ok(button.contentWidth <= button.width + 1, `${button.text} must be fully readable at ${width}px`);
        assert.ok(button.right <= layout.viewport, 'button must stay inside the phone viewport');
      }
    }
  } finally { await browser.close(); }
});

test('desktop child decisions escape the compact summary column', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 1440, height: 900 });
    for (const width of [300, 460, 780]) {
      await page.setContent(`<style>${fs.readFileSync('static/app.css', 'utf8')}
        body { display:block; } #convList { width:${width}px; }
        </style><div id="convList"><div class="conv-item is-current-child-row"><div class="conv-main-row has-inline-step">
        <span class="conv-title">Build claim this pending work</span>
        <div class="conv-outcome is-inline is-next is-next-step">
          <span class="conv-outcome-step" data-label="Decide">Approve this row, decline this row, or keep it pending.</span>
          <span class="conv-quick-action-slot is-decision"><button class="conv-quick-action">Approve row</button><button class="conv-quick-action">Decline row</button></span>
          <button class="conv-row-popout" aria-label="Pop out session">↗</button>
        </div><span class="conv-meta-col"></span><span class="conv-pct-badge">14%</span><span class="conv-row-end">8m</span>
        </div></div></div>`);
      const layout = await page.evaluate(() => {
        const rect = selector => document.querySelector(selector).getBoundingClientRect().toJSON();
        return { title: rect('.conv-title'), outcome: rect('.conv-outcome'), row: rect('.conv-main-row'),
          buttons: [...document.querySelectorAll('.conv-quick-action')].map(b => ({
            ...b.getBoundingClientRect().toJSON(), contentWidth:b.scrollWidth, clientWidth:b.clientWidth,
          })),
          popout: rect('.conv-row-popout') };
      });
      assert.ok(layout.outcome.top >= layout.title.bottom, 'decision belongs below the child title');
      assert.ok(layout.outcome.width >= layout.row.width - 1, 'decision uses the full child row');
      for (const button of layout.buttons) {
        assert.ok(button.width > 0 && button.height <= 32 && button.contentWidth <= button.clientWidth + 1,
          'short labels stay on one fully readable line');
        assert.ok(button.right <= layout.row.right + 1, 'choices stay inside the row');
      }
      assert.ok(layout.popout.top < layout.outcome.bottom, 'pop-out remains in the decision area');
    }
  } finally { await browser.close(); }
});

test('a lone child row keeps its reply button and parent link whole on one line', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 1440, height: 900 });
    for (const width of [320, 408, 640]) for (const theme of ['dark', 'light']) {
      await page.setContent(`<html data-theme="${theme}"><style>${fs.readFileSync('static/app.css', 'utf8')}
        body { display:block; } #convList { width:${width}px; }
        </style><div id="convList"><div class="conv-item is-current-child-row"><div class="conv-main-row has-inline-step">
        <span class="conv-title">Diagnose, improve, and verify the example report</span>
        <div class="conv-outcome is-inline is-next is-next-step">
          <span class="conv-outcome-step" data-label="Plan">Carry out the pending work once the earlier step has finished.</span>
          <span class="conv-quick-action-slot"><button class="conv-quick-action">Continue work</button></span>
          <button class="conv-row-popout" aria-label="Pop out session">↗</button>
        </div><span class="conv-meta-col"><button type="button" class="conv-family-link" data-parent-sid="origin" title="Open the session that spawned this lane">Open parent</button></span>
        <span class="conv-row-end"><span class="conv-rel">8m</span><span class="conv-row-hover-slot"><button class="conv-kebab-btn"></button></span></span></div></div></div></html>`);
      const before = await page.$eval('.conv-family-link', el => el.getBoundingClientRect().left);
      await page.focus('.conv-family-link');
      assert.equal(await page.$eval('.conv-family-link', el => el.getBoundingClientRect().left), before,
        `pressing the parent link must not move it at ${width}px (${theme})`);
      const layout = await page.evaluate(() => {
        const rect = selector => document.querySelector(selector).getBoundingClientRect().toJSON();
        const hit = selector => {
          const r = rect(selector);
          return !!document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)?.closest(selector);
        };
        const pill = document.querySelector('.conv-quick-action');
        return { row: rect('.conv-item'), title: rect('.conv-title'), outcome: rect('.conv-outcome'), pill: rect('.conv-quick-action'),
          pillText: [pill.scrollWidth, pill.clientWidth], meta: rect('.conv-meta-col'), parent: rect('.conv-family-link'),
          parentHit: hit('.conv-family-link'), pillHit: hit('.conv-quick-action') };
      });
      const at = ` at ${width}px (${theme})`;
      assert.ok(layout.row.height <= 32, `the row is ${layout.row.height}px, not one line` + at);
      assert.ok(layout.pill.right <= layout.outcome.right + 1 && layout.pillText[0] <= layout.pillText[1] + 1, 'the reply label is cut off' + at);
      assert.ok(layout.parent.right <= layout.meta.right + 1 && layout.parent.height <= 24, 'the parent link is cut off' + at);
      assert.ok(layout.title.width >= (width === 320 ? 50 : 120), 'the title keeps readable room' + at);
      assert.ok(layout.parentHit && layout.pillHit, 'both controls stay clickable' + at);
    }
    const node = await (await page.$('.conv-family-link')).evaluate(el => el.textContent);
    assert.equal(node, 'Open parent', 'the icon keeps its words for screen readers');
  } finally { await browser.close(); }
});
