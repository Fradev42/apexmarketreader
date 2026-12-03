// Unit tests for the section drawer's helpers (no browser needed): `node --test tests/js/`.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const lade = require('../../src/apex_market_reader/static/lade.js');

test('focus trap: Tab wraps from the last item to the first, Shift+Tab the other way', () => {
  const items = ['sluiten', 'a1', 'a2', 'a3'];
  assert.equal(lade.nextFocus(items, 'a3', false), 'sluiten');
  assert.equal(lade.nextFocus(items, 'sluiten', true), 'a3');
  assert.equal(lade.nextFocus(items, 'a1', false), null); // the browser moves on by itself
  assert.equal(lade.nextFocus(items, 'a2', true), null);
  assert.equal(lade.nextFocus(items, 'elders', false), 'sluiten'); // focus outside: pull it in
  assert.equal(lade.nextFocus(items, 'elders', true), 'a3');
  assert.equal(lade.nextFocus([], 'a1', false), null);
});

test('current section: the last one whose top passed the reading line', () => {
  const tops = [
    { id: 'samenvatting', top: -900 },
    { id: 'instellingen', top: -100 },
    { id: 'build', top: 150 },
    { id: 'bronnen', top: 700 },
  ];
  assert.equal(lade.currentSection(tops, 200), 'build');
  assert.equal(lade.currentSection(tops, 0), 'instellingen');
  // Before the first section reaches the line, the first one is current.
  assert.equal(lade.currentSection([{ id: 'samenvatting', top: 400 }], 200), 'samenvatting');
  assert.equal(lade.currentSection([], 200), null);
});
