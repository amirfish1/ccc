// CCC-1030: an open row menu survives background repaints and transcript
// scrolling, and a held repaint lands once the menu closes.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const {findChromePath} = require('../puppeteer-browser-config.js');

const read = name => fs.readFileSync(require.resolve('../static/' + name), 'utf8');
const core = read('conversation-core.js'), app = read('app.js'), menu = read('conversation-interactions.js');
const between = (source, from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, 'missing source slice: ' + from);
  return source.slice(start, end);
};
const fn = (source, name) => between(source, '  function ' + name + '(', '\n  }\n') + '\n  }\n';
// The real guards at the top of each renderer, then a stand-in repaint.
const renderer = (name, end) => between(app, '  function ' + name + '(', end) + '\n paint(); }\n';

const script = `
  const sharedState = window.S = { _sidebarRenderPendingWhilePaused: false, _sidebarLifecycleRenderPending: false,
    _sidebarRenderRaf: 0, _archiveAllInflight: new Map(), _convRowActionHoverUntil: 0, isImeKey: () => false };
  const hostServices = { renderSidebar: (rows, opts) => renderSidebar(rows, opts) };
  const pendingSpawns = new Map(); let _renameInProgress = false, _archiveRenderDeferredForApp = false;
  let _sidebarRenderPendingWhilePaused = false;
  const _dashboardCoveredByApp = () => false, deferSidebarRenderIfDragging = () => false,
    shouldPauseSidebarRender = () => false, shouldPausePeriodicUiWork = () => false,
    isConversationListScrollActive = () => false, _readAloudThrottlesSidebar = () => false,
    renderTodayTray = () => {}, renderConversationGoalStrip = () => {}, activePaneId = () => '',
    currentConversationRow = () => null;
  window.paints = 0;
  const row = id => '<div class="conv-item" data-id="' + id + '"><div class="conv-main-row"><span class="conv-title">' + id + '</span>'
    + '<div class="conv-row-end"><span class="conv-row-hover-slot"><button class="conv-kebab-btn" aria-expanded="false">k</button></span>'
    + '<div class="conv-row-actions"><button class="archive" aria-label="Archive">A</button><button class="copy" aria-label="Copy">C</button>'
    + '<details class="conv-row-more-actions"><summary>More actions</summary><button aria-label="Rename">R</button></details></div></div></div></div>';
  const paint = () => { window.paints += 1; document.getElementById('convList').innerHTML = row('one') + row('two'); };
  ${['_sidebarHasHoveredConvItem', '_pausePeriodicSidebarRender', '_scheduleSidebarRender', 'deferSidebarRenderForRowMenu'].map(n => fn(core, n)).join('\n')}
  ${renderer('renderSidebar', "    const $kanbanBoard = document.getElementById('kanbanBoard');")}
  ${renderer('renderArchiveList', "    const searchKey = (filter || '')")}
  sharedState._scheduleSidebarRender = _scheduleSidebarRender;
  ${between(menu, '  function positionRowActions(', '  function installConversationInteraction31(')}
  installConversationInteraction28(); installConversationInteraction29(); installConversationInteraction30();
  document.getElementById('outside').addEventListener('click', ev => ev.stopPropagation());
  document.addEventListener('click', ev => { if (ev.target.closest('.archive')) renderArchiveList('', { force: true }); });
  paint();
  window.lifecycle = () => _scheduleSidebarRender({ lifecycle: true });
  window.background = () => renderArchiveList('', { force: true });
`;

test('an open row menu stays until the user is done with it', async () => {
  const browser = await puppeteer.launch({executablePath: findChromePath(), args: ['--no-sandbox']});
  try {
    const page = await browser.newPage();
    await page.setViewport({width: 900, height: 600});
    await page.setContent(`<style>${read('app.css')} body { display:block; }
      #convList { width:380px; height:60px; overflow-y:auto; } #pane { height:80px; overflow-y:auto; }</style>
      <div id="convList"></div><div id="pane"><div style="height:900px">text</div></div><button id="outside">x</button>`);
    await page.addScriptTag({content: script});
    const settle = () => page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 20)))));
    const isOpen = () => page.evaluate(() => !!document.querySelector('.is-actions-open'));
    const paints = () => page.evaluate(() => window.paints);
    const click = selector => page.$eval(selector, el => el.click());
    const open = async () => { await click('[data-id="one"] .conv-kebab-btn'); assert.ok(await isOpen(), 'the menu opens'); };

    await open();
    await page.evaluate(() => { document.getElementById('pane').scrollTop = 300; });
    await settle();
    assert.ok(await isOpen(), 'a transcript scroll leaves the menu open');
    let before = await paints();
    await page.evaluate(() => { window.lifecycle(); window.background(); });
    await settle();
    assert.ok(await isOpen(), 'status and archive repaints leave the menu open');
    assert.equal(await paints(), before, 'both repaints are held');
    await click('.is-actions-open summary');
    await page.evaluate(() => window.background());
    assert.ok(await isOpen(), 'opening More actions keeps the hold');

    await click('#outside');
    await settle();
    assert.ok(!await isOpen(), 'an outside click closes it even when its handler stops the event');
    assert.equal(await paints(), before + 1, 'the held repaint lands once the menu closes');

    await open();
    await page.keyboard.press('Escape');
    assert.ok(!await isOpen(), 'Escape closes it');
    await open();
    await page.evaluate(() => { document.getElementById('convList').scrollTop = 10; });
    await settle();
    assert.ok(!await isOpen(), 'scrolling the list closes it');

    await open();
    before = await paints();
    await click('.is-actions-open .archive');
    assert.equal(await paints(), before + 1, 'a chosen action repaints at once');
  } finally { await browser.close(); }
});
