"""The client-facing pages: Overzicht (``/``), Klanten (``/klanten/``), a client's
portfolio (``/klanten/<client>/``) and one car (``/klanten/<client>/<holding>/``).

HTML only; the figures come from :mod:`apex_market_reader.portfolio` and
:mod:`apex_market_reader.dashboard`. All text is Dutch and calm in tone: values are
"indicatief", nothing is promised.
"""

import datetime as dt
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from html import escape

from apex_market_reader import nl
from apex_market_reader.dashboard import (
    ABOVE,
    BELOW,
    WITHIN,
    LotRow,
    lot_vs_estimate,
    sell_through,
)
from apex_market_reader.definitions import define
from apex_market_reader.enums import HoldingStatus, MileageUnit
from apex_market_reader.formatting import (
    format_date,
    format_date_long,
    format_month_year,
    format_number,
    format_pct,
    format_pct_change,
)
from apex_market_reader.layout import (
    Chrome,
    allocation_bars,
    badge,
    delta,
    kpi,
    monogram,
    page,
    photo,
    pill,
    sparkline,
    tooltip,
    unbroken,
    value_chart,
)
from apex_market_reader.models import HoldingAdvice
from apex_market_reader.money import aggregate, currency_note, money
from apex_market_reader.portfolio import (
    DEFAULT_PERIOD,
    PERIOD_3M,
    PERIOD_12M,
    PERIOD_SINCE_PURCHASE,
    EurAmount,
    HoldingView,
    Mover,
    Movers,
    Portfolio,
    holding_comparables,
    movers,
)

STATUS_KIND = {  # badge tones
    HoldingStatus.IN_COLLECTION: "success",
    HoldingStatus.FOR_SALE: "warning",
    HoldingStatus.SOLD: "neutral",
}


@dataclass(frozen=True)
class Media:
    """Photos that exist on disk, as paths relative to ``media/holdings/``."""

    available: frozenset[str] = field(default_factory=frozenset)

    def url(self, client: str, holding: str, file: str, root: str) -> str | None:
        rel = f"{client}/{holding}/{file}"
        return f"{root}media/holdings/{rel}" if rel in self.available else None


@dataclass(frozen=True)
class Market:
    """The market data the client pages use."""

    rows: list[LotRow]
    slugs: dict[int, str]  # lot id -> slug of its page under lots/
    updated_at: dt.datetime | None = None


# --------------------------------------------------------------------------- helpers


def _eur_amount(amount: EurAmount | None, missing: str = "niet bekend") -> str:
    """A stored amount (valuation, acquisition or sale price) in the chosen currency, its
    own currency in parentheses below when that differs."""
    if amount is None:
        return f'<span class="zacht">{missing}</span>'
    return money(amount.original_minor, amount.original_currency)


def _year_title(view: HoldingView) -> str:
    h = view.holding
    return f"{h.model_year} {view.title}" if h.model_year else view.title


def _status_badge(view: HoldingView) -> str:
    status = view.holding.status
    return badge(nl.HOLDING_STATUS_LABELS[status], STATUS_KIND[status])


def _advice_tag(view: HoldingView) -> str:
    advice = view.latest_advice
    if advice is None:
        return ""
    return (
        f'<p class="advies-tag"><span class="advies-tag-label">Advies</span> '
        f"{escape(nl.ADVICE_LABELS[advice.advice_type])}</p>"
    )


def _holding_photo(
    pf: Portfolio, view: HoldingView, media: Media, root: str, *, size: str = "", eager=False
) -> str:
    image = view.primary_image
    src = media.url(pf.client.slug, view.slug, image.file_path, root) if image is not None else None
    alt = _year_title(view)
    if image is not None and image.caption:
        alt = f"{alt}: {image.caption}"
    return photo(src, alt, view.title, size=size, eager=eager)


def _raster_modifier(n: int) -> str:
    """Card rows fill the content width: four cards go in rows of four (or two on a
    tablet) rather than three plus one; counts divisible by three keep three columns."""
    return " kaartraster--4" if n % 4 == 0 and n % 3 else ""


def _fictitious_badge(pf: Portfolio) -> str:
    return pill("Fictieve voorbeeldklant") if pf.client.fictitious else ""


def _client_href(pf: Portfolio, root: str) -> str:
    return f"{root}klanten/{pf.client.slug}/"


# --------------------------------------------------------------------------- Overzicht


def _vs_badge(row: LotRow) -> str:
    """``+13% boven schatting``: against the high estimate when above it, the low one
    when below it; in the lot's own currency, so no exchange rate is involved."""
    vs = lot_vs_estimate(row)
    if vs.category == ABOVE and row.estimate_high_minor and row.price_minor is not None:
        pct = (row.price_minor - row.estimate_high_minor) * 100 / row.estimate_high_minor
        return badge(f"{format_pct_change(pct)} boven schatting", "success")
    if vs.category == BELOW and vs.vs_low_pct is not None:
        return badge(f"{format_pct_change(vs.vs_low_pct)} onder schatting", "error")
    if vs.category == WITHIN:
        return badge("Binnen schatting", "neutral")
    return badge("Geen volledige schatting", "neutral")


