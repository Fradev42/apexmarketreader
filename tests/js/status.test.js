// Unit tests for the status chip's age check (no browser needed): `node --test tests/js/`.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const s = require('../../src/apex_market_reader/static/status.js');

const BUILT = '2026-12-03T12:00:00Z';
const HOUR = 36e5;
const at = (hours) => Date.parse(BUILT) + hours * HOUR;

// A minimal stand-in for the chip element.
function chip(status) {
  const attrs = {
    'data-status': status,
    'data-built-at': BUILT,
    'data-warn-after-hours': '48',
    'data-error-after-hours': '168',
    title: 'Gegevens opgebouwd op 3 dec. 2026, 13:00',
    'aria-label': 'Status: OK. Gegevens opgebouwd op 3 dec. 2026, 13:00',
  };
  const icon = { textContent: status === 'ok' ? '✓' : status === 'fout' ? '✕' : '!' };
  return {
    icon,
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    setAttribute: (k, v) => { attrs[k] = v; },
    querySelector: () => icon,
  };
}

test('age alone: ok under 48 h, aandacht after, fout after 7 days', () => {
  assert.equal(s.ageState(BUILT, at(1), 48, 168), 'ok');
  assert.equal(s.ageState(BUILT, at(72), 48, 168), 'aandacht');
  assert.equal(s.ageState(BUILT, at(192), 48, 168), 'fout');
  assert.equal(s.ageState('geen datum', at(1), 48, 168), null);
  assert.equal(s.ageState(BUILT, at(1), undefined, 168), null); // no thresholds: no check
});

test('1 hour old: the build-time state stays', () => {
  const c = chip('ok');
  assert.equal(s.apply(c, at(1)), 'ok');
  assert.equal(c.getAttribute('data-oud'), null);
  assert.equal(c.icon.textContent, '✓');
});

test('3 days old: ok becomes aandacht, with the reason in title and label', () => {
  const c = chip('ok');
  assert.equal(s.apply(c, at(72)), 'aandacht');
  assert.equal(c.getAttribute('data-status'), 'aandacht');
  assert.equal(c.icon.textContent, '!');
  assert.match(c.getAttribute('title'), /Let op: opgebouwd 3 dagen geleden$/);
  assert.match(c.getAttribute('aria-label'), /Let op: opgebouwd 3 dagen geleden$/);
});

test('8 days old: becomes fout', () => {
  const c = chip('aandacht');
  assert.equal(s.apply(c, at(192)), 'fout');
  assert.equal(c.icon.textContent, '✕');
});

test('never lowers a build-time state', () => {
  const c = chip('fout');
  assert.equal(s.apply(c, at(72)), 'fout'); // age says aandacht: fout stays
  assert.equal(c.getAttribute('data-oud'), null);
  assert.equal(s.apply(chip('aandacht'), at(1)), 'aandacht');
  assert.equal(s.raise('fout', 'ok'), 'fout');
  assert.equal(s.raise('ok', 'fout'), 'fout');
});
