// CCC-1031: transcript text in a search result must not become page markup.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../require-puppeteer.js');
const {findChromePath} = require('../puppeteer-browser-config.js');

const app = fs.readFileSync(require.resolve('../static/app.js'), 'utf8');
const text = fs.readFileSync(require.resolve('../static/conversation-text.js'), 'utf8');
const fn = (source, name) => {
  const start = source.indexOf('  function ' + name + '(');
  assert.ok(start >= 0, 'missing function ' + name);
  return source.slice(start, source.indexOf('\n  }\n', start) + 4);
};
const template = app.match(/const historySnippetHtml = c\._historySnippet[\s\S]*?: '';/);
assert.ok(template, 'missing the row snippet template');

test('a cut-off tag in one result does not swallow the results after it', async () => {
  const browser = await puppeteer.launch({executablePath: findChromePath(), args: ['--no-sandbox']});
  try {
    const page = await browser.newPage();
    await page.setContent('<div id="list"></div>');
    await page.addScriptTag({content: fn(text, 'escapeHtml') + '\n' + fn(text, '_escapeHtmlChar') + '\n' + fn(app, '_historySnippetHtml')
      + '\nwindow.show = snippets => { document.getElementById("list").innerHTML = snippets.map(_historySnippet => {'
      + ' const c = {_historySnippet}; ' + template[0]
      + ' return "<div class=\\"row\\">" + historySnippetHtml + "</div>"; }).join(""); };'});
    const result = await page.evaluate(async () => {
      window.show(['a <mark>match</mark> here <image name=[Image…', '<img src=x onerror="window.ran=1"> <mark>b</mark>',
        '</div></div> <mark>c', 'if a &lt; b &amp;&amp; <mark>d</mark>', 'last']);
      await new Promise(resolve => setTimeout(resolve, 100));
      const list = document.getElementById('list');
      return { top: list.children.length, nested: list.querySelectorAll('.row .row').length, ran: !!window.ran,
        images: list.querySelectorAll('img, image').length, texts: [...list.children].map(row => row.textContent),
        marks: [...list.querySelectorAll('mark')].map(mark => mark.textContent) };
    });
    assert.equal(result.top, 5, 'every result stays a row of the list');
    assert.equal(result.nested, 0, 'no result nests inside another');
    assert.ok(!result.ran && !result.images, 'transcript HTML never runs');
    assert.deepEqual(result.marks, ['match', 'b', 'd'], 'matches stay highlighted');
    assert.equal(result.texts[0], 'a match here <image name=[Image…', 'the tag shows as text');
    assert.equal(result.texts[3], 'if a < b && d', 'escaped snippets are not escaped twice');
  } finally { await browser.close(); }
});
