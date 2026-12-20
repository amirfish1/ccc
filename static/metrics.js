/* Metrics page (/metrics): renders GET /api/metrics/tickets (CCC-970).
 * Hourly/daily ticket flow, Needs-you backlog by lane, Decision Desk
 * automation and hygiene counts across this machine and paired peers.
 * Plain SVG, no chart library. Times are shown in US Pacific. */
(function () {
  'use strict';
  var TZ = 'America/Los_Angeles';
  var RANGES = {
    hour: [[1, 'Last 24 hours'], [2, 'Last 48 hours'], [7, 'Last 7 days'], [31, 'Last 31 days']],
    day: [[14, 'Last 14 days'], [30, 'Last 30 days'], [90, 'Last 90 days'], [400, 'All history']],
  };
  var LANES = ['decision', 'hands', 'precondition', 'reviewer'];
  var state = readState();
  var data = null;
  var timer = null;

  function readState() {
    var q = new URLSearchParams(location.search);
    var bucket = q.get('bucket') === 'hour' ? 'hour' : 'day';
    return {
      bucket: bucket,
      days: parseInt(q.get('days'), 10) || (bucket === 'hour' ? 2 : 30),
      scope: q.get('scope') || 'all',
      queue: q.get('queue') || '',
    };
  }

  function writeState() {
    var q = new URLSearchParams();
    q.set('bucket', state.bucket);
    q.set('days', String(state.days));
    if (state.scope !== 'all') q.set('scope', state.scope);
    if (state.queue) q.set('queue', state.queue);
    history.replaceState(null, '', '/metrics?' + q.toString());
  }

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function sum(a) { return a.reduce(function (s, v) { return s + (v || 0); }, 0); }

  var fmtHour = new Intl.DateTimeFormat('en-US', { timeZone: TZ, month: 'short', day: 'numeric', hour: 'numeric' });
  var fmtDay = new Intl.DateTimeFormat('en-US', { timeZone: TZ, weekday: 'short', month: 'short', day: 'numeric' });
  function label(ts) { return (state.bucket === 'hour' ? fmtHour : fmtDay).format(new Date(ts * 1000)); }
  function dur(min) {
    if (min == null) return '–';
    if (min < 90) return min + ' min';
    if (min < 60 * 48) return (min / 60).toFixed(1) + ' h';
    return (min / 1440).toFixed(1) + ' d';
  }

  // ---- chart ---------------------------------------------------------------
  // spec: {bars: [{name, color, values}] (stacked), lines: [{name, color, values, dash}]}
  function chart(spec) {
    var W = 560, H = 170, L = 34, R = 8, T = 8, B = 22;
    var n = data.buckets.length;
    var stackTop = new Array(n).fill(0);
    (spec.bars || []).forEach(function (b) {
      b.values.forEach(function (v, i) { stackTop[i] = spec.group ? Math.max(stackTop[i], v || 0) : stackTop[i] + (v || 0); });
    });
    var max = Math.max.apply(null, stackTop.concat([1]));
    (spec.lines || []).forEach(function (l) { l.values.forEach(function (v) { if (v != null && v > max) max = v; }); });
    max = niceMax(max);
    var pw = (W - L - R) / n;
    var y = function (v) { return T + (H - T - B) * (1 - v / max); };
    var out = ['<svg viewBox="0 0 ' + W + ' ' + H + '" role="img">'];
    [0, 0.5, 1].forEach(function (f) {
      var v = max * f;
      out.push('<line class="grid-line" x1="' + L + '" x2="' + (W - R) + '" y1="' + y(v) + '" y2="' + y(v) + '"/>');
      out.push('<text x="' + (L - 4) + '" y="' + (y(v) + 3) + '" text-anchor="end">' + short(v, spec.unit) + '</text>');
    });
    var every = Math.max(1, Math.ceil(n / 7));
    for (var i = 0; i < n; i++) {
      if (i % every === 0) out.push('<text x="' + (L + pw * (i + 0.5)) + '" y="' + (H - 6) + '" text-anchor="middle">' + esc(tick(data.buckets[i])) + '</text>');
      var base = 0;
      var nb = (spec.bars || []).length;
      (spec.bars || []).forEach(function (b, k) {
        var v = b.values[i] || 0;
        if (!v) return;
        // Stacked bars are parts of one total; grouped bars sit side by side.
        var x = L + pw * i + pw * 0.12, bw = pw * 0.76;
        if (spec.group) { bw = pw * 0.76 / nb; x += bw * k; }
        var y0 = y(spec.group ? 0 : base), y1 = y((spec.group ? 0 : base) + v);
        out.push('<rect x="' + x + '" width="' + Math.max(0.8, bw) + '" y="' + y1 + '" height="' + Math.max(0.5, y0 - y1) + '" fill="' + b.color + '"/>');
        base += v;
      });
      out.push('<rect data-i="' + i + '" x="' + (L + pw * i) + '" width="' + pw + '" y="' + T + '" height="' + (H - T - B) + '" fill="transparent"/>');
    }
    (spec.lines || []).forEach(function (l) {
      var d = '', pen = false;
      l.values.forEach(function (v, i) {
        if (v == null) { pen = false; return; }
        d += (pen ? 'L' : 'M') + (L + pw * (i + 0.5)).toFixed(1) + ' ' + y(v).toFixed(1);
        pen = true;
      });
      if (d) out.push('<path d="' + d + '" fill="none" stroke="' + l.color + '" stroke-width="1.8"' + (l.dash ? ' stroke-dasharray="4 3"' : '') + '/>');
    });
    out.push('</svg>');
    var all = (spec.bars || []).concat(spec.lines || []);
    var legend = '<div class="legend">' + all.map(function (s) {
      return '<span><i style="background:' + s.color + '"></i>' + esc(s.name) + '</span>';
    }).join('') + '</div>';
    return { html: out.join('') + legend, series: all, unit: spec.unit };
  }
  function niceMax(v) {
    var p = Math.pow(10, Math.floor(Math.log10(v)));
    var m = [1, 2, 2.5, 5, 10].find(function (s) { return s * p >= v; });
    return m * p;
  }
  function short(v, unit) {
    if (unit === 'min') return v >= 1440 ? (v / 1440).toFixed(v >= 14400 ? 0 : 1) + 'd' : v >= 60 ? Math.round(v / 60) + 'h' : Math.round(v) + 'm';
    return v >= 1000 ? (v / 1000).toFixed(1) + 'k' : String(Math.round(v * 10) / 10);
  }
  function tick(ts) {
    var d = new Date(ts * 1000);
    if (state.bucket === 'hour') {
      return new Intl.DateTimeFormat('en-US', { timeZone: TZ, hour: 'numeric' }).format(d);
    }
    return new Intl.DateTimeFormat('en-US', { timeZone: TZ, month: 'short', day: 'numeric' }).format(d);
  }

  function panel(title, sub, c, wide) {
    var id = 'p' + Math.random().toString(36).slice(2, 8);
    charts[id] = c;
    return '<section' + (wide ? ' class="wide"' : '') + ' data-chart="' + id + '"><h2>' + esc(title) + '</h2>' +
      (sub ? '<p class="sub">' + sub + '</p>' : '') + c.html + '</section>';
  }
  var charts = {};

  // ---- render ----------------------------------------------------------------
  function render() {
    charts = {};
    var s = data.series;
    var col = { c1: css('--c1'), c2: css('--c2'), c3: css('--c3'), c4: css('--c4'), c5: css('--c5'), c6: css('--c6'), text: css('--text') };
    renderNow();
    var lanesKnown = s.snapshot_owner_decision.some(function (v) { return v != null; });
    var html = [];
    html.push(panel('Needs you: in and out',
      'Tickets that started waiting on you, and how each wait ended. Line: waiting at the end of each ' + state.bucket + '.',
      chart({
        bars: [
          { name: 'Answered by you', color: col.c1, values: s.resolved_owner },
          { name: 'Decided by an agent', color: col.c2, values: s.resolved_agent },
          { name: 'Auto-approved', color: col.c3, values: s.resolved_auto },
          { name: 'Closed or moved', color: col.c6, values: s.resolved_closed.map(function (v, i) { return v + (s.resolved_moved[i] || 0); }) },
        ],
        lines: [
          { name: 'New waits', color: col.c4, values: s.owner_entered },
          { name: 'Waiting', color: col.c5, values: s.owner_backlog },
        ],
      })));
    html.push(panel('Needs you: waiting by lane',
      lanesKnown ? 'Exact counts from the hourly snapshot.'
        : 'Lanes are recorded by the hourly snapshot, which has not run in this window yet. Line: waiting, rebuilt from ticket history.',
      chart({
        bars: [
          { name: 'Decision', color: col.c1, values: s.snapshot_owner_decision },
          { name: 'Hands', color: col.c4, values: s.snapshot_owner_hands },
          { name: 'Precondition', color: col.c3, values: s.snapshot_owner_precondition },
          { name: 'Reviewer', color: col.c2, values: s.snapshot_owner_reviewer },
        ],
        lines: [{ name: 'Waiting (rebuilt)', color: col.c5, values: s.owner_backlog, dash: true }],
      })));
    html.push(panel('Time in Needs you',
      'Median wait for the waits that ended in each ' + state.bucket + '.',
      chart({ unit: 'min', lines: [{ name: 'Median wait', color: col.c4, values: s.owner_wait_median_min }] })));
    html.push(panel('Decision Desk',
      'Questions agents decided themselves, questions queued for you, reversals, and codified-rule hits.' +
        (state.queue ? ' These cover all queues: the desk log does not record a queue.' : ''),
      chart({
        group: true,
        bars: [
          { name: 'Self-decided', color: col.c2, values: s.desk_decided },
          { name: 'Asked you', color: col.c1, values: s.desk_asked },
          { name: 'Reversed', color: col.c5, values: s.desk_reversed },
        ],
        lines: [{ name: 'Rule hits', color: col.c3, values: s.desk_rule_hits }],
      })));
    html.push(panel('Tickets filed and closed',
      'Line: open tickets at the end of each ' + state.bucket + '.',
      chart({
        group: true,
        bars: [
          { name: 'Filed', color: col.c1, values: s.filed },
          { name: 'Closed', color: col.c2, values: s.closed },
        ],
        lines: [
          { name: 'Open', color: col.c4, values: s.open_backlog },
          { name: 'Open (snapshot)', color: col.c5, values: s.snapshot_open, dash: true },
        ],
      })));
    html.push(panel('Hygiene',
      'Duplicate links, sibling re-checks after a close, reopens after a close, and auto-approvals WatchTower declined.',
      chart({
        bars: [
          { name: 'Duplicate links', color: col.c3, values: s.duplicate_links },
          { name: 'Reopened', color: col.c5, values: s.reopened },
          { name: 'Sibling re-checks', color: col.c2, values: s.sibling_rechecks },
          { name: 'Auto-approval declined', color: col.c4, values: s.auto_declined },
        ],
      })));
    html.push(rulesTable());
    html.push(queueTable());
    $('grid').innerHTML = html.join('');
    var notes = (data.unrecorded || []).slice();
    var src = data.sources || {};
    notes.unshift('Built from ' + (src.tickets || 0).toLocaleString() + ' tickets and ' + (src.desk_rows || 0).toLocaleString() +
      ' Decision Desk rows; ' + (src.snapshot_hours || 0) + ' hourly snapshots in this window. Times are US Pacific.');
    $('note').textContent = notes.join(' ');
  }

  function renderNow() {
    var now = data.now || { owner: {} };
    var owner = now.owner || {};
    var waiting = LANES.reduce(function (t, l) { return t + (owner[l] || 0); }, 0);
    var s = data.series;
    var parts = [
      ['Needs you now', waiting, LANES.filter(function (l) { return owner[l]; }).map(function (l) { return owner[l] + ' ' + l; }).join(' · ') || 'none waiting'],
      ['Open tickets now', now.open || 0, ''],
      ['New waits', sum(s.owner_entered), 'in this window'],
      ['Self-decided', sum(s.desk_decided), sum(s.desk_reversed) + ' reversed' + (state.queue ? ' · all queues' : '')],
      ['Filed / closed', sum(s.filed) + ' / ' + sum(s.closed), sum(s.reopened) + ' reopened'],
    ];
    $('now').innerHTML = parts.map(function (p) {
      return '<div class="stat"><b>' + esc(p[1]) + '</b><span>' + esc(p[0]) + (p[2] ? ' · ' + esc(p[2]) : '') + '</span></div>';
    }).join('');
  }

  function rulesTable() {
    var rows = (data.rules || []).slice(0, 15);
    var body = rows.length ? rows.map(function (r) {
      return '<tr><td>' + esc(r.rule) + '</td><td>' + r.applied + '</td><td>' + r.reviewed + '</td><td>' + r.reversed + '</td></tr>';
    }).join('') : '<tr><td colspan="4">No rule hits in this window.</td></tr>';
    return '<section><h2>Codified rules</h2><p class="sub">Hits per Decision Desk rule. Reversals point at rules that may be too loose.</p>' +
      '<table><thead><tr><th>Rule</th><th>Applied</th><th>Reviewed</th><th>Reversed</th></tr></thead><tbody>' + body + '</tbody></table></section>';
  }

  function queueTable() {
    var rows = (data.queues || []).filter(function (r) { return r.filed || r.closed || r.owner_entered || r.open_now; }).slice(0, 20);
    var body = rows.length ? rows.map(function (r) {
      var a = r.aged || [0, 0, 0, 0];
      return '<tr><td>' + esc(r.queue) + '</td><td>' + r.filed + '</td><td>' + r.closed + '</td><td>' + r.owner_entered + '</td><td>' +
        r.open_now + '</td><td>' + r.owner_now + '</td><td>' + a[0] + '</td><td>' + a[1] + '</td><td>' + a[2] + '</td><td>' + a[3] + '</td></tr>';
    }).join('') : '<tr><td colspan="10">No queue activity in this window.</td></tr>';
    return '<section class="wide"><h2>Queues</h2><p class="sub">Most owner waits first. Open tickets by age are as of now.</p>' +
      '<div style="overflow-x:auto"><table><thead><tr><th>Queue</th><th>Filed</th><th>Closed</th><th>New waits</th><th>Open</th><th>Needs you</th>' +
      '<th>&lt;1d</th><th>1–7d</th><th>7–30d</th><th>&gt;30d</th></tr></thead><tbody>' + body + '</tbody></table></div></section>';
  }

  function renderHosts() {
    var hosts = data.hosts || [];
    var sel = $('hostSel');
    var opts = ['<option value="all">All machines</option>'].concat(hosts.map(function (h) {
      return '<option value="' + esc(h.name) + '">' + esc(h.name) + (h.self ? ' (this one)' : '') + '</option>';
    }));
    sel.innerHTML = opts.join('');
    sel.value = state.scope;
    if (sel.value !== state.scope) sel.value = 'all';
    $('hosts').innerHTML = hosts.map(function (h) {
      if (h.self || h.included) return esc(h.name) + (h.stale ? ' (cached)' : '');
      return '<span class="bad" title="' + esc(h.detail || h.status) + '">' + esc(h.name) + ': unavailable</span>';
    }).join(' · ');
  }

  function renderQueues() {
    var sel = $('queueSel');
    var names = data.queue_names || [];
    sel.innerHTML = '<option value="">All queues</option>' + names.map(function (q) {
      return '<option value="' + esc(q) + '">' + esc(q) + '</option>';
    }).join('');
    sel.value = state.queue;
  }

  function renderControls() {
    Array.prototype.forEach.call(document.querySelectorAll('#bucketSeg button'), function (b) {
      b.setAttribute('aria-pressed', String(b.dataset.bucket === state.bucket));
    });
    var r = $('rangeSel');
    r.innerHTML = RANGES[state.bucket].map(function (o) { return '<option value="' + o[0] + '">' + o[1] + '</option>'; }).join('');
    if (!RANGES[state.bucket].some(function (o) { return o[0] === state.days; })) state.days = RANGES[state.bucket][1][0];
    r.value = String(state.days);
  }

  function load() {
    writeState();
    var q = new URLSearchParams({ bucket: state.bucket, days: String(state.days), scope: state.scope });
    if (state.queue) q.set('queue', state.queue);
    return fetch('/api/metrics/tickets?' + q.toString(), { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || d.ok === false) throw new Error((d && d.error) || 'no data');
        data = d;
        renderHosts();
        renderQueues();
        render();
      })
      .catch(function (e) {
        if (!data) $('grid').innerHTML = '<div class="empty wide">Could not load metrics: ' + esc(e.message) + '</div>';
      });
  }

  function schedule() {
    clearInterval(timer);
    // The answer is cached server-side; refresh on a slow timer only while
    // the tab is visible so the page stays current without a refresh button.
    timer = setInterval(function () { if (!document.hidden) load(); }, state.bucket === 'hour' ? 120000 : 600000);
  }

  // ---- tooltip -----------------------------------------------------------------
  document.addEventListener('mousemove', function (e) {
    var tip = $('tip');
    var rect = e.target && e.target.getAttribute && e.target.getAttribute('data-i');
    var sec = rect != null && e.target.closest('section[data-chart]');
    if (!sec || !data) { tip.style.display = 'none'; return; }
    var c = charts[sec.dataset.chart];
    var i = parseInt(rect, 10);
    tip.innerHTML = '<b>' + esc(label(data.buckets[i])) + '</b><br>' + c.series.map(function (s) {
      var v = s.values[i];
      return esc(s.name) + ': ' + (c.unit === 'min' ? dur(v) : (v == null ? '–' : v));
    }).join('<br>');
    tip.style.display = 'block';
    tip.style.left = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8) + 'px';
    tip.style.top = (e.clientY + 14) + 'px';
  });

  document.addEventListener('DOMContentLoaded', function () {
    renderControls();
    Array.prototype.forEach.call(document.querySelectorAll('#bucketSeg button'), function (b) {
      b.addEventListener('click', function () {
        if (state.bucket === b.dataset.bucket) return;
        state.bucket = b.dataset.bucket;
        state.days = state.bucket === 'hour' ? 2 : 30;
        renderControls();
        schedule();
        load();
      });
    });
    $('rangeSel').addEventListener('change', function () { state.days = parseInt(this.value, 10); load(); });
    $('hostSel').addEventListener('change', function () { state.scope = this.value; load(); });
    $('queueSel').addEventListener('change', function () { state.queue = this.value; load(); });
    var mo = new MutationObserver(function () { if (data) render(); });
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    schedule();
    load();
  });
})();
