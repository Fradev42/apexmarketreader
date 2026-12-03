"""The static site for preview deploys (Cloudflare Pages), built by ``apex-mr build-site``.

Pages, all on the shared layout of :mod:`apex_market_reader.layout` and in Dutch:

* ``/``                        Overzicht: the market in figures, recent results, clients.
* ``/klanten/``                every client's collection as a card.
* ``/klanten/<c>/``            one client's portfolio; ``/klanten/<c>/<h>/`` one car.
* ``/markt/``                  key figures, two charts and the table of all lots.
* ``/lots/<slug>/``            one market lot (see :mod:`apex_market_reader.lot_detail`).
* ``/systeem/``                build and test status, data quality, exchange rates, schema.

Rendered once at build time from the database plus CI results; read-only. The client
pages live in :mod:`apex_market_reader.client_pages`; the market pages are here. One
stylesheet (``assets/apex.css``) is assembled from ``static/``; fonts come from the
Fontsource npm packages (``npm ci``) and are copied next to the pages, so nothing loads
from third-party servers. Client pages are only published for clients marked fictitious
unless ``APEX_ALLOW_PRIVATE_CLIENT_PAGES`` is set (see :mod:`apex_market_reader.portfolio`).
"""

import datetime as dt
import math
import os
import re
import shutil
import statistics
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from importlib.resources import files
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from apex_market_reader import __version__, nl
from apex_market_reader.client_pages import (
    Market,
    Media,
    render_clients,
    render_holding,
    render_home,
    render_portfolio,
)
from apex_market_reader.dashboard import (
    ABOVE,
    BELOW,
    WITHIN,
    Completeness,
    LotRow,
    VsEstimate,
    completeness,
    lot_row,
    lot_vs_estimate,
    price_extremes,
    result_breakdown,
    row_issues,
    sell_through,
    share_above_estimate,
)
from apex_market_reader.enums import NormalisationStatus, ResultStatus, Steering, Transmission
from apex_market_reader.formatting import (
    format_date,
    format_datetime_utc,
    format_fx_rate,
    format_number,
    format_pct,
    format_pct_change,
)
from apex_market_reader.fx import FxTable
from apex_market_reader.layout import (
    CURRENCY_SCRIPT,
    FAVICON_FILE,
    FORMAT_SCRIPT,
    LOGO_FILE,
    STYLESHEET,
    Chrome,
    badge,
    page,
    photo,
    tooltip,
)
from apex_market_reader.lot_detail import (
    KNOWN,
    MISSING,
    NOT_APPLICABLE,
    Comparables,
    PriceVsEstimate,
    assign_slugs,
    comparables,
    lot_completeness,
    lot_slug_base,
    price_vs_estimate,
    timeline_events,
)
from apex_market_reader.models import (
    Base,
    Client,
    Holding,
    HoldingValuation,
    Observation,
    RawDocument,
    Source,
)
from apex_market_reader.money import (
    ORIGINAL,
    IndicativeFx,
    aggregate,
    current_rates,
    disclosure,
    load_display_rates,
    money,
    money_range,
    selector,
    title_attr,
    titled,
    using_rates,
)
from apex_market_reader.normalise.schemas import CSV_COLUMNS
from apex_market_reader.portfolio import (
    PrivateClientDataError,
    check_publishable,
    portfolio,
)

__all__ = ["PrivateClientDataError", "build_site"]

# (npm package, stylesheet inside it): the same files the theme README imports.
FONT_STYLESHEETS: tuple[tuple[str, str], ...] = (
    ("@fontsource/libre-caslon-text", "400.css"),
    ("@fontsource-variable/source-sans-3", "wght.css"),
)
_FONT_URL = re.compile(r"url\(\./files/([A-Za-z0-9._-]+)\)")
# The one stylesheet, in this order: brand tokens and base, layout and components, market.
CSS_PARTS = ("apex-thema.css", "app.css", "markt.css")

NOT_STATED = "Niet vermeld in de bron"


@dataclass(frozen=True)
class TestResults:
    __test__ = False  # not a pytest test class

    tests: int
    failures: int
    errors: int
    skipped: int

    @property
    def passed(self) -> int:
        return self.tests - self.failures - self.errors - self.skipped

    @property
    def ok(self) -> bool:
        return self.failures == 0 and self.errors == 0


@dataclass(frozen=True)
class BuildInfo:
    branch: str | None = None
    commit: str | None = None
    repository: str | None = None
    lint: str | None = None  # "success" / "failure" / None (not run)
    tests: TestResults | None = None

    @classmethod
    def from_env(cls, lint: str | None, junit: Path | None) -> "BuildInfo":
        return cls(
            branch=os.environ.get("GITHUB_REF_NAME"),
            commit=os.environ.get("GITHUB_SHA"),
            repository=os.environ.get("GITHUB_REPOSITORY"),
            lint=lint,
            tests=read_junit(junit) if junit and junit.exists() else None,
        )


def read_junit(path: Path) -> TestResults:
    """Sum the counters of every <testsuite> in a pytest JUnit XML report."""
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        for key in totals:
            totals[key] += int(suite.get(key, "0"))
    return TestResults(**totals)


# --------------------------------------------------------------------------- small helpers


def _missing(why: str = NOT_STATED) -> str:
    """The one way to show a missing value: a muted dash that explains itself."""
    return (
        f'<span class="leeg" title="{escape(why)}"><span aria-hidden="true">—</span>'
        f'<span class="visueel-verborgen">{escape(why)}</span></span>'
    )


def _t(value: object, why: str = NOT_STATED) -> str:
    if value is None or value == "":
        return _missing(why)
    return escape(str(value))


def _label(text: str, tone: str) -> str:
    """A status label (layout.badge). Colour is never the only signal: the word says it."""
    return badge(text, tone)


def _result(status: ResultStatus) -> str:
    return nl.RESULT_LABELS[status]


_BASIS = re.compile(r"^incl\. (?:(?P<rate>[\d.]+)% )?premium$")


def basis_text(basis: str | None) -> str:
    """The price basis in Dutch: ``incl. 15% opgeld`` / ``hamerprijs`` / ``opgeld onbekend``."""
    if not basis:
        return ""
    if basis == "hammer price":
        return "hamerprijs"
    if basis == "premium basis unknown":
        return "opgeld onbekend"
    m = _BASIS.match(basis)
    if m:
        rate = m.group("rate")
        if not rate:
            return "incl. opgeld"
        value = Decimal(rate)
        decimals = 0 if value == value.to_integral_value() else 1
        return f"incl. {format_pct(value / 100, decimals=decimals)} opgeld"
    return basis


def lot_href(slug: str, root: str = "") -> str:
    """Link to a market lot page. ``root`` leads back to the site root."""
    return f"{root}lots/{slug}/"


def _year_title(r: LotRow) -> str:
    return f"{r.year} {r.title}" if r.year else r.title


FICTITIOUS = re.compile(r"\s*\(fictiti(?:ous|eus)\)\s*$", re.IGNORECASE)


def _house_name(name: str | None) -> str:
    """The auction house without the "(fictitious)" marker; the page says it once."""
    return FICTITIOUS.sub("", name or "")


# --------------------------------------------------------------------------- KPIs


def coverage_line(rows: Sequence[LotRow], updated: dt.datetime | None) -> str:
    """``5 veilingen · 31 lots · 25 jan. \u2013 4 okt. 2025 · gegevens bijgewerkt 3 december
    2026`` (HTML-escaped). A veiling is one auction house on one sale date. Parts that
    are unknown are left out."""
    sales = {(r.auction_house, r.sale_date) for r in rows if r.auction_house and r.sale_date}
    dates = sorted(r.sale_date for r in rows if r.sale_date)
    parts = []
    if sales:
        parts.append(f"{len(sales)} {'veiling' if len(sales) == 1 else 'veilingen'}")
    parts.append(nl.lots(len(rows)))
    if dates:
        first, last = dates[0], dates[-1]
        if first == last:
            parts.append(format_date(first))
        elif first.year == last.year:
            parts.append(f"{format_date(first).rsplit(' ', 1)[0]} \u2013 {format_date(last)}")
        else:
            parts.append(f"{format_date(first)} \u2013 {format_date(last)}")
    if updated is not None:
        parts.append(f"gegevens bijgewerkt {format_date(updated.date())}")
    return " · ".join(escape(p) for p in parts)


def _sup(n: int, target: str, *, first: bool = True) -> str:
    """A footnote marker: a link to the note with a hit area of at least 24 px and a focus
    ring. The note links back to the first marker that points to it (:func:`_back`)."""
    ident = f' id="ref-{target}"' if first else ""
    return f'<sup class="vn-ref"><a{ident} href="#{target}" aria-label="voetnoot {n}">{n}</a></sup>'


def _back(target: str) -> str:
    return (
        f'<a class="vn-terug" href="#ref-{target}" aria-label="Terug naar de tekst">'
        '<span aria-hidden="true">\u21a9</span></a>'
    )


