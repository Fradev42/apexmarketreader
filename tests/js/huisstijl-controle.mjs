/**
 * Controleert dat niemand een gegenereerd huisstijlblok met de hand aanpaste.
 * Elk blok draagt een vingerafdruk van zijn inhoud; klopt die niet, dan faalt de controle.
 * Gebruik: node <pad>/controle.mjs [map van de repo]
 */
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

export const vingerafdruk = (tekst) => createHash('sha256').update(tekst.trim()).digest('hex').slice(0, 16);
export const BLOK = /huisstijl:begin ([0-9a-f]{16})[^\n]*\n([\s\S]*?)\n[^\n]*huisstijl:eind/g;

export function controleer(map) {
  const bestanden = execFileSync('git', ['ls-files', '-co', '--exclude-standard'], { cwd: map, encoding: 'utf8' })
    .split('\n').filter((f) => /\.(css|js|mjs|ts|md)$/.test(f) && !f.startsWith('huisstijl/'));
  const fout = [];
  let aantal = 0;
  for (const f of bestanden) {
    if (!existsSync(join(map, f))) continue;
    for (const [, hash, inhoud] of readFileSync(join(map, f), 'utf8').matchAll(BLOK)) {
      aantal++;
      if (vingerafdruk(inhoud) !== hash) fout.push(f);
    }
  }
  return { aantal, fout };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { aantal, fout } = controleer(process.argv[2] || process.cwd());
  if (fout.length || !aantal) {
    console.error(aantal
      ? `Huisstijl met de hand aangepast in: ${fout.join(', ')}. Pas huisstijl/bron.mjs in de repo apex-detailing aan en genereer opnieuw.`
      : 'Geen huisstijlblokken gevonden.');
    process.exit(1);
  }
  console.log(`Huisstijl in orde (${aantal} blokken).`);
}
