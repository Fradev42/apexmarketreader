"""The definitions of the metrics and terms used on the site, in plain Dutch.

One place: the footnotes on Overzicht, Markt and Klanten and the glossary on Systeem
(``#methode``) all read their text from :data:`DEFINITIONS`, so the explanation cannot
drift from page to page. The computations they describe live in ``dashboard.py``
(market) and ``portfolio.py`` (collections).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Definition:
    key: str
    term: str
    text: str
    where: str  # the pages that use it


DEFINITIONS: tuple[Definition, ...] = (
    Definition(
        "verkoopratio",
        "Verkoopratio",
        "Verkochte lots (ook na de veiling) gedeeld door de aangeboden lots. Ingetrokken lots "
        "werden niet aangeboden en tellen niet mee; lots met een onbekend resultaat tellen als "
        "aangeboden maar niet verkocht.",
        "Overzicht, Markt",
    ),
    Definition(
        "totale_verkopen",
        "Totale verkopen",
        "De som van de verkoopprijzen van de verkochte lots, in euro. Een verkoop zonder "
        "opgeslagen wisselkoers wordt niet meegeteld.",
        "Markt",
    ),
    Definition(
        "mediaan",
        "Mediaan resultaat",
        "De middelste verkoopprijs van de verkochte lots, in euro: de helft verkocht voor meer, "
        "de helft voor minder.",
        "Overzicht",
    ),
    Definition(
        "schatting",
        "Boven, binnen of onder de schatting",
        "Boven: de verkoopprijs ligt boven de hoge schatting. Binnen: tussen de lage en de hoge "
        "schatting. Onder: onder de lage schatting. Vergeleken in de munt van de schatting, dus "
        "zonder wisselkoers; alleen verkochte lots met een prijs en een schatting tellen mee.",
        "Markt, lotpagina's",
    ),
    Definition(
        "prijsbasis",
        "Hamerprijs of prijs incl. opgeld",
        "De hamerprijs is het bod waarop de hamer viel; de prijs incl. opgeld telt daar de "
        "commissie van het veilinghuis bij. Prijzen staan zoals elk veilinghuis ze meldt. In "
        "totalen, medianen en vergelijkingen worden beide soorten samen geteld, zonder "
        "omrekening: de prijsbasis staat bij elk lot.",
        "Markt, lotpagina's",
    ),
    Definition(
        "indicatieve_koers",
        "Indicatieve koers",
        "Eén wisselkoers per munt: de laatste opgeslagen ECB-referentiekoers. Alle bedragen in "
        "een andere munt worden daarmee omgerekend, niet met de koers op de verkoopdatum.",
        "alle pagina's",
    ),
    Definition(
        "indicatieve_waarde",
        "Indicatieve waarde",
        "De laatste waardering van een wagen door de adviseur. Een inschatting, geen "
        "gegarandeerde marktwaarde.",
        "Overzicht, Klanten",
    ),
    Definition(
        "sinds_aankoop",
        "Sinds aankoop",
        "De laatste indicatieve waarde min de aankoopprijs, voor de wagens die nog in de "
        "collectie zijn en waarvan beide bekend zijn.",
        "Overzicht, Klanten",
    ),
    Definition(
        "waardeverloop",
        "Waardeverloop",
        "De totale indicatieve waarde van de wagens die nu in de collectie zijn, vanaf de datum "
        "waarop elk van die wagens gewaardeerd was; aankopen en verkopen tellen dus niet mee.",
        "Klanten",
    ),
    Definition(
        "matching_numbers",
        "Matching numbers",
        "De motor, versnellingsbak en andere hoofdonderdelen zijn de originele van de wagen, "
        "volgens het veilinghuis. Ja, nee of niet vermeld.",
        "Markt, lotpagina's, Klanten",
    ),
    Definition(
        "restauratiestatus",
        "Restauratiestatus",
        "Hoe de wagen er volgens de bron bij staat: concoursstaat, origineel, gedeeltelijk of "
        "volledig gerestaureerd, restomod (gerestaureerd met moderne techniek), "
        "restauratieproject (nog te restaureren), of niet vermeld.",
        "Markt, lotpagina's, Klanten",
    ),
    Definition(
        "na_veiling",
        "Verkocht na de veiling",
        "Het lot bleef op de veiling onverkocht maar werd kort daarna alsnog verkocht. Telt als "
        "verkocht.",
        "Overzicht, Markt",
    ),
    Definition(
        "ingetrokken",
        "Ingetrokken",
        "Het lot werd voor de veiling teruggetrokken en dus niet aangeboden. Het wordt bewaard "
        "maar telt niet mee in de verkoopratio.",
        "Markt",
    ),
)

BY_KEY = {d.key: d for d in DEFINITIONS}


def define(key: str) -> str:
    """The definition text of ``key`` (plain text; escape it for HTML)."""
    return BY_KEY[key].text