def _kpis(rows: Sequence[LotRow]) -> str:
    st = sell_through(rows)
    ex = price_extremes(rows)
    above = share_above_estimate(rows)
    unconverted = ex.sold_with_price - ex.compared

    if ex.compared:
        total = aggregate(ex.total_eur_minor)
        total_sub = f"uit {ex.compared} {'verkoop' if ex.compared == 1 else 'verkopen'}"
        if unconverted:
            total_sub += f" \u00b7 {unconverted} zonder wisselkoers niet meegeteld"
    else:
        total, total_sub = _missing("Geen verkoop met een prijs in euro of een wisselkoers"), ""

    if ex.highest is not None and ex.lowest is not None:
        hi, lo = ex.highest, ex.lowest
        highest = money(hi.price_minor, hi.currency)
        lowest = tooltip(
            f"Hoogste verkoop: {money(hi.price_minor, hi.currency)}, {escape(hi.title)}. "
            f"Laagste verkoop: {money(lo.price_minor, lo.currency)}, {escape(lo.title)}.",
            tip_id="hoogste-laagste",
            label="Hoogste en laagste verkoop",
            html=True,
        )
        highest_sub = f'<span class="tegel-sub-tekst">{escape(hi.title)}</span>{lowest}'
    else:
        highest, highest_sub = _missing("Geen verkoop met een waarde in euro"), ""

    fx_note = (
        f"{escape(disclosure())} De koersen staan op de pagina "
        '<a href="../systeem/#koersen">Systeem</a>; het oorspronkelijke bedrag staat eronder.'
    )
    if unconverted:
        fx_note += (
            f" {unconverted} {'verkoop heeft' if unconverted == 1 else 'verkopen hebben'} geen "
            "opgeslagen koers en worden niet omgerekend of gerangschikt."
        )
    return f"""
<section id="kerncijfers" class="sectie sectie--compact" aria-labelledby="kpi-titel">
<div class="wrap">
<h2 id="kpi-titel" class="visueel-verborgen">Kerncijfers</h2>
<div class="tegels">
  <div class="kaart tegel"><h3>Verkoopratio{_sup(1, "vn-ratio")}</h3>
    <p class="getal">{format_pct(st.rate)}</p>
    <p class="tegel-sub">{st.sold} van {st.offered} aangeboden lots</p></div>
  <div class="kaart tegel"><h3>Totale verkopen{_sup(2, "vn-prijs")}</h3>
    <p class="getal">{total}</p>
    <p class="tegel-sub">{total_sub}</p></div>
  <div class="kaart tegel"><h3>Hoogste verkoop{_sup(2, "vn-prijs", first=False)}</h3>
    <p class="getal">{highest}</p>
    <p class="tegel-sub tegel-sub--tip">{highest_sub}</p></div>
  <div class="kaart tegel"><h3>Boven schatting{_sup(3, "vn-boven")}</h3>
    <p class="getal">{format_pct(above.share)}</p>
    <p class="tegel-sub">{above.above} van {above.compared} verkochte lots</p></div>
</div>
<ol class="voetnoten">
  <li id="vn-ratio">Verkoopratio = (verkocht + verkocht na de veiling) ÷ aangeboden
  lots. Ingetrokken lots werden niet aangeboden en tellen niet mee; lots met een onbekend
  resultaat tellen als aangeboden maar niet verkocht. {_back("vn-ratio")}</li>
  <li id="vn-prijs">{fx_note} Prijzen zoals elk veilinghuis ze meldt: sommige met opgeld,
  andere als hamerprijs. {_back("vn-prijs")}</li>
  <li id="vn-boven">Boven = verkoopprijs boven de hoge schatting, in de munt van de
  schatting. Geteld over verkochte lots waarvan de positie ten opzichte van de schatting
  bekend is. {_back("vn-boven")}</li>
</ol>
</div></section>"""


# --------------------------------------------------------------------------- charts


_CATEGORY_WORDS = {
    BELOW: "onder de schatting",
    WITHIN: "binnen de schatting",
    ABOVE: "boven de schatting",
}
# Dot plot groups, in reading order: (category, heading). None = only a low estimate.
_VS_GROUPS: tuple[tuple[str | None, str], ...] = (
    (ABOVE, "Boven de hoge schatting"),
    (WITHIN, "Binnen de schatting"),
    (BELOW, "Onder de lage schatting"),
    (None, "Geen hoge schatting vermeld"),
)
VS_MIN_SPAN = (-25, 25)  # the axis always covers at least -25 % to +25 %
VS_STEP = 25  # the axis ends on multiples of this
# Tukey's "far out" fences: an outlier lies more than 3 x IQR beyond the quartiles. (The
# usual 1.5 x IQR flags ordinary sales in a skewed sample of a few dozen lots.)
VS_FENCE = 3.0


def inlier_range(pcts: Sequence[float]) -> tuple[float, float] | None:
    """The lowest and highest value that is not an outlier, by Tukey's fences: outside
    Q1 - 3 x IQR .. Q3 + 3 x IQR (:data:`VS_FENCE`; quartiles: ``statistics.quantiles``,
    inclusive method). With fewer than four values no value is an outlier. None without values."""
    if not pcts:
        return None
    if len(pcts) < 4:
        return min(pcts), max(pcts)
    q1, _, q3 = statistics.quantiles(pcts, n=4, method="inclusive")
    lo_fence, hi_fence = q1 - VS_FENCE * (q3 - q1), q3 + VS_FENCE * (q3 - q1)
    inliers = [p for p in pcts if lo_fence <= p <= hi_fence]
    return min(inliers), max(inliers)


@dataclass(frozen=True)
class VsAxis:
    """The dot plot's shared axis. Its domain is fitted to the values that are not
    outliers (:func:`inlier_range`), rounded out to multiples of 25 and at least -25 % to
    +25 %, so one extreme sale does not squeeze all others together. A sale outside the
    domain is still drawn: as an arrow at the edge with its value (:meth:`outside`)."""

    low: int
    high: int
    step: int

    @classmethod
    def fit(cls, pcts: Sequence[float]) -> "VsAxis":
        span = inlier_range(pcts) or (0.0, 0.0)
        low = min(VS_MIN_SPAN[0], math.floor(span[0] / VS_STEP) * VS_STEP)
        high = max(VS_MIN_SPAN[1], math.ceil(span[1] / VS_STEP) * VS_STEP)
        step = VS_STEP
        while (high - low) / step > 4:
            step *= 2
        low = math.floor(low / step) * step
        high = math.ceil(high / step) * step
        return cls(low, high, step)

    @property
    def ticks(self) -> list[int]:
        return list(range(self.low, self.high + 1, self.step))

    def outside(self, pct: float) -> int:
        """-1 below the domain, 1 above it, 0 inside."""
        return -1 if pct < self.low else 1 if pct > self.high else 0

    def x(self, pct: float) -> float:
        """Position in percent of the plot width (clamped to the axis)."""
        return (max(self.low, min(self.high, pct)) - self.low) / (self.high - self.low) * 100


def _category_words(category: str | None) -> str:
    return _CATEGORY_WORDS.get(category or "", "geen hoge schatting, dus categorie onbekend")


def _short_name(r: LotRow) -> str:
    return " ".join(p for p in (r.make, r.model, f"· {r.year}" if r.year else "") if p)


def _braces(text: str) -> str:
    """Literal text inside a money template."""
    return text.replace("{", "{{").replace("}", "}}")


def _estimate_template(r: LotRow) -> tuple[str, list[tuple[int | None, str | None, str]]]:
    """The estimate for plain-text places (tooltips): template and amounts."""
    lo, hi, cur = r.estimate_low_minor, r.estimate_high_minor, r.currency
    if lo is not None and hi is not None:
        return "{0} \u2013 {1}", [(lo, cur, ORIGINAL), (hi, cur, ORIGINAL)]
    if lo is not None:
        return "vanaf {0}", [(lo, cur, ORIGINAL)]
    if hi is not None:
        return "tot {0}", [(hi, cur, ORIGINAL)]
    return "niet vermeld", []


def _vs_row(r: LotRow, vs: VsEstimate, axis: VsAxis) -> str:
    pct = vs.vs_low_pct or 0
    side = axis.outside(pct)
    if side:  # beyond the axis: an arrow at the edge with the value, never dropped
        edge = axis.high if side > 0 else axis.low
        where = "boven" if side > 0 else "onder"
        arrow = "\u25b6" if side > 0 else "\u25c0"
        label = format_pct_change(pct)
        text = f"{label} {arrow}" if side > 0 else f"{arrow} {label}"
        mark = (
            f'<span class="stip-buiten stip-buiten--{where}" title="{escape(label)} tegenover '
            f'de lage schatting; buiten de schaal ({escape(format_pct_change(edge))})">'
            f"{text}</span>"
        )
    else:
        mark = f'<span class="stip-punt" style="left:{axis.x(pct):.2f}%"></span>'
    band = ""
    if vs.band_high_pct is not None:
        band = (
            f'<span class="stip-band" style="left:{axis.x(0):.2f}%;'
            f'width:{axis.x(vs.band_high_pct) - axis.x(0):.2f}%"></span>'
        )
    est_template, est_amounts = _estimate_template(r)
    n = len(est_amounts)
    tip = title_attr(
        f"{_braces(_year_title(r))}: verkocht voor {{{n}}}; schatting {est_template}",
        [*est_amounts, (r.price_minor, r.currency, ORIGINAL)],
    )
    words = _category_words(vs.category)
    estimate = money_range(r.estimate_low_minor, r.estimate_high_minor, r.currency)
    return (
        f'<li class="stiprij stiprij--{vs.category or "onbekend"}"{tip}>'
        f'<span class="stip-naam">{escape(_short_name(r))}</span>'
        f'<span class="stip-vlak" aria-hidden="true">{band}{mark}</span>'
        f'<span class="stip-waarde">{format_pct_change(pct)}</span>'
        f'<span class="visueel-verborgen">: {escape(words)}. Verkocht voor '
        f"{money(r.price_minor, r.currency)}, schatting {estimate or 'niet vermeld'}.</span></li>"
    )