def median_result(rows: Sequence[LotRow]) -> int | None:
    """Median sale price in EUR cents over sold lots with a EUR value."""
    values = [r.price_eur_minor for r in rows if r.is_sold and r.price_eur_minor is not None]
    return int(statistics.median(values)) if values else None


def recent_results(rows: Sequence[LotRow], n: int = 6) -> list[LotRow]:
    sold = [r for r in rows if r.is_sold and r.price_minor is not None and r.sale_date]
    sold.sort(key=lambda r: (r.sale_date or dt.date.min, r.price_eur_minor or 0), reverse=True)
    return sold[:n]


def _result_card(row: LotRow, slug: str | None, root: str) -> str:
    """A compact, text-only card: auction results have no photos, so no image area and
    the model name is shown once."""
    title = f"{row.make} {row.model}"
    year = f"{row.year} " if row.year else ""
    price = money(row.price_minor, row.currency)
    link = f"{root}lots/{slug}/" if slug else None
    name = unbroken(year + title)
    heading = f'<a href="{link}">{name}</a>' if link else name
    where = ", ".join(p for p in (_venue(row.auction_house), format_date(row.sale_date)) if p)
    variant = f'<p class="kaart-variant">{escape(row.variant)}</p>' if row.variant else ""
    return f"""<li class="kaart autokaart autokaart--tekst">
<div class="autokaart-tekst">
<h3 class="autokaart-titel">{heading}</h3>{variant}
<p class="autokaart-bedrag">{price}</p>
<p class="autokaart-badges">{badge(nl.RESULT_LABELS[row.result], "success")}
{_vs_badge(row)}</p>
<p class="kaart-sub">{escape(where)}</p>
</div></li>"""


def _venue(name: str | None) -> str:
    if not name:
        return ""
    return name.replace(" (fictitious)", "").replace(" (fictief)", "")


# --------------------------------------------------------------------------- Stijgers & dalers

PERIOD_TABS = (
    (PERIOD_3M, "3 maanden"),
    (PERIOD_12M, "12 maanden"),
    (PERIOD_SINCE_PURCHASE, "Sinds aankoop"),
)


def _pill(m: Mover) -> str:
    up = m.change_minor > 0
    arrow, kind = ("\u25b2", "stijging") if up else ("\u25bc", "daling")
    return (
        f'<span class="pil pil--{kind}"><span aria-hidden="true">{arrow}</span> '
        f"{format_pct_change(m.change_pct)}</span>"
    )


def _mover_row(m: Mover, period: str, media: Media) -> str:
    """One compact row: a 40 px photo or make monogram, the name and one line of meta
    (both truncated with an ellipsis, the full text in ``title``), the start date in the
    shared tooltip, and the figures. The name is the link; it covers the whole row."""
    client, view = m.client, m.view
    image = view.primary_image
    src = media.url(client.slug, view.slug, image.file_path, "") if image is not None else None
    thumb = (
        f'<img class="beweger-duim" src="{escape(src)}" alt="" width="40" height="40" '
        'loading="lazy" decoding="async">'
        if src
        else monogram(view.holding.make)
    )
    bought = m.start_date == view.holding.acquisition_date
    when = (
        f"{'Aankoop' if bought else 'Waardering'} van {format_date_long(m.start_date)}"
        if m.start_date
        else "Datum onbekend"
    )
    tip = tooltip(
        when,
        tip_id=f"van-{period}-{client.slug}-{view.slug}",
        label="Datum van de beginwaarde",
    )
    name = _year_title(view)
    href = f"klanten/{client.slug}/{view.slug}/"
    return f"""<li class="beweger">
{thumb}
<span class="beweger-tekst"><a class="beweger-naam" href="{href}" \
title="{escape(name)}">{unbroken(name)}</a>
<span class="beweger-meta"><span class="beweger-meta-tekst">\
van {_eur_amount(m.start)} \u00b7 {escape(client.display_name)}</span>{tip}</span></span>
<span class="beweger-cijfers"><span class="beweger-waarde">{_eur_amount(m.end)}</span>
{_pill(m)}<span class="beweger-euro">{aggregate(m.change_minor, signed=True)}</span></span>
</li>"""


def _mover_column(
    kind: str, title: str, items: list[Mover], rows: int, period: str, empty: str, media: Media
) -> str:
    """A column of ``rows`` rows: a shorter list is padded with a quiet empty row, so
    Stijgers and Dalers have the same item count and the same height."""
    arrow = "\u25b2" if kind == "stijgers" else "\u25bc"
    filler = (
        '<li class="beweger beweger--leeg"><span>Geen andere '
        f"{'stijger' if kind == 'stijgers' else 'daler'} in deze periode</span></li>"
    )
    body = (
        f'<ol class="bewegers-lijst">{"".join(_mover_row(m, period, media) for m in items)}'
        f"{filler * (rows - len(items))}</ol>"
        if items
        else f'<p class="bewegers-leeg">{empty}</p>'
    )
    return (
        f'<div class="bewegers-kolom bewegers-kolom--{kind}"><h3 class="bewegers-kolomkop">'
        f'<span aria-hidden="true">{arrow}</span> {title}</h3>{body}</div>'
    )


