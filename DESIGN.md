<!-- huisstijl:begin 2603c416201c04df gegenereerd uit apex-detailing/huisstijl, niet met de hand aanpassen -->
# DESIGN.md: APEX-thema

Kleuren, typografie en regels van www.apexcollectioncare.be, om in een ander project te hergebruiken.
Leg dit bestand in de hoofdmap van het nieuwe project: AI-hulpmiddelen (Claude Code, de skill impeccable, Lovable)
lezen het en houden zich aan de stijl.

## Karakter

Rustig, betrouwbaar, ingetogen en verzorgd. Klassiek, niet trendy. Gemaakt voor een ouder publiek (55+):
grote letters, veel ruimte, hoog contrast, niets dat beweegt of opspringt.

## Kleuren

| Naam | Hex | Gebruik |
|---|---|---|
| Crème | `#F7F4EE` | achtergrond van elke pagina |
| Donker crème | `#EFEAE0` | afwisselende secties |
| Wit (warm) | `#FFFDF9` | kaarten, formuliervelden |
| Bijna-zwart | `#1E1E1E` | lopende tekst (15,9:1 op crème) |
| Zachte tekst | `#3D3A35` | secundaire tekst (10,6:1). Nooit lichter grijs gebruiken. |
| **Racegroen** | `#1F3A2E` | hoofdkleur: titels, links, knoppen, groene vlakken (11,6:1) |
| Racegroen donker | `#15281F` | hover van groene knoppen |
| **Bordeaux** | `#6B1E24` | spaarzaam accent: bovenschriften, actieve menu-items, focusrand, één detail per scherm |
| Lijn | `#D9D3C7` | scheidingslijnen en kaartranden, nooit voor tekst |
| Lijn sterk | `#8A8170` | randen van formuliervelden (3:1) |

Verhouding: ± 80 % crème, 15 % racegroen en tekst, hooguit 5 % bordeaux.

### Statussen

Overal dezelfde vier, als donkere tekst op een zacht vlak (minstens 7:1) en altijd met een woord erbij:
in orde (`#1F3A2E` op `#E1EAE3`), let op (`#5A3F0C` op `#F3E7CC`), fout of geannuleerd (`#6B1E24` op `#F2DFDD`)
en neutraal (`#3D3A35` op `#E8E3D8`).

## Typografie

- **Titels:** Libre Caslon Text, gewicht 400, in racegroen.
- **Tekst, menu, knoppen:** Source Sans 3 (variabel), gewicht 400; vet = 650.
- **Basismaat:** 18 px op smartphone, 19 px op tablet en desktop. Nooit kleiner dan 16 px.
- Regelhoogte 1,6; hooguit ± 70 tekens per regel.
- Bovenschriften: hoofdletters, klein (0,85 rem), letterafstand 0,14 em, bordeaux.

## Vormen en ruimte

- Hoeken 4 px: strak, niet rond. Geen schaduwen op kaarten; een dunne lijn volstaat.
- Ruime secties (56 tot 104 px boven en onder), inhoud hooguit 72 rem breed.
- Knoppen minstens 52 px hoog. Hoofdknop: racegroen vlak met witte tekst. Tweede knop: racegroene rand, transparant.

## Toegankelijkheid (niet onderhandelbaar)

- Contrast minstens AA voor alles, AAA voor lopende tekst.
- Hover nooit alleen met kleur: ook onderlijning of rand.
- Zichtbare focusrand (3 px bordeaux; wit op groene vlakken).
- Geen carrousels, geen pop-ups, geen automatisch afspelende video, en beweging uit bij `prefers-reduced-motion`.
- Links in lopende tekst zijn onderlijnd.

## Niet doen

- Geen kleurverlopen, glans, neon of donkere modus met andere kleuren.
- Geen extra accentkleuren (blauw, oranje, ...). Voor een status gelden enkel de vier hierboven.
- Geen lichtgrijze tekst op crème.
<!-- huisstijl:eind -->
