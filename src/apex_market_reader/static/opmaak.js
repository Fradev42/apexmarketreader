/* Opmaak: every number, percentage, date, amount and exchange rate the browser writes.
 *
 * The JavaScript twin of formatting.py: the same conventions, the same output, checked
 * against the same examples (tests/fixtures/formatting_cases.json, money_format.json).
 *   +15,3 %  −4,0 %  0,0 %   change in percent (U+202F before %, U+2212 minus)
 *   87 %                     share, whole percent
 *   15 nov. 2025             date (long form "15 november 2025" for tooltips only)
 *   € 1.234.567              money, exactly as Intl.NumberFormat('nl-BE') writes it
 *   1,0737                   exchange rate, four decimals
 * The month table is written out, not taken from the browser's locale data.
 */
(function (global) {
  'use strict';

  var NBSP = ' ';
  var NNBSP = ' ';
  var MINUS = '−';
  var EMPTY = '—';
  var MONTHS = ['januari', 'februari', 'maart', 'april', 'mei', 'juni', 'juli', 'augustus',
    'september', 'oktober', 'november', 'december'];
  var MONTHS_SHORT = ['jan.', 'feb.', 'mrt.', 'apr.', 'mei', 'jun.', 'jul.', 'aug.', 'sep.',
    'okt.', 'nov.', 'dec.'];

  /* Half away from zero on the decimal value: round(x * 10^d) from the decimal string, so
     0.05 -> 0.1 (as in Python's Decimal), never 0.0 by binary float error. */
  function roundScaled(x, d) {
    var s = String(Math.abs(Number(x)));
    if (s.indexOf('e') >= 0) s = Math.abs(Number(x)).toFixed(20);
    var parts = s.split('.');
    var intPart = parts[0], frac = (parts[1] || '') + '0'.repeat(d + 1);
    var digits = (intPart + frac.slice(0, d)).replace(/^0+(?=\d)/, '');
    var n = Number(digits) + (Number(frac.charAt(d)) >= 5 ? 1 : 0);
    return Number(x) < 0 ? -n : n;
  }

  function roundHalfAway(x) { return roundScaled(x, 0); }

  function digits(n) {
    return String(Math.abs(n)).replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  }

  function formatNumber(n) { return (n < 0 ? MINUS : '') + digits(n); }

  function formatPctChange(pct) {
    if (pct === null || pct === undefined) return EMPTY;
    var t = roundScaled(pct, 1);
    var text = Math.floor(Math.abs(t) / 10) + ',' + (Math.abs(t) % 10) + NNBSP + '%';
    if (t === 0) return text;
    return (t > 0 ? '+' : MINUS) + text;
  }

  function formatPct(share, decimals) {
    if (share === null || share === undefined) return EMPTY;
    decimals = decimals || 0;
    var scaled = roundScaled(share, decimals + 2);  /* x 100 on the decimal digits */
    var s = String(Math.abs(scaled));
    while (s.length < decimals + 1) s = '0' + s;
    var text = decimals ? s.slice(0, -decimals) + ',' + s.slice(-decimals) : s;
    return (scaled < 0 ? MINUS : '') + text + NNBSP + '%';
  }

  function formatFxRate(rate) {
    var t = roundScaled(rate, 4);
    var s = String(Math.abs(t));
    while (s.length < 5) s = '0' + s;
    return (t < 0 ? MINUS : '') + s.slice(0, -4) + ',' + s.slice(-4);
  }

  /* "2025-11-15" or a Date (its calendar day in UTC) -> {y, m, d} */
  function parts(value) {
    if (value === null || value === undefined || value === '') return null;
    if (typeof value === 'string') {
      var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
      return m ? { y: Number(m[1]), m: Number(m[2]), d: Number(m[3]) } : null;
    }
    return { y: value.getUTCFullYear(), m: value.getUTCMonth() + 1, d: value.getUTCDate() };
  }

  function formatDate(value) {
    var p = parts(value);
    return p ? p.d + ' ' + MONTHS_SHORT[p.m - 1] + ' ' + p.y : '';
  }

  function formatDateLong(value) {
    var p = parts(value);
    return p ? p.d + ' ' + MONTHS[p.m - 1] + ' ' + p.y : '';
  }

  /* ---------------------------------------------------------------- money (Intl nl-BE) */

  var cache = {};
  function intl(currency) {
    if (!cache[currency]) {
      cache[currency] = new Intl.NumberFormat('nl-BE', {
        style: 'currency', currency: currency, maximumFractionDigits: 0
      });
    }
    return cache[currency];
  }

  function symbolOf(currency) {
    var ps = intl(currency).formatToParts(1);
    for (var i = 0; i < ps.length; i++) if (ps[i].type === 'currency') return ps[i].value;
    return currency;
  }

  /* Whole units: "€ 1.234.567", "€ -2.500" (as formatting.format_money) */
  function formatMoney(amount, currency) {
    return intl(currency).format(roundHalfAway(amount));
  }

  /* Minor units; signed: "+€ 20.000" / "−€ 2.500" (as formatting.format_minor) */
  function formatMinor(minor, currency, signed, exponent) {
    var e = exponent === undefined ? 2 : exponent;
    var whole = roundHalfAway(minor / Math.pow(10, e));
    if (!signed || whole === 0) return formatMoney(whole, currency);
    return (whole > 0 ? '+' : MINUS) + formatMoney(Math.abs(whole), currency);
  }

  /* Chart axes: "€ 450k", "€ 1,5 mln", "€ 800" (as formatting.format_axis) */
  function formatAxis(minor, currency, exponent) {
    var e = exponent === undefined ? 2 : exponent;
    var amount = roundHalfAway(minor / Math.pow(10, e));
    var head = symbolOf(currency) + NBSP + (amount < 0 ? '-' : '');
    if (Math.abs(amount) >= 1000000) {
      var tenths = Math.abs(roundHalfAway(amount / 100000));
      var units = Math.floor(tenths / 10), tenth = tenths % 10;
      return head + units + (tenth ? ',' + tenth : '') + NBSP + 'mln';
    }
    if (Math.abs(amount) >= 1000) return head + digits(roundHalfAway(amount / 1000)) + 'k';
    return head + digits(amount);
  }

  var api = {
    roundHalfAway: roundHalfAway, formatNumber: formatNumber,
    formatPctChange: formatPctChange, formatPct: formatPct, formatFxRate: formatFxRate,
    formatDate: formatDate, formatDateLong: formatDateLong,
    formatMoney: formatMoney, formatMinor: formatMinor, formatAxis: formatAxis,
    symbolOf: symbolOf
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else global.apexOpmaak = api;
})(this);
