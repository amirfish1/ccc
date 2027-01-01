// Rename from the phone row menu. The list refreshes on its own every few
// seconds, so the menu has to hold those repaints, and Rename has to reach the
// row that is on screen. Renaming a replaced row showed no edit box and left
// the list frozen until a reload.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const {findChromePath} = require('../puppeteer-browser-config.js');

const read = name => fs.readFileSync(require.resolve('../static/' + name), 'utf8');
const core = read('conversation-core.js'), app = read('app.js');
const between = (source, from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, 'missing source slice: ' + from);
  return source.slice(start, end);
};
const fn = (source, name) => between(source, '  function ' + name + '(', '\n  }\n') + '\n  }\n';

const script = `
  let _renameInProgress = false, _sidebarDragInProgress = false, _sidebarRenderPendingAfterDrag = false,
    _sidebarRenderAfterDragRaf = 0, _archiveRenderDeferredForApp = false, _sidebarRenderPendingWhilePaused = false;
  const sharedState = {
    get _sidebarDragInProgress() { return _sidebarDragInProgress; }, set _sidebarDragInProgress(v) { _sidebarDragInProgress = v; },
    set _sidebarRenderPendingAfterDrag(v) { _sidebarRenderPendingAfterDrag = v; },
  };
  const isTouchPrimary = () => true, isSimpleMode = () => !!window.simple, isImeKey = () => false, pendingSpawns = new Map(),
    $convSearch = {value: ''}, filterConversations = () => [], _dashboardCoveredByApp = () => false,
    deferSidebarRenderForRowMenu = () => false, shouldPauseSidebarRender = () => false,
    cancelMobileConversationRowTap = () => {}, noteMobileConversationRowSwipe = () => {};
  const row = id => '<div class="conv-item" data-id="' + id + '" data-session-id="' + id + '">'
    + '<div class="wa-row" style="height:60px"><span class="wa-title">' + id + '</span></div>'
    + '<div class="conv-title-row"><div class="conv-main-row"><div class="conv-title" data-role="title">' + id + '</div></div></div>'
    + '<button class="conv-trash-btn" data-role="trash" aria-label="Move to Trash">T</button></div>';
  window.paints = 0; window.simpleRuns = [];
  // Like the real ones, these skip while the list is held.
  const _simpleHistoryApply = () => { if (!isSidebarDragInProgress()) window.simpleRuns.push('history'); };
  const _simpleHomeRefresh = () => { if (!isSidebarDragInProgress()) window.simpleRuns.push('home'); };
  const paint = window.paint = () => { window.paints += 1; document.getElementById('convList').innerHTML = row('one') + row('two'); };
  ${fn(core, 'isSidebarDragInProgress')} ${fn(core, 'deferSidebarRenderIfDragging')}
  ${['beginSidebarDrag', 'flushSidebarRenderAfterDrag', 'endSidebarDrag', 'startInlineRename'].map(name => fn(app, name)).join('\n')}
  ${between(app, '  function renderArchiveList(', "    const searchKey = (filter || '')")}
    paint(); }
  const renderSidebar = () => renderArchiveList('', {force: true});
  ${between(app, '  function _swipeActionButtonForRow(row) {', '  // Drag the composer down to dismiss')}
  window.refresh = () => renderArchiveList('');
  window.openSheet = () => openRowActionSheet(document.querySelector('[data-session-id="one"]'));
  paint();
`;

test('Rename from the phone row menu edits the row on screen and never freezes the list', async () => {
  const browser = await puppeteer.launch({executablePath: findChromePath(), args: ['--no-sandbox']});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.setViewport({width: 390, height: 800, isMobile: true, hasTouch: true});
    await page.setContent('<meta name="viewport" content="width=device-width"><style>' + read('app.css')
      + ' body{display:block!important;margin:0}</style><div id="convList"></div>');
    await page.addScriptTag({content: script});
    const settle = () => page.evaluate(() => new Promise(done => setTimeout(done, 260)));
    const paints = () => page.evaluate(() => window.paints);
    const tapRename = () => page.$eval('[data-sheet-role="rename"]', button => button.click());
    const editing = () => page.evaluate(() => {
      const input = document.querySelector('#convList [data-session-id="one"] .conv-title-input');
      return !!input && document.activeElement === input && input.getBoundingClientRect().width > 300;
    });
    const finish = async label => {
      await page.keyboard.press('Escape');
      await settle();
      assert.equal(await page.$('.conv-title-input'), null, label + ': Escape closes the edit box');
      const before = await paints();
      await page.evaluate(() => window.refresh());
      assert.equal(await paints(), before + 1, label + ': the list still refreshes afterwards');
    };

    // A refresh while the menu is open waits, then lands when the menu closes.
    await page.evaluate(() => window.openSheet());
    const before = await paints();
    await page.evaluate(() => { window.refresh(); window.refresh(); });
    assert.equal(await paints(), before, 'refreshes wait while the menu is open');
    await page.$eval('.row-action-sheet-close', button => button.click());
    await settle();
    assert.equal(await paints(), before + 1, 'the held refresh lands once the menu closes');

    await page.evaluate(() => window.openSheet());
    await page.evaluate(() => window.refresh());
    await tapRename();
    assert.ok(await editing(), 'Rename opens the edit box after a held refresh');
    await finish('held refresh');

    // Something else can still replace the rows under the menu.
    await page.evaluate(() => window.openSheet());
    await page.evaluate(() => window.paint());
    await tapRename();
    assert.ok(await editing(), 'Rename opens the edit box on the replacement row');
    await finish('replaced row');

    // The session can also leave the list altogether.
    await page.evaluate(() => window.openSheet());
    await page.evaluate(() => document.querySelector('[data-session-id="one"]').remove());
    await tapRename();
    await finish('row gone');

    // Simple mode skips its own refreshes during the hold, so an action taken
    // from the menu has to show as soon as the menu closes.
    await page.evaluate(() => { window.paint(); window.simple = true; window.openSheet(); });
    await page.evaluate(() => document.querySelector('[data-sheet-role="trash"]').click());
    await settle();
    assert.deepEqual(await page.evaluate(() => window.simpleRuns), ['history', 'home'], 'Simple mode catches up after the menu closes');
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
});
