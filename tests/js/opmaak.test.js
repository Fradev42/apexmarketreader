// The formatting script against the same hand-written cases as tests/test_formatting.py.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const o = require('../../src/apex_market_reader/static/opmaak.js');
const cases = require(path.join(__dirname, '..', 'fixtures', 'formatting_cases.json'));
const money = require(path.join(__dirname, '..', 'fixtures', 'money_format.json'));

const exps = { JPY: 0 };
const exp = (c) => (exps[c] === undefined ? 2 : exps[c]);

test('change in percent: signed, one decimal, U+202F, U+2212', () => {
  for (const [v, text] of cases.pct_change) assert.equal(o.formatPctChange(v), text, String(v));
});

test('share: unsigned whole percent', () => {
  for (const [v, text] of cases.pct) assert.equal(o.formatPct(v), text, String(v));
  for (const [v, d, text] of cases.pct_decimals) assert.equal(o.formatPct(v, d), text, String(v));
});

test('exchange rate: four decimals', () => {
  for (const [v, text] of cases.fx_rate) assert.equal(o.formatFxRate(v), text, String(v));
});

test('numbers', () => {
  for (const [v, text] of cases.number) assert.equal(o.formatNumber(v), text, String(v));
});

test('dates: all twelve months, short and long', () => {
  for (const [iso, short, long] of cases.date) {
    assert.equal(o.formatDate(iso), short);
    assert.equal(o.formatDateLong(iso), long);
    assert.equal(o.formatDate(new Date(iso + 'T12:00:00Z')), short);
  }
  assert.equal(o.formatDate(null), '');
});

test('money: identical to the server', () => {
  for (const c of money.format) assert.equal(o.formatMinor(c.minor, c.currency, false, exp(c.currency)), c.text);
  for (const c of money.signed) assert.equal(o.formatMinor(c.minor, c.currency, true, exp(c.currency)), c.text);
  for (const c of money.axis) assert.equal(o.formatAxis(c.minor, c.currency, exp(c.currency)), c.text);
});