def _vs_chart(rows: Sequence[LotRow]) -> str:
    """Dot plot: every sale relative to its own low estimate, grouped by whether it sold
    above, within or below the estimate, so the group says what the number means."""
    measured = [(r, lot_vs_estimate(r)) for r in rows]
    skipped = [vs.reason for _, vs in measured if vs.vs_low_pct is None]
    plotted = [(r, vs) for r, vs in measured if vs.vs_low_pct is not None]
    axis = VsAxis.fit([vs.vs_low_pct or 0 for _, vs in plotted])

    groups = []
    for category, heading in _VS_GROUPS:
        members = sorted(
            ((r, vs) for r, vs in plotted if vs.category == category),
            key=lambda item: (-(item[1].vs_low_pct or 0), item[0].title),
        )
        if not members:
            continue
        groups.append(
            f'<li class="stipgroep stipgroep--{category or "onbekend"}">'
            f'<h4 class="stipgroep-kop"><span class="stip-sleutel" aria-hidden="true"></span>'
            f'{escape(heading)} <span class="zacht">· {nl.lots(len(members))}</span></h4>'
            f'<ul class="stiprijen">{"".join(_vs_row(r, vs, axis) for r, vs in members)}</ul>'
            "</li>"
        )

    no_price = skipped.count("no_price")
    no_low = skipped.count("no_low_estimate")
    notes = []
    if no_price:
        notes.append(f"{nl.lots(no_price)} zonder verkoopprijs")
    if no_low:
        notes.append(f"{no_low} zonder lage schatting")
    note = f'<p class="voetnoot stip-noot">Niet getoond: {" en ".join(notes)}.</p>' if notes else ""
    ticks = (
        "".join(
            f'<span class="stip-tick" style="left:{axis.x(v):.2f}%">{format_pct_change(v)}</span>'
            for v in axis.ticks
        )
        + f'<span class="stip-nul" style="left:{axis.x(0):.2f}%">lage schatting</span>'
    )
    grid = axis.step / (axis.high - axis.low) * 100
    style = f"--rooster:{grid:.4f}%;--nul:{axis.x(0):.4f}%"
    legend = (
        '<ul class="stip-legenda" aria-label="Legende">'
        '<li><span class="sleutel sleutel--above" aria-hidden="true"></span>Boven de hoge '
        "schatting</li>"
        '<li><span class="sleutel sleutel--within" aria-hidden="true"></span>Binnen de '
        "schatting</li>"
        '<li><span class="sleutel sleutel--below" aria-hidden="true"></span>Onder de lage '
        "schatting</li>"
        '<li><span class="sleutel sleutel--onbekend" aria-hidden="true"></span>Geen hoge '
        "schatting</li>"
        '<li><span class="sleutel sleutel--buiten" aria-hidden="true">\u25b6</span>Buiten de '
        "schaal</li>"
        '<li><span class="sleutel sleutel--band" aria-hidden="true"></span>Schatting'
        "</li></ul>"
    )
    body = (
        f'<div class="stip-plot" style="{style}">'
        f'<div class="stip-as" aria-hidden="true"><span></span>'
        f'<span class="stip-schaal">{ticks}</span><span></span></div>'
        f'<ul class="stipgroepen" aria-label="Verkochte lots naar positie ten opzichte van de '
        f'schatting">{"".join(groups)}</ul></div>'
        if groups
        else '<p class="leeg-blok">Geen verkocht lot heeft zowel een verkoopprijs als een lage '
        "schatting.</p>"
    )
    return f"""
<figure class="kaart grafiek grafiek--stippen">
<figcaption><h3>Verkoopprijs tegenover schatting</h3>
<p class="zacht">Elke stip is een verkoop, geplaatst naar het verschil tussen de prijs en de
lage schatting (0\u202f%). De grijze balk is de schatting, van laag tot hoog, in de munt van het
lot zelf. Een uitschieter staat als pijl aan de rand, met zijn waarde.</p>{legend}</figcaption>
{body}{note}
</figure>"""


# Results bar: one segment per result, in display order.
_RESULT_SEGMENT = {
    ResultStatus.SOLD: "verkocht",
    ResultStatus.SOLD_AFTER_SALE: "naverkoop",
    ResultStatus.NOT_SOLD: "niet",
    ResultStatus.WITHDRAWN: "ingetrokken",
    ResultStatus.FOR_SALE: "onbekend",
    ResultStatus.UNKNOWN: "onbekend",
}


def _results_chart(rows: Sequence[LotRow]) -> str:
    """One full-width stacked bar of all lots by result, with counts in the legend."""
    breakdown = result_breakdown(rows)
    total = len(rows) or 1
    segments, legend = [], []
    for status, n in breakdown:
        kind = _RESULT_SEGMENT[status]
        share = n / total
        words = f"{_result(status)}: {n} ({format_pct(share)})"
        if n:
            segments.append(
                f'<span class="stapel-deel stapel-deel--{kind}" style="width:{share:.4%}" '
                f'title="{escape(words)}"></span>'
            )
        legend.append(
            f'<li><span class="sleutel sleutel--{kind}" aria-hidden="true"></span>'
            f"{escape(_result(status))} <strong>{n}</strong> "
            f'<span class="zacht">({format_pct(share)})</span></li>'
        )
    return f"""
<figure class="kaart grafiek grafiek--resultaten">
<figcaption><h3>Resultaten</h3>
<p class="zacht">Alle {nl.lots(len(rows))} naar resultaat.</p></figcaption>
<div class="stapel" aria-hidden="true">{"".join(segments)}</div>
<ul class="stapel-legenda">{"".join(legend)}</ul>
</figure>"""


# --------------------------------------------------------------------------- lots table

# Result badges (status tones): sold green, not sold red, the rest neutral. The word
# itself always says it too.
_RESULT_KIND = {
    ResultStatus.SOLD: "success",
    ResultStatus.SOLD_AFTER_SALE: "success",
    ResultStatus.NOT_SOLD: "error",
    ResultStatus.WITHDRAWN: "neutral",
    ResultStatus.FOR_SALE: "neutral",
    ResultStatus.UNKNOWN: "neutral",
}

_NO_PRICE_WHY = {
    ResultStatus.NOT_SOLD: "Geen prijs: het lot werd niet verkocht",
    ResultStatus.WITHDRAWN: "Geen prijs: het lot werd ingetrokken",
    ResultStatus.FOR_SALE: "Geen verkoopprijs: nog te koop",
    ResultStatus.UNKNOWN: "Geen prijs: het resultaat is onbekend",
}


def _price_cell(r: LotRow) -> tuple[str, str]:
    """(html, sort key). The price (in the chosen currency, the auction's own below when
    it differs), then its basis. Sorted by its EUR value, so currencies compare."""
    if r.price_minor is None or r.currency is None:
        return _missing(_NO_PRICE_WHY.get(r.result, "Prijs niet vermeld in de bron")), ""
    html = money(r.price_minor, r.currency)
    html += f'<span class="zacht blok">{escape(basis_text(r.price_basis))}</span>'
    eur = current_rates().to_eur_minor(r.price_minor, r.currency)
    return html, str(eur) if eur is not None else ""


def _estimate_cell(r: LotRow) -> tuple[str, str]:
    lo, hi = r.estimate_low_minor, r.estimate_high_minor
    if (lo is None and hi is None) or r.currency is None:
        return _missing("Geen schatting vermeld"), ""
    first = lo if lo is not None else hi
    assert first is not None
    eur = current_rates().to_eur_minor(first, r.currency)
    return money_range(lo, hi, r.currency), str(eur) if eur is not None else ""


def _vs_cell(r: LotRow) -> tuple[str, str]:
    vs = lot_vs_estimate(r)
    if vs.vs_low_pct is None:
        if vs.reason == "no_price":
            why = _NO_PRICE_WHY.get(r.result, "Geen verkoopprijs vermeld in de bron")
        else:
            why = "Geen lage schatting vermeld, dus de prijs kan niet vergeleken worden"
        return _missing(why), ""
    words = _category_words(vs.category)
    html = (
        f'<span class="vs vs--{vs.category or "onbekend"}" title="{escape(words.capitalize())}">'
        f"{format_pct_change(vs.vs_low_pct)}</span>"
        f'<span class="visueel-verborgen"> ({escape(words)})</span>'
    )
    return html, f"{vs.vs_low_pct:.6f}"


_QUALIFIER = {"indicated": "aangegeven", "believed": "vermoedelijk", "warranted": "gegarandeerd"}


def _mileage_cell(r: LotRow) -> tuple[str, str]:
    if r.mileage_value is None or r.mileage_unit is None:
        return _missing("Kilometerstand niet vermeld in de bron"), ""
    if r.mileage_qualifier == "unknown":
        qualifier = _missing("Niet vermeld of de stand aangegeven, vermoed of gegarandeerd is")
    else:
        qualifier = escape(_QUALIFIER.get(r.mileage_qualifier, r.mileage_qualifier))
    unit = "km" if r.mileage_unit.value == "km" else "mijl"
    mileage = escape(format_number(r.mileage_value))
    html = f'{mileage} {unit}<span class="zacht blok">{qualifier}</span>'
    return html, str(r.mileage_km)


# (label, sort type, CSS class, column width in %). Each cell carries its sort key in
# data-sort. Mileage, matching numbers and restoration are on the lot pages.
LOT_COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("Lot", "text", "lot", 24),
    ("Prijs", "num", "bedrag", 17),
    ("Schatting", "num", "bedrag", 22),
    ("t.o.v. sch.", "num", "bedrag", 8),
    ("Resultaat", "text", "", 11),
    ("Veiling", "text", "", 18),
)


def _lot_cell(r: LotRow, slug: str, root: str) -> tuple[str, str]:
    """A small photo slot, then make and model as the link (the model in bold) and
    variant · year below, muted. Long names wrap instead of being cut."""
    second = " · ".join(p for p in (r.variant, str(r.year) if r.year else None) if p)
    thumb = photo(None, _year_title(r), f"{r.make} {r.model}", size="mini")
    html = (
        f'<span class="lot-cel">{thumb}<span class="lot-cel-tekst">'
        f'<a class="lot-link" href="{lot_href(slug, root)}">{escape(r.make)} '
        f'<span class="lot-model">{escape(r.model)}</span></a>'
        f'<span class="zacht blok">{_t(second, "Geen variant of bouwjaar vermeld")}</span>'
        "</span></span>"
    )
    return html, f"{r.make} {r.model} {r.year or 0:04d}"


