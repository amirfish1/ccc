const assert = require('node:assert/strict');
const { test } = require('node:test');
const puppeteer = require('../require-puppeteer.js');
const { findChromePath } = require('../puppeteer-browser-config.js');

test('first tap reaches the reply chip without inserting reactions before click', async () => {
  const browser = await puppeteer.launch({ executablePath: findChromePath(), args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: 375, height: 812, isMobile: true, hasTouch: true });
    await page.setContent(`<meta name="viewport" content="width=device-width">
      <div class="conv-pane" data-pane-id="p2">
        <div class="event assistant" data-jsonl-line="7">
          <div class="assistant-text"><p>Choose a reply</p>
            <div class="session-state-block"><span class="ssb-actions">
              <button class="ssb-action ssb-act-say" data-ssb-act="say" data-ssb-value="Include picture"><span>Send with picture</span></button>
            </span></div>
          </div>
        </div>
        <textarea></textarea>
      </div>`);
    for (const file of ['views', 'interactions']) {
      await page.addScriptTag({ path: require.resolve('../static/conversation-' + file + '.js') });
    }
    await page.evaluate(() => {
      const input = document.querySelector('textarea');
      window.sent = [];
      const state = {
        paneByPaneId: () => ({ conversationId: 'example' }),
        sessionIdByConv: {}, tapbackLoad: () => ({}), TAPBACK_EMOJI: { up: '+', down: '-' },
        composerInputForPane: () => input,
        sendToTerminal: id => sent.push([id, input.value]),
      };
      window.CCCConversationViews.createController({ state, helpers: {} }).installConversationView7();
      window.CCCConversationInteractions.createController({ state, helpers: {} }).installConversationInteraction67();
      document.addEventListener('mouseover', e => {
        if (e.target.closest('.ssb-action')) window.changedOnHover = !!document.querySelector('.tapback-bar');
      });
    });
    await page.tap('.ssb-action span');
    assert.deepEqual(await page.evaluate(() => sent), [['p2', 'Include picture']]);
    assert.equal(await page.evaluate(() => window.changedOnHover), false);
    await page.hover('p');
    assert.equal(await page.evaluate(() => document.querySelectorAll('.tapback-bar button').length), 2);
  } finally {
    await browser.close();
  }
});
