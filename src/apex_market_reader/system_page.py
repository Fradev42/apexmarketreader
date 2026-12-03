"""The system page (/systeem/): the internal reference for how APEX Market Reader works.

Renders a :class:`~apex_market_reader.system_report.SystemReport` (all numbers come from
there) into thirteen sections, in this order, each with a stable anchor and listed in the
table of contents at the top. Plain HTML and CSS: works without JavaScript, except the
currency selector.
"""

import datetime as dt
from collections.abc import Sequence
from html import escape
from typing import TYPE_CHECKING

from apex_market_reader import __version__
from apex_market_reader.definitions import DEFINITIONS
from apex_market_reader.formatting import (
    format_date,
    format_datetime_utc,
    format_fx_rate,
    format_number,
    format_pct,
)
from apex_market_reader.layout import (
    DRAWER_SCRIPT,
    STATUS_LOOK,
    Chrome,
    DrawerLink,
    badge,
    drawer_page,
    missing,
    page,
    problem_badge,
)
from apex_market_reader.money import current_rates, selector
from apex_market_reader.system_report import (
    OTHER_DOMAIN,
    SCHEMA_DOMAINS,
    FailedRow,
    FieldCompleteness,
    HoldingRef,
    LotRef,
    SourceStats,
    Stage,
    SystemReport,
    TableInfo,
    TaxonomyTreeNode,
    reason_nl,
)

if TYPE_CHECKING:
    from apex_market_reader.site import BuildInfo

ROOT = "../"

# (anchor, heading), in page order.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("samenvatting", "Samenvatting"),
    ("instellingen", "Instellingen"),
    ("build", "Build en status"),
    ("bronnen", "Bronnen"),
    ("datastroom", "Datastroom"),
    ("kwaliteit", "Datakwaliteit"),
    ("fouten", "Validatiefouten"),
    ("taxonomie", "Taxonomie"),
    ("klantdata", "Klantcollecties — datagezondheid"),
    ("koersen", "Wisselkoersen en inflatie"),
    ("methode", "Methode en definities"),
    ("opdrachten", "Opdrachten"),
    ("schema", "Schema"),
)
# The section drawer: every section once, in page order, under a group title.
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Overzicht", ("samenvatting", "instellingen", "build")),
    ("Data", ("bronnen", "datastroom", "kwaliteit", "fouten", "taxonomie")),
    ("Klanten", ("klantdata",)),
    ("Referentie", ("koersen", "methode", "opdrachten", "schema")),
)
# Shorter names in the drawer, where the heading is long.
DRAWER_LABELS = {"klantdata": "Klantcollecties"}
# A one-line description under the heading, for the sections whose content does not start
# with one already.
LEADS = {
    "samenvatting": "Zijn de gegevens in orde, en hoe recent zijn ze?",
    "instellingen": "Hoe bedragen op deze site getoond worden.",
    "build": "Welke versie van de site dit is, en of tests en lint slaagden.",
    "kwaliteit": "Hoe volledig de gegevens zijn, en wat nog niet gekoppeld is.",
}
# Validation errors: this many rows show, the rest fold under one <details>.
FAILED_ROWS_SHOWN = 6

SOURCE_TYPES = {
    "auction_house": "veilinghuis",
    "online_auction": "online veiling",
    "marketplace": "advertentieplatform",
    "dealer": "handelaar",
    "register": "register",
    "index": "prijsindex",
    "apex_internal": "APEX intern",
}
ACCESS_METHODS = {
    "licensed_api": "API met licentie",
    "public_page": "openbare pagina",
    "open_data": "open data",
    "manual": "handmatig",
}
LEVELS = {
    "make": "Merk",
    "model": "Model",
    "generation": "Generatie",
    "variant": "Variant",
    "trim": "Uitvoering",
}
DUPLICATE_REASONS = {
    "chassis": "Zelfde chassisnummer",
    "wagen en datum": "Zelfde wagen en verkoopdatum",
}
NOT_RECORDED = "Niet vastgelegd: de databank heeft hier nog geen veld voor."


# --------------------------------------------------------------------------- small helpers


def _n(value: int) -> str:
    return format_number(value)


def _date(value: dt.date | None, why: str = "Nog geen datum") -> str:
    return escape(format_date(value)) if value else missing(why)


def _moment(value: dt.datetime | None, why: str = "Nog geen tijdstip") -> str:
    return escape(format_datetime_utc(value)) if value else missing(why)


