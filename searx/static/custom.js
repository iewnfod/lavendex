/* SearXNG custom: site names in results + query-term highlighting */

/* SITE_NAMES comes from searx/static/site-names.js -- rendered at build time
   from the why-no-site-names data (git submodule under searx/custom/vendor/,
   `make site-names.sync` locally / the Docker build does it).  base.html may
   load further site-names-<list>.js files after it, which merge optional
   lists into SITE_NAMES ([site_names] in custom.toml).  Those script tags sit
   above this file; the guard keeps custom.js working (showing bare domains)
   when the file is missing. */
if (typeof SITE_NAMES === "undefined") { var SITE_NAMES = {}; }

function matchSiteName(domain) {
  if (!domain) return null;
  domain = domain.toLowerCase();
  var best = null;
  for (var key in SITE_NAMES) {
    if (domain === key || domain.endsWith("." + key)) {
      if (best === null || key.length > best.length) best = key;
    }
  }
  return best ? SITE_NAMES[best] : null;
}

function prettyPath(u) {
  var p = u.pathname.replace(/\/+$/, "");
  if (u.search) p += u.search;
  return decodeURIComponent(p.replace(/\//g, " › "));
}

document.addEventListener('DOMContentLoaded', function () {
  /* ---- 0. sync autocomplete "open" state onto .search_box ---- */
  var acBox = document.querySelector('.search_box .autocomplete');
  if (acBox) {
    var sbox = acBox.closest('.search_box');
    var syncOpen = function () {
      /* only treat as open when there are NON-EMPTY suggestions */
      var hasItems = false;
      acBox.querySelectorAll('li').forEach(function (li) {
        if (li.classList.contains('no-item-found')) return;
        if ((li.textContent || '').trim().length > 0) hasItems = true;
      });
      if (acBox.classList.contains('open') && hasItems) sbox.classList.add('ac-open');
      else sbox.classList.remove('ac-open');
      /* hide the dropdown entirely while it only holds an empty <ul> */
      acBox.classList.toggle('ac-empty', !hasItems);
    };
    if (window.MutationObserver) {
      new MutationObserver(syncOpen).observe(acBox, {
        attributes: true, attributeFilter: ['class'],
        childList: true, subtree: true
      });
    }
    syncOpen();
    /* re-check on every interaction - covers refocus sequences */
    var qInput = document.getElementById('q');
    if (qInput) {
      ['focus', 'blur', 'input', 'keydown', 'click'].forEach(function (ev) {
        qInput.addEventListener(ev, syncOpen, true);
      });
      /* the stock JS re-opens with STALE suggestions on every focus;
         - empty input: clear the list and close it
         - non-empty input: re-trigger the autocompleter fetch */
      qInput.addEventListener('focus', function () {
        if (!qInput.value.trim()) {
          setTimeout(function () {
            var ul = acBox.querySelector('ul');
            if (ul) ul.replaceChildren();
            acBox.classList.remove('open');
            syncOpen();
          }, 0);
        } else {
          setTimeout(function () {
            qInput.dispatchEvent(new Event('input', { bubbles: true }));
          }, 0);
        }
      });
    }
  }

  /* ---- 0b. footer links: a link that starts a wrapped line loses its "|" ----
     Each link is an unbreakable .footer-link; the separator is its ::before
     (see custom.css).  Mark the first link of every line so CSS can drop it. */
  document.querySelectorAll('footer .footer-right p').forEach(function (p) {
    var mark = function () {
      var top = null;
      p.querySelectorAll('.footer-link').forEach(function (link) {
        var t = Math.round(link.getBoundingClientRect().top);
        link.classList.toggle('line-start', t !== top);
        top = t;
      });
    };
    mark();
    if (window.ResizeObserver) new ResizeObserver(mark).observe(p);
  });

  /* ---- 1. rewrite the url line: site name + domain/path ---- */
  document.querySelectorAll('article.result .url_header').forEach(function (a) {
    var wrapper = a.querySelector('.url_wrapper');
    if (!wrapper) return;
    var u;
    try { u = new URL(a.href); } catch (e) { return; }
    var domain = u.hostname.replace(/^www\./, '');
    var name = matchSiteName(domain) || domain;
    var o1 = wrapper.querySelector('.url_o1');
    var o2 = wrapper.querySelector('.url_o2');
    var full = u.origin + (prettyPath(u) ? " " + prettyPath(u) : "");
    if (o1) {
      o1.innerHTML = '';
      o1.textContent = name;
    }
    if (o2) {
      o2.innerHTML = '';
      /* prepend relative publish date if the result has one */
      var article = a.closest('article.result');
      var tEl = article ? article.querySelector('time.published_date, time[datetime]') : null;
      if (tEl) {
        var dt = new Date(tEl.getAttribute('datetime'));
        if (!isNaN(dt.getTime())) {
          var s = (Date.now() - dt.getTime()) / 1000;
          var rel;
          if (s < 60) rel = '刚刚';
          else if (s < 3600) rel = Math.floor(s / 60) + '分钟前';
          else if (s < 86400) rel = Math.floor(s / 3600) + '小时前';
          else if (s < 2592000) rel = Math.floor(s / 86400) + '天前';
          else if (s < 31536000) rel = Math.floor(s / 2592000) + '个月前';
          else rel = Math.floor(s / 31536000) + '年前';
          var relSpan = document.createElement('span');
          relSpan.className = 'pub-rel';
          relSpan.textContent = rel + ' · ';
          o2.appendChild(relSpan);
          tEl.remove();
        }
      }
      o2.appendChild(document.createTextNode(full));
    }
  });

  /* ---- 2. highlight query terms in snippets ---- */
  var q = document.getElementById('q');
  var query = q ? q.value.trim() : '';
  if (!query) return;

  var terms = query.toLowerCase().split(/\s+/).filter(function (t) {
    return t.length > 1 && !/^[!@]/.test(t);
  });
  if (!terms.length) return;

  document.querySelectorAll('article.result .content').forEach(function (el) {
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);

    nodes.forEach(function (node) {
      var text = node.nodeValue;
      var lower = text.toLowerCase();

      var ranges = [];
      terms.forEach(function (t) {
        var start = 0;
        while (true) {
          var i = lower.indexOf(t, start);
          if (i < 0) break;
          ranges.push([i, i + t.length]);
          start = i + t.length;
        }
      });
      if (!ranges.length) return;

      ranges.sort(function (a, b) { return a[0] - b[0]; });
      var merged = [];
      ranges.forEach(function (r) {
        if (merged.length && r[0] <= merged[merged.length - 1][1]) {
          merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], r[1]);
        } else {
          merged.push(r);
        }
      });

      var frag = document.createDocumentFragment();
      var pos = 0;
      merged.forEach(function (r) {
        if (r[0] > pos) frag.appendChild(document.createTextNode(text.slice(pos, r[0])));
        var m = document.createElement('mark');
        m.className = 'hl';
        m.textContent = text.slice(r[0], r[1]);
        frag.appendChild(m);
        pos = r[1];
      });
      if (pos < text.length) frag.appendChild(document.createTextNode(text.slice(pos)));
      node.parentNode.replaceChild(frag, node);
    });
  });
});

/* ---- account menu (top-right avatar): click-away closes it ----
   A click anywhere outside the open menu closes it and still lands on
   the page (no overlay, so nothing is blocked while the menu is open). */
document.addEventListener('click', function (e) {
  var menu = document.querySelector('details.account_menu[open]');
  if (!menu || menu.contains(e.target)) return;
  menu.removeAttribute('open');
});
/* Escape also closes it */
document.addEventListener('keydown', function (e) {
  if (e.key !== 'Escape') return;
  var menu = document.querySelector('details.account_menu[open]');
  if (menu) menu.removeAttribute('open');
});
