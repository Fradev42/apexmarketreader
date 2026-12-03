/* Valutakeuze (currency selector).
 *
 * The server renders every amount in EUR as <span class="money" data-amount="…"
 * data-currency="…" data-kind="original|aggregate">. This script converts them to the
 * currency chosen in the top bar, with the indicative rates embedded in the page
 * (<script type="application/json" id="fx-rates">), and remembers the choice.
 *
 * Amounts are minor units. A conversion goes via EUR cents, rounded half away from
 * zero, exactly as the server does (money.py), so the EUR strings are identical.
 * Percentages are never touched. No libraries.
 */
(function (global) {
  'use strict';

  var KEY = 'apex-valuta';
  var MINUS = '−';
  var cache = {};

  function formatter(currency) {
    if (!cache[currency]) {
      cache[currency] = new Intl.NumberFormat('nl-BE', {
        style: 'currency', currency: currency, maximumFractionDigits: 0
      });
    }
    return cache[currency];
  }

  function exponent(rates, currency) {
    var e = rates && rates.exponents ? rates.exponents[currency] : undefined;
    return e === undefined ? 2 : e;
  }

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

  /* "€ 1.234.567"; signed: "+€ 20.000" / "−€ 2.500" (as money.format_minor) */
  function formatMinor(minor, currency, signed, rates) {
    var major = minor / Math.pow(10, exponent(rates, currency));
    if (!signed) return formatter(currency).format(major);
    var whole = roundHalfAway(major);
    if (whole === 0) return formatter(currency).format(0);
    return (whole > 0 ? '+' : MINUS) + formatter(currency).format(Math.abs(whole));
  }

  function symbolOf(currency) {
    var parts = formatter(currency).formatToParts(1);
    for (var i = 0; i < parts.length; i++) if (parts[i].type === 'currency') return parts[i].value;
    return currency;
  }

  var plainNumber = new Intl.NumberFormat('nl-BE', { maximumFractionDigits: 0 });

  /* Chart axes: "€ 450k", "€ 1,5 mln", "€ 800" (as money.format_axis) */
  function formatAxis(minor, currency, rates) {
    var amount = roundHalfAway(minor / Math.pow(10, exponent(rates, currency)));
    var sym = symbolOf(currency) + ' ';
    if (Math.abs(amount) >= 1000000) {
      var tenths = roundHalfAway(amount / 100000);
      var text = (tenths % 10 === 0 ? String(tenths / 10) : (tenths / 10).toFixed(1));
      return sym + text.replace('.', ',') + ' mln';
    }
    if (Math.abs(amount) >= 1000) return sym + plainNumber.format(roundHalfAway(amount / 1000)) + 'k';
    return sym + plainNumber.format(amount);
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
  var select = doc.getElementById('valuta-keuze');
  if (!source || !select) { done(); return; }
  var rates;
  try { rates = JSON.parse(source.textContent); } catch (e) { done(); return; }
  var allowed = rates.currencies || ['EUR'];

  var stored = null;
  try { stored = global.localStorage.getItem(KEY); } catch (e) { stored = null; }
  var current = allowed.indexOf(stored) >= 0 ? stored : 'EUR';
  select.value = current;
  if (current !== 'EUR') apply(current, rates, doc);
  done();

  select.addEventListener('change', function () {
    var value = allowed.indexOf(select.value) >= 0 ? select.value : 'EUR';
    apply(value, rates, doc);
    try { global.localStorage.setItem(KEY, value); } catch (e) { /* private mode */ }
  });
})(this);
