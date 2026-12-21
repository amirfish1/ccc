const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const puppeteer = require('../require-puppeteer.js');
const {findChromePath} = require('../puppeteer-browser-config.js');
// Headless Chrome reports no hover pointer (and emulation is version-dependent),
// so switch the mouse-only rules on directly.
const css = fs.readFileSync(path.join(__dirname, '../static/app.css'), 'utf8')
  .replaceAll('@media (hover: hover)', '@media all');

// CCC-978: with a mouse, compact view hid each reply's time until hover.
test('reply times show without hover while action icons still wait for it', async () => {
  const browser = await puppeteer.launch({executablePath: findChromePath(), args: ['--no-sandbox']});
  try {
    const page = await browser.newPage();
    await page.setViewport({width: 1200, height: 800});
    for (const engine of ['claude', 'eve', 'codex']) {
      for (const compact of [false, true]) {
        await page.setContent(`<style>${css}</style><body class="${compact ? 'conv-compact' : ''}"><div class="conv-pane is-${engine}-session"><div class="conversations-view"><div class="event assistant"><span class="msg-ts">Yesterday · 14:31</span><span class="assistant-message-actions"><button class="assistant-message-action">C</button></span><div class="assistant-text"><p>Reply</p></div></div></div></div></body>`);
        await page.addStyleTag({content: '*{transition:none!important}'});
        await page.mouse.move(1190, 790);
        const seen = await page.evaluate(() => {
          const style = selector => getComputedStyle(document.querySelector(selector));
          return {
            display: style('.msg-ts').display,
            time: Number(style('.msg-ts').opacity),
            actions: Number(style('.assistant-message-actions').opacity),
          };
        });
        const where = `${engine} compact=${compact}`;
        assert.notEqual(seen.display, 'none', where);
        assert.ok(seen.time >= 0.5, `${where}: time opacity ${seen.time}`);
        if (compact) assert.equal(seen.actions, 0, `${where}: icons stay hover-only`);
      }
    }
  } finally {
    await browser.close();
  }
});