def _movers_panel(mv: Movers, label: str, media: Media) -> str:
    if mv.period_start is None:
        basis = "Laatste waardering tegenover de aankoopprijs."
    else:
        basis = (
            "Laatste waardering tegenover de laatste waardering op of v\u00f3\u00f3r "
            f"{format_date(mv.period_start)}."
        )
    change = (
        f"{aggregate(mv.change_minor, signed=True)} ({format_pct_change(mv.change_pct)})"
        if mv.change_pct is not None
        else "\u2014"
    )
    default = " periode-paneel--standaard" if mv.period == DEFAULT_PERIOD else ""
    rows = max(len(mv.risers), len(mv.fallers))
    no_rise, no_fall = "Geen stijgers in deze periode", "Geen dalers in deze periode"
    return f"""<div class="periode-paneel{default}" id="periode-{mv.period}" \
data-periode="{mv.period}">
<h2 class="visueel-verborgen">{label}</h2>
<p class="bewegers-basis">{basis}</p>
<div class="bewegers-kolommen">
{_mover_column("stijgers", "Stijgers", mv.risers, rows, mv.period, no_rise, media)}
{_mover_column("dalers", "Dalers", mv.fallers, rows, mv.period, no_fall, media)}
</div>
<dl class="bewegers-samenvatting">
<div><dt>Gewaardeerd in deze periode</dt><dd>{nl.cars(mv.compared)}</dd></div>
<div><dt>Totale indicatieve waarde, alle collecties</dt>\
<dd>{aggregate(mv.total_value_minor)}</dd></div>
<div><dt>Verandering in de periode</dt><dd>{change}</dd></div>
</dl>
</div>"""


def movers_band(portfolios: Sequence[Portfolio], as_of: dt.date, media: Media) -> str:
    """The "Stijgers & dalers" band: every period rendered; JS only switches tabs.
    Without JS the 12-month view shows and the tabs are anchor links to the others."""
    tabs = "".join(
        f'<li><a href="#periode-{key}" data-periode-link="{key}"'
        f"{' aria-current="true"' if key == DEFAULT_PERIOD else ''}>{label}</a></li>"
        for key, label in PERIOD_TABS
    )
    panels = "".join(
        _movers_panel(movers(portfolios, key, as_of), label, media) for key, label in PERIOD_TABS
    )
    return f"""<section class="bewegers" aria-labelledby="bewegers-titel"><div class="wrap">
<div class="bewegers-kop">
<div><h1 id="bewegers-titel">Stijgers &amp; dalers</h1>
<p class="bewegers-sub">Indicatieve waarde, op basis van adviseurswaarderingen</p></div>
<nav class="periodes" aria-label="Periode"><ul>{tabs}</ul></nav>
</div>
{panels}
</div></section>"""


MOVERS_JS = (
    """
(function () {
  var band = document.querySelector('.bewegers');
  if (!band) return;
  var links = band.querySelectorAll('[data-periode-link]');
  var keys = Array.prototype.map.call(links, function (l) { return l.dataset.periodeLink; });
  function show(key) {
    band.setAttribute('data-actief', key);
    links.forEach(function (l) {
      if (l.dataset.periodeLink === key) l.setAttribute('aria-current', 'true');
      else l.removeAttribute('aria-current');
    });
  }
  links.forEach(function (l) {
    l.addEventListener('click', function (e) {
      e.preventDefault();
      show(l.dataset.periodeLink);
      try { history.replaceState(null, '', '#periode-' + l.dataset.periodeLink); } catch (_) {}
    });
  });
  var hash = location.hash.replace('#periode-', '');
  show(keys.indexOf(hash) >= 0 ? hash : '"""
    + DEFAULT_PERIOD
    + """');
})();
"""
)


def render_home(
    market: Market,
    portfolios: Sequence[Portfolio],
    chrome: Chrome,
    media: Media | None = None,
    as_of: dt.date | None = None,
) -> str:
    rows = market.rows
    st = sell_through(rows)
    median = median_result(rows)
    dates = [r.sale_date for r in rows if r.sale_date and r.is_sold]
    last_sale = max(dates, default=None)
    converted = sum(1 for r in rows if r.is_sold and r.price_is_converted)
    kpis = "".join(
        [
            kpi(
                "Lots in de databank",
                format_number(len(rows)),
                "veilingresultaten, alle uitkomsten",
            ),
            kpi(
                "Verkoopratio",
                format_pct(st.rate),
                f"{st.sold} van {st.offered} aangeboden lots verkocht",
            ),
            kpi(
                "Mediaan resultaat",
                aggregate(median, missing="\u2014"),
                f"over verkochte lots; {converted} {'prijs' if converted == 1 else 'prijzen'} "
                "omgerekend",
            ),
            kpi(
                "Meest recente verkoop",
                format_date(last_sale) if last_sale else "—",
                "datum van de veiling",
                figure_class="kpi-getal--datum",
            ),
        ]
    )
    cards = "".join(_result_card(r, market.slugs.get(r.id), "") for r in recent_results(rows))
    band = movers_band(portfolios, as_of or chrome.built_at.date(), media or Media())
    body = f"""
{band}
<section class="sectie sectie--compact" aria-labelledby="kern-titel"><div class="wrap">
<h2 id="kern-titel" class="sectiekop">De markt in cijfers</h2>
<div class="kpi-rij kpi-rij--4">{kpis}</div>
<p class="voetnoot">Verkoopratio: {escape(define("verkoopratio"))} {currency_note("")}</p>
</div></section>
<section class="sectie sectie--vlak" aria-labelledby="recent-titel"><div class="wrap">
<div class="sectiekop-rij"><h2 id="recent-titel">Recente resultaten</h2>
<a class="meer" href="markt/">Alle resultaten in de markt</a></div>
<ul class="kaartraster">{cards}</ul>
</div></section>"""
    return page(
        "Overzicht",
        body,
        root="",
        active="overzicht",
        chrome=chrome,
        description="Stijgers en dalers in de collecties en marktresultaten (voorbeelddata).",
        script=MOVERS_JS,
    )


