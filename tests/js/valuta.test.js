// Unit tests for the currency script (no browser needed): `node --test tests/js/`.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const v = require('../../src/apex_market_reader/static/valuta.js');
const f = require(path.join(__dirname, '..', 'fixtures', 'money_format.json'));

const exps = { EUR: 2, GBP: 2, USD: 2, CHF: 2, JPY: 0, SEK: 2, AUD: 2 };
const fmtRates = { rates: {}, exponents: exps };

test('formats exactly like the shared fixtures (and the server)', () => {
  for (const c of f.format) assert.equal(v.formatMinor(c.minor, c.currency, false, fmtRates), c.text);
  for (const c of f.signed) assert.equal(v.formatMinor(c.minor, c.currency, true, fmtRates), c.text);
  for (const c of f.axis) assert.equal(v.formatAxis(c.minor, c.currency, fmtRates), c.text);
});

test('converts via EUR cents, as the server does', () => {
  for (const c of f.convert) assert.equal(v.convertMinor(c.minor, c.from, c.to, f.rates), c.expected);
  assert.equal(v.convertMinor(100, 'JPY', 'EUR', f.rates), null); // no rate: not converted
});

test('original amounts: parenthetical only when the currency differs', () => {
  const gbp = { amount: '42300000', currency: 'GBP', kind: 'original' };
  let out = v.render(gbp, 'EUR', f.rates);
  assert.deepEqual(out, { main: '€ 484.758', orig: '(£ 423.000)', showOrig: true });
  out = v.render(gbp, 'GBP', f.rates);
  assert.equal(out.main, '£ 423.000');
  assert.equal(out.showOrig, false);
});

test('aggregates never show a parenthetical, signed ones keep their sign', () => {
  const total = { amount: '61750000', currency: 'EUR', kind: 'aggregate' };
  assert.deepEqual(v.render(total, 'GBP', f.rates).showOrig, false);
  assert.equal(v.render(total, 'GBP', f.rates).main, '£ 538.831');
  const change = { amount: '-600000', currency: 'EUR', kind: 'aggregate', sign: 'always' };
  assert.equal(v.render(change, 'EUR', f.rates).main, '−€ 6.000');
  assert.equal(v.render(change, 'GBP', f.rates).showOrig, false);
});

test('a range is one unit with one parenthetical', () => {
  const est = { low: '40000000', high: '45000000', currency: 'GBP', kind: 'original' };
  const out = v.render(est, 'EUR', f.rates);
  assert.equal(out.main, '€ 458.400 – € 515.700');
  assert.equal(out.orig, '(£ 400.000 – £ 450.000)');
  assert.equal(v.render({ low: '', high: '45000000', currency: 'GBP' }, 'GBP', f.rates).main,
    'tot £ 450.000');
});

test('templates fill in every amount and keep literal braces', () => {
  const text = v.fillTemplate('{{x}} {0}; {1}', [[42300000, 'GBP', 'original'], [100, 'EUR', 'aggregate']], 'EUR', f.rates);
  assert.equal(text, '{x} € 484.758 (£ 423.000); € 1');
});
