// Browser check of the currency setting (manual; needs Playwright and a built, served site).
// The select is on /systeem/ only; every other page applies the stored choice.
//   node tests/browser/valuta-check.js http://localhost:8765/ [screenshot prefix]
const { chromium } = require('playwright');
const base = process.argv[2] || 'http://localhost:8765/';
const prefix = process.argv[3] || '';
const PAGES = { home: '', portfolio: 'klanten/klant-a-collectie-leie/', lot: 'lots/' };
(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: 1440, height: 900 } });
  const p = await ctx.newPage();
  const errors = [];
  p.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  p.on('pageerror', e => errors.push(String(e)));
  // find a GBP lot page from the market table
  await p.goto(base + 'markt/');
  const gbpLot = await p.evaluate(() => {
    const row = [...document.querySelectorAll('#lots tbody tr')].find(tr => tr.querySelector('.money[data-currency="GBP"]'));
    return row.querySelector('a.lot-link').getAttribute('href').replace('../', '');
  });
  const snap = () => p.evaluate(() => ({
    sel: document.getElementById('valuta-keuze') && document.getElementById('valuta-keuze').value,
    visibleSelect: !!document.querySelector('.valuta') && getComputedStyle(document.querySelector('.valuta')).display !== 'none',
    mains: [...document.querySelectorAll('.money')].slice(0, 400).map(e => (e.querySelector('.money-main') || e).textContent),
    origsShown: [...document.querySelectorAll('.money[data-kind="original"]')].map(e => {
      const o = e.querySelector('.money-orig'); return o ? { cur: e.dataset.currency, shown: !o.hidden, text: o.textContent } : null; }).filter(Boolean),
    aggOrig: document.querySelectorAll('.money[data-kind="aggregate"] .money-orig').length,
    pcts: [...document.querySelectorAll('.pil, .stip-waarde, .delta-pct, .vs')].map(e => e.textContent).join('|'),
    rates: !!document.getElementById('fx-rates'),
  }));
  const out = {};
  // 1. GBP lot in EUR: € main with (£ …) below
  await p.goto(base + gbpLot);
  let s = await snap();
  out.lotEUR = { sel: s.sel, selectShown: s.visibleSelect, first: s.mains.slice(0, 3), gbpOrigShown: s.origsShown.filter(o => o.cur === 'GBP').every(o => o.shown) };
  const pctEUR = s.pcts;
  if (prefix) await p.screenshot({ path: `${prefix}-lot-eur-1440.png`, fullPage: true });
  // 2. switch to GBP on the system page, then back to the lot
  await p.goto(base + 'systeem/');
  await p.selectOption('#valuta-keuze', 'GBP');
  await p.goto(base + gbpLot);
  s = await snap();
  out.lotGBP = { first: s.mains.slice(0, 3), gbpOrigHidden: s.origsShown.filter(o => o.cur === 'GBP').every(o => !o.shown), eurOrigShown: s.origsShown.filter(o => o.cur === 'EUR').every(o => o.shown), pctsUnchanged: s.pcts === pctEUR, allMainsGBP: s.mains.every(m => /£/.test(m)) };
  if (prefix) await p.screenshot({ path: `${prefix}-lot-gbp-1440.png`, fullPage: true });
  // 3. persists across navigation and reload
  for (const [name, path] of Object.entries({ home: '', portfolio: 'klanten/klant-a-collectie-leie/' })) {
    await p.goto(base + path);
    s = await snap();
    out[name + 'GBP'] = { sel: s.sel, allMainsGBP: s.mains.every(m => /£/.test(m)), aggOrig: s.aggOrig, sample: s.mains.slice(0, 4) };
    if (prefix) await p.screenshot({ path: `${prefix}-${name}-gbp-1440.png`, fullPage: true });
  }
  await p.goto(base + 'systeem/'); await p.reload(); s = await snap(); out.reloadSel = s.sel;
  // 4. back to EUR: strings identical to the server's
  await p.selectOption('#valuta-keuze', 'EUR');
  await p.goto(base + 'klanten/klant-a-collectie-leie/');
  const jsEUR = (await snap()).mains;
  const server = await (await ctx.request.get(base + 'klanten/klant-a-collectie-leie/')).text();
  const p2 = await ctx.newPage(); await p2.setContent(server.replace(/<script src=[^>]*valuta[^>]*><\/script>/, ''));
  const serverEUR = await p2.evaluate(() => [...document.querySelectorAll('.money')].slice(0, 400).map(e => (e.querySelector('.money-main') || e).textContent));
  out.eurParity = { same: JSON.stringify(jsEUR) === JSON.stringify(serverEUR), n: jsEUR.length, diff: jsEUR.map((v, i) => v === serverEUR[i] ? null : [v, serverEUR[i]]).filter(Boolean).slice(0, 5) };
  out.errors = errors;
  console.log(JSON.stringify(out, null, 1));
  await b.close();
})();