# --------------------------------------------------------------------------- Klanten


def _client_card(pf: Portfolio) -> str:
    s = pf.summary()
    last = format_date(s.last_valuation) if s.last_valuation else "nog geen"
    change = delta(s.unrealised_minor if s.compared else None, s.unrealised_pct)
    line = sparkline(pf.held_trend())
    trend = f"<div><dt>Waardeverloop</dt><dd>{line}</dd></div>" if line else ""
    return f"""<li class="kaart klantkaart">
<h2 class="klantkaart-titel"><a href="{pf.client.slug}/">{escape(pf.client.display_name)}</a></h2>
<p class="kaart-sub">{escape(pf.client.region or "")} · {nl.cars(s.cars)}
{_fictitious_badge(pf)}</p>
<dl class="klantkaart-cijfers">
<div><dt>Indicatieve waarde</dt>
<dd class="klantkaart-waarde">{aggregate(s.total_value_minor)}</dd></div>
<div><dt>Sinds aankoop</dt><dd>{change}</dd></div>
<div><dt>Laatste waardering</dt><dd>{last}</dd></div>
{trend}</dl>
<p class="klantkaart-link"><a href="{pf.client.slug}/" aria-hidden="true" tabindex="-1">Open de
collectie →</a></p>
</li>"""


def render_clients(portfolios: Sequence[Portfolio], chrome: Chrome) -> str:
    converted = f" {currency_note('../')}" if any(p.uses_conversion for p in portfolios) else ""
    if portfolios:
        cards = f'<ul class="klantraster">{"".join(_client_card(p) for p in portfolios)}</ul>'
    else:
        cards = '<p class="leeg-blok">Er zijn nog geen klanten geladen.</p>'
    body = f"""
<section class="paginakop"><div class="wrap">
<h1>Klanten</h1>
<p class="intro">Per klant de collectie als portefeuille. Waarden zijn indicatief: de
laatste waardering door de adviseur, geen gegarandeerde marktwaarde.</p>
</div></section>
<section class="sectie sectie--compact"><div class="wrap">{cards}
<p class="voetnoot klanten-voetnoot">Sinds aankoop: {escape(define("sinds_aankoop"))}
Waardeverloop: {escape(define("waardeverloop"))}{converted}</p>
</div></section>"""
    return page("Klanten", body, root="../", active="klanten", chrome=chrome)


# --------------------------------------------------------------------------- portfolio


# Valuation sources (valuations/routing.py), as the client sees them.
SOURCE_LABELS = {"market_comps": "Marktvergelijking", "autouncle": "AutoUncle"}


def _segment_label(view: HoldingView) -> str:
    from apex_market_reader.valuations.segments import LABELS

    seg = view.holding.segment_effective
    return LABELS[seg] if seg else ""


def _source_line(view: HoldingView) -> str:
    """Which source the latest monthly valuation used, and the other one alongside.
    Values are never blended."""
    decisions = view.holding.valuation_decisions
    if not decisions:
        return '<span class="zacht">nog geen maandelijkse waardering</span>'
    d = decisions[-1]
    when = escape(format_month_year(d.valuation_month))
    if d.primary_source is None or d.value_used_eur is None:
        return f'<span class="zacht">geen waarde in {when}: te weinig gegevens</span>'
    used = money(int(d.value_used_eur * 100), "EUR")
    label = SOURCE_LABELS.get(d.primary_source, d.primary_source)
    extra = f" ({d.comps_count} verkopen)" if d.primary_source == "market_comps" else ""
    line = f"{escape(label)}{extra}: {used}"
    if d.other_source and d.other_value_eur is not None:
        other = SOURCE_LABELS.get(d.other_source, d.other_source)
        line += (
            f'<span class="blok zacht">{escape(other)} ter vergelijking: '
            f"{money(int(d.other_value_eur * 100), 'EUR')}</span>"
        )
    return f'{line}<span class="blok zacht">{when}</span>'


