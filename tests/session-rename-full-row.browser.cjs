// Renaming a session opens an edit box across the whole row, in every row
// layout, including the phone list where the desktop title line is hidden.
// Runs the real startInlineRename against the real stylesheet.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const {findChromePath} = require('../puppeteer-browser-config.js');

const read = name => fs.readFileSync(require.resolve('../static/' + name), 'utf8');
const app = read('app.js');
const start = app.indexOf('  function startInlineRename(item) {');
const rename = app.slice(start, app.indexOf('\n  }\n', start)) + '\n  }\n';

const NAME = 'A very long session name that keeps going well past the width of any sidebar row';
const row = (inline, stack) => {
  const title = '<div class="conv-title" data-role="title">' + NAME + '</div>';
  return '<div class="conv-item" data-id="one" data-session-id="one" draggable="true">'
    + '<div class="wa-row"><div class="wa-body"><span class="wa-title">' + NAME + '</span></div></div>'
    + '<span class="drag-handle">::</span>'
    + '<div class="conv-title-row"><div class="conv-main-row' + (inline ? ' has-inline-step' : '') + '">'
    + '<span class="conv-session-icon">CCC</span>'
    + (stack ? '<div class="conv-title-stack">' + title + '<span class="chip">T-1</span></div>' : title)
    + (inline ? '<div class="conv-outcome is-inline">Working: on it</div><span class="conv-row-break"></span>' : '')
    + '<span class="conv-meta-col"><span class="chip">chip</span></span>'
    + '<span class="conv-pct-badge">20%</span>'
    + '<div class="conv-row-end"><span class="conv-rel">2m</span><button class="conv-kebab-btn">k</button></div>'
    + '</div></div></div>';
};

const LAYOUTS = [
  {name: 'desktop card', width: 1440, sidebar: 480, inline: true},
  {name: 'desktop single line', width: 1440, sidebar: 380},
  {name: 'desktop stacked ticket title', width: 1440, sidebar: 380, inline: true, stack: true},
  {name: 'Workers dense table', width: 1440, sidebar: 380, list: 'workers-dense'},
  {name: 'phone', width: 390, sidebar: 390, touch: true, inline: true},
];

test('rename edits across the full session row', async () => {
  const browser = await puppeteer.launch({executablePath: findChromePath(), args: ['--no-sandbox']});
  try {
    for (const layout of LAYOUTS) {
      const page = await browser.newPage();
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('console', m => console.error(m.text()));
      await page.setViewport({width: layout.width, height: 800, isMobile: !!layout.touch, hasTouch: !!layout.touch});
      await page.setContent('<meta name="viewport" content="width=device-width"><style>' + read('app.css')
        + ' body{display:block!important;margin:0}#convList{width:' + layout.sidebar + 'px}</style>'
        + '<div id="convList" class="' + (layout.list || '') + '">' + row(layout.inline, layout.stack) + '</div>');
      await page.addScriptTag({content: 'let _renameInProgress = false;'
        + 'const isImeKey = () => false, renderSidebar = () => {}, filterConversations = () => [], $convSearch = {value: ""};'
        + rename + 'window.rename = () => startInlineRename(document.querySelector(".conv-item"));'});
      const height = () => page.$eval('.conv-item', el => el.getBoundingClientRect().height);
      const before = await height();
      await page.evaluate(() => window.rename());
      const shot = await page.evaluate(() => {
        const item = document.querySelector('.conv-item'), input = item.querySelector('.conv-title-input');
        const box = input.getBoundingClientRect(), outer = item.getBoundingClientRect();
        const at = x => document.elementFromPoint(x, box.top + box.height / 2);
        const hit = x => at(x) === input || (console.log('HIT ' + at(x)?.outerHTML.slice(0, 150) + JSON.stringify(box)), false);
        return {focused: document.activeElement === input, input: box.width, row: outer.width,
          onTop: hit(box.left + 3) && hit(box.right - 3)};
      });
      if (process.env.CCC_SHOT_DIR) {
        await page.screenshot({path: process.env.CCC_SHOT_DIR + '/' + layout.name.replace(/ /g, '-') + '.png',
          clip: {x: 0, y: 0, width: layout.sidebar, height: 110}});
      }
      assert.ok(shot.focused, layout.name + ': the edit box has focus');
      assert.ok(shot.onTop, layout.name + ': nothing covers the edit box');
      assert.ok(shot.input >= shot.row - 24, `${layout.name}: edit box is ${shot.input}px of a ${shot.row}px row`);
      assert.equal(await height(), before, layout.name + ': the list does not jump');
      await page.keyboard.press('Escape');
      assert.equal(await page.$('.is-renaming, .conv-title-input'), null, layout.name + ': Escape restores the row');
      assert.equal(await height(), before);
      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally { await browser.close(); }
});
