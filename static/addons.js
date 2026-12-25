/* Add-ons page (/addons): renders GET /api/addons and starts installs and
 * removals (ccc_server/addons.py). Polls only while a job runs. */
(function () {
  'use strict';
  var data = null;
  var job = null;       // {id, key, status} of the running or last job
  var recount = null;
  var LOCAL = ['localhost', '127.0.0.1', '[::1]'].indexOf(location.hostname) >= 0;

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function plural(n, word) { return n.toLocaleString() + ' ' + word + (n === 1 ? '' : 's'); }
  function day(ts) { return new Date(ts * 1000).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }); }
  function stars(n) { return n >= 10000 ? Math.round(n / 1000) + 'k' : (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k'; }
  function about(n) {
    var step = n >= 1000 ? 100 : 10;
    return (Math.max(1, Math.round(n / step)) * step).toLocaleString();
  }
  function label(agent) { return data.agents.filter(function (a) { return a.id === agent; })[0].label; }
  function keyOf(item) { return item.id || Object.keys(item.agents)[0] + ':' + item.plugin; }

  var BADGE = { in_use: 'In use', unused: 'Not used', early: 'Too early to tell', automatic: 'Runs by itself' };

  function useFact(item) {
    var u = item.uses;
    if (item.verdict === 'in_use') {
      return '<b>Used in ' + u.used_in.toLocaleString() + ' of ' + plural(u.sessions, 'session') + '</b> since ' +
        day(u.since) + ', last on ' + day(u.last_ts) + '.';
    }
    if (item.verdict === 'automatic') return 'Works in the background, so CCC can\'t count its uses.';
    if (item.verdict === 'unused') return '<b>Not used in ' + plural(u.sessions, 'session') + '</b> since ' + day(u.since) + '. Consider removing it.';
    return 'No uses yet. Counting since ' + day(u.since) + '.';
  }

  function costFact(item) {
    var out = item.tokens ? 'Adds about ' + about(item.tokens) + ' tokens to every session' : '';
    if (item.mcp) out += (out ? ', plus' : 'Adds') + ' its tool list';
    if (item.hooks) out += (out ? '. Runs' : 'Runs') + ' its own scripts during sessions';
    return out && out + '.';
  }

  // Where the dashboard opens, or null when it can't from this browser.
  function dashboardHref(item) {
    var d = item.dashboard;
    if (!d || !d.ready || !item.installed || (d.kind === 'local' && !LOCAL)) return null;
    return d.kind === 'file' ? '/addons?open=' + encodeURIComponent(item.id) : d.url;
  }

  function dashboardLink(item, text, cls) {
    var href = dashboardHref(item);
    return '<a class="' + cls + '" href="' + esc(href) + '"' +
      (item.dashboard.kind === 'file' ? ' data-open="' + esc(item.id) + '"' : ' target="_blank" rel="noopener"') + '>' + text + '</a>';
  }

  function dashboardFact(item) {
    var d = item.dashboard;
    if (!d) return '';
    if (!item.installed) return 'Has its own dashboard.';
    if (d.kind === 'file' && !d.ready) return 'Its dashboard appears after your next session ends.';
    if (d.kind === 'local' && !d.ready) return 'Its dashboard opens once a session has started it.';
    if (d.kind === 'local' && !LOCAL) return 'Its dashboard opens only on ' + esc(data.host) + ': ' + esc(d.url);
    return '';
  }

  function card(item) {
    var key = keyOf(item);
    var ids = Object.keys(item.agents);
    var inAgents = ids.filter(function (a) { return item.agents[a].state === 'installed'; });
    var canAdd = ids.filter(function (a) { return item.agents[a].state === 'available'; });
    var mine = job && job.key === key ? job : null;
    var busy = job && job.status === 'running';
    var off = busy ? ' disabled' : '';
    var facts = [];
    // Turned off everywhere: it costs nothing and can't be used.
    var asleep = inAgents.length && inAgents.every(function (a) { return item.agents[a].on === false; });
    if (asleep) facts.push('Turned off, so it adds nothing to your sessions.');
    else {
      if (item.installed) facts.push(useFact(item));
      facts.push(costFact(item));
    }
    facts.push(dashboardFact(item));
    if (item.license && item.license !== 'MIT' && item.license !== 'Apache-2.0' && !item.notes.length) facts.push(esc(item.license));
    item.notes.forEach(function (n) { facts.push(esc(n)); });
    inAgents.forEach(function (a) {
      var after = item.agents[a].after;
      if (after) facts.push(esc(after.text) + (after.url ? ' <a target="_blank" rel="noopener" href="' + esc(after.url) + '">How</a>' : ''));
    });

    var chips = ids.map(function (a) {
      var s = item.agents[a];
      if (s.state === 'installed') return '<span' + (s.on === false ? '' : ' class="has"') + '>' + esc(label(a)) + (s.on === false ? ' (turned off)' : ' ✓') + '</span>';
      // Install covers every agent; a chip adds just that one.
      if (s.state === 'available' && (inAgents.length || canAdd.length > 1)) return '<button type="button" title="Install only in ' + esc(label(a)) + '" data-install="' + esc(item.id) + '" data-agent="' + a + '"' + off + '>+ ' + esc(label(a)) + '</button>';
      return '<span>' + esc(label(a)) + (s.state === 'no_agent' ? ' (not on this computer)' : '') + '</span>';
    }).join('');

    var commands = [];
    canAdd.forEach(function (a) { commands = commands.concat(item.agents[a].commands); });
    var status = '';
    if (mine) {
      status = '<div class="status ' + (mine.status === 'error' ? 'bad' : mine.status === 'done' ? 'good' : '') + '" role="status">' + esc(mine.text) + '</div>';
    }
    var foot = '';
    if (!inAgents.length && canAdd.length) foot += '<button class="btn main" type="button" data-install="' + esc(item.id) + '"' + off + '>Install</button>';
    var opens = dashboardHref(item);
    if (opens) foot += dashboardLink(item, 'Open dashboard', 'btn');
    if (inAgents.length) foot += '<button class="btn quiet" type="button" data-remove="' + esc(key) + '"' + off + '>Remove</button>';
    if (mine && mine.status === 'running') foot += '<button class="btn quiet" type="button" data-cancel="1">Cancel</button>';

    var source = item.url ? '<a target="_blank" rel="noopener" href="' + esc(item.url) + '">' : '';
    // With a dashboard the name opens it, and the author's page moves below.
    var title = opens ? dashboardLink(item, esc(item.name), '') : source ? source + esc(item.name) + '</a>' : esc(item.name);
    if (opens && source) foot += source + 'Source</a>';
    return '<article class="card" data-key="' + esc(key) + '"><div class="top"><h3>' + title + '</h3>' +
      (item.installed && !asleep ? '<span class="badge ' + item.verdict + '">' + BADGE[item.verdict] + '</span>' : '') +
      (item.stars ? '<span class="stars" title="GitHub stars, December 2026">★ ' + stars(item.stars) + '</span>' : '') + '</div>' +
      '<p class="what">' + esc(item.what) + '</p>' +
      '<ul class="facts">' + facts.filter(Boolean).map(function (f) { return '<li>' + f + '</li>'; }).join('') + '</ul>' +
      '<div class="agents">' + chips + '</div>' + status +
      (foot ? '<div class="foot">' + foot + '</div>' : '') +
      (commands.length ? '<details><summary>What Install runs</summary><pre>' + esc(commands.join('\n')) + '</pre></details>' : '') +
      '</article>';
  }

  function render() {
    var open = {};
    document.querySelectorAll('article details[open]').forEach(function (d) { open[d.closest('article').dataset.key] = 1; });
    var mine = data.tools.filter(function (t) { return t.installed; }).concat(data.others);
    var rest = data.tools.filter(function (t) { return !t.installed; });
    var html = '';
    if (mine.length) html += '<h2>Installed</h2><div class="grid">' + mine.map(card).join('') + '</div>';
    if (rest.length) html += '<h2>Popular</h2><div class="grid">' + rest.map(card).join('') + '</div>';
    $('list').innerHTML = html;
    document.querySelectorAll('article').forEach(function (a) {
      var d = a.querySelector('details');
      if (d && open[a.dataset.key]) d.open = true;
    });
  }

  function getJson(url, body) {
    var opts = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' };
    return fetch(url, opts).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || 'Something went wrong (' + r.status + ')');
        return j;
      });
    });
  }

  function load() {
    return getJson('/api/addons').then(function (d) {
      data = d;
      if (d.job && !(job && job.id === d.job)) { job = { id: d.job, key: '', status: 'running', text: '' }; poll(); }
      render();
      clearTimeout(recount);
      if (d.counting) recount = setTimeout(load, 10000);
    }).catch(function (e) {
      if (!data) $('list').innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
    });
  }

  function start(url, body, key, verb) {
    job = { id: null, key: key, status: 'running', verb: verb, text: verb === 'install' ? 'Installing…' : 'Removing…' };
    render();
    getJson(url, body).then(function (r) { job.id = r.job_id; poll(); }).catch(function (e) {
      job.status = 'error'; job.text = e.message; render();
    });
  }

  function poll() {
    var current = job;
    getJson('/api/setup/jobs/' + current.id).then(function (j) {
      if (job !== current) return;
      j = j.job || j;
      if (j.status === 'running') {
        if (j.step_label && current.text !== j.step_label + '…') { current.text = j.step_label + '…'; render(); }
        setTimeout(poll, 1000);
        return;
      }
      current.status = j.status;
      current.text = j.status === 'error' ? (j.error || 'It didn\'t finish') :
        current.verb === 'remove' ? 'Removed. Sessions already open keep it until they end.' : 'Installed. It starts working in new sessions.';
      load().then(function () {
        // The card changes section when it is installed or removed: follow it.
        var moved = document.querySelector('article[data-key="' + CSS.escape(current.key) + '"]');
        if (moved && job === current) moved.scrollIntoView({ block: 'nearest' });
      });
    }).catch(function () {
      if (job !== current) return;
      current.misses = (current.misses || 0) + 1;
      if (current.misses < 5) { setTimeout(poll, 3000); return; }
      // CCC restarted and forgot the job; the list below is read from disk.
      job = null;
      load();
    });
  }

  function openDashboard(id, push) {
    var tool = data && data.tools.filter(function (t) { return t.id === id; })[0];
    if (!tool || !tool.dashboard || tool.dashboard.kind !== 'file' || !tool.dashboard.ready) return;
    $('viewerTitle').textContent = tool.name;
    $('viewerTab').href = tool.dashboard.url;
    $('frame').src = tool.dashboard.url;
    document.body.classList.add('viewing');
    if (push) history.pushState({}, '', '/addons?open=' + encodeURIComponent(id));
    $('back').focus();
  }

  function route() {
    var id = new URLSearchParams(location.search).get('open');
    document.body.classList.remove('viewing');
    if (id) openDashboard(id, false);
    if (!document.body.classList.contains('viewing')) $('frame').removeAttribute('src');
  }

  document.addEventListener('click', function (e) {
    var link = e.target.closest('a[data-open]');
    if (link && !e.metaKey && !e.ctrlKey && !e.shiftKey) { e.preventDefault(); openDashboard(link.dataset.open, true); return; }
    var b = e.target.closest('button');
    if (!b) return;
    if (b.id === 'back') { history.pushState({}, '', '/addons'); route(); return; }
    if (b.dataset.cancel && job && job.id) { getJson('/api/setup/jobs/' + job.id + '/cancel', {}).catch(function () {}); return; }
    if (b.dataset.install) {
      var body = { id: b.dataset.install };
      if (b.dataset.agent) body.agents = [b.dataset.agent];
      start('/api/addons/install', body, b.dataset.install, 'install');
    } else if (b.dataset.remove) {
      var item = data.tools.concat(data.others).filter(function (t) { return keyOf(t) === b.dataset.remove; })[0];
      start('/api/addons/remove', item.id ? { id: item.id } : { plugin: item.plugin, agents: Object.keys(item.agents) }, b.dataset.remove, 'remove');
    }
  });
  window.addEventListener('popstate', route);
  // Coming back from a session: installed state and counts may have moved.
  document.addEventListener('visibilitychange', function () { if (!document.hidden && !(job && job.status === 'running')) load(); });
  load().then(route);
})();