def _holding_card(pf: Portfolio, view: HoldingView, media: Media) -> str:
    h = view.holding
    sub = " · ".join(
        p for p in (h.variant or "", str(h.model_year or ""), _segment_label(view)) if p
    )
    if view.is_held:
        value_label = "Indicatieve waarde"
        value = _eur_amount(view.value, "nog niet gewaardeerd")
        change_label = "Sinds aankoop"
    else:
        value_label = f"Verkocht op {format_date(h.sold_date)}" if h.sold_date else "Verkocht"
        value = _eur_amount(view.sold)
        change_label = "Gerealiseerd resultaat"
    return f"""<li class="kaart autokaart">
{_holding_photo(pf, view, media, "../../")}
<div class="autokaart-tekst">
<p class="autokaart-status">{_status_badge(view)}</p>
<h3 class="autokaart-titel"><a href="{view.slug}/">{unbroken(view.title)}</a></h3>
<p class="kaart-variant">{escape(sub)}</p>
<dl class="autokaart-cijfers">
<div><dt>{value_label}</dt><dd class="autokaart-bedrag">{value}</dd></div>
<div><dt>{change_label}</dt><dd>{delta(view.change_minor, view.change_pct)}</dd></div>
</dl>
{_advice_tag(view)}
</div></li>"""


def _sort_th(label: str, kind: str = "", numeric: bool = False) -> str:
    cls = ' class="bedrag"' if numeric else ""
    typ = ' data-type="num"' if numeric else ""
    if not kind:
        return f'<th scope="col"{cls}>{label}</th>'
    return (
        f'<th scope="col"{cls}{typ} aria-sort="none"><button type="button" class="sorteer">'
        f'{label}<span class="pijl" aria-hidden="true"></span></button></th>'
    )


def _holding_table(pf: Portfolio) -> str:
    trs = []
    for v in pf.holdings:
        h = v.holding
        end = v.end_value
        trs.append(
            f'<tr><th scope="row"><a href="{v.slug}/">{escape(v.full_title)}</a></th>'
            f'<td class="bedrag" data-sort="{h.model_year or ""}">{h.model_year or "—"}</td>'
            f'<td class="bedrag" data-sort="{end.minor if end else ""}">'
            f"{_eur_amount(end, '—')}</td>"
            f'<td class="bedrag" data-sort="{v.change_pct if v.change_pct is not None else ""}">'
            f"{delta(v.change_minor, v.change_pct)}</td>"
            f"<td>{_status_badge(v)}</td></tr>"
        )
    return f"""<div class="tabel-wrap tabel-wrap--plak" role="region" tabindex="0"
  aria-label="Wagens als tabel"><table class="tabel tabel--bezit sorteerbaar">
<caption class="visueel-verborgen">Wagens in de collectie; kies een kolomkop om te
sorteren</caption>
<thead><tr>{_sort_th("Wagen")}{_sort_th("Bouwjaar", "jaar", True)}
{_sort_th("Waarde", "waarde", True)}{_sort_th("Sinds aankoop", "verschil", True)}
{_sort_th("Status")}</tr></thead>
<tbody>{"".join(trs)}</tbody></table></div>"""


def _advice_panel(pf: Portfolio) -> str:
    items = pf.open_advice()
    if not items:
        return '<p class="leeg-blok">Geen openstaande adviezen.</p>'
    lis = "".join(
        f"""<li class="advies">
<p class="advies-kop">{badge(nl.ADVICE_LABELS[a.advice_type], "neutral")}
<a href="{v.slug}/">{escape(_year_title(v))}</a></p>
<p class="advies-tekst">{escape(a.text)}</p>
<p class="kaart-sub"><time datetime="{a.advice_date.isoformat()}">{format_date(a.advice_date)}
</time></p>
</li>"""
        for v, a in items
    )
    return f'<ul class="adviezen">{lis}</ul>'


def _summary_notes(pf: Portfolio) -> str:
    s = pf.summary()
    notes = []
    if s.without_value:
        names = ", ".join(_year_title(v) for v in s.without_value)
        notes.append(f"Zonder waardering in euro, dus niet meegeteld: {escape(names)}.")
    if s.without_cost:
        names = ", ".join(_year_title(v) for v in s.without_cost)
        notes.append(f"Aankoopprijs onbekend, dus niet in het resultaat: {escape(names)}.")
    if pf.uses_conversion:
        notes.append(f"{currency_note('../../')} Het oorspronkelijke bedrag staat tussen haakjes.")
    if pf.sold:
        notes.append(
            "Verkochte wagens tellen niet mee in de waarde en het niet-gerealiseerde resultaat."
        )
    if not notes:
        return ""
    return '<ul class="voetnoten">' + "".join(f"<li>{n}</li>" for n in notes) + "</ul>"


