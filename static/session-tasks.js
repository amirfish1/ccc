// Session task strip (CCC-924).
//
// An agent records the asks of a multi-part message with `ccc tasks add` and
// ticks them off with `ccc tasks done`; `ccc tasks start` marks the ones being
// worked on now (CCC-1038). This draws that list as one collapsed
// line above the composer; a tap opens it. While the transcript shows its
// "Waiting on" block, the line sits in that block's head instead, so the two
// read as one panel (CCC-955). It appears only while the session has a list,
// and it never edits the list: the agent owns it. A finished list goes away
// once the owner writes again (`retired`, decided by the server; CCC-976).
//
// Freshness comes from the source: each change publishes a `session.tasks`
// dashboard event (re-dispatched by app.js as `ccc:session-tasks`). Reader-only
// popouts have no event stream, so there the strip re-reads while visible.
(function () {
  'use strict';
  const POPOUT = /[?&]ccc_popout=/.test(location.search);
  const POPOUT_REFRESH_MS = 20000;
  const SHOW_DONE_TAIL = 3;
  const lists = new Map();      // sid -> latest view
  const openBySid = new Set();  // sids whose strip the user opened
  const paneSid = new Map();    // pane element -> sid
  // pane element -> its strip. Kept here, not looked up: a "Waiting on"
  // redraw removes the old block with the strip inside it.
  const paneStrip = new WeakMap();

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function livePanes() {
    const out = [];
    paneSid.forEach((sid, paneEl) => {
      if (!paneEl.isConnected) { paneSid.delete(paneEl); return; }
      out.push([paneEl, sid]);
    });
    return out;
  }

  // Where the strip goes: the head line of this session's "Waiting on" block
  // when the transcript shows one, else just above the composer box (CCC-1034).
  function hostFor(paneEl, sid) {
    const lanes = paneEl.querySelectorAll('.conv-live-lane-strip');
    const lane = lanes.length ? lanes[lanes.length - 1] : null;
    const head = lane && lane.dataset.sid === sid ? lane.querySelector(':scope > .clls-head') : null;
    if (head) return { el: head, after: head.querySelector(':scope > .clls-label'), inLane: true };
    const bar = paneEl.querySelector('.conv-input-bar');
    return bar ? { el: bar.parentElement, before: bar, inLane: false } : null;
  }

  function summaryHtml(view) {
    const head = '<b>Tasks ' + view.done + ' of ' + view.total + '</b>';
    const doing = view.doing || [];
    const tail = doing.length
      ? ' · now: ' + esc(doing[0]) + (doing.length > 1 ? ' +' + (doing.length - 1) : '')
      : view.next ? ' · next: ' + esc(view.next) : ' · all done';
    return head + '<span class="session-tasks-next">' + tail + '</span>';
  }

  function itemsHtml(view) {
    const tasks = view.tasks || [];
    let shown = tasks;
    let hiddenDone = 0;
    if (tasks.length > 8) {
      const done = tasks.filter(t => t.done);
      const keep = new Set(done.slice(-SHOW_DONE_TAIL));
      shown = tasks.filter(t => !t.done || keep.has(t));
      hiddenDone = tasks.length - shown.length;
    }
    return shown.map(t => '<li class="' + (t.done ? 'is-done' : t.doing ? 'is-doing" aria-current="step' : '') + '">'
      + '<span class="session-tasks-mark" aria-hidden="true">' + (t.done ? '✓' : t.doing ? '●' : '○') + '</span>'
      + '<span class="session-tasks-num">' + esc(t.id) + '</span> ' + esc(t.text) + '</li>').join('')
      + (hiddenDone ? '<li class="session-tasks-more">' + hiddenDone + ' more done</li>' : '');
  }

  function render(paneEl, sid) {
    let strip = paneStrip.get(paneEl) || null;
    paneEl.querySelectorAll('.session-tasks').forEach(el => { if (el !== strip) el.remove(); });
    const view = lists.get(sid);
    const host = view && view.total && !view.retired ? hostFor(paneEl, sid) : null;
    if (!host) {
      if (strip) strip.remove();
      paneStrip.delete(paneEl);
      return;
    }
    if (!strip) {
      strip = document.createElement('details');
      strip.className = 'session-tasks';
      strip.innerHTML = '<summary></summary><ol></ol>';
      strip.addEventListener('toggle', () => {
        const owner = strip.dataset.sid;
        if (strip.open) openBySid.add(owner); else openBySid.delete(owner);
      });
      paneStrip.set(paneEl, strip);
    }
    // Above the composer, other strips may sit between; only the parent counts.
    if (strip.parentNode !== host.el || (host.inLane && strip.previousSibling !== host.after)) {
      host.el.insertBefore(strip, host.inLane ? (host.after ? host.after.nextSibling : host.el.firstChild) : host.before);
    }
    strip.classList.toggle('is-in-lane', host.inLane);
    // Same session: the element's own state is current (its toggle event,
    // which updates openBySid, fires a task later). New session: restore.
    const sameSid = strip.dataset.sid === sid;
    strip.dataset.sid = sid;
    const summary = summaryHtml(view);
    const sum = strip.querySelector('summary');
    if (sum.innerHTML !== summary) sum.innerHTML = summary;
    sum.title = (view.doing || []).length ? 'Working on: ' + view.doing.join(', ') : view.next ? 'Next: ' + view.next : 'Every task is done';
    const items = itemsHtml(view);
    const ol = strip.querySelector('ol');
    if (ol.innerHTML !== items) ol.innerHTML = items;
    const wantOpen = sameSid ? strip.open : openBySid.has(sid);
    if (strip.open !== wantOpen) strip.open = wantOpen;
  }

  function renderSid(sid) {
    livePanes().forEach(([paneEl, s]) => { if (s === sid) render(paneEl, s); });
  }

  async function load(sid) {
    if (!sid) return;
    try {
      const res = await fetch('/api/session/' + encodeURIComponent(sid) + '/tasks', { cache: 'no-store' });
      if (!res.ok) return;
      const view = await res.json();
      if (!view || !view.ok) return;
      lists.set(sid, view);
      renderSid(sid);
    } catch (_) {}
  }

  window.addEventListener('ccc:conversation-selected', (event) => {
    const d = event.detail || {};
    const sid = String(d.threadId || '');
    const paneEl = d.paneEl;
    if (!paneEl || !sid) return;
    paneSid.set(paneEl, sid);
    // Draw what we know at once (or clear the previous session's strip),
    // then confirm against the server.
    render(paneEl, sid);
    load(sid);
  });

  // The "Waiting on" block was drawn, redrawn or removed: follow it.
  window.addEventListener('ccc:live-lane-strip', (event) => {
    const view = event.detail && event.detail.view;
    const paneEl = view && view.closest && view.closest('.conv-pane');
    const sid = paneEl && paneSid.get(paneEl);
    if (sid) render(paneEl, sid);
  });

  // A new user message landed in the transcript: a finished list may now
  // belong to an earlier message. The server knows who wrote it.
  window.addEventListener('ccc:user-message', (event) => {
    const view = event.detail && event.detail.view;
    const paneEl = view && view.closest && view.closest('.conv-pane');
    const sid = paneEl && paneSid.get(paneEl);
    const list = sid && lists.get(sid);
    if (list && list.total && list.done === list.total && !list.retired) load(sid);
  });

  window.addEventListener('ccc:session-tasks', (event) => {
    const view = event.detail || {};
    const sid = String(view.session_id || '');
    if (!sid) return;
    lists.set(sid, view);
    renderSid(sid);
  });

  if (POPOUT) {
    setInterval(() => {
      if (document.hidden) return;
      new Set(paneSid.values()).forEach(load);
    }, POPOUT_REFRESH_MS);
  }
  // A tab that slept may have missed events; re-read what is on screen.
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) new Set(paneSid.values()).forEach(load);
  });

  // A conversation opened before this script ran missed its selection event.
  function adoptFrontPane() {
    if (paneSid.size || typeof window.cccWorkspaceContext !== 'function') return;
    try {
      const ctx = window.cccWorkspaceContext();
      const paneEl = ctx.input && ctx.input.closest('.conv-pane');
      if (ctx.sid && paneEl) {
        paneSid.set(paneEl, String(ctx.sid));
        load(String(ctx.sid));
      }
    } catch (_) {}
  }
  if (document.readyState === 'complete') adoptFrontPane();
  else window.addEventListener('load', adoptFrontPane, { once: true });

  window.cccSessionTasks = { load, render: renderSid };
})();