def _sale_cell(r: LotRow) -> tuple[str, str]:
    """Auction house, then location · date; both muted. The full name (with any marker)
    is in the tooltip."""
    second = " · ".join(p for p in (r.location, format_date(r.sale_date)) if p)
    house = r.auction_house or ""
    html = (
        f'<span class="blok" title="{escape(house)}">{_t(_house_name(house))}</span>'
        f'<span class="zacht blok">{_t(second, "Geen plaats of datum vermeld")}</span>'
    )
    return html, r.sale_date.isoformat() if r.sale_date else ""


def lot_cells(r: LotRow, slug: str, root: str = "../") -> list[tuple[str, str]]:
    """The table cells for one lot as (html, sort key)."""
    return [
        _lot_cell(r, slug, root),
        _price_cell(r),
        _estimate_cell(r),
        _vs_cell(r),
        (_label(_result(r.result), _RESULT_KIND[r.result]), _result(r.result)),
        _sale_cell(r),
    ]


def _select(id_: str, label: str, options: Sequence[tuple[str, str]]) -> str:
    opts = "".join(f'<option value="{escape(v)}">{escape(t)}</option>' for v, t in options)
    return (
        f'<div class="veld"><label for="{id_}">{escape(label)}</label>'
        f'<select id="{id_}"><option value="">Alle</option>{opts}</select></div>'
    )


def _lot_tr(r: LotRow, slug: str) -> str:
    cells = []
    for (html, key), (label, _, css, _) in zip(lot_cells(r, slug), LOT_COLUMNS, strict=True):
        tag = "th" if not cells else "td"
        scope = ' scope="row"' if tag == "th" else ""
        title = f' title="{escape(_year_title(r))}"' if tag == "th" else ""
        cls = f' class="{css}"' if css else ""
        cells.append(
            f'<{tag}{scope}{cls}{title} data-label="{escape(label)}" data-sort="{escape(key)}">'
            f"{html}</{tag}>"
        )
    return (
        f'<tr data-result="{r.result.value}" data-make="{escape(r.make)}" '
        f'data-decade="{escape(r.decade or "")}">{"".join(cells)}</tr>'
    )


SORT_HINTS = {
    "Lot": "Sorteert op merk, model en bouwjaar",
    "Veiling": "Sorteert op veilingdatum",
    "t.o.v. sch.": "Verkoopprijs tegenover de lage schatting; lots zonder komen achteraan",
    "Prijs": "Sorteert op het omgerekende bedrag, over munten heen",
    "Schatting": "Sorteert op de omgerekende lage schatting, over munten heen",
}


def _decade_label(decade: str) -> str:
    return f"jaren {decade[2:4]}" if len(decade) == 5 and decade.endswith("s") else decade


def _lots_section(rows: Sequence[LotRow], slugs: dict[int, str]) -> str:
    if not rows:
        return "<p>Er zijn nog geen lots ingeladen.</p>"
    heads = "".join(
        f'<th scope="col" aria-sort="none" data-type="{kind}"'
        f'{f' class="{css}"' if css else ""}><button type="button" class="sorteer"'
        f"{f' title="{escape(SORT_HINTS[label])}"' if label in SORT_HINTS else ''}>"
        f'{escape(label)}<span class="pijl" aria-hidden="true"></span></button></th>'
        for label, kind, css, _ in LOT_COLUMNS
    )
    cols = "".join(f'<col style="width:{width}%">' for *_, width in LOT_COLUMNS)
    results = [(s.value, _result(s)) for s, n in result_breakdown(rows) if n]
    makes = sorted({r.make for r in rows})
    decades = sorted({r.decade for r in rows if r.decade})
    currencies = ", ".join(sorted({r.currency for r in rows if r.currency}))
    fictitious = any(FICTITIOUS.search(r.auction_house or "") for r in rows)
    fiction_note = (
        " Alle veilinghuizen en veilingen in deze steekproef zijn fictief." if fictitious else ""
    )
    return f"""
<p class="tabel-uitleg">Prijzen staan in de gekozen valuta; de veilingen rekenden in
{currencies}, en dat oorspronkelijke bedrag staat tussen haakjes eronder.
{escape(disclosure())} <em>t.o.v. sch.</em> is de verkoopprijs tegenover de lage schatting,
in de munt van de veiling. Kies een rij om de pagina van dat lot te openen.{fiction_note}</p>
<p class="voetnoot">Een liggend streepje (<span aria-hidden="true">—</span>) betekent dat
de waarde niet beschikbaar is; wijs het aan om te zien waarom.</p>
<div class="filterbalk">
<div id="lot-filters" class="filters" hidden>
  <div class="veld veld--zoek"><label for="f-zoek">Zoeken</label>
    <input id="f-zoek" type="search" autocomplete="off"
      placeholder="Zoek op merk, model of veiling"></div>
  {_select("f-result", "Resultaat", results)}
  {_select("f-make", "Merk", [(m, m) for m in makes])}
  {_select("f-decade", "Periode", [(d, _decade_label(d)) for d in decades])}
</div>
<div class="tabel-status"><p class="tabel-info" id="lot-telling" aria-live="polite"
  >{nl.lots(len(rows))}</p><button type="button" id="f-reset" class="tekstknop" hidden
  >Filters wissen</button></div>
</div>
<div class="tabel-wrap tabel-wrap--lots">
<table id="lots" class="tabel tabel--lots">
<caption class="visueel-verborgen">Alle lots. Gebruik de knoppen in de kolomkoppen om te
sorteren; elk lot verwijst naar een eigen pagina.</caption>
<colgroup>{cols}</colgroup>
<thead><tr>{heads}</tr></thead>
<tbody>{"".join(_lot_tr(r, slugs[r.id]) for r in rows)}</tbody></table></div>
<p id="lot-leeg" hidden>Geen lots voor deze filters.</p>"""


# --------------------------------------------------------------------------- data quality


def _quality_section(session: Session, comp: Completeness) -> str:
    failed = session.scalars(
        select(RawDocument)
        .where(RawDocument.normalisation_status == NormalisationStatus.FAILED)
        .order_by(RawDocument.id)
    ).all()
    issue_rows = [
        f"<tr><td>{_t(i.row, 'Rijnummer onbekend')}</td>"
        f"<td>{_t(i.field, 'Veld kon niet bepaald worden')}</td>"
        f"<td>{_t(i.raw_value, 'Leeg, of de hele rij is betrokken')}</td>"
        f"<td>{escape(i.reason)}</td></tr>"
        for raw in failed
        for i in row_issues(raw)
    ]
    if issue_rows:
        failed_html = f"""
<div class="tabel-wrap" role="region" aria-label="Rijen die niet gelezen konden worden"
  tabindex="0">
<table class="tabel tabel--fouten"><caption class="visueel-verborgen">Rijen die niet gelezen
konden worden</caption>
<thead><tr><th scope="col">Rij</th><th scope="col">Veld</th><th scope="col">Ruwe waarde</th>
<th scope="col">Reden</th></tr></thead><tbody>{"".join(issue_rows)}</tbody></table></div>"""
    else:
        failed_html = "<p>Elke rij kon gelezen worden.</p>"

    def line(label: str, missing: int, of: int, note: str = "") -> str:
        extra = f'<span class="zacht blok">{escape(note)}</span>' if note else ""
        return (
            f'<tr><th scope="row">{escape(label)}{extra}</th>'
            f'<td class="bedrag">{missing}</td><td class="bedrag">{of}</td></tr>'
        )

    missing_rows = "".join(
        [
            line("Kilometerstand", comp.total - comp.mileage_known, comp.total),
            line(
                "Verkoopprijs",
                comp.sold - comp.sold_with_price,
                comp.sold,
                "Geteld over verkochte lots; onverkochte en ingetrokken lots hebben geen prijs.",
            ),
            line(
                "Hamerprijs of incl. opgeld",
                comp.sold_with_price - comp.premium_basis_known,
                comp.sold_with_price,
                "Geteld over verkopen met een prijs.",
            ),
            line("Matching numbers", comp.total - comp.matching_known, comp.total),
            line("Restauratiestatus", comp.total - comp.restoration_known, comp.total),
            line("Chassisnummer", comp.total - comp.chassis_known, comp.total),
        ]
    )
    noun = "rij" if len(failed) == 1 else "rijen"
    matching = format_pct(comp.share(comp.matching_known, comp.total))
    return f"""
<div class="tegels tegels--kwaliteit">
  <div class="kaart tegel"><h3>Lots ingeladen</h3><p class="getal">{comp.total}</p>
    <p class="tegel-sub">uit het voorbeeldbestand</p></div>
  <div class="kaart tegel"><h3>Matching numbers bekend</h3><p class="getal">{matching}</p>
    <p class="tegel-sub">{comp.matching_known} van {comp.total} lots · restauratie bekend
    voor {comp.restoration_known}</p></div>
</div>
<h3 class="tussenkop">Rijen die niet gelezen konden worden</h3>
<p>{len(failed)} {noun} van het bestand konden niet gelezen worden. Ze blijven ongewijzigd
bewaard in <code>raw_documents</code> en worden opnieuw gelezen door
<code>apex-mr renormalise</code> zodra de parser beter wordt. Rijnummers zijn regelnummers in
het CSV-bestand.</p>
{failed_html}
<h3 class="tussenkop">Ontbrekende waarden in de ingeladen lots</h3>
<div class="tabel-wrap" role="region" aria-label="Ontbrekende waarden"
  tabindex="0"><table class="tabel"><caption class="visueel-verborgen">Ontbrekende waarden per
veld</caption><thead><tr><th scope="col">Veld</th><th scope="col" class="bedrag">Ontbreekt
</th><th scope="col" class="bedrag">Van</th></tr></thead><tbody>{missing_rows}</tbody>
</table></div>"""


# --------------------------------------------------------------------------- system page