def render_portfolio(pf: Portfolio, media: Media, chrome: Chrome) -> str:
    s = pf.summary()
    c = pf.client
    last = format_date(s.last_valuation) if s.last_valuation else "nog geen"
    best = (
        kpi(
            "Beste performer",
            f'<span class="kpi-getal-tekst">{escape(s.best.title)}</span>',
            delta(s.best.change_minor, s.best.change_pct),
        )
        if s.best
        else kpi("Beste performer", "—", "nog niet te bepalen")
    )
    kpis = "".join(
        [
            kpi(
                "Indicatieve waarde",
                aggregate(s.total_value_minor),
                f"{nl.cars(s.valued)} gewaardeerd",
            ),
            kpi(
                "Aankoopwaarde",
                aggregate(s.total_cost_minor),
                f"van de {nl.cars(s.compared)} met beide bedragen",
            ),
            kpi(
                "Niet-gerealiseerd resultaat",
                delta(s.unrealised_minor if s.compared else None, s.unrealised_pct, stacked=True),
                "waarde min aankoopprijs",
                figure_class="kpi-getal--delta",
            ),
            kpi("Wagens", str(s.cars), "in collectie of te koop"),
            best,
        ]
    )
    history = pf.history()
    marques = [(r.label, r.value_minor, r.display_pct) for r in pf.by_marque()]
    eras = [(r.label, r.value_minor, r.display_pct) for r in pf.by_era()]
    cards = "".join(_holding_card(pf, v, media) for v in pf.holdings)
    chart = value_chart(
        history,
        title=f"Indicatieve waarde van {c.display_name} in de tijd",
        ident="verloop",
        table_caption="Indicatieve waarde van de collectie per datum",
    )
    note = escape(c.advisor_note) if c.advisor_note else ""
    body = f"""
<section class="paginakop"><div class="wrap">
<nav class="kruimels" aria-label="Kruimelpad"><ol><li><a href="../">Klanten</a></li>
<li aria-current="page">{escape(c.display_name)}</li></ol></nav>
<div class="paginakop-rij">
<div><h1>{escape(c.display_name)}</h1>
<p class="kop-meta">{escape(c.region or "")} · laatste waardering {last}
{_fictitious_badge(pf)}</p></div>
</div>
{
        f'<p class="adviseursnota"><span class="bovenschrift">Nota van de adviseur</span>{note}</p>'
        if note
        else ""
    }
</div></section>
<section class="sectie sectie--compact" aria-labelledby="kern-titel"><div class="wrap">
<h2 id="kern-titel" class="visueel-verborgen">Kerncijfers</h2>
<div class="kpi-rij kpi-rij--5">{kpis}</div>
{_summary_notes(pf)}
</div></section>
<section class="sectie sectie--vlak sectie--compact" aria-label="Verloop en verdeling">
<div class="wrap paneelraster">
<section class="kaart paneel paneel--breed" aria-labelledby="verloop-titel">
<h2 id="verloop-titel">Waarde van de collectie</h2>
<p class="paneel-uitleg">Som van de laatste waardering per wagen op elk moment. Een waarde
geldt tot de volgende waardering; verkochte wagens vallen weg op hun verkoopdatum.</p>
{chart}
</section>
<section class="kaart paneel" aria-labelledby="merk-titel">
<h2 id="merk-titel">Verdeling per merk</h2>
<p class="paneel-uitleg">Aandeel in de indicatieve waarde van de wagens in de collectie.</p>
{allocation_bars(marques, "Verdeling van de waarde per merk")}
</section>
<section class="kaart paneel" aria-labelledby="periode-titel">
<h2 id="periode-titel">Verdeling per periode</h2>
<p class="paneel-uitleg">Naar bouwjaar, als aandeel in de indicatieve waarde.</p>
{allocation_bars(eras, "Verdeling van de waarde per periode")}
</section>
</div></section>
<section class="sectie sectie--compact" aria-labelledby="wagens-titel"><div class="wrap">
<div class="sectiekop-rij"><h2 id="wagens-titel">Wagens</h2>
<div class="weergave" id="weergave" hidden role="group" aria-label="Weergave">
<button type="button" class="weergave-knop" data-weergave="kaarten"
  aria-pressed="true">Kaarten</button>
<button type="button" class="weergave-knop" data-weergave="tabel"
  aria-pressed="false">Tabel</button>
</div></div>
<ul class="kaartraster{_raster_modifier(len(pf.holdings))}" id="bezit-kaarten">{cards}</ul>
<div id="bezit-tabel" class="bezit-tabel">
<h3 class="tussenkop js-verberg">Dezelfde wagens als tabel</h3>
{_holding_table(pf)}</div>
</div></section>
<section class="sectie sectie--vlak sectie--compact" aria-labelledby="advies-titel">
<div class="wrap"><h2 id="advies-titel">Adviezen</h2>
<p class="paneel-uitleg">Openstaande adviezen voor de hele collectie, het meest recente
eerst.</p>
{_advice_panel(pf)}
</div></section>"""
    return page(
        c.display_name,
        body,
        root="../../",
        active="klanten",
        chrome=chrome,
        script=PORTFOLIO_JS,
    )


# --------------------------------------------------------------------------- one car


def _mileage(view: HoldingView) -> str:
    h = view.holding
    if h.mileage_value is None or h.mileage_unit is None:
        return '<span class="zacht">niet bekend</span>'
    unit = "km" if h.mileage_unit == MileageUnit.KM else "mijl"
    return f"{format_number(h.mileage_value)} {unit}"


def _fact(label: str, value: str) -> str:
    return f"<div><dt>{label}</dt><dd>{value}</dd></div>"


