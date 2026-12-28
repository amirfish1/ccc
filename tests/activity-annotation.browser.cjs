const {test} = require('node:test');
const assert = require('node:assert/strict');
const puppeteer = require('../require-puppeteer.js');
const {findChromePath} = require('../puppeteer-browser-config.js');
const {functionSource} = require('./conversation-source.cjs');

test('annotations sit below activity text and controls without squeezing the reply', async () => {
  const browser = await puppeteer.launch({executablePath: findChromePath(), args: ['--no-sandbox']});
  try {
    const page = await browser.newPage();
    await page.addStyleTag({path: require.resolve('../static/app.css')});
    await page.addScriptTag({content: ['_annotationBlockAnchor', '_insertAnnotationNote',
      '_wrapRangeInAnnotationMark'].map(name => functionSource(name)).join('\n')});
    for (const width of [734, 310]) {
      for (const controls of [false, true]) {
        const result = await page.evaluate((width, controls) => {
          document.body.innerHTML = '<div class="activity-run-message">'
            + '<div class="activity-run-note">The first check finished and the second check is running.</div>'
            + (controls ? '<span class="activity-run-timer">3m</span><button class="activity-run-cancel">Stop</button>' : '')
            + '</div>';
          const grid = document.querySelector('.activity-run-message');
          grid.style.width = width + 'px';
          const reply = grid.firstElementChild;
          const before = reply.offsetWidth;
          const range = document.createRange();
          range.setStart(reply.firstChild, 4);
          range.setEnd(reply.firstChild, 15);
          const mark = _wrapRangeInAnnotationMark(range, 'test');
          const note = _insertAnnotationNote(mark, 'Please explain this step. '.repeat(8), 'test', 'session');
          const after = reply.offsetWidth;
          const below = note.getBoundingClientRect().top >= reply.getBoundingClientRect().bottom;
          const aligned = !controls || [...grid.querySelectorAll('.activity-run-timer,.activity-run-cancel')]
            .every(el => el.getBoundingClientRect().bottom <= note.getBoundingClientRect().top);
          note.firstChild.textContent = 'x'.repeat(300);
          return {before, after, below, aligned, fits: grid.scrollWidth <= width};
        }, width, controls);
        assert.equal(result.after, result.before);
        assert.ok(result.below && result.aligned && result.fits, JSON.stringify(result));
      }
    }
  } finally {
    await browser.close();
  }
});
