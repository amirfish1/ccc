/* Annotate mode for /view/ app pages. Notes stay in browser session storage;
   optional cropped screenshots are uploaded only to this CCC server. */
(function () {
  'use strict';

  if (window.__cccAppAnnotate) return;
  window.__cccAppAnnotate = true;
  if (location.hash === '#thumb') return;

  var Z_BASE = 2147483000;
  var notes = [];
  var active = false;
  var launch = null;
  var hud = null;
  var overlay = null;
  var selection = null;
  var selectionLabel = null;
  var editor = null;
  var selectedEl = null;
  var statusTimer = 0;
  var storageKey = 'ccc-app-annotate-notes:' + location.pathname;
  var previewManaged = false;
  try {
    previewManaged = window.parent !== window
      && !!window.frameElement
      && window.frameElement.hasAttribute('data-ccc-content-preview')
      && window.frameElement.classList.contains('file-viewer-frame');
  } catch (_) {
    previewManaged = false;
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function installStyles() {
    if (document.getElementById('ccca-styles')) return;
    var style = el('style');
    style.id = 'ccca-styles';
    style.textContent = [
      '.ccca-ui,.ccca-ui *{box-sizing:border-box}',
      '.ccca-launch:not(.ccck-btn){position:fixed;left:16px;bottom:calc(16px + env(safe-area-inset-bottom));z-index:' + (Z_BASE + 10) + ';min-height:44px;padding:0 16px;border:1px solid rgba(255,255,255,.22);border-radius:999px;background:#1f6feb;color:#fff;font:600 14px/1 system-ui,-apple-system,Segoe UI,sans-serif;box-shadow:0 8px 28px rgba(0,0,0,.32);cursor:pointer}',
      '.ccca-launch:focus-visible,.ccca-hud button:focus-visible,.ccca-editor button:focus-visible,.ccca-editor textarea:focus-visible,.ccca-editor input:focus-visible{outline:3px solid #79c0ff;outline-offset:2px}',
      '.ccca-toast{position:fixed;left:16px;bottom:calc(70px + env(safe-area-inset-bottom));z-index:' + (Z_BASE + 20) + ';max-width:min(360px,calc(100vw - 32px));padding:10px 13px;border:1px solid rgba(255,255,255,.18);border-radius:12px;background:rgba(13,17,23,.95);color:#f0f6fc;font:600 13px/1.35 system-ui,-apple-system,Segoe UI,sans-serif;box-shadow:0 10px 30px rgba(0,0,0,.34)}',
      '.ccca-hud{position:fixed;top:calc(10px + env(safe-area-inset-top));left:50%;transform:translateX(-50%);z-index:' + (Z_BASE + 60) + ';display:flex;align-items:center;gap:8px;max-width:calc(100vw - 16px);padding:8px;border:1px solid rgba(255,255,255,.18);border-radius:16px;background:rgba(13,17,23,.94);color:#f0f6fc;font:13px/1.25 system-ui,-apple-system,Segoe UI,sans-serif;box-shadow:0 12px 36px rgba(0,0,0,.38);backdrop-filter:blur(10px)}',
      '.ccca-hud strong{white-space:nowrap;padding:0 4px}',
      '.ccca-hud button,.ccca-editor button{min-height:36px;padding:0 11px;border:1px solid rgba(255,255,255,.18);border-radius:10px;background:#21262d;color:#f0f6fc;font:600 12px/1 system-ui,-apple-system,Segoe UI,sans-serif;cursor:pointer}',
      '.ccca-hud button[data-act=insert],.ccca-editor button[data-act=save]{border-color:#238636;background:#238636;color:#fff}',
      '.ccca-hud button:hover,.ccca-editor button:hover{filter:brightness(1.13)}',
      '.ccca-status{max-width:34vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#a5d6ff}',
      '.ccca-overlay{position:fixed;inset:0;z-index:' + (Z_BASE + 40) + ';cursor:crosshair;touch-action:pan-x pan-y}',
      '.ccca-selection{position:fixed;z-index:' + (Z_BASE + 45) + ';border:2px solid #58a6ff;border-radius:4px;background:rgba(88,166,255,.12);box-shadow:0 0 0 1px rgba(0,0,0,.25),0 0 24px rgba(88,166,255,.28);pointer-events:none}',
      '.ccca-pick-label{position:fixed;z-index:' + (Z_BASE + 46) + ';max-width:min(480px,calc(100vw - 20px));padding:4px 8px;border-radius:7px;background:#0969da;color:#fff;font:600 11px/1.35 system-ui,-apple-system,Segoe UI,sans-serif;pointer-events:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.ccca-editor{position:fixed;z-index:' + (Z_BASE + 55) + ';width:min(390px,calc(100vw - 20px));max-height:calc(100vh - 20px);overflow:auto;padding:14px;border:1px solid rgba(255,255,255,.18);border-radius:16px;background:#0d1117;color:#f0f6fc;box-shadow:0 18px 56px rgba(0,0,0,.48);font:13px/1.4 system-ui,-apple-system,Segoe UI,sans-serif;cursor:default}',
      '.ccca-editor h2{margin:0 0 6px;font-size:15px;line-height:1.3}',
      '.ccca-target{margin:0 0 10px;padding:7px 8px;border-radius:8px;background:#161b22;color:#8b949e;font:12px/1.35 ui-monospace,SFMono-Regular,Consolas,monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.ccca-editor label{display:block;margin:8px 0 5px;font-weight:650}',
      '.ccca-editor textarea{display:block;width:100%;min-height:88px;resize:vertical;padding:9px 10px;border:1px solid #30363d;border-radius:10px;background:#010409;color:#f0f6fc;font:13px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}',
      '.ccca-check{display:flex!important;align-items:center;gap:8px;margin-top:9px!important;font-weight:500!important;min-height:32px}',
      '.ccca-check input{width:18px;height:18px;margin:0}',
      '.ccca-error{min-height:18px;margin:6px 0 0;color:#ff7b72;font-weight:600}',
      '.ccca-actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:11px}',
      '.ccca-actions .ccca-spacer{flex:1}',
      '@media(max-width:620px){.ccca-hud{top:auto;bottom:calc(10px + env(safe-area-inset-bottom));width:calc(100vw - 16px);justify-content:center;flex-wrap:wrap}.ccca-status{max-width:100%;flex-basis:100%;text-align:center}.ccca-launch{bottom:calc(16px + env(safe-area-inset-bottom))}.ccca-hud button{min-height:40px;flex:1}}',
      '@media print{.ccca-ui{display:none!important}}'
    ].join('\n');
    (document.head || document.documentElement).appendChild(style);
  }

  function loadNotes() {
    try {
      var raw = sessionStorage.getItem(storageKey);
      var parsed = raw ? JSON.parse(raw) : [];
      if (Array.isArray(parsed)) {
        notes = parsed.filter(function (note) {
          return note && typeof note.comment === 'string' && note.comment.trim();
        }).slice(0, 100);
      }
    } catch (_) {
      notes = [];
    }
  }

  function persistNotes() {
    try {
      if (!notes.length) sessionStorage.removeItem(storageKey);
      else sessionStorage.setItem(storageKey, JSON.stringify(notes.slice(0, 100)));
    } catch (_) {
      /* Session storage can be full or disabled; the in-memory notes still work. */
    }
  }

  function emitState() {
    try {
      window.dispatchEvent(new CustomEvent('ccc-app-annotate-state', {
        detail: { active: active, count: notes.length }
      }));
    } catch (_) {}
  }

  function cssEscape(value) {
    if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(value);
    return String(value).replace(/[^a-zA-Z0-9_-]/g, function (ch) {
      return '\\' + ch.charCodeAt(0).toString(16) + ' ';
    });
  }

  function attrEscape(value) {
    return String(value).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  }

  function matchesExactly(selector, node) {
    if (!selector) return false;
    try {
      var matches = document.querySelectorAll(selector);
      return matches.length === 1 && matches[0] === node;
    } catch (_) {
      return false;
    }
  }

  function usefulDataAttributes(node) {
    var preferred = [];
    var rest = [];
    if (!node || !node.attributes) return preferred.concat(rest);
    Array.prototype.forEach.call(node.attributes, function (attr) {
      if (!attr || !attr.name || attr.name.indexOf('data-') !== 0) return;
      if (!/^[a-zA-Z_][a-zA-Z0-9_.:-]*$/.test(attr.name)) return;
      var value = String(attr.value || '').trim();
      if (!value || value.length > 80 || /[\r\n]/.test(value)) return;
      var item = { name: attr.name, value: value };
      if (/^data-(testid|test|cy|qa|id|key|name)$/.test(attr.name)) preferred.push(item);
      else rest.push(item);
    });
    return preferred.concat(rest);
  }

  function simpleCandidates(node) {
    var tag = node.tagName ? node.tagName.toLowerCase() : '';
    var out = [];
    if (node.id) out.push('#' + cssEscape(node.id));
    usefulDataAttributes(node).forEach(function (attr) {
      out.push('[' + attr.name + '="' + attrEscape(attr.value) + '"]');
      out.push(tag + '[' + attr.name + '="' + attrEscape(attr.value) + '"]');
    });
    var classNames = node.classList ? Array.prototype.slice.call(node.classList) : [];
    classNames.forEach(function (cls) {
      if (!cls || cls.indexOf('ccca-') === 0) return;
      out.push('.' + cssEscape(cls));
      out.push(tag + '.' + cssEscape(cls));
    });
    var role = node.getAttribute && node.getAttribute('role');
    if (role && role.length < 40) {
      out.push('[role="' + attrEscape(role) + '"]');
      out.push(tag + '[role="' + attrEscape(role) + '"]');
    }
    out.push(tag);
    return out.filter(Boolean);
  }

  function segmentFor(node) {
    var tag = node.tagName ? node.tagName.toLowerCase() : '*';
    var segment = tag;
    if (node.id) segment += '#' + cssEscape(node.id);
    else {
      var data = usefulDataAttributes(node)[0];
      if (data) segment += '[' + data.name + '="' + attrEscape(data.value) + '"]';
      else if (node.classList && node.classList.length) {
        var cls = null;
        Array.prototype.slice.call(node.classList).some(function (name) {
          if (name && name.indexOf('ccca-') !== 0) {
            cls = name;
            return true;
          }
          return false;
        });
        if (cls) segment += '.' + cssEscape(cls);
      }
    }
    var parent = node.parentElement;
    if (parent) {
      var sameTag = Array.prototype.filter.call(parent.children, function (child) {
        return child.tagName === node.tagName;
      });
      if (sameTag.length > 1) segment += ':nth-of-type(' + (sameTag.indexOf(node) + 1) + ')';
    }
    return segment;
  }

  function selectorFor(node) {
    if (!node || node.nodeType !== 1) return '';
    var candidates = simpleCandidates(node);
    for (var i = 0; i < candidates.length; i += 1) {
      if (matchesExactly(candidates[i], node)) return candidates[i];
    }
    var segments = [];
    var cur = node;
    var depth = 0;
    while (cur && cur.nodeType === 1 && cur !== document.documentElement && depth < 8) {
      segments.unshift(segmentFor(cur));
      var joined = segments.join(' > ');
      if (matchesExactly(joined, node)) return joined;
      if (cur === document.body) break;
      cur = cur.parentElement;
      depth += 1;
    }
    return segments.join(' > ');
  }

  function isVisible(node) {
    if (!node || node.nodeType !== 1) return false;
    var rects = node.getClientRects();
    if (!rects.length) return false;
    var style = window.getComputedStyle(node);
    return style.visibility !== 'hidden' && style.display !== 'none';
  }

  function clipText(text, max) {
    var clean = String(text || '').replace(/\s+/g, ' ').trim();
    var limit = max || 80;
    if (clean.length <= limit) return clean;
    return clean.slice(0, Math.max(0, limit - 1)).trimEnd() + '…';
  }

  function visibleText(node) {
    if (!node || node.nodeType !== 1) return '';
    var tag = node.tagName ? node.tagName.toLowerCase() : '';
    var text = '';
    if (tag === 'input' || tag === 'textarea') text = node.value || node.placeholder || node.getAttribute('aria-label') || '';
    else if (tag === 'select') {
      var selected = node.selectedOptions && node.selectedOptions[0];
      text = selected ? selected.textContent : '';
    } else text = node.innerText || node.textContent || '';
    if (!text.trim()) text = node.getAttribute('aria-label') || node.getAttribute('title') || node.getAttribute('alt') || '';
    return clipText(text, 80);
  }

  function headingBefore(node) {
    var ownHeading = node.matches && node.matches('h1,h2,h3,h4,h5,h6,[role="heading"]') ? node : null;
    if (!ownHeading && node.querySelector) {
      ownHeading = node.querySelector('h1,h2,h3,h4,h5,h6,[role="heading"]');
    }
    if (ownHeading && isVisible(ownHeading) && !ownHeading.closest('.ccca-ui')) {
      return clipText(ownHeading.innerText || ownHeading.textContent || '', 60);
    }
    var headings = document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]');
    var best = '';
    var bestNode = null;
    Array.prototype.forEach.call(headings, function (heading) {
      if (!isVisible(heading)) return;
      if (heading.closest('.ccca-ui')) return;
      if (heading === node || heading.contains(node)) {
        bestNode = heading;
        return;
      }
      var rel = heading.compareDocumentPosition(node);
      if (rel & Node.DOCUMENT_POSITION_FOLLOWING) {
        if (!bestNode || (bestNode.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING)) bestNode = heading;
      }
    });
    if (bestNode) best = clipText(bestNode.innerText || bestNode.textContent || '', 60);
    return best;
  }

  function rowContext(node) {
    var row = node.closest && node.closest('[data-row-name],[data-name],tr,[role="row"],[role="listitem"],li');
    if (!row || row.closest('.ccca-ui')) return '';
    var named = row.getAttribute('data-row-name') || row.getAttribute('data-name') || row.getAttribute('aria-label') || '';
    if (named) return clipText(named, 60);
    var strong = row.querySelector && row.querySelector('strong,b,[role="rowheader"],th,button,a');
    if (strong && isVisible(strong)) return clipText(strong.innerText || strong.textContent || '', 60);
    return clipText(row.innerText || row.textContent || '', 60);
  }

  function contextFor(node) {
    var heading = headingBefore(node);
    var row = rowContext(node);
    var parts = [];
    if (heading) parts.push(heading);
    if (row && row !== heading) parts.push(row);
    if (!parts.length) {
      var labelled = node.closest && node.closest('[aria-label]');
      if (labelled && !labelled.closest('.ccca-ui')) parts.push(clipText(labelled.getAttribute('aria-label'), 60));
    }
    return parts.join(' › ') || clipText(document.title || 'page', 60);
  }

  function firstVisibleText(selector) {
    var nodes = document.querySelectorAll(selector);
    for (var i = 0; i < nodes.length; i += 1) {
      var node = nodes[i];
      if (!isVisible(node) || node.closest('.ccca-ui')) continue;
      var text = clipText(node.innerText || node.textContent || node.getAttribute('aria-label') || '', 60);
      if (text) return text;
    }
    return '';
  }

  function pageState() {
    var tab = firstVisibleText('[role="tab"][aria-selected="true"],[role="tab"][data-state="active"],[role="tab"].active,[role="tab"][aria-current="page"]');
    var open = firstVisibleText('details[open] > summary,[aria-expanded="true"]');
    return 'tab: ' + (tab || 'none') + '; open: ' + (open || 'none') + '; viewport: ' + window.innerWidth + '×' + window.innerHeight;
  }

  function nodeCount(root) {
    try {
      return root.querySelectorAll('*').length + 1;
    } catch (_) {
      return 10000;
    }
  }

  function syncFormState(source, clone) {
    var sourceNodes = [source].concat(Array.prototype.slice.call(source.querySelectorAll('input,textarea,select')));
    var cloneNodes = [clone].concat(Array.prototype.slice.call(clone.querySelectorAll('input,textarea,select')));
    for (var i = 0; i < sourceNodes.length && i < cloneNodes.length; i += 1) {
      var src = sourceNodes[i];
      var dst = cloneNodes[i];
      var tag = src.tagName ? src.tagName.toLowerCase() : '';
      if (tag === 'textarea') dst.textContent = src.value || '';
      else if (tag === 'select') {
        Array.prototype.forEach.call(dst.options || [], function (option, index) {
          if (src.options[index]) option.selected = src.options[index].selected;
        });
      } else if (tag === 'input') {
        if (src.type === 'checkbox' || src.type === 'radio') {
          if (src.checked) dst.setAttribute('checked', '');
          else dst.removeAttribute('checked');
        } else dst.setAttribute('value', src.value || '');
      }
    }
  }

  function inlineComputedStyles(source, clone, budget) {
    if (!source || !clone || budget.count > budget.max) return;
    budget.count += 1;
    var style = window.getComputedStyle(source);
    var css = '';
    for (var i = 0; i < style.length; i += 1) {
      var prop = style[i];
      css += prop + ':' + style.getPropertyValue(prop) + ';';
    }
    clone.setAttribute('style', css);
    var sourceChildren = source.children || [];
    var cloneChildren = clone.children || [];
    for (var child = 0; child < sourceChildren.length && child < cloneChildren.length; child += 1) {
      inlineComputedStyles(sourceChildren[child], cloneChildren[child], budget);
    }
  }

  function captureElementPng(node) {
    return new Promise(function (resolve) {
      if (!node || nodeCount(node) > 1200) {
        resolve(null);
        return;
      }
      var rect = node.getBoundingClientRect();
      var width = Math.max(2, Math.ceil(rect.width));
      var height = Math.max(2, Math.ceil(rect.height));
      if (!width || !height || width * height > 5000000) {
        resolve(null);
        return;
      }
      var clone = node.cloneNode(true);
      syncFormState(node, clone);
      inlineComputedStyles(node, clone, { count: 0, max: 1200 });
      Array.prototype.forEach.call(clone.querySelectorAll('.ccca-ui'), function (ui) {
        ui.remove();
      });
      clone.setAttribute('xmlns', 'http://www.w3.org/1999/xhtml');
      var html = new XMLSerializer().serializeToString(clone);
      var scale = Math.min(2, window.devicePixelRatio || 1);
      var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + width + '" height="' + height + '" viewBox="0 0 ' + width + ' ' + height + '">' +
        '<foreignObject width="100%" height="100%">' + html + '</foreignObject></svg>';
      var image = new Image();
      var done = false;
      var finish = function (blob) {
        if (done) return;
        done = true;
        resolve(blob || null);
      };
      var timer = window.setTimeout(function () { finish(null); }, 5000);
      image.onload = function () {
        try {
          var canvas = document.createElement('canvas');
          canvas.width = Math.max(2, Math.round(width * scale));
          canvas.height = Math.max(2, Math.round(height * scale));
          var ctx = canvas.getContext('2d');
          ctx.scale(scale, scale);
          ctx.drawImage(image, 0, 0, width, height);
          window.clearTimeout(timer);
          canvas.toBlob(function (blob) { finish(blob); }, 'image/png');
        } catch (_) {
          window.clearTimeout(timer);
          finish(null);
        }
      };
      image.onerror = function () {
        window.clearTimeout(timer);
        finish(null);
      };
      image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    });
  }

  function uploadScreenshot(blob) {
    return fetch('/api/upload-image', {
      method: 'POST',
      headers: { 'Content-Type': 'image/png' },
      body: blob
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok || !data.ok || !data.path) throw new Error(data.error || 'upload failed');
        return data.path;
      });
    });
  }

  function formatField(value) {
    return String(value || '').replace(/\r?\n/g, ' ');
  }

  function formatNotes() {
    var lines = ['Page: ' + location.href, ''];
    notes.forEach(function (note, index) {
      lines.push(String(index + 1) + ') comment: ' + formatField(note.comment));
      lines.push('   el: ' + formatField(note.el));
      lines.push('   text: ' + formatField(note.text));
      lines.push('   in: ' + formatField(note.context));
      lines.push('   state: ' + formatField(note.state));
      if (note.screenshot) lines.push('   screenshot: ' + formatField(note.screenshot));
      if (index < notes.length - 1) lines.push('');
    });
    return lines.join('\n');
  }

  function insertIntoBox(box, text, view) {
    var win = view || (box.ownerDocument && box.ownerDocument.defaultView) || window;
    var existing = box.value || '';
    var separator = existing.trim() ? (existing.endsWith('\n') ? '' : '\n\n') : '';
    box.value = existing + separator + text;
    box.dispatchEvent(new win.Event('input', { bubbles: true }));
    box.dispatchEvent(new win.Event('change', { bubbles: true }));
    try {
      box.focus({ preventScroll: true });
      box.setSelectionRange(box.value.length, box.value.length);
    } catch (_) {
      try { box.focus(); } catch (__) { /* ignored */ }
    }
  }

  function frameIsUsable(frame) {
    if (!frame || frame.hidden) return false;
    if (!frame.getClientRects().length) return false;
    try {
      return !!frame.contentDocument;
    } catch (_) {
      return false;
    }
  }

  function findFrameComposer() {
    var frames = document.querySelectorAll('.ccck-frames iframe');
    for (var i = 0; i < frames.length; i += 1) {
      var frame = frames[i];
      if (!frameIsUsable(frame)) continue;
      try {
        var box = frame.contentDocument.getElementById('convInput');
        if (box && !box.disabled && box.offsetParent !== null) return box;
      } catch (_) {
        /* Cross-origin or still-loading frames are skipped. */
      }
    }
    return null;
  }

  function findParentComposer() {
    if (window.parent === window) return null;
    try {
      if (typeof window.parent.cccWorkspaceContext === 'function') {
        var context = window.parent.cccWorkspaceContext();
        if (context && context.input && !context.input.disabled) return context.input;
      }
    } catch (_) {
      return null;
    }
    try {
      var fallback = window.parent.document.getElementById('convInput');
      return fallback && !fallback.disabled ? fallback : null;
    } catch (_) {
      return null;
    }
  }

  function revealComposer() {
    var mode = document.querySelector('.ccck-modes [data-mode="agent"]');
    if (mode && mode.getAttribute('aria-pressed') !== 'true') mode.click();
    var fab = document.querySelector('.ccck-fab');
    if (fab && !fab.hidden) fab.click();
  }

  function insertIntoComposer(text) {
    var attempts = 0;
    revealComposer();
    return new Promise(function (resolve) {
      function tryInsert() {
        if (attempts === 4) revealComposer();
        var box = findFrameComposer() || findParentComposer();
        if (box) {
          try {
            insertIntoBox(box, text, box.ownerDocument && box.ownerDocument.defaultView);
            resolve(true);
            return;
          } catch (_) {
            resolve(false);
            return;
          }
        }
        attempts += 1;
        if (attempts >= 20) {
          resolve(false);
          return;
        }
        window.setTimeout(tryInsert, 300);
      }
      tryInsert();
    });
  }

  function rectBox(rect) {
    return {
      left: Math.max(0, rect.left - 2),
      top: Math.max(0, rect.top - 2),
      width: Math.max(4, rect.width + 4),
      height: Math.max(4, rect.height + 4)
    };
  }

  function placeSelection(node) {
    if (!selection || !node || !isVisible(node)) {
      if (selection) selection.style.display = 'none';
      if (selectionLabel) selectionLabel.style.display = 'none';
      return;
    }
    var box = rectBox(node.getBoundingClientRect());
    selection.style.display = 'block';
    selection.style.left = box.left + 'px';
    selection.style.top = box.top + 'px';
    selection.style.width = box.width + 'px';
    selection.style.height = box.height + 'px';
    selectionLabel.style.display = 'block';
    selectionLabel.textContent = clipText((node.tagName || '').toLowerCase() + ' ' + selectorFor(node), 110);
    var labelTop = box.top - 25;
    if (labelTop < 4) labelTop = Math.min(window.innerHeight - 24, box.top + box.height + 5);
    selectionLabel.style.left = Math.min(Math.max(4, box.left), Math.max(4, window.innerWidth - 220)) + 'px';
    selectionLabel.style.top = labelTop + 'px';
  }

  function annotateTargetAt(x, y) {
    if (!overlay) return null;
    overlay.style.pointerEvents = 'none';
    var found = document.elementFromPoint(x, y);
    overlay.style.pointerEvents = '';
    if (!found || found.nodeType !== 1) return null;
    if (found.closest('.ccca-ui')) return null;
    return found;
  }

  function largerParentFor(node) {
    if (!node || !node.parentElement) return null;
    var base = node.getBoundingClientRect();
    var baseArea = Math.max(1, base.width * base.height);
    var fallback = node.parentElement;
    var cur = node.parentElement;
    for (var depth = 0; cur && cur !== document.documentElement && depth < 4; depth += 1) {
      var rect = cur.getBoundingClientRect();
      var area = rect.width * rect.height;
      if (area >= baseArea * 1.5 ||
          (rect.width >= base.width + 16 && rect.height >= base.height + 10)) {
        return cur;
      }
      cur = cur.parentElement;
    }
    return fallback === document.documentElement ? null : fallback;
  }

  function editorPosition(rect) {
    var width = Math.min(390, window.innerWidth - 20);
    var left = rect.left;
    var top = rect.bottom + 12;
    if (left + width > window.innerWidth - 10) left = window.innerWidth - width - 10;
    if (left < 10) left = 10;
    if (top + 310 > window.innerHeight - 10) top = Math.max(10, rect.top - 322);
    return { left: left, top: top, width: width };
  }

  function closeEditor() {
    if (editor) editor.remove();
    editor = null;
    selectedEl = null;
    placeSelection(null);
  }

  function setStatus(text) {
    if (!hud) return;
    var status = hud.querySelector('[data-k=status]');
    if (!status) return;
    status.textContent = text || '';
    window.clearTimeout(statusTimer);
    if (text) {
      statusTimer = window.setTimeout(function () {
        if (status.isConnected) status.textContent = '';
      }, 4500);
    }
  }

  function updateHudCount() {
    if (!hud) return;
    var count = hud.querySelector('[data-k=count]');
    if (count) count.textContent = notes.length + (notes.length === 1 ? ' note' : ' notes');
  }

  function showEditor(node, initialComment, initialScreenshot) {
    closeEditor();
    selectedEl = node;
    placeSelection(node);
    var rect = node.getBoundingClientRect();
    var pos = editorPosition(rect);
    editor = el('section', 'ccca-ui ccca-editor');
    editor.setAttribute('role', 'dialog');
    editor.setAttribute('aria-modal', 'true');
    editor.setAttribute('aria-label', 'Add annotation note');
    editor.style.left = pos.left + 'px';
    editor.style.top = pos.top + 'px';
    editor.style.width = pos.width + 'px';

    var title = el('h2', '', 'Add note');
    var target = el('p', 'ccca-target', selectorFor(node));
    var commentLabel = el('label', '', 'Comment');
    var commentId = 'ccca-comment-' + Date.now();
    commentLabel.setAttribute('for', commentId);
    var textarea = el('textarea');
    textarea.id = commentId;
    textarea.placeholder = 'What is wrong or worth noting here?';
    textarea.value = initialComment || '';
    var checkLabel = el('label', 'ccca-check');
    var check = el('input');
    check.type = 'checkbox';
    check.checked = !!initialScreenshot;
    checkLabel.appendChild(check);
    checkLabel.appendChild(document.createTextNode('Attach cropped screenshot'));
    var error = el('p', 'ccca-error');
    error.setAttribute('aria-live', 'polite');
    var actions = el('div', 'ccca-actions');
    var parentButton = el('button', '', 'Parent');
    parentButton.type = 'button';
    parentButton.dataset.act = 'parent';
    var cancelButton = el('button', '', 'Cancel');
    cancelButton.type = 'button';
    cancelButton.dataset.act = 'cancel';
    var spacer = el('span', 'ccca-spacer');
    var saveButton = el('button', '', 'Save note');
    saveButton.type = 'button';
    saveButton.dataset.act = 'save';
    actions.appendChild(parentButton);
    actions.appendChild(cancelButton);
    actions.appendChild(spacer);
    actions.appendChild(saveButton);
    editor.appendChild(title);
    editor.appendChild(target);
    editor.appendChild(commentLabel);
    editor.appendChild(textarea);
    editor.appendChild(checkLabel);
    editor.appendChild(error);
    editor.appendChild(actions);
    overlay.appendChild(editor);
    window.setTimeout(function () {
      textarea.focus();
      textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    }, 0);

    parentButton.addEventListener('click', function () {
      var parent = selectedEl && largerParentFor(selectedEl);
      if (!parent || parent === document.documentElement) {
        error.textContent = 'No larger parent box is available.';
        return;
      }
      var comment = textarea.value;
      var wantsShot = check.checked;
      showEditor(parent, comment, wantsShot);
      setStatus('Selected parent box.');
    });
    cancelButton.addEventListener('click', closeEditor);
    saveButton.addEventListener('click', function () {
      var comment = textarea.value.trim();
      if (!comment) {
        error.textContent = 'Type a comment before saving this note.';
        textarea.focus();
        return;
      }
      error.textContent = '';
      saveButton.disabled = true;
      parentButton.disabled = true;
      cancelButton.disabled = true;
      saveButton.textContent = check.checked ? 'Capturing…' : 'Saving…';
      var node = selectedEl;
      var info = {
        comment: comment,
        el: selectorFor(node),
        text: visibleText(node),
        context: contextFor(node),
        state: pageState(),
        screenshot: ''
      };
      var screenshotPromise = check.checked
        ? captureElementPng(node).then(function (blob) {
            if (!blob) throw new Error('capture unavailable');
            return uploadScreenshot(blob);
          })
        : Promise.resolve('');
      screenshotPromise.then(function (path) {
        info.screenshot = path || '';
        notes.push(info);
        persistNotes();
        updateHudCount();
        emitState();
        closeEditor();
        setStatus(check.checked && !path ? 'Note saved; screenshot unavailable.' : 'Note ' + notes.length + ' saved.');
      }).catch(function () {
        notes.push(info);
        persistNotes();
        updateHudCount();
        emitState();
        closeEditor();
        setStatus('Note saved without screenshot.');
      });
    });
  }

  function swallowPageEvent(event) {
    if (event.target && event.target.closest && event.target.closest('.ccca-editor')) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.stopImmediatePropagation) event.stopImmediatePropagation();
  }

  function buildOverlay() {
    overlay = el('div', 'ccca-ui ccca-overlay');
    selection = el('div', 'ccca-selection');
    selection.style.display = 'none';
    selectionLabel = el('div', 'ccca-pick-label');
    selectionLabel.style.display = 'none';
    overlay.appendChild(selection);
    overlay.appendChild(selectionLabel);
    document.body.appendChild(overlay);

    overlay.addEventListener('pointermove', function (event) {
      if (editor) return;
      var node = annotateTargetAt(event.clientX, event.clientY);
      placeSelection(node);
    }, true);
    overlay.addEventListener('pointerdown', function (event) {
      if (event.target && event.target.closest && event.target.closest('.ccca-editor')) return;
      swallowPageEvent(event);
      if (editor) return;
      var node = annotateTargetAt(event.clientX, event.clientY);
      if (!node) return;
      showEditor(node, '', false);
    }, true);
    overlay.addEventListener('pointerup', swallowPageEvent, true);
    overlay.addEventListener('click', swallowPageEvent, true);
    overlay.addEventListener('dblclick', swallowPageEvent, true);
    overlay.addEventListener('contextmenu', swallowPageEvent, true);
  }

  function clearNotesWithConfirmation() {
    if (!notes.length) {
      setStatus('No notes to clear.');
      return;
    }
    if (!window.confirm('Discard ' + notes.length + ' annotation note' + (notes.length === 1 ? '' : 's') + '?')) return;
    notes = [];
    persistNotes();
    updateHudCount();
    emitState();
    setStatus('Notes discarded.');
  }

  function showToast(text) {
    var toast = el('div', 'ccca-ui ccca-toast', text);
    toast.setAttribute('role', 'status');
    document.body.appendChild(toast);
    window.setTimeout(function () { toast.remove(); }, 4200);
  }

  function finishNotes() {
    if (!notes.length) {
      setStatus('No notes yet — tap an element first.');
      return;
    }
    var insertButton = hud && hud.querySelector('[data-act=insert]');
    if (insertButton) {
      insertButton.disabled = true;
      insertButton.textContent = 'Inserting…';
    }
    var text = formatNotes();
    insertIntoComposer(text).then(function (ok) {
      if (insertButton) {
        insertButton.disabled = false;
        insertButton.textContent = 'Insert notes';
      }
      if (!ok) {
        setStatus('Open the app conversation or session composer, then try again.');
        return;
      }
      var insertedCount = notes.length;
      notes = [];
      persistNotes();
      stopAnnotating();
      showToast(insertedCount + ' annotation note' + (insertedCount === 1 ? '' : 's') + ' inserted into the composer.');
      if (launch) launch.focus();
    });
  }

  function buildHud() {
    hud = el('div', 'ccca-ui ccca-hud');
    hud.setAttribute('role', 'region');
    hud.setAttribute('aria-label', 'Annotation controls');
    var count = el('strong', '', '0 notes');
    count.dataset.k = 'count';
    var status = el('span', 'ccca-status');
    status.dataset.k = 'status';
    status.setAttribute('aria-live', 'polite');
    var insertButton = el('button', '', 'Insert notes');
    insertButton.type = 'button';
    insertButton.dataset.act = 'insert';
    var clearButton = el('button', '', 'Clear');
    clearButton.type = 'button';
    clearButton.dataset.act = 'clear';
    var exitButton = el('button', '', 'Exit');
    exitButton.type = 'button';
    exitButton.dataset.act = 'exit';
    hud.appendChild(count);
    hud.appendChild(insertButton);
    hud.appendChild(clearButton);
    hud.appendChild(exitButton);
    hud.appendChild(status);
    document.body.appendChild(hud);
    insertButton.addEventListener('click', finishNotes);
    clearButton.addEventListener('click', clearNotesWithConfirmation);
    exitButton.addEventListener('click', function () { stopAnnotating(); });
    updateHudCount();
  }

  function startAnnotating() {
    if (active) return;
    active = true;
    if (launch) launch.hidden = true;
    buildOverlay();
    buildHud();
    setStatus(notes.length ? 'Existing notes kept locally.' : 'Tap an element to annotate it.');
    emitState();
  }

  function stopAnnotating() {
    if (!active) return;
    active = false;
    closeEditor();
    if (overlay) overlay.remove();
    if (hud) hud.remove();
    overlay = null;
    hud = null;
    selection = null;
    selectionLabel = null;
    if (launch) launch.hidden = false;
    emitState();
  }

  function trapEditorTab(event) {
    if (!editor || event.key !== 'Tab') return false;
    var focusable = editor.querySelectorAll('button,input,textarea,[tabindex]:not([tabindex="-1"])');
    if (!focusable.length) return false;
    var first = focusable[0];
    var last = focusable[focusable.length - 1];
    if (event.shiftKey && (document.activeElement === first || !editor.contains(document.activeElement))) {
      last.focus();
      return true;
    }
    if (!event.shiftKey && document.activeElement === last) {
      first.focus();
      return true;
    }
    if (!editor.contains(document.activeElement)) {
      first.focus();
      return true;
    }
    return false;
  }

  function handleKeydown(event) {
    if (!active) return;
    if (trapEditorTab(event)) {
      event.preventDefault();
      return;
    }
    if (event.key !== 'Escape') return;
    if (editor) closeEditor();
    else stopAnnotating();
    event.preventDefault();
  }

  function boot() {
    if (!document.body) {
      window.setTimeout(boot, 50);
      return;
    }
    installStyles();
    loadNotes();
    launch = el('button', 'ccca-ui ccca-launch', '✎ Annotate');
    launch.type = 'button';
    launch.setAttribute('aria-label', 'Annotate this app page');
    launch.addEventListener('click', startAnnotating);
    if (!previewManaged) {
      document.body.appendChild(launch);
      window.dispatchEvent(new Event('ccc:app-annotate-ready'));
    }
    document.addEventListener('keydown', handleKeydown, true);
    window.addEventListener('resize', function () {
      if (selectedEl) placeSelection(selectedEl);
    });
    document.addEventListener('scroll', function () {
      if (selectedEl) placeSelection(selectedEl);
    }, true);
  }

  window.CCCAppAnnotate = {
    start: startAnnotating,
    stop: stopAnnotating,
    toggle: function () {
      if (active) stopAnnotating();
      else startAnnotating();
    },
    insert: finishNotes,
    isActive: function () { return active; },
    count: function () { return notes.length; },
    isPreviewManaged: function () { return previewManaged; }
  };

  boot();
}());