def _gallery(pf: Portfolio, view: HoldingView, media: Media) -> str:
    root = "../../../"
    images = [
        (i, media.url(pf.client.slug, view.slug, i.file_path, root)) for i in view.holding.images
    ]
    images = [(i, src) for i, src in images if src]
    if not images:
        return (
            f'<div class="galerij">{photo(None, _year_title(view), view.title, size="groot")}'
            '<p class="kaart-sub">Nog geen foto\u2019s. Zie de README om foto\u2019s toe te '
            "voegen.</p></div>"
        )
    images.sort(key=lambda p: (not p[0].is_primary, p[0].sort_order, p[0].id or 0))
    first, src = images[0]
    alt = _year_title(view) + (f": {first.caption}" if first.caption else "")
    thumbs = "".join(
        f'<li><a href="{escape(s)}">'
        f"{photo(s, _caption_alt(view, i.caption), view.title, size='duim')}"
        "</a></li>"
        for i, s in images[1:]
    )
    caption = f"<figcaption>{escape(first.caption)}</figcaption>" if first.caption else ""
    thumbs_html = f'<ul class="duimen">{thumbs}</ul>' if thumbs else ""
    return (
        f'<div class="galerij"><figure class="galerij-hoofd">'
        f"{photo(src, alt, view.title, size='groot', eager=True)}{caption}</figure>"
        f"{thumbs_html}</div>"
    )


def _comparables_table(view: HoldingView, market: Market) -> str:
    comps = holding_comparables(view.holding, market.rows)
    if not comps:
        return (
            '<p class="leeg-blok">Geen recente verkopen van dit model (bouwjaar ±3 jaar) '
            "in de marktdata.</p>"
        )
    trs = []
    for r in comps:
        slug = market.slugs.get(r.id)
        name = escape(" ".join(p for p in (r.make, r.model, r.variant) if p))
        link = f'<a href="../../../lots/{slug}/">{name}</a>' if slug else name
        trs.append(
            f'<tr><th scope="row">{link}</th><td class="bedrag">{r.year or "—"}</td>'
            f"<td>{escape(_venue(r.auction_house))}"
            f'<span class="blok zacht">{escape(r.location or "")}</span></td>'
            f"<td>{format_date(r.sale_date)}</td>"
            f"<td>{escape(nl.RESULT_LABELS[r.result])}</td>"
            f'<td class="bedrag">{money(r.price_minor, r.currency)}</td></tr>'
        )
    return f"""<div class="tabel-wrap tabel-wrap--plak" role="region" tabindex="0"
  aria-label="Vergelijkbare verkopen"><table class="tabel tabel--vergelijkbaar">
<caption class="visueel-verborgen">Recente verkopen van hetzelfde model, bouwjaar binnen
drie jaar</caption>
<thead><tr><th scope="col">Lot</th><th scope="col" class="bedrag">Bouwjaar</th>
<th scope="col">Bron</th><th scope="col">Datum</th><th scope="col">Resultaat</th>
<th scope="col" class="bedrag">Prijs</th></tr></thead>
<tbody>{"".join(trs)}</tbody></table></div>
<p class="voetnoot">Zelfde merk en model, bouwjaar binnen drie jaar, verkocht; de meest
recente eerst. Prijzen zoals het veilinghuis ze meldt (met of zonder opgeld).</p>"""


def _caption_alt(view: HoldingView, caption: str | None) -> str:
    return _year_title(view) + (f": {caption}" if caption else "")


def _advice_state(a: HoldingAdvice) -> str:
    if a.closed_on:
        return badge("Afgerond " + format_date(a.closed_on), "neutral")
    return badge("Open", "warning")


def _advice_history(view: HoldingView) -> str:
    items = view.advice_history
    if not items:
        return '<p class="leeg-blok">Nog geen adviezen voor deze wagen.</p>'
    lis = "".join(
        f"""<li><time datetime="{a.advice_date.isoformat()}">{format_date(a.advice_date)}</time>
<p class="advies-kop">{badge(nl.ADVICE_LABELS[a.advice_type], "neutral")}
{_advice_state(a)}</p>
<p class="advies-tekst">{escape(a.text)}</p></li>"""
        for a in items
    )
    return f'<ol class="tijdlijn">{lis}</ol>'


