// "Page with section drawer" (layout.drawer_page): the left menu of a long page.
// Wide screens (>= 64em): a sticky column, open by default; the "Inhoud" button collapses
// it, and the choice is remembered (localStorage "apex-lade", read early by HEAD_SCRIPT as
// html[data-lade-dicht] so a closed drawer does not flash open).
// Narrow screens: closed; the button opens it over the page with a dimmed backdrop. Esc,
// a backdrop click or choosing a link closes it; focus stays inside while it is open, the
// page behind is inert, and focus returns to the button.
// The link of the section in view gets aria-current="location" (IntersectionObserver).
// Without JS the drawer is a plain list of links (CSS). Tested in tests/js/lade.test.js.
(function (global) {
  'use strict';
  var KEY = 'apex-lade';
  var WIDE = '(min-width: 64em)';

  // The focusable element Tab (or Shift+Tab) should move to, wrapping inside `items`.
  function nextFocus(items, current, back) {
    if (!items.length) return null;
    var i = items.indexOf(current);
    if (i === -1) return back ? items[items.length - 1] : items[0];
    if (back) return i === 0 ? items[items.length - 1] : null;
    return i === items.length - 1 ? items[0] : null;
  }

  // The section to mark as current: the last one whose top has passed the reading line.
  function currentSection(tops, line) {
    var id = tops.length ? tops[0].id : null;
    for (var i = 0; i < tops.length; i++) if (tops[i].top <= line) id = tops[i].id;
    return id;
  }

  function init(doc, win) {
    var root = doc.querySelector('[data-lade]');
    if (!root) return;
    var html = doc.documentElement;
    var nav = root.querySelector('.lade');
    var button = root.querySelector('.lade-knop');
    var close = root.querySelector('.lade-sluit');
    var backdrop = root.querySelector('.lade-achtergrond');
    var links = Array.prototype.slice.call(nav.querySelectorAll('a[href^="#"]'));
    var wide = win.matchMedia(WIDE);
    var outside = Array.prototype.slice.call(
      doc.querySelectorAll('body > :not(main), .lade-inhoud'));
    button.hidden = false;

    function isOpen() {
      return wide.matches ? !html.hasAttribute('data-lade-dicht') : root.hasAttribute('data-open');
    }
    function sync() { button.setAttribute('aria-expanded', String(isOpen())); }
    function setInert(on) {
      outside.forEach(function (el) { if (on) el.setAttribute('inert', ''); else el.removeAttribute('inert'); });
    }
    function openOverlay() {
      root.setAttribute('data-open', '');
      backdrop.hidden = false;
      setInert(true);
      sync();
      (close || links[0]).focus();
    }
    function closeOverlay(returnFocus) {
      if (!root.hasAttribute('data-open')) return;
      root.removeAttribute('data-open');
      backdrop.hidden = true;
      setInert(false);
      sync();
      if (returnFocus) button.focus();
    }

    button.addEventListener('click', function () {
      if (wide.matches) {
        var closed = !html.hasAttribute('data-lade-dicht');
        html.toggleAttribute('data-lade-dicht', closed);
        try { win.localStorage.setItem(KEY, closed ? 'dicht' : 'open'); } catch (e) { /* private mode */ }
        sync();
      } else if (root.hasAttribute('data-open')) {
        closeOverlay(true);
      } else {
        openOverlay();
      }
    });
    if (close) close.addEventListener('click', function () { closeOverlay(true); });
    backdrop.addEventListener('click', function () { closeOverlay(true); });
    links.forEach(function (a) {
      a.addEventListener('click', function () { if (!wide.matches) closeOverlay(false); });
    });
    doc.addEventListener('keydown', function (e) {
      if (!root.hasAttribute('data-open')) return;
      if (e.key === 'Escape') { e.preventDefault(); closeOverlay(true); return; }
      if (e.key !== 'Tab') return;
      var items = Array.prototype.slice.call(nav.querySelectorAll('a[href], button'));
      var to = nextFocus(items, doc.activeElement, e.shiftKey);
      if (to) { e.preventDefault(); to.focus(); }
    });
    var onChange = function () { closeOverlay(false); sync(); };
    if (wide.addEventListener) wide.addEventListener('change', onChange);
    else if (wide.addListener) wide.addListener(onChange);
    sync();

    // The section in view: re-evaluated whenever a section crosses the viewport.
    var sections = links.map(function (a) {
      return doc.getElementById(a.getAttribute('href').slice(1));
    }).filter(Boolean);
    function mark() {
      var line = win.innerHeight * 0.3;
      var id = currentSection(sections.map(function (s) {
        return { id: s.id, top: s.getBoundingClientRect().top };
      }), line);
      links.forEach(function (a) {
        if (a.getAttribute('href') === '#' + id) a.setAttribute('aria-current', 'location');
        else a.removeAttribute('aria-current');
      });
    }
    if ('IntersectionObserver' in win) {
      var io = new win.IntersectionObserver(mark, { rootMargin: '0px 0px -70% 0px' });
      sections.forEach(function (s) { io.observe(s); });
    }
    mark();
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { nextFocus: nextFocus, currentSection: currentSection, init: init };
  } else if (global.document) {
    init(global.document, global);
  }
})(this);