def _build_line(info: BuildInfo, now: dt.datetime) -> str:
    commit = info.commit[:7] if info.commit else None
    commit_html = _t(commit, "Gebouwd buiten CI")
    if info.commit and info.repository:
        url = f"https://github.com/{info.repository}/commit/{info.commit}"
        commit_html = f'<a href="{escape(url)}">{escape(commit or "")}</a>'
    built = format_datetime_utc(now)
    return (
        f"branch {_t(info.branch, 'Gebouwd buiten CI')} · commit {commit_html} · "
        f"v{escape(__version__)} · {escape(built)}"
    )


def _schema() -> str:
    parts = []
    for table in Base.metadata.sorted_tables:
        cols = "".join(
            f"<li><code>{escape(c.name)}</code> <span class='zacht'>"
            f"{escape(str(c.type).lower())}{'' if c.nullable else ', verplicht'}</span></li>"
            for c in table.columns
        )
        parts.append(
            f"<details class='schema'><summary><code>{escape(table.name)}</code>"
            f"</summary><ul class='kolommen'>{cols}</ul></details>"
        )
    return "".join(parts)


def _fx_used(rows: Sequence[LotRow]) -> str:
    """The indicative rates every page converts with (one per currency)."""
    rates = current_rates()
    used = sorted(c for c in rates.eur if c != "EUR")
    if not used:
        return "<p>Er zijn geen wisselkoersen geladen: bedragen staan in hun eigen munt.</p>"
    lines = "".join(
        f"<tr><td>{escape(cur)}</td><td>{escape(format_date(rates.as_of))}</td>"
        f'<td class="bedrag">1 {cur} = '
        f"{escape(format_fx_rate(rates.eur[cur]))} EUR</td>"
        f"<td>{escape(rates.source_label)}</td></tr>"
        for cur in used
    )
    return f"""
<p>Alle bedragen worden omgerekend aan \u00e9\u00e9n indicatieve koers per munt: de laatste
opgeslagen ECB-referentiekoers, niet de koers op de verkoopdatum. Dezelfde koersen gebruikt
de valutakeuze bovenaan elke pagina. Koersen worden geladen met <code>apex-mr load-fx</code>
en bewaard in <code>fx_rates</code>.</p>
<div class="tabel-wrap" role="region" aria-label="Gebruikte wisselkoersen" tabindex="0">
<table class="tabel tabel--fx"><caption class="visueel-verborgen">Gebruikte wisselkoersen
</caption><thead><tr><th scope="col">Munt</th><th scope="col">Koersdatum</th>
<th scope="col" class="bedrag">Koers</th><th scope="col">Bron</th></tr></thead>
<tbody>{lines}</tbody></table></div>"""


def render_system(
    session: Session, info: BuildInfo, now: dt.datetime, data: "SiteData", chrome: Chrome
) -> str:
    rows = data.rows
    comp = completeness(rows, data.lots)
    raw = session.scalar(select(func.count()).select_from(RawDocument)) or 0
    failed = (
        session.scalar(
            select(func.count())
            .select_from(RawDocument)
            .where(RawDocument.normalisation_status == NormalisationStatus.FAILED)
        )
        or 0
    )
    if info.tests is None:
        tests, detail = _label("niet uitgevoerd", "neutral"), ""
    else:
        t = info.tests
        tests = _label("geslaagd" if t.ok else "mislukt", "success" if t.ok else "error")
        detail = f"{t.passed} geslaagd · {t.failures + t.errors} mislukt · {t.skipped} overgeslagen"
    lint = {
        "success": _label("in orde", "success"),
        "failure": _label("problemen gevonden", "error"),
    }.get(info.lint or "", _label("niet uitgevoerd", "neutral"))
    body = f"""
<section class="paginakop"><div class="wrap">
<h1>Systeem</h1>
<p class="intro">Instellingen voor de weergave en technische informatie over deze build:
status van tests en lint, de kwaliteit van de ingeladen gegevens, de gebruikte
wisselkoersen en het databankschema.</p>
<p class="kop-meta">{coverage_line(rows, data.updated_at)}</p>
</div></section>
<section id="instellingen" class="sectie sectie--vlak sectie--compact"
  aria-labelledby="instellingen-titel"><div class="wrap">
<h2 id="instellingen-titel">Instellingen</h2>
<div class="kaart instellingen">{selector()}</div>
</div></section>
<section class="sectie sectie--compact" aria-labelledby="status-titel"><div class="wrap">
<h2 id="status-titel">Build en status</h2>
<div class="kaart"><dl class="feiten">
  <div><dt>Build</dt><dd>{_build_line(info, now)}</dd></div>
  <div><dt>Tests</dt><dd>{tests} <span class="zacht">{detail}</span></dd></div>
  <div><dt>Lint en opmaak</dt><dd>{lint}</dd></div>
  <div><dt>Ruwe rijen</dt><dd>{raw}</dd></div>
  <div><dt>Genormaliseerde lots</dt><dd>{len(rows)}</dd></div>
  <div><dt>Mislukte validatie</dt><dd>{failed}</dd></div>
</dl>
<p class="voetnoot">Alle gegevens op deze site zijn fictieve voorbeelddata uit
<code>tests/fixtures/</code>.</p></div>
</div></section>
<section id="kwaliteit" class="sectie sectie--vlak sectie--compact"
  aria-labelledby="kwaliteit-titel"><div class="wrap">
<h2 id="kwaliteit-titel">Datakwaliteit</h2>
{_quality_section(session, comp)}
</div></section>
<section id="koersen" class="sectie sectie--compact" aria-labelledby="koersen-titel">
<div class="wrap"><h2 id="koersen-titel">Gebruikte wisselkoersen</h2>
{_fx_used(rows)}
</div></section>
<section class="sectie sectie--vlak sectie--compact" aria-labelledby="schema-titel">
<div class="wrap"><h2 id="schema-titel">Schema</h2>
<div class="kaart">{_schema()}</div>
</div></section>"""
    return page("Systeem", body, root="../", active="systeem", chrome=chrome)


# --------------------------------------------------------------------------- market page


@dataclass(frozen=True)
class SiteData:
    """Everything the market pages are rendered from, loaded once per build."""

    lots: list[Observation]  # in the market table's default order
    rows: list[LotRow]
    slugs: dict[int, str]  # lot id -> slug
    sources: list[str]
    updated_at: dt.datetime | None = None  # latest raw document received


def load_site_data(session: Session, fx: FxTable | None = None) -> SiteData:
    lots = list(
        session.scalars(
            select(Observation)
            .options(selectinload(Observation.raw_document), selectinload(Observation.source))
            .order_by(
                Observation.make,
                Observation.model,
                Observation.model_year,
                Observation.id,
            )
        )
    )
    slugs = assign_slugs(
        [
            (
                lot.id,
                lot_slug_base(lot.model_year, lot.make, lot.model, lot.variant),
                lot.raw_document.content_hash,
            )
            for lot in lots
        ]
    )
    sources = list(session.scalars(select(Source.name).order_by(Source.name)))
    fx = fx if fx is not None else FxTable.load(session)
    updated = session.scalar(select(func.max(RawDocument.fetched_at)))
    return SiteData(lots, [lot_row(lot, fx) for lot in lots], slugs, sources, updated)


def render_market(data: SiteData, chrome: Chrome) -> str:
    rows = data.rows
    body = f"""
<section class="paginakop"><div class="wrap">
<h1>Markt</h1>
<p class="intro">Veilingresultaten van klassieke, youngtimer- en recente exclusieve wagens:
verkocht, niet verkocht of ingetrokken. Alles wordt bewaard, ook wat niet verkocht werd.</p>
<p class="kop-meta">{coverage_line(rows, data.updated_at)}</p>
</div></section>
{_kpis(rows)}
<section id="prijzen" class="sectie sectie--vlak sectie--compact"
  aria-labelledby="grafieken-titel"><div class="wrap">
<h2 id="grafieken-titel">Prijzen en resultaten</h2>
<div class="grafieken">{_results_chart(rows)}{_vs_chart(rows)}</div>
</div></section>
<section id="alle-lots" class="sectie sectie--compact" aria-labelledby="lots-titel">
<div class="wrap">
<h2 id="lots-titel">Alle lots</h2>
{_lots_section(rows, data.slugs)}
<p class="voetnoot">Datakwaliteit, mislukte rijen en de gebruikte wisselkoersen staan op de
pagina <a href="../systeem/">Systeem</a>.</p>
</div></section>"""
    return page("Markt", body, root="../", active="markt", chrome=chrome, script=SITE_JS)


# --------------------------------------------------------------------------- lot pages


def _lot_page_header(
    lot: Observation,
    row: LotRow,
    neighbours: tuple[LotRow | None, LotRow | None],
    slugs: dict[int, str],
) -> str:
    year = f'<span class="titel-jaar">{lot.model_year}</span> ' if lot.model_year else ""
    variant = f' <span class="titel-variant">{escape(lot.variant)}</span>' if lot.variant else ""
    house = escape(_house_name(row.auction_house)) or _missing()
    date = f" · {escape(format_date(row.sale_date))}" if row.sale_date else ""
    return f"""
<section class="paginakop"><div class="wrap">
<nav class="kruimels" aria-label="Kruimelpad"><ol>
<li><a href="../../markt/">Markt</a></li>
<li><a href="../../markt/#alle-lots">Alle lots</a></li>
<li aria-current="page">{escape(_year_title(row))}</li>
</ol></nav>
<div class="lotkop">
<div class="lotkop-tekst">
<h1 class="lot-titel">{year}{escape(lot.make)} {escape(lot.model)}{variant}</h1>
<p class="lot-status">{_label(_result(row.result), _RESULT_KIND[row.result])}
<span class="zacht">{house}{date}</span></p>
<p class="nota nota--klein">Dit lot komt uit het <strong>fictieve</strong> testbestand
<code>tests/fixtures/sample_auction_results.csv</code>. Het zijn geen echte
veilinggegevens.</p>
</div>
{photo(None, _year_title(row), f"{lot.make} {lot.model}", size="lotkop")}
</div>
{_pager(neighbours, slugs)}
</div></section>"""