def _pct(part: int, whole: int) -> str:
    return escape(format_pct(part / whole)) if whole else missing("Niets om te tellen")


def _table(label: str, head: Sequence[tuple[str, bool]], rows: Sequence[str], cls: str = "") -> str:
    """A scrollable table; ``head`` is (title, numeric) per column."""
    heads = "".join(
        f'<th scope="col"{' class="bedrag"' if numeric else ""}>{escape(title)}</th>'
        for title, numeric in head
    )
    classes = f"tabel {cls}".strip()
    return (
        f'<div class="tabel-wrap" role="region" aria-label="{escape(label)}" tabindex="0">'
        f'<table class="{classes}"><caption class="visueel-verborgen">{escape(label)}'
        f"</caption><thead><tr>{heads}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _section(anchor: str, body: str) -> str:
    """One section: a card with its heading, a one-line description and the content."""
    title = dict(SECTIONS)[anchor]
    lead = f'<p class="sectie-uitleg">{escape(LEADS[anchor])}</p>' if anchor in LEADS else ""
    return (
        f'<section id="{anchor}" class="kaart lade-sectie" aria-labelledby="{anchor}-titel">'
        f'<h2 id="{anchor}-titel">{escape(title)}</h2>{lead}{body}</section>'
    )


def _drawer_groups(r: SystemReport) -> list[tuple[str, list[DrawerLink]]]:
    """The drawer, from SECTIONS and GROUPS. Problems carry the header's badge: unreadable
    rows on Validatiefouten, failing tests and lint on Build en status, so the badges add
    up to the count on the Systeem link."""
    st = r.status
    badges = {
        "fouten": problem_badge(st.failed_rows, "aandacht"),
        "build": problem_badge(int(st.tests_failed) + int(st.lint_failed), "fout"),
    }
    titles = dict(SECTIONS)
    return [
        (
            group,
            [DrawerLink(a, DRAWER_LABELS.get(a, titles[a]), badges.get(a, "")) for a in anchors],
        )
        for group, anchors in GROUPS
    ]


def _lot_link(lot: LotRef) -> str:
    if lot.slug:
        return f'<a href="{ROOT}lots/{escape(lot.slug)}/">{escape(lot.title)}</a>'
    return escape(lot.title)


def _lot_list(lots: Sequence[LotRef], summary: str) -> str:
    if not lots:
        return ""
    items = "".join(f"<li>{_lot_link(lot)}</li>" for lot in lots)
    return (
        f'<details class="uitklap"><summary>{escape(summary)}</summary>'
        f'<ul class="lijst-kolommen">{items}</ul></details>'
    )


def _holding_link(h: HoldingRef) -> str:
    base = f"{ROOT}klanten/{escape(h.client_slug)}/"
    return (
        f'<a href="{base}{escape(h.holding_slug)}/">{escape(h.title)}</a> '
        f'<span class="zacht">· <a href="{base}">{escape(h.client_name)}</a></span>'
    )


# --------------------------------------------------------------------------- 1 Samenvatting


def _tile(title: str, value: str, sub: str) -> str:
    return (
        f'<div class="kaart tegel"><h3>{escape(title)}</h3><p class="getal">{value}</p>'
        f'<p class="tegel-sub">{sub}</p></div>'
    )


def _summary(r: SystemReport, chrome_basis: str) -> str:
    # The same status as the header chip and the badge on the Systeem link.
    st = r.status
    label, tone, _icon = STATUS_LOOK[st.state]
    line = (
        "Alles in orde: elke rij kon gelezen worden en er faalden geen tests of lint."
        if st.state == "ok"
        else "; ".join(st.reasons).capitalize() + "."
    )
    more = (
        '<p class="status-extra">Verder na te kijken (telt niet als probleem): '
        f"{escape('; '.join(r.attention))}.</p>"
        if r.attention
        else ""
    )
    c = r.clients
    data_date = r.data_date
    tiles = "".join(
        [
            _tile(
                "Problemen",
                _n(st.issues),
                "geen" if not st.issues else "zie de statusregel hierboven",
            ),
            _tile(
                "Waarnemingen",
                _n(r.observations),
                f"uit {_n(r.raw_documents)} ruwe documenten",
            ),
            _tile(
                "Mislukte rijen",
                _n(r.failed_documents),
                'bewaard, zie <a href="#fouten">Validatiefouten</a>',
            ),
            _tile(
                "Bronnen",
                _n(r.sources_with_data),
                f"met gegevens, van {_n(len(r.sources))} geregistreerd",
            ),
            _tile(
                "Klanten",
                _n(c.clients),
                f"{_n(c.holdings)} wagens, waarvan {_n(c.held)} in de collectie",
            ),
            _tile(
                "Gegevens tot",
                _date(data_date.date, "Nog geen verkopen of waarderingen"),
                (f"{escape(chrome_basis)}; " if data_date.date else "")
                + f"opgebouwd op {_moment(r.built_at)}",
            ),
        ]
    )
    return (
        f'<p class="status-regel">{badge(label, tone)} {escape(line)}</p>{more}'
        f'<div class="tegels tegels--samenvatting">{tiles}</div>'
    )


# --------------------------------------------------------------------------- 3 Build


def _build_line(info: "BuildInfo", now: dt.datetime) -> str:
    commit = info.commit[:7] if info.commit else None
    commit_html = missing("Gebouwd buiten CI")
    if info.commit and info.repository:
        url = f"https://github.com/{info.repository}/commit/{info.commit}"
        commit_html = f'<a href="{escape(url)}"><code>{escape(commit or "")}</code></a>'
    branch = f"<code>{escape(info.branch)}</code>" if info.branch else missing("Gebouwd buiten CI")
    return (
        f"branch {branch} · commit {commit_html} · v{escape(__version__)} · "
        f"{escape(format_datetime_utc(now))}"
    )


def _build(r: SystemReport, info: "BuildInfo", sample_note: str) -> str:
    if info.tests is None:
        tests, detail = badge("niet uitgevoerd", "neutral"), ""
    else:
        t = info.tests
        tests = badge("geslaagd" if t.ok else "mislukt", "success" if t.ok else "error")
        detail = f"{t.passed} geslaagd · {t.failures + t.errors} mislukt · {t.skipped} overgeslagen"
    lint = {
        "success": badge("in orde", "success"),
        "failure": badge("problemen gevonden", "error"),
    }.get(info.lint or "", badge("niet uitgevoerd", "neutral"))
    return f"""<div class="kaart"><dl class="feiten">
  <div><dt>Build</dt><dd>{_build_line(info, r.built_at)}</dd></div>
  <div><dt>Tests</dt><dd>{tests} <span class="zacht">{detail}</span></dd></div>
  <div><dt>Lint en opmaak</dt><dd>{lint}</dd></div>
  <div><dt>Ruwe rijen</dt><dd>{_n(r.raw_documents)}</dd></div>
  <div><dt>Genormaliseerde lots</dt><dd>{_n(r.observations)}</dd></div>
  <div><dt>Mislukte validatie</dt><dd>{_n(r.failed_documents)}</dd></div>
</dl>
<p class="voetnoot">{sample_note}</p></div>"""


# --------------------------------------------------------------------------- 4 Bronnen


def _source_row(s: SourceStats) -> str:
    url = (
        f'<a href="{escape(s.base_url)}" rel="noopener">{escape(s.base_url)}</a>'
        if s.base_url
        else missing("Geen basis-URL vastgelegd")
    )
    checked = "Nog niet gecontroleerd"
    return (
        f'<tr><th scope="row">{escape(s.name)}</th>'
        f"<td>{escape(SOURCE_TYPES.get(s.type, s.type))}</td>"
        f"<td>{escape(ACCESS_METHODS.get(s.access_method, s.access_method))}</td>"
        f"<td>{url}</td>"
        f'<td class="bedrag">{_n(s.raw_documents)}</td>'
        f'<td class="bedrag">{_n(s.observations)}</td>'
        f'<td class="bedrag">{_n(s.failed_rows)}</td>'
        f"<td>{_moment(s.first_fetch, 'Nog niets opgehaald')}</td>"
        f"<td>{_moment(s.last_fetch, 'Nog niets opgehaald')}</td>"
        f"<td>{_moment(s.terms_checked_at, checked)}</td>"
        f"<td>{_moment(s.robots_checked_at, checked)}</td>"
        f"<td>{missing(NOT_RECORDED)}</td></tr>"
    )


def _sources(r: SystemReport) -> str:
    if not r.sources:
        return '<p class="leeg-blok">Er zijn nog geen bronnen geregistreerd.</p>'
    head = [
        ("Bron", False),
        ("Soort", False),
        ("Toegang", False),
        ("Basis-URL", False),
        ("Ruwe documenten", True),
        ("Waarnemingen", True),
        ("Mislukt", True),
        ("Eerste ophaling", False),
        ("Laatste ophaling", False),
        ("Voorwaarden gelezen", False),
        ("robots.txt gelezen", False),
        ("Snelheidslimiet", False),
    ]
    return (
        "<p>Elke bron waaruit gegevens komen. Ruwe documenten worden ongewijzigd bewaard naast "
        "de genormaliseerde gegevens, zodat het inlezen altijd opnieuw kan. Ophalen gebeurt "
        "pas na controle van de voorwaarden en robots.txt van de bron.</p>"
        + _table("Bronnen", head, [_source_row(s) for s in r.sources], "tabel--breed")
    )


# --------------------------------------------------------------------------- 5 Datastroom


def _stages(r: SystemReport) -> str:
    def item(i: int, st: Stage) -> str:
        count = _n(st.count) + (f' <span class="zacht">van {_n(st.of)}</span>' if st.of else "")
        command = (
            f"<code>apex-mr {escape(st.command)}</code>"
            if st.command
            else missing("Er is nog geen opdracht voor deze stap")
        )
        number = f'<span class="stroom-nr" aria-hidden="true">{i}</span>' if i else ""
        return (
            f'<li class="stroom-stap kaart">{number}<div class="stroom-tekst">'
            f'<h3 class="stroom-titel">{escape(st.label)}</h3>'
            f'<p class="stroom-getal">{count}</p><p class="zacht">{escape(st.detail)}</p></div>'
            f'<dl class="stroom-feiten"><div><dt>Opdracht</dt><dd>{command}</dd></div>'
            f"<div><dt>Laatst</dt><dd>{_moment(st.latest)}</dd></div></dl></li>"
        )

    steps = "".join(item(i, st) for i, st in enumerate(r.stages, 1))
    others = "".join(item(0, st) for st in r.other_inputs)
    return (
        "<p>Van ruw document tot ingedeelde waarneming, in volgorde. Het tijdstip is de "
        "jongste aanmaak- of wijzigingsdatum in die tabel; er is geen apart logboek van "
        "uitvoeringen.</p>"
        f'<ol class="stroom">{steps}</ol>'
        f'<h3 class="tussenkop">Andere invoer</h3><ul class="stroom stroom--los">{others}</ul>'
    )


# --------------------------------------------------------------------------- 6 Datakwaliteit


def _completeness_table(fields: Sequence[FieldCompleteness], label: str) -> str:
    rows = [
        f'<tr><th scope="row">{escape(f.label)}</th><td class="bedrag">{_n(f.known)}</td>'
        f'<td class="bedrag">{_n(f.of)}</td><td class="bedrag">{_pct(f.known, f.of)}</td>'
        f"<td>{escape(f.denominator)}</td></tr>"
        for f in fields
    ]
    head = [
        ("Veld", False),
        ("Bekend", True),
        ("Van", True),
        ("Aandeel", True),
        ("Geteld over", False),
    ]
    return _table(label, head, rows, "tabel--volledig")


def _quality(r: SystemReport) -> str:
    by_key = {f.key: f for f in r.completeness}
    matching = by_key["matching"]
    restoration = by_key["restoration"]
    tiles = "".join(
        [
            _tile(
                "Lots ingeladen",
                _n(r.observations),
                f"uit {_n(r.sources_with_data)} "
                f"{'bron' if r.sources_with_data == 1 else 'bronnen'} met gegevens",
            ),
            _tile(
                "Matching numbers bekend",
                _pct(matching.known, matching.of),
                f"{_n(matching.known)} van {_n(matching.of)} lots · restauratie bekend voor "
                f"{_n(restoration.known)}",
            ),
        ]
    )
    per_source = "".join(
        f'<h4 class="tussenkop-klein">{escape(name)}</h4>'
        + _completeness_table(fields, f"Volledigheid voor {name}")
        for name, fields in r.completeness_by_source.items()
    )
    if per_source:
        per_source = f'<h3 class="tussenkop">Volledigheid per bron</h3>{per_source}'

    if r.duplicates:
        dupes = "".join(
            f"<li><strong>{DUPLICATE_REASONS[d.reason]}"
            f"</strong> <code>{escape(d.key)}</code>: "
            + ", ".join(_lot_link(lot) for lot in d.lots)
            + "</li>"
            for d in r.duplicates
        )
        dupes_html = f'<ul class="lijst">{dupes}</ul>'
    else:
        dupes_html = (
            "<p>Geen: geen twee lots delen een chassisnummer, of merk, model, bouwjaar en "
            "verkoopdatum.</p>"
        )

    obs = r.observations
    links = (
        f"<p>{_n(len(r.without_vehicle))} van {_n(obs)} lots zijn nog niet aan een wagen "
        f"(<code>vehicles</code>) gekoppeld; {_n(len(r.without_taxonomy))} van {_n(obs)} zijn "
        "nog niet in de taxonomie ingedeeld (dat gebeurt via de gekoppelde wagen).</p>"
        + _lot_list(r.without_vehicle, f"Lots zonder wagen ({_n(len(r.without_vehicle))})")
        + _lot_list(r.without_taxonomy, f"Lots zonder taxonomie ({_n(len(r.without_taxonomy))})")
    )
    return f"""<div class="tegels tegels--kwaliteit">{tiles}</div>
<h3 class="tussenkop">Volledigheid van de genormaliseerde velden</h3>
<p>Per veld: in hoeveel lots het bekend is. De noemer verschilt per veld en staat in de
laatste kolom: een verkoopprijs telt alleen over verkochte lots, de prijsbasis alleen over
verkopen met een prijs, de munt over lots met een prijs of schatting.</p>
{_completeness_table(r.completeness, "Volledigheid per veld")}
{per_source}
<h3 class="tussenkop">Mogelijke dubbels</h3>
{dupes_html}
<h3 class="tussenkop">Koppelingen</h3>
{links}"""


# --------------------------------------------------------------------------- 7 Validatiefouten


def _issue_rows(row: FailedRow) -> list[str]:
    out = []
    for issue in row.issues:
        _, text = reason_nl(issue.reason)
        out.append(
            "<tr><td>"
            + (escape(issue.field) if issue.field else missing("Veld kon niet bepaald worden"))
            + "</td><td>"
            + (
                f"<code>{escape(issue.raw_value)}</code>"
                if issue.raw_value
                else missing("Leeg, of de hele rij is betrokken")
            )
            + f'</td><td><span title="{escape(issue.reason)}">{escape(text)}</span>'
            f'<span class="zacht blok" lang="en">{escape(issue.reason)}</span></td></tr>'
        )
    return out


def _failures(r: SystemReport) -> str:
    n = len(r.failed_rows)
    if not n:
        return "<p>Elke rij kon gelezen worden.</p>"
    noun = "rij kon" if n == 1 else "rijen konden"
    cards = []
    for row in r.failed_rows:
        where = f"Rij {row.row}" if row.row else "Rij onbekend"
        errors = len(row.issues)
        cards.append(
            f'<article class="kaart foutrij" aria-labelledby="fout-{row.raw_document_id}">'
            f'<h3 id="fout-{row.raw_document_id}" class="foutrij-kop">{escape(where)} '
            f'<span class="zacht">· {escape(row.source)} · document {row.raw_document_id} · '
            f"{errors} {'fout' if errors == 1 else 'fouten'}</span></h3>"
            + _table(
                f"Fouten in {where.lower()}",
                [("Veld", False), ("Ruwe waarde", False), ("Reden", False)],
                _issue_rows(row),
                "tabel--fouten",
            )
            + "</article>"
        )
    shown, rest = cards[:FAILED_ROWS_SHOWN], cards[FAILED_ROWS_SHOWN:]
    more = (
        f'<details class="uitklap"><summary>Nog {_n(len(rest))} '
        f"{'rij' if len(rest) == 1 else 'rijen'}</summary>{''.join(rest)}</details>"
        if rest
        else ""
    )
    return (
        f"<p><strong>{n} {noun} niet gelezen worden.</strong> Ze blijven ongewijzigd bewaard in "
        "<code>raw_documents</code> en worden opnieuw gelezen door "
        "<code>apex-mr renormalise</code>, bijvoorbeeld zodra de parser beter wordt. "
        "Rijnummers zijn regelnummers in het bronbestand.</p>" + "".join(shown) + more
    )


# --------------------------------------------------------------------------- 8 Taxonomie


def _tree(nodes: Sequence[TaxonomyTreeNode]) -> str:
    items = []
    for n in nodes:
        label = (
            f'<span class="tax-naam">{escape(n.name)}</span> '
            f'<span class="zacht">{escape(LEVELS.get(n.level, n.level).lower())} · '
            f"{_n(n.observations)} lots</span>"
        )
        if n.children:
            items.append(
                f'<li><details class="tax"><summary>{label}</summary>{_tree(n.children)}'
                "</details></li>"
            )
        else:
            items.append(f'<li class="tax-blad">{label}</li>')
    return f'<ul class="tax-boom">{"".join(items)}</ul>'


def _taxonomy(r: SystemReport) -> str:
    levels = "".join(
        f"<div><dt>{escape(LEVELS.get(level, level))}</dt><dd>{_n(count)}</dd></div>"
        for level, count in r.taxonomy_levels
    )
    tree = (
        _tree(r.taxonomy_tree)
        if r.taxonomy_tree
        else '<p class="leeg-blok">De taxonomie is nog leeg.</p>'
    )
    rows = [
        f"<tr><td>{escape(u.make)}</td><td>{escape(u.model)}</td>"
        f"<td>{escape(u.variant) if u.variant else missing('Geen variant vermeld')}</td>"
        f'<td class="bedrag">{_n(u.observations)}</td></tr>'
        for u in r.unmapped
    ]
    unmapped = (
        '<details class="uitklap uitklap--lijn"><summary>Niet ingedeelde namen '
        f'<span class="uitklap-teller">{_n(len(r.unmapped))}</span></summary>'
        + _table(
            "Niet ingedeelde namen",
            [("Merk", False), ("Model", False), ("Variant", False), ("Lots", True)],
            rows,
        )
        + "</details>"
        if rows
        else "<p>Elke waarneming is ingedeeld.</p>"
    )
    return f"""<p>De indeling merk → model → generatie → variant → uitvoering.
Een lot telt bij een knoop als zijn gekoppelde wagen daar (of eronder) is ingedeeld.</p>
<div class="kaart"><dl class="feiten feiten--niveaus">{levels}</dl></div>
<h3 class="tussenkop">Boom</h3>
{tree}
<h3 class="tussenkop">Niet ingedeelde namen ({_n(len(r.unmapped))})</h3>
<p>Merk, model en variant zoals de bron ze schreef, voor de lots die nog niet zijn
ingedeeld.</p>
{unmapped}"""


# --------------------------------------------------------------------------- 9 Klantdata


def _holding_issue(title: str, refs: Sequence[HoldingRef], none: str, note: str = "") -> str:
    head = (
        f'<h3 class="tussenkop-klein">{escape(title)} '
        f'<span class="zacht">· {_n(len(refs))}</span></h3>'
    )
    extra = f'<p class="zacht">{note}</p>' if note else ""
    if not refs:
        return f"{head}{extra}<p>{escape(none)}</p>"
    items = "".join(f"<li>{_holding_link(h)}</li>" for h in refs)
    return f'{head}{extra}<ul class="lijst lijst-kolommen">{items}</ul>'


def _client_data(r: SystemReport) -> str:
    c = r.clients
    facts = f"""<div class="kaart"><dl class="feiten">
  <div><dt>Klanten</dt><dd>{_n(c.clients)}</dd></div>
  <div><dt>Wagens</dt><dd>{_n(c.holdings)}</dd></div>
  <div><dt>In de collectie</dt><dd>{_n(c.held)}</dd></div>
  <div><dt>Verkocht</dt><dd>{_n(c.sold)}</dd></div>
  <div><dt>Adviezen</dt><dd>{_n(c.advice)}
    <span class="zacht">({_n(c.open_advice)} open)</span></dd></div>
  <div><dt>Laatste advies</dt><dd>{_date(c.latest_advice, "Nog geen adviezen")}</dd></div>
</dl></div>"""
    return (
        "<p>Alleen de gezondheid van de klantgegevens, geen waarden: die staan op "
        f'<a href="{ROOT}klanten/">Klanten</a>.</p>'
        + facts
        + _holding_issue(
            "Wagens in de collectie zonder waardering",
            c.without_valuation,
            "Elke wagen in de collectie heeft minstens één waardering.",
        )
        + _holding_issue(
            f"Laatste waardering ouder dan {c.stale_months} maanden",
            c.stale_valuation,
            "Geen enkele waardering is zo oud.",
            f"Ouder dan {escape(format_date(c.stale_before))}; de drempel staat in de "
            "instelling <code>APEX_VALUATION_STALE_MONTHS</code>.",
        )
        + _holding_issue(
            "Wagens in de collectie zonder foto",
            c.without_images,
            "Elke wagen in de collectie heeft een foto.",
        )
        + _holding_issue(
            "Wagens zonder aankoopprijs",
            c.without_purchase_price,
            "Van elke wagen is de aankoopprijs bekend.",
        )
    )


# --------------------------------------------------------------------------- 10 Koersen


def _rates(r: SystemReport) -> str:
    rates = current_rates()
    used = sorted(c for c in rates.eur if c != "EUR")
    if used:
        lines = [
            f"<tr><td>{escape(cur)}</td><td>{escape(format_date(rates.as_of))}</td>"
            f'<td class="bedrag">1 {cur} = {escape(format_fx_rate(rates.eur[cur]))} EUR</td>'
            f"<td>{escape(rates.source_label)}</td></tr>"
            for cur in used
        ]
        fx = _table(
            "Gebruikte wisselkoersen",
            [("Munt", False), ("Koersdatum", False), ("Koers", True), ("Bron", False)],
            lines,
            "tabel--fx",
        )
    else:
        fx = "<p>Er zijn geen wisselkoersen geladen: bedragen staan in hun eigen munt.</p>"
    if r.cpi:
        rows = [
            f"<tr><td>{escape(s.country)}</td><td>{escape(s.base)}</td>"
            f"<td>{escape(format_date(s.first))} \u2013 {escape(format_date(s.last))}</td>"
            f'<td class="bedrag">{_n(s.months)}</td>'
            f'<td class="bedrag">{escape(s.last_value.replace(".", ","))}</td></tr>'
            for s in r.cpi
        ]
        cpi = _table(
            "Consumentenprijsindex",
            [
                ("Land", False),
                ("Basis", False),
                ("Periode", False),
                ("Maanden", True),
                ("Laatste waarde", True),
            ],
            rows,
        )
    else:
        cpi = (
            '<p class="leeg-blok">Er is nog geen CPI-reeks geladen '
            "(<code>cpi_index</code> is leeg).</p>"
        )
    return f"""<p>Alle bedragen worden omgerekend aan één indicatieve koers per munt:
de laatste opgeslagen ECB-referentiekoers, niet de koers op de verkoopdatum. Dezelfde koersen
gebruikt de valutakeuze onder Instellingen. Koersen worden geladen met
<code>apex-mr load-fx</code> en bewaard in <code>fx_rates</code>.</p>
{fx}
<h3 class="tussenkop">Inflatie (CPI)</h3>
<p>De consumentenprijsindex wordt nog nergens op de site gebruikt; de kolom voor
inflatiegecorrigeerde prijzen (<code>price_real_eur_minor</code>) wordt nog niet gevuld.</p>
{cpi}"""


# --------------------------------------------------------------------------- 11 Methode


def _method() -> str:
    items = "".join(
        f'<div id="def-{d.key}"><dt>{escape(d.term)}</dt><dd>{escape(d.text)} '
        f'<span class="zacht">Gebruikt op: {escape(d.where)}.</span></dd></div>'
        for d in DEFINITIONS
    )
    return (
        "<p>Elke maat en term die op de site voorkomt. De voetnoten op Overzicht, Markt en "
        "Klanten gebruiken dezelfde teksten.</p>"
        f'<div class="kaart"><dl class="begrippen">{items}</dl></div>'
    )


# --------------------------------------------------------------------------- 12 Opdrachten


def _commands(r: SystemReport) -> str:
    rows = [
        f'<tr><th scope="row"><code>apex-mr {escape(c.name)}</code></th>'
        f'<td lang="en">{escape(c.help)}</td>'
        f'<td><code class="gebruik">{escape(c.usage)}</code></td></tr>'
        for c in r.commands
    ]
    return (
        "<p>Elke opdracht van de opdrachtregel, met de helptekst van de opdracht zelf (in het "
        "Engels, zoals <code>apex-mr --help</code> ze toont).</p>"
        + _table(
            "Opdrachten", [("Opdracht", False), ("Wat het doet", False), ("Gebruik", False)], rows
        )
    )


# --------------------------------------------------------------------------- 13 Schema


def _table_details(t: TableInfo) -> str:
    cols = [
        f"<tr><td><code>{escape(c.name)}</code></td><td><code>{escape(c.type)}</code></td>"
        f"<td>{'ja' if c.required else 'nee'}</td>"
        f"<td>{f'<code>{escape(c.references)}</code>' if c.references else ''}</td></tr>"
        for c in t.columns
    ]
    desc = (
        escape(t.description) if t.description else '<span class="zacht">geen beschrijving</span>'
    )
    return (
        f'<details class="schema" id="tabel-{escape(t.name)}"><summary>'
        f'<span class="schema-naam"><code>{escape(t.name)}</code></span>'
        f'<span class="schema-tellers">{_n(len(t.columns))} kolommen · {_n(t.rows)} '
        f"{'rij' if t.rows == 1 else 'rijen'}</span></summary>"
        f'<p class="schema-uitleg">{desc}</p>'
        + _table(
            f"Kolommen van {t.name}",
            [("Kolom", False), ("Type", False), ("Verplicht", False), ("Verwijst naar", False)],
            cols,
            "tabel--schema",
        )
        + "</details>"
    )


def _schema(r: SystemReport) -> str:
    domains = [d for d, _ in SCHEMA_DOMAINS] + [OTHER_DOMAIN]
    parts = []
    for domain in domains:
        tables = [t for t in r.tables if t.domain == domain]
        if not tables:
            continue
        parts.append(
            f'<h3 class="tussenkop-klein">{escape(domain)}</h3>'
            f'<div class="schema-raster">{"".join(_table_details(t) for t in tables)}</div>'
        )
    return (
        f"<p>Alle {_n(len(r.tables))} tabellen in de databank, per domein, met het aantal rijen "
        "bij deze build. Gelezen uit de databank zelf, dus een nieuwe tabel verschijnt hier "
        "vanzelf.</p>"
        '<p class="alles-knoppen" data-alles="#schema details.schema" hidden>'
        '<button type="button" class="tekstknop" data-alles-open>Alles openen</button>'
        '<button type="button" class="tekstknop" data-alles-dicht>Alles sluiten</button></p>'
        + "".join(parts)
    )


# --------------------------------------------------------------------------- the page

# "Alles openen / Alles sluiten" above a set of <details> (data-alles = their selector).
OPEN_ALL_SCRIPT = (
    "(function(){document.querySelectorAll('[data-alles]').forEach(function(p){"
    "var all=function(){return document.querySelectorAll(p.getAttribute('data-alles'))};"
    "p.hidden=false;"
    "p.querySelector('[data-alles-open]').onclick=function(){all().forEach(function(d){d.open=true})};"
    "p.querySelector('[data-alles-dicht]').onclick=function(){all().forEach(function(d){d.open=false})}"
    "})})();"
)


def render_system_page(
    report: SystemReport, info: "BuildInfo", chrome: Chrome, *, sample_note: str, basis: str
) -> str:
    bodies = {
        "samenvatting": _summary(report, basis),
        "instellingen": f'<div class="kaart instellingen">{selector()}</div>',
        "build": _build(report, info, sample_note),
        "bronnen": _sources(report),
        "datastroom": _stages(report),
        "kwaliteit": _quality(report),
        "fouten": _failures(report),
        "taxonomie": _taxonomy(report),
        "klantdata": _client_data(report),
        "koersen": _rates(report),
        "methode": _method(),
        "opdrachten": _commands(report),
        "schema": _schema(report),
    }
    sections = "".join(_section(anchor, bodies[anchor]) for anchor, _ in SECTIONS)
    content = f"""<header class="lade-paginakop">
<h1>Systeem</h1>
<p class="intro">Hoe APEX Market Reader werkt: bronnen, datastroom, kwaliteit, taxonomie,
klantgegevens, methode, opdrachten en het databankschema. Elk getal komt uit de databank of
de build van {escape(format_datetime_utc(report.built_at))}.</p>
</header>
{sections}"""
    body = drawer_page(_drawer_groups(report), content)
    return page(
        "Systeem",
        body,
        root=ROOT,
        active="systeem",
        chrome=chrome,
        description="Interne naslag: bronnen, datastroom, datakwaliteit en schema.",
        script=DRAWER_SCRIPT + OPEN_ALL_SCRIPT,
    )
