/* Valutakeuze (currency selector).
 *
 * The server renders every amount in EUR as <span class="money" data-amount="…"
 * data-currency="…" data-kind="original|aggregate">. This script converts them to the
 * currency chosen under Instellingen on the system page (the gear in the top bar), with
 * the indicative rates embedded in the page (<script type="application/json"
 * id="fx-rates">). The choice is kept in localStorage ("apex-valuta") and applied on every
 * page; only the system page has the select.
 *
 * Amounts are minor units. A conversion goes via EUR cents, rounded half away from
 * zero, exactly as the server does (money.py), so the EUR strings are identical.
 * Percentages are never touched. Formatting: opmaak.js. No libraries.
 */
(function (global) {
  'use strict';

  var KEY = 'apex-valuta';
  /* All formatting lives in opmaak.js (loaded before this file; required in node). */
  var O = typeof module !== 'undefined' && module.exports ? require('./opmaak.js')
    : global.apexOpmaak;

  function exponent(rates, currency) {
    var e = rates && rates.exponents ? rates.exponents[currency] : undefined;
    return e === undefined ? 2 : e;
  }

  /* Conversion arithmetic (not formatting): half away from zero on the float product,
     exactly as money.DisplayRates.to_eur_minor is checked against in the tests. */
  function roundHalfAway(x) {
    return x < 0 ? -Math.round(-x) : Math.round(x);
  }

  /* minor units of `from` -> minor units of `to` (null when a rate is missing) */
  function convertMinor(minor, from, to, rates) {
    if (from === to) return minor;
    var rf = rates.rates[from], rt = rates.rates[to];
    if (rf === undefined || rt === undefined) return null;
    var eurCents = roundHalfAway(minor / Math.pow(10, exponent(rates, from)) * Number(rf) * 100);
    if (to === 'EUR') return eurCents;
    return roundHalfAway(eurCents / 100 / Number(rt) * Math.pow(10, exponent(rates, to)));
  }

  function formatMinor(minor, currency, signed, rates) {
    return O.formatMinor(minor, currency, signed, exponent(rates, currency));
  }

  function formatAxis(minor, currency, rates) {
    return O.formatAxis(minor, currency, exponent(rates, currency));
  }

  function rangeText(low, high) {
    if (low && high) return low + ' – ' + high;
    if (low) return 'vanaf ' + low;
    return high ? 'tot ' + high : '';
  }

  /* One amount as plain text (templates): "€ 94.545 (£ 82.500)" when converted. */
  function plain(minor, currency, kind, target, rates) {
    if (minor === null || currency === null) return '';
    if (kind === 'aggregate') {
      var agg = convertMinor(minor, 'EUR', target, rates);
      return agg === null ? formatMinor(minor, 'EUR', false, rates)
        : formatMinor(agg, target, false, rates);
    }
    var conv = convertMinor(minor, currency, target, rates);
    if (conv === null || currency === target) return formatMinor(minor, currency, false, rates);
    return formatMinor(conv, target, false, rates) + ' (' +
      formatMinor(minor, currency, false, rates) + ')';
  }

  function fillTemplate(template, values, target, rates) {
    return template.replace(/\{(\d+)\}/g, function (_, i) {
      var v = values[Number(i)];
      return v ? plain(v[0], v[1], v[2], target, rates) : '';
    }).replace(/\{\{/g, '{').replace(/\}\}/g, '}');
  }

  /* What one .money element shows in `target`: {main, orig, showOrig} */
  function render(data, target, rates) {
    var cur = data.currency, kind = data.kind, signed = data.sign === 'always';
    if (data.low !== undefined || data.high !== undefined) {
      var lo = data.low === undefined || data.low === '' ? null : Number(data.low);
      var hi = data.high === undefined || data.high === '' ? null : Number(data.high);
      var can = convertMinor(0, cur, target, rates) !== null;
      var to = can ? target : cur;
      var shown = function (v) {
        return v === null ? '' : formatMinor(can ? convertMinor(v, cur, target, rates) : v, to, false, rates);
      };
      var orig = function (v) { return v === null ? '' : formatMinor(v, cur, false, rates); };
      return {
        main: rangeText(shown(lo), shown(hi)),
        orig: '(' + rangeText(orig(lo), orig(hi)) + ')',
        showOrig: to !== cur
      };
    }
    var amount = Number(data.amount);
    var from = kind === 'aggregate' ? 'EUR' : cur;
    var conv = convertMinor(amount, from, target, rates);
    var shownCur = conv === null ? from : target;
    var shownMinor = conv === null ? amount : conv;
    var main = data.format === 'axis' ? formatAxis(shownMinor, shownCur, rates)
      : formatMinor(shownMinor, shownCur, signed, rates);
    return {
      main: main,
      orig: '(' + formatMinor(amount, from, false, rates) + ')',
      showOrig: kind !== 'aggregate' && shownCur !== from
    };
  }

  function apply(target, rates, doc) {
    var els = doc.querySelectorAll('.money');
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      var out = render(el.dataset, target, rates);
      var main = el.querySelector('.money-main');
      if (main) main.textContent = out.main; else el.textContent = out.main;
      var orig = el.querySelector('.money-orig');
      if (orig) {
        orig.textContent = out.orig;
        orig.hidden = !out.showOrig;
      }
    }
    var tpl = doc.querySelectorAll('[data-money-template]');
    for (var j = 0; j < tpl.length; j++) {
      var t = tpl[j];
      var text = fillTemplate(t.dataset.moneyTemplate, JSON.parse(t.dataset.moneyValues), target, rates);
      if (t.dataset.moneyTarget === 'text') t.textContent = text;
      else t.setAttribute(t.dataset.moneyTarget, text);
    }
    doc.documentElement.setAttribute('data-valuta', target);
  }

  var api = {
    convertMinor: convertMinor, formatMinor: formatMinor, formatAxis: formatAxis,
    plain: plain, fillTemplate: fillTemplate, render: render
  };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
    return;
  }
  global.apexValuta = api;

  var doc = global.document;
  var done = function () { doc.documentElement.removeAttribute('data-valuta-wacht'); };
  var source = doc.getElementById('fx-rates');
  var select = doc.getElementById('valuta-keuze');  /* only on the system page */
  if (!source) { done(); return; }
  var rates;
  try { rates = JSON.parse(source.textContent); } catch (e) { done(); return; }
  var allowed = rates.currencies || ['EUR'];

  function stored() {
    var value = null;
    try { value = global.localStorage.getItem(KEY); } catch (e) { value = null; }
    return allowed.indexOf(value) >= 0 ? value : 'EUR';
  }

  var current = stored();
  if (select) select.value = current;
  if (current !== 'EUR') apply(current, rates, doc);
  done();

  /* A page restored from the back/forward cache still shows the currency it had; the
     choice may have changed on the system page since. */
  global.addEventListener('pageshow', function (event) {
    if (!event.persisted) return;
    var now = stored();
    if (select) select.value = now;
    if (now !== doc.documentElement.getAttribute('data-valuta')) apply(now, rates, doc);
  });

  if (select) {
    select.addEventListener('change', function () {
      var value = allowed.indexOf(select.value) >= 0 ? select.value : 'EUR';
      apply(value, rates, doc);
      try { global.localStorage.setItem(KEY, value); } catch (e) { /* private mode */ }
    });
  }
})(this);