def _pager(neighbours: tuple[LotRow | None, LotRow | None], slugs: dict[int, str]) -> str:
    prev, nxt = neighbours

    def link(r: LotRow | None, rel: str, text: str, empty: str) -> str:
        if r is None:
            return f'<span class="blader blader--{rel} blader--leeg zacht">{empty}</span>'
        arrow = "← " if rel == "prev" else ""
        arrow_after = " →" if rel == "next" else ""
        return (
            f'<a class="blader blader--{rel}" rel="{rel}" href="{lot_href(slugs[r.id], "../../")}">'
            f'<span class="zacht blok">{arrow}{text}{arrow_after}</span>'
            f"{escape(_year_title(r))}</a>"
        )

    return (
        '<nav class="bladeren" aria-label="Vorig en volgend lot (volgorde van de tabel)">'
        f"{link(prev, 'prev', 'Vorig lot', 'Geen vorig lot')}"
        f"{link(nxt, 'next', 'Volgend lot', 'Geen volgend lot')}</nav>"
    )


def _fact(label: str, value: str) -> str:
    return f"<div><dt>{escape(label)}</dt><dd>{value}</dd></div>"


def _key_facts(lot: Observation, row: LotRow) -> str:
    if row.price_minor is not None and row.currency is not None:
        price = money(row.price_minor, row.currency)
        price += f'<span class="zacht blok">{escape(basis_text(row.price_basis))}</span>'
        if row.currency not in current_rates().eur:
            price += '<span class="zacht blok">Niet omgerekend: geen koers opgeslagen</span>'
    else:
        price = _missing(_NO_PRICE_WHY.get(row.result, "Prijs niet vermeld in de bron"))
    estimate = money_range(row.estimate_low_minor, row.estimate_high_minor, row.currency)
    mileage, _ = _mileage_cell(row)
    return f"""
<dl class="feiten feiten--groot">
{_fact("Prijs", price)}
{_fact("Schatting", estimate or _missing("Geen schatting vermeld"))}
{_fact("Kilometerstand", mileage)}
{_fact("Veilinghuis", _t(_house_name(row.auction_house)))}
{_fact("Veiling", _t(lot.sale_name))}
{_fact("Plaats", _t(row.location))}
{_fact("Veilingdatum", _t(format_date(row.sale_date)))}
{_fact("Lotnummer", _t(lot.lot_number))}
</dl>"""


def _pct_x(value: int, d0: float, d1: float) -> float:
    """Map an amount to an x position in percent, leaving room for labels at the edges."""
    return 6 + 88 * (value - d0) / (d1 - d0)


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _range_svg(pve: PriceVsEstimate) -> str:
    values = [v for v in (pve.low_minor, pve.high_minor, pve.price_minor) if v is not None]
    lo_v, hi_v = min(values), max(values)
    spread = (hi_v - lo_v) or max(hi_v * 0.1, 1)
    d0, d1 = lo_v - spread * 0.3, hi_v + spread * 0.3
    parts = ['<line class="as" x1="2%" x2="98%" y1="58" y2="58"/>']
    lo, hi = pve.low_minor, pve.high_minor
    if lo is not None and hi is not None:
        x0, x1 = _pct_x(lo, d0, d1), _pct_x(hi, d0, d1)
        parts.append(
            f'<rect class="schatting" x="{x0:.2f}%" y="46" width="{max(x1 - x0, 0.4):.2f}%" '
            'height="24" rx="2"/>'
        )
        if x1 - x0 < 16:
            mid = _clamp((x0 + x1) / 2, 10, 90)
            parts.append(f'<text class="as-label" x="{mid:.2f}%" y="96">schatting</text>')
        else:
            parts.append(f'<text class="as-label" x="{_clamp(x0, 6, 94):.2f}%" y="96">laag</text>')
            parts.append(f'<text class="as-label" x="{_clamp(x1, 6, 94):.2f}%" y="96">hoog</text>')
    single = (lo, "laag") if hi is None else (hi, "hoog") if lo is None else (None, "")
    for bound, word in (single,):
        if bound is not None:
            x = _pct_x(bound, d0, d1)
            parts.append(f'<line class="grens" x1="{x:.2f}%" x2="{x:.2f}%" y1="44" y2="72"/>')
            parts.append(f'<text class="as-label" x="{_clamp(x, 6, 94):.2f}%" y="96">{word}</text>')
    if pve.price_minor is not None:
        x = _pct_x(pve.price_minor, d0, d1)
        parts.append(f'<line class="prijs-lijn" x1="{x:.2f}%" x2="{x:.2f}%" y1="30" y2="80"/>')
        parts.append(f'<circle class="prijs-punt" cx="{x:.2f}%" cy="58" r="7"/>')
        parts.append(
            f'<text class="prijs-label" x="{_clamp(x, 13, 87):.2f}%" y="22">verkoopprijs</text>'
        )
    template = _braces(pve.summary.rstrip(".")) + "."
    amounts: list[tuple[int | None, str | None, str]] = []
    if lo is not None and hi is not None:
        template += " Schatting {0} \u2013 {1}."
        amounts += [(lo, pve.currency, ORIGINAL), (hi, pve.currency, ORIGINAL)]
    elif lo is not None or hi is not None:
        template += f" Schatting {'vanaf' if lo is not None else 'tot'} {{0}}."
        amounts.append((lo if lo is not None else hi, pve.currency, ORIGINAL))
    if pve.price_minor is not None:
        template += f" Verkoopprijs {{{len(amounts)}}}."
        amounts.append((pve.price_minor, pve.currency, ORIGINAL))
    desc = titled("desc", template, amounts).replace("<desc", '<desc id="pve-desc"', 1)
    return (
        '<svg class="spanne" width="100%" height="104" role="img" '
        'aria-labelledby="pve-titel pve-desc"><title id="pve-titel">Verkoopprijs tegenover de '
        f"schatting vooraf</title>{desc}"
        f"{''.join(parts)}</svg>"
    )


def _price_vs_estimate(row: LotRow) -> str:
    pve = price_vs_estimate(row)
    if pve.state in ("nothing", "no_estimate"):
        return f'<p class="leeg-blok">{escape(pve.summary)}</p>'
    lines = [
        _fact(
            "Schatting",
            money_range(pve.low_minor, pve.high_minor, pve.currency) or _missing(NOT_STATED),
        ),
        _fact(
            "Verkoopprijs",
            money(pve.price_minor, pve.currency)
            if pve.price_minor is not None
            else _missing(pve.summary),
        ),
    ]
    if pve.state == "no_price":
        summary = (
            f'<p class="leeg-blok">{escape(pve.summary)} Alleen de schatting wordt getoond.</p>'
        )
    else:
        summary = f'<p class="uitkomst">{escape(pve.summary)}.</p>'
    basis = ""
    if pve.price_minor is not None and row.price_basis:
        basis = (
            f'<p class="zacht">Prijsbasis: {escape(basis_text(row.price_basis))}. Het record zegt '
            "niet of de schatting het opgeld bevat.</p>"
        )
    legend = (
        '<p class="legenda zacht" aria-hidden="true"><span class="legenda-vlak"></span> '
        "schatting, van laag tot hoog"
        + (
            ' <span class="legenda-punt"></span> verkoopprijs'
            if pve.price_minor is not None
            else ""
        )
        + "</p>"
    )
    return f'{summary}{_range_svg(pve)}{legend}<dl class="feiten">{"".join(lines)}</dl>{basis}'


_CHECK_SIGN = {KNOWN: "✓", MISSING: "✗", NOT_APPLICABLE: "—"}
_CHECK_WORD = {KNOWN: "Bekend", MISSING: "Ontbreekt", NOT_APPLICABLE: "Niet van toepassing"}


def _completeness(lot: Observation) -> str:
    comp = lot_completeness(lot)
    share = comp.score or 0
    items = "".join(
        f'<li class="check check--{c.status}"><span class="check-teken" aria-hidden="true">'
        f"{_CHECK_SIGN[c.status]}</span><span>{escape(c.label)}"
        f"{f' <span class="zacht">({escape(c.note)})</span>' if c.note else ''}</span>"
        f'<span class="check-woord">{_CHECK_WORD[c.status]}</span></li>'
        for c in comp.checks
    )
    text = f"{comp.known} van {comp.applicable} kerngegevens bekend"
    return f"""
<p class="uitkomst">{text} ({format_pct(comp.score)})</p>
<div class="meter" role="img" aria-label="{text}"><span style="width:{share:.0%}"></span></div>
<ul class="checklijst">{items}</ul>"""


def _timeline(lot: Observation) -> str:
    events = timeline_events(lot, lot.raw_document)
    if not events:
        return '<p class="leeg-blok">Geen datums in de gegevens.</p>'
    items = "".join(
        f'<li><time datetime="{e.when.year if len(e.label) == 4 else e.when.isoformat()}">'
        f'{escape(e.label)}</time><span class="tijd-titel">{escape(e.title)}</span>'
        f"{f'<span class="zacht blok">{escape(e.note)}</span>' if e.note else ''}</li>"
        for e in events
    )
    return (
        f'<ol class="tijdlijn">{items}</ol><p class="zacht">Alleen datums die in de gegevens '
        "staan, in volgorde; de afstanden zijn niet op schaal.</p>"
    )


