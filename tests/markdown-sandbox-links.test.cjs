const {test} = require('node:test');
const assert = require('node:assert/strict');
require('../static/conversation-text.js');
const renderer = globalThis.CCCConversationText.createRenderer({});
const render = text => renderer.renderMarkdown(text);

test('sandbox video and document links use the regular file viewer', () => {
  for (const file of ['/tmp/movie.mp4', '/mnt/data/report.pdf']) {
    assert.equal(render('[open](sandbox:' + file + ')'), render('[open](' + file + ')'));
  }
  assert.match(render('[cut](sandbox:/tmp/my%20clip.mp4)'), /data-path="\/tmp\/my clip.mp4"/);
  assert.match(render('![image](sandbox:/tmp/still.png)'), /data-path="\/tmp\/still.png"/);
});

test('web URLs and authorities are not rewritten to local paths', () => {
  assert.match(render('[web](https://example.org/movie.mp4)'), /href="https:\/\/example.org\/movie.mp4"/);
  for (const path of ['//host/file', '/%2Fhost/file', 'relative']) {
    assert.match(render('[file](sandbox:' + path + ')'), /data-path="sandbox:/);
  }
});