def render_holding(
    pf: Portfolio, view: HoldingView, market: Market, media: Media, chrome: Chrome
) -> str:
    h = view.holding
    latest = view.latest
    acq = (
        f"{_eur_amount(view.acquisition)}"
        + (
            f'<span class="blok zacht">op {format_date(h.acquisition_date)}</span>'
            if h.acquisition_date
            else ""
        )
        if h.acquisition_price_minor is not None
        else '<span class="zacht">niet bekend</span>'
    )
    if view.is_held:
        value_fact = _fact(
            "Indicatieve waarde",
            _eur_amount(view.value, "nog niet gewaardeerd")
            + (
                f'<span class="blok zacht">waardering van {format_date(latest.date)}</span>'
                if latest
                else ""
            ),
        )
        result_fact = _fact("Sinds aankoop", delta(view.change_minor, view.change_pct))
    else:
        value_fact = _fact(
            "Verkocht",
            _eur_amount(view.sold)
            + (
                f'<span class="blok zacht">op {format_date(h.sold_date)}</span>'
                if h.sold_date
                else ""
            ),
        )
        result_fact = _fact("Gerealiseerd resultaat", delta(view.change_minor, view.change_pct))
    facts = "".join(
        [
            value_fact,
            result_fact,
            _fact("Aankoop", acq),
            _fact("Status", _status_badge(view)),
            _fact(
                "Segment",
                escape(_segment_label(view)) or '<span class="zacht">onbekend</span>',
            ),
            _fact("Waardebron", _source_line(view)),
            _fact(
                "Chassisnummer",
                escape(h.chassis_number)
                if h.chassis_number
                else '<span class="zacht">niet vermeld</span>',
            ),
            _fact("Kilometerstand", _mileage(view)),
            _fact("Matching numbers", nl.TRISTATE_LABELS[h.matching_numbers]),
            _fact("Restauratie", nl.RESTORATION_LABELS[h.restoration_status]),
        ]
    )
    condition = (
        f'<p class="staat"><span class="bovenschrift">Staat</span>{escape(h.condition_notes)}</p>'
        if h.condition_notes
        else ""
    )
    points = [(p.date, p.value.minor) for p in view.history if p.value is not None]
    variant = f'<span class="titel-variant">{escape(h.variant)}</span>' if h.variant else ""
    year = f'<span class="titel-jaar">{h.model_year}</span> ' if h.model_year else ""
    body = f"""
<section class="paginakop"><div class="wrap">
<nav class="kruimels" aria-label="Kruimelpad"><ol><li><a href="../../">Klanten</a></li>
<li><a href="../">{escape(pf.client.display_name)}</a></li>
<li aria-current="page">{escape(_year_title(view))}</li></ol></nav>
<h1 class="lot-titel">{year}{unbroken(view.title)}{variant}</h1>
<p class="kop-meta">{_status_badge(view)} {_fictitious_badge(pf)}</p>
</div></section>
<section class="sectie sectie--compact" aria-label="Foto's en kerngegevens"><div class="wrap">
<div class="detailraster">
{_gallery(pf, view, media)}
<section class="kaart" aria-labelledby="feiten-titel"><h2 id="feiten-titel">Kerngegevens</h2>
<dl class="feiten feiten--paneel">{facts}</dl>{condition}</section>
</div></div></section>
<section class="sectie sectie--vlak sectie--compact" aria-labelledby="waarde-titel">
<div class="wrap"><div class="kaart paneel">
<h2 id="waarde-titel">Waardeverloop</h2>
<p class="paneel-uitleg">Waarderingen door de adviseur; elke waarde geldt tot de
volgende.</p>
{
        value_chart(
            points,
            title=f"Indicatieve waarde van {_year_title(view)} in de tijd",
            ident="waarde",
            table_caption="Waarderingen van deze wagen",
        )
    }
</div></div></section>
<section class="sectie sectie--compact" aria-labelledby="markt-titel"><div class="wrap">
<h2 id="markt-titel">Vergelijkbare verkopen in de markt</h2>
{_comparables_table(view, market)}
</div></section>
<section class="sectie sectie--vlak sectie--compact" aria-labelledby="advies-titel">
<div class="wrap"><h2 id="advies-titel">Adviezen</h2>
{_advice_history(view)}
<p class="terug"><a href="../">← Terug naar {escape(pf.client.display_name)}</a></p>
</div></section>"""
    return page(_year_title(view), body, root="../../../", active="klanten", chrome=chrome)


# Card/table toggle and column sorting. Without JS both views are shown, unsorted.
PORTFOLIO_JS = """
(function () {
  var group = document.getElementById('weergave');
  var cards = document.getElementById('bezit-kaarten');
  var table = document.getElementById('bezit-tabel');
  if (!group || !cards || !table) return;
  group.hidden = false;
  Array.prototype.forEach.call(table.querySelectorAll('.js-verberg'), function (el) {
    el.hidden = true;
  });
  var buttons = group.querySelectorAll('button');
  function show(view) {
    cards.hidden = view !== 'kaarten';
    table.hidden = view !== 'tabel';
    Array.prototype.forEach.call(buttons, function (b) {
      b.setAttribute('aria-pressed', String(b.dataset.weergave === view));
    });
    try { localStorage.setItem('apex-weergave', view); } catch (e) {}
  }
  Array.prototype.forEach.call(buttons, function (b) {
    b.addEventListener('click', function () { show(b.dataset.weergave); });
  });
  var saved = null;
  try { saved = localStorage.getItem('apex-weergave'); } catch (e) {}
  show(saved === 'tabel' ? 'tabel' : 'kaarten');
})();
(function () {
  Array.prototype.forEach.call(document.querySelectorAll('table.sorteerbaar'), function (t) {
    var tbody = t.tBodies[0];
    var heads = Array.prototype.slice.call(t.tHead.rows[0].cells);
    heads.forEach(function (th, col) {
      var btn = th.querySelector('button');
      if (!btn) return;
      btn.addEventListener('click', function () {
        var dir = th.getAttribute('aria-sort') === 'descending' ? 'ascending' : 'descending';
        heads.forEach(function (h) {
          if (h.hasAttribute('aria-sort')) h.setAttribute('aria-sort', 'none');
        });
        th.setAttribute('aria-sort', dir);
        var rows = Array.prototype.slice.call(tbody.rows);
        rows.sort(function (a, b) {
          var ka = a.cells[col].getAttribute('data-sort');
          var kb = b.cells[col].getAttribute('data-sort');
          if (ka === kb) return 0;
          if (!ka) return 1;
          if (!kb) return -1;
          var c = Number(ka) - Number(kb);
          return dir === 'ascending' ? c : -c;
        }).forEach(function (r) { tbody.appendChild(r); });
      });
    });
  });
})();
"""