def _dot_plot(comps: Comparables) -> str:
    points = comps.plotted
    currency = comps.this.currency
    amounts = [r.price_minor or 0 for r in points]
    lo_v, hi_v = min(amounts), max(amounts)
    spread = (hi_v - lo_v) or max(hi_v * 0.1, 1)
    d0, d1 = lo_v - spread * 0.05, hi_v + spread * 0.05
    marks = ['<line class="as" x1="2%" x2="98%" y1="50" y2="50"/>']
    for r in sorted(points, key=lambda r: r.id == comps.this.id):  # this lot drawn last
        x = 4 + 92 * ((r.price_minor or 0) - d0) / (d1 - d0)
        amount = [(r.price_minor, currency, ORIGINAL)]
        tip = titled("title", f"{_braces(_year_title(r))}: {{0}}", amount)
        if r.id == comps.this.id:
            this_tip = titled("title", f"Dit lot. {_braces(_year_title(r))}: {{0}}", amount)
            marks.append(
                f'<circle class="punt punt--dit" cx="{x:.2f}%" cy="50" r="10">'
                f"{this_tip}</circle>"
                f'<text class="prijs-label" x="{_clamp(x, 10, 90):.2f}%" y="24">dit lot</text>'
            )
        else:
            marks.append(f'<circle class="punt" cx="{x:.2f}%" cy="50" r="7">{tip}</circle>')
    marks.append(
        f'<text class="as-label as-label--begin" x="2%" y="86">'
        f"{money(lo_v, currency, tag='text')}</text>"
        f'<text class="as-label as-label--eind" x="98%" y="86">'
        f"{money(hi_v, currency, tag='text')}</text>"
    )
    desc = titled(
        "desc",
        "; ".join(
            f"{_braces(_year_title(r))}{' (dit lot)' if r.id == comps.this.id else ''}: {{{i}}}"
            for i, r in enumerate(points)
        ),
        [(r.price_minor, currency, ORIGINAL) for r in points],
    ).replace("<desc", '<desc id="stip-desc"', 1)
    return (
        '<svg class="stippen" width="100%" height="96" role="img" '
        'aria-labelledby="stip-titel stip-desc"><title id="stip-titel">Verkoopprijzen van dit '
        f"merk en model in {escape(currency or '')}</title>{desc}"
        f"{''.join(marks)}</svg>"
        '<p class="legenda zacht" aria-hidden="true">'
        + (
            '<span class="legenda-punt legenda-punt--dit"></span> dit lot '
            if any(r.id == comps.this.id for r in points)
            else ""
        )
        + '<span class="legenda-punt legenda-punt--ander"></span> andere lots</p>'
    )


def _comparables(row: LotRow, rows: Sequence[LotRow], slugs: dict[int, str]) -> str:
    comps = comparables(row, rows)
    model = f"{row.make} {row.model}"
    if not comps.lots:
        return (
            f'<p class="leeg-blok">Nog geen vergelijkbare lots in de gegevens (geen andere '
            f"{escape(model)}).</p>"
        )
    trs = "".join(
        f'<tr><th scope="row"><a href="{lot_href(slugs[r.id], "../../")}">{escape(r.title)}</a>'
        f"</th><td>{_t(r.year)}</td>"
        f"<td>{_label(_result(r.result), _RESULT_KIND[r.result])}</td>"
        f'<td class="bedrag">{_price_cell(r)[0]}</td></tr>'
        for r in comps.lots
    )
    table = f"""
<div class="tabel-wrap" role="region" aria-label="Vergelijkbare lots" tabindex="0">
<table class="tabel tabel--vergelijk"><caption class="visueel-verborgen">Andere lots van
hetzelfde merk en model</caption><thead><tr><th scope="col">Lot</th>
<th scope="col">Bouwjaar</th><th scope="col">Resultaat</th>
<th scope="col" class="bedrag">Prijs</th></tr></thead>
<tbody>{trs}</tbody></table></div>"""
    cur = escape(row.currency or "deze munt")
    this_priced = any(r.id == row.id for r in comps.plotted)
    same = sum(1 for r in comps.plotted if r.id != row.id)
    others = escape(", ".join(sorted({r.currency or "" for r in comps.other_currency})))
    if comps.can_plot:
        skipped = ""
        if comps.other_currency:
            n = len(comps.other_currency)
            skipped = (
                f" Niet getekend: {n} {'verkoop' if n == 1 else 'verkopen'} in {others}; "
                "daarvoor is een wisselkoers nodig."
            )
        lead = (
            f"Verkoopprijzen in {cur}, dit lot gemarkeerd."
            if this_priced
            else f"Verkoopprijzen in {cur} van de andere lots; dit lot heeft geen verkoopprijs."
        )
        plot = f'<p class="zacht">{lead}{skipped}</p>{_dot_plot(comps)}'
    else:
        if not this_priced and same == 1:
            why = f"dit lot heeft geen verkoopprijs en maar één ander lot werd verkocht in {cur}."
        elif comps.other_currency:
            why = f"de andere prijzen zijn in {others}, niet in {cur}."
        else:
            why = f"er is geen andere verkoopprijs in {cur}."
        plot = f'<p class="leeg-blok">Geen prijsgrafiek: {why}</p>'
    noun = "ander lot" if len(comps.lots) == 1 else "andere lots"
    return f"<p>{len(comps.lots)} {noun} van de {escape(model)} in de gegevens.</p>{table}{plot}"


_STEERING = {Steering.LHD: "Links", Steering.RHD: "Rechts"}
_TRANSMISSION = {
    Transmission.MANUAL: "Manueel",
    Transmission.AUTOMATIC: "Automaat",
    Transmission.SEMI_AUTOMATIC: "Halfautomaat",
}


def _condition(lot: Observation) -> str:
    facts = [
        ("Matching numbers", nl.TRISTATE_LABELS[lot.matching_numbers]
         if lot.matching_numbers.value != "unknown" else ""),
        ("Restauratie", nl.RESTORATION_LABELS[lot.restoration_status]
         if lot.restoration_status.value != "unknown" else ""),
        ("Carrosserie", lot.body_style),
        ("Kleur buiten", lot.colour_exterior),
        ("Kleur binnen", lot.colour_interior),
        ("Stuur", _STEERING.get(lot.steering, "")),
        ("Versnellingsbak", _TRANSMISSION.get(lot.transmission, "")),
        ("Chassisnummer", lot.chassis_number),
        ("Motornummer", lot.engine_number),
        ("Eerste inschrijving", lot.first_registration_year),
        ("Aantal eigenaars", lot.number_of_owners),
    ]  # fmt: skip
    notes = [
        ("Staat", lot.condition_notes),
        ("Herkomst", lot.provenance_notes),
        ("Documentatie", lot.documentation_notes),
    ]
    short = "".join(_fact(k, _t(v)) for k, v in facts)
    long = "".join(_fact(k, _t(v)) for k, v in notes)
    return f'<dl class="feiten">{short}</dl><dl class="feiten feiten--notities">{long}</dl>'


def _source_data(lot: Observation) -> str:
    raw = lot.raw_document
    payload = raw.content or {}
    keys = [k for k in CSV_COLUMNS if k in payload] + sorted(set(payload) - set(CSV_COLUMNS))
    trs = "".join(
        f'<tr><th scope="row"><code>{escape(k)}</code></th>'
        f"<td>{_t(payload[k], 'Leeg in het bronbestand')}</td></tr>"
        for k in keys
    )
    imported = format_date(raw.fetched_at.date()) if raw.fetched_at else ""
    return f"""
<details class="kaart technisch" data-ruw>
<summary>Brongegevens</summary>
<dl class="feiten">
{_fact("Bron", escape(lot.source.name))}
{_fact("Ingeladen", _t(imported))}
{_fact("Herkomst", _t(raw.origin))}
</dl>
<p class="zacht">De rij precies zoals ze werd ingeladen, vóór normalisatie.</p>
<div class="tabel-wrap" role="region" aria-label="Ruw record" tabindex="0">
<table class="tabel tabel--bron"><caption class="visueel-verborgen">Ruw record, veld per
veld</caption><thead><tr><th scope="col">Veld</th><th scope="col">Waarde</th></tr></thead>
<tbody>{trs}</tbody></table></div>
</details>"""


def render_lot_page(data: SiteData, index: int, chrome: Chrome) -> str:
    lot, row = data.lots[index], data.rows[index]
    prev = data.rows[index - 1] if index > 0 else None
    nxt = data.rows[index + 1] if index + 1 < len(data.rows) else None
    body = f"""
{_lot_page_header(lot, row, (prev, nxt), data.slugs)}
<section class="sectie sectie--compact" aria-labelledby="feiten-titel"><div class="wrap">
<h2 id="feiten-titel">Kerngegevens</h2>
{_key_facts(lot, row)}
</div></section>
<section class="sectie sectie--vlak sectie--compact" aria-label="Prijs en volledigheid">
<div class="wrap"><div class="detail-raster">
<section class="kaart" aria-labelledby="pve-kop"><h2 id="pve-kop">Prijs tegenover
schatting</h2>{_price_vs_estimate(row)}</section>
<section class="kaart" aria-labelledby="compleet-kop"><h2 id="compleet-kop">Volledigheid</h2>
{_completeness(lot)}</section>
</div></div></section>
<section class="sectie sectie--compact" aria-labelledby="tijd-titel"><div class="wrap">
<div class="detail-raster">
<section aria-labelledby="tijd-titel"><h2 id="tijd-titel">Tijdlijn</h2>{_timeline(lot)}</section>
<section aria-labelledby="vergelijk-titel"><h2 id="vergelijk-titel">Vergelijkbare lots</h2>
{_comparables(row, data.rows, data.slugs)}</section>
</div></div></section>
<section class="sectie sectie--vlak sectie--compact" aria-labelledby="staat-titel">
<div class="wrap">
<h2 id="staat-titel">Originaliteit en staat</h2>
{_condition(lot)}
</div></section>
<section class="sectie sectie--compact" aria-label="Brongegevens"><div class="wrap">
{_source_data(lot)}
<p class="terug"><a href="../../markt/#alle-lots">← Terug naar alle lots</a></p>
</div></section>"""
    return page(_year_title(row), body, root="../../", active="markt", chrome=chrome)


