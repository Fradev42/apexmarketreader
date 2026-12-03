// The status chip in the header (layout.status_chip): its state is set at build time
// (ok / aandacht / fout, from system_report.BuildStatus). This only checks the age of the
// build in the browser and can only raise that state, never lower it: older than
// data-warn-after-hours -> "aandacht", older than data-error-after-hours -> "fout".
// The thresholds come from the page (config), not from this file. Inlined in every page;
// without JS the build-time state stands. Tested in tests/js/status.test.js.
(function (global) {
  'use strict';
  var ORDER = ['ok', 'aandacht', 'fout'];
  var ICON = { ok: '✓', aandacht: '!', fout: '✕' };

  // The state the age alone gives, or null when the timestamp cannot be read.
  function ageState(builtAt, now, warnHours, errorHours) {
    var t = Date.parse(builtAt);
    if (!isFinite(t) || !(warnHours > 0) || !(errorHours > 0)) return null;
    var hours = (now - t) / 36e5;
    if (hours > errorHours) return 'fout';
    if (hours > warnHours) return 'aandacht';
    return 'ok';
  }

  // The worse of two states.
  function raise(current, byAge) {
    return ORDER.indexOf(byAge) > ORDER.indexOf(current) ? byAge : current;
  }

  function ageText(builtAt, now) {
    var days = Math.floor((now - Date.parse(builtAt)) / 864e5);
    if (days >= 2) return 'opgebouwd ' + days + ' dagen geleden';
    return 'opgebouwd ' + Math.floor((now - Date.parse(builtAt)) / 36e5) + ' uur geleden';
  }

  // Update one chip element; returns the state it now shows.
  function apply(chip, now) {
    var built = chip.getAttribute('data-built-at');
    var current = chip.getAttribute('data-status') || 'ok';
    var byAge = ageState(
      built, now,
      Number(chip.getAttribute('data-warn-after-hours')),
      Number(chip.getAttribute('data-error-after-hours'))
    );
    if (!byAge) return current;
    var next = raise(current, byAge);
    if (next === current) return current;
    var why = 'Let op: ' + ageText(built, now);
    chip.setAttribute('data-status', next);
    chip.setAttribute('data-oud', '');
    var icon = chip.querySelector('.statuschip-icoon');
    if (icon) icon.textContent = ICON[next];
    chip.setAttribute('title', chip.getAttribute('title') + ' · ' + why);
    chip.setAttribute('aria-label', chip.getAttribute('aria-label') + ' · ' + why);
    return next;
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { ageState: ageState, raise: raise, apply: apply };
  } else if (global.document) {
    var chips = global.document.querySelectorAll('.statuschip');
    for (var i = 0; i < chips.length; i++) apply(chips[i], Date.now());
  }
})(this);
