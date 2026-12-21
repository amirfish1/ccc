const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const ctx = {};
vm.runInNewContext(fs.readFileSync(require.resolve('../static/conversation-events.js'), 'utf8'), ctx);
const escapeHtml = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const render = data => ctx.CCCConversationEvents.modelCallBodyHtml(data, { escapeHtml, renderMarkdown: s => '<p>' + escapeHtml(s) + '</p>' });
const formatted = html => html.replace(/<details class="model-call-raw">[\s\S]*?<\/details>/g, '');
const user = text => render({ prompt: [{ role: 'user', text }] });

test('a chat turn separates history, added instructions and the message', () => {
  const history = JSON.stringify([{ id: 'm1', speaker: 'Dana', text: 'See [the list]\nplease' }]);
  const note = '[Private note: keep it short [see policy], and check the saved requests before replying.]';
  const full = '[Earlier chat messages, for context: ' + history + ']\n\n' + note + '\n\nSam: any update?';
  const html = user(full), shown = formatted(html);
  assert.match(shown, /<b>Dana<\/b>[\s\S]*See \[the list\]\nplease/);
  assert.match(shown, /Instructions added to this message[\s\S]*\[see policy\], and check/);
  assert.match(shown, /model-call-message"><div[^>]*>Sam: any update\?<\/div>/);
  assert.ok(!shown.includes('&quot;speaker&quot;'));
  assert.ok(html.includes(escapeHtml(full)), 'raw view keeps the exact text');
});

test('unrecognized or short brackets stay in the message', () => {
  for (const text of ['[ok] ship it', '[Earlier chat messages: [broken', '[' + 'x'.repeat(80)])
    assert.match(user(text), new RegExp('model-call-message"><div[^>]*>' + text.replace(/[[\]]/g, '\\$&')));
});

test('tool data becomes fields with real line breaks, and is escaped', () => {
  const html = formatted(render({ prompt: [
    { role: 'user', text: 'hi' },
    { role: 'tool call · lookup', text: '{}' },
    { role: 'tool result · lookup', text: JSON.stringify([{ title: 'one\ntwo', '<b>': '<img src=x>', open: false, n: 0 }]) }] }));
  assert.match(html, /Tool call · lookup[\s\S]*No inputs/);
  assert.match(html, /<dt>title<\/dt><dd dir="auto">one\ntwo<\/dd>/);
  assert.match(html, /<dt>open<\/dt><dd dir="auto">false<\/dd><dt>n<\/dt><dd dir="auto">0<\/dd>/);
  assert.ok(!html.includes('<img') && !html.includes('<b>'));
});

test('only the latest turn and the response start open', () => {
  const html = render({ prompt: [{ role: 'system', text: 's' }, { role: 'user', text: 'old' }, { role: 'assistant', text: 'a' },
    { role: 'user', text: 'new' }], response: [{ role: 'assistant', text: 'r' }] });
  assert.equal((html.match(/<details class="model-call-part[^"]*" open>/g) || []).length, 2);
});