# --------------------------------------------------------------------------- assets

# Search, filters and sorting for the lots table: plain JS, inlined in the page, no
# dependencies. Without JS the full table is still shown (the filter controls stay hidden).
SITE_JS = """
(function () {
  var table = document.getElementById('lots');
  if (!table) return;
  var tbody = table.tBodies[0];
  var rows = Array.prototype.slice.call(tbody.rows);
  var total = rows.length;
  var byId = function (id) { return document.getElementById(id); };
  var search = byId('f-zoek'), result = byId('f-result');
  var make = byId('f-make'), decade = byId('f-decade');
  var count = byId('lot-telling'), empty = byId('lot-leeg');
  byId('lot-filters').hidden = false;

  var fold = function (s) {
    return s.normalize('NFD').replace(/\\p{M}/gu, '').toLowerCase();
  };
  var haystack = rows.map(function (r) { return fold(r.textContent); });

  function apply() {
    var needle = fold(search.value.trim());
    var shown = 0;
    rows.forEach(function (r, i) {
      var ok = (!needle || haystack[i].indexOf(needle) !== -1) &&
        (!result.value || r.dataset.result === result.value) &&
        (!make.value || r.dataset.make === make.value) &&
        (!decade.value || r.dataset.decade === decade.value);
      r.hidden = !ok;
      if (ok) shown++;
    });
    count.textContent = shown === total ? 'Alle ' + total + ' lots getoond'
      : shown + ' van ' + total + ' lots getoond';
    empty.hidden = shown !== 0;
    byId('f-reset').hidden = !(search.value || result.value || make.value || decade.value);
  }
  [search, result, make, decade].forEach(function (el) {
    el.addEventListener('input', apply);
    el.addEventListener('change', apply);
  });
  byId('f-reset').addEventListener('click', function () {
    search.value = ''; result.value = ''; make.value = ''; decade.value = '';
    apply();
    search.focus();  /* the button hides itself, so keep focus somewhere useful */
  });

  /* The whole row opens the lot page; the real link in the Lot cell stays the keyboard
     path. Clicks on links and text selections are left alone. */
  tbody.addEventListener('click', function (e) {
    if (e.target.closest('a')) return;
    if (window.getSelection && String(window.getSelection()).length) return;
    var tr = e.target.closest('tr');
    var link = tr && tr.querySelector('a.lot-link');
    if (!link) return;
    if (e.metaKey || e.ctrlKey) window.open(link.href);
    else window.location.href = link.href;
  });

  var heads = Array.prototype.slice.call(table.tHead.rows[0].cells);
  heads.forEach(function (th, col) {
    th.querySelector('button').addEventListener('click', function () {
      var dir = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
      heads.forEach(function (h) { h.setAttribute('aria-sort', 'none'); });
      th.setAttribute('aria-sort', dir);
      var numeric = th.dataset.type === 'num';
      var key = function (r) { return r.cells[col].getAttribute('data-sort') || ''; };
      rows.slice().sort(function (a, b) {
        var ka = key(a), kb = key(b);
        if (ka === kb) return 0;
        if (ka === '') return 1;  /* missing values always last */
        if (kb === '') return -1;
        var c = numeric ? Number(ka) - Number(kb)
          : ka.localeCompare(kb, 'nl', { numeric: true, sensitivity: 'base' });
        return dir === 'ascending' ? c : -c;
      }).forEach(function (r) { tbody.appendChild(r); });
    });
  });
  apply();
})();
"""


def copy_fonts(node_modules: Path, out_dir: Path) -> list[str]:
    """Copy the Fontsource stylesheets and the font files they reference.

    Returns the hrefs to link, or an empty list if the packages are not installed
    (the theme then falls back to its metric-matched system fonts).
    """
    hrefs: list[str] = []
    for package, stylesheet in FONT_STYLESHEETS:
        source = node_modules / package
        css_path = source / stylesheet
        if not css_path.is_file():
            return []
        target = out_dir / "fonts" / package.split("/")[-1]
        (target / "files").mkdir(parents=True, exist_ok=True)
        css = css_path.read_text(encoding="utf-8")
        for name in sorted(set(_FONT_URL.findall(css))):
            shutil.copy2(source / "files" / name, target / "files" / name)
        (target / stylesheet).write_text(css, encoding="utf-8")
        shutil.copy2(source / "LICENSE", target / "LICENSE")
        hrefs.append(f"fonts/{package.split('/')[-1]}/{stylesheet}")
    return hrefs


def stylesheet() -> str:
    """The one stylesheet: the static parts joined in order."""
    static = files("apex_market_reader").joinpath("static")
    return "\n".join(static.joinpath(name).read_text(encoding="utf-8") for name in CSS_PARTS)


def _copy_assets(out_dir: Path) -> None:
    static = files("apex_market_reader").joinpath("static")
    assets = out_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (out_dir / STYLESHEET).write_text(stylesheet(), encoding="utf-8")
    for target in (LOGO_FILE, FAVICON_FILE, FORMAT_SCRIPT, CURRENCY_SCRIPT):
        name = target.split("/")[-1]
        (out_dir / target).write_bytes(static.joinpath(name).read_bytes())


def _copy_media(clients: Sequence[Client], media_dir: Path, out_dir: Path) -> Media:
    """Copy the photos of the published holdings; only files that exist are linked."""
    available: set[str] = set()
    for client in clients:
        for holding in client.holdings:
            for image in holding.images:
                rel = f"{client.slug}/{holding.slug}/{image.file_path}"
                source = media_dir / "holdings" / rel
                if source.is_file():
                    target = out_dir / "media" / "holdings" / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    available.add(rel)
    return Media(frozenset(available))


def _write(path: Path, html: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def _data_currencies(session: Session) -> set[str]:
    """Every currency an amount on the site can be in."""
    found: set[str] = set()
    for column in (
        Observation.currency,
        Holding.acquisition_currency,
        Holding.sold_currency,
        HoldingValuation.currency,
    ):
        found.update(c for c in session.scalars(select(column).distinct()) if c)
    return found


def latest_data_date(session: Session) -> dt.date | None:
    """The newest date in the data: the latest auction sale or collection valuation (the
    footer's "Gegevens tot")."""
    dates = [
        session.scalar(select(func.max(Observation.event_date))),
        session.scalar(select(func.max(HoldingValuation.valuation_date))),
    ]
    known = [d for d in dates if d is not None]
    return max(known) if known else None


def _write_pages(
    session: Session,
    out_dir: Path,
    info: BuildInfo,
    now: dt.datetime,
    clients: Sequence[Client],
    media: Media,
    fonts: list[str],
) -> None:
    """Render every page. Amounts are converted at the indicative ``rates`` (one rate per
    currency), both here and in the browser."""
    fx = IndicativeFx(current_rates())
    data = load_site_data(session, fx)
    chrome = Chrome(
        built_at=now,
        fonts=tuple(fonts),
        data_until=latest_data_date(session),
    )
    market = Market(data.rows, data.slugs, data.updated_at)
    portfolios = [portfolio(c, fx) for c in clients]

    index = out_dir / "index.html"
    _write(index, render_home(market, portfolios, chrome, media, now.date()))
    _write(out_dir / "klanten" / "index.html", render_clients(portfolios, chrome))
    for pf in portfolios:
        base = out_dir / "klanten" / pf.client.slug
        _write(base / "index.html", render_portfolio(pf, media, chrome))
        for view in pf.holdings:
            _write(base / view.slug / "index.html", render_holding(pf, view, market, media, chrome))
    _write(out_dir / "markt" / "index.html", render_market(data, chrome))
    _write(out_dir / "systeem" / "index.html", render_system(session, info, now, data, chrome))
    # One page per normalised lot. Rows that failed validation have no lot, so no page.
    for i, lot in enumerate(data.lots):
        _write(
            out_dir / "lots" / data.slugs[lot.id] / "index.html", render_lot_page(data, i, chrome)
        )


def build_site(
    session: Session,
    out_dir: Path,
    info: BuildInfo,
    node_modules: Path | None = None,
    *,
    media_dir: Path | None = None,
    now: dt.datetime | None = None,
    environ: dict[str, str] | None = None,
) -> tuple[Path, bool]:
    """Write the whole site. Returns (index path, whether the web fonts were included).

    Raises :class:`PrivateClientDataError` before writing anything if a client that is
    not marked fictitious would be published (see :func:`portfolio.check_publishable`).
    """
    now = now or dt.datetime.now(dt.UTC)
    clients = list(
        session.scalars(
            select(Client)
            .options(
                selectinload(Client.holdings).selectinload(Holding.valuations),
                selectinload(Client.holdings).selectinload(Holding.images),
                selectinload(Client.holdings).selectinload(Holding.advice),
            )
            .order_by(Client.display_name, Client.id)
        )
    )
    check_publishable(clients, environ)

    out_dir.mkdir(parents=True, exist_ok=True)
    for generated in ("lots", "klanten", "markt", "systeem", "media", "assets"):
        if (out_dir / generated).exists():
            shutil.rmtree(out_dir / generated)  # drop pages of things that no longer exist
    for old in ("site.css", "apex-thema.css", "apex-logo.svg"):  # files of older builds
        (out_dir / old).unlink(missing_ok=True)
    fonts = copy_fonts(node_modules or Path("node_modules"), out_dir)
    _copy_assets(out_dir)
    media = _copy_media(clients, media_dir or Path("media"), out_dir)

    rates = load_display_rates(session, _data_currencies(session))
    with using_rates(rates):
        _write_pages(session, out_dir, info, now, clients, media, fonts)
    # Cloudflare Pages: keep previews out of search engines.
    (out_dir / "_headers").write_text("/*\n  X-Robots-Tag: noindex\n", encoding="utf-8")
    return out_dir / "index.html", bool(fonts)
