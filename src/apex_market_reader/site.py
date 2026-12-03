"""Static dashboard for preview deploys (Cloudflare Pages).

Renders a static site at build time from ``observations`` / ``raw_documents`` plus CI
results. Sections, top to bottom: header, key figures, two charts, the lots table (with
client-side sorting, search and filters in plain embedded JS), data quality, and a
collapsed technical section. Each lot also gets a page at ``lots/<slug>/`` (see
:mod:`apex_market_reader.lot_detail`). Read-only: it never writes to the database.

Styling follows the APEX theme (``DESIGN.md``): ``static/apex-thema.css`` (one fix, noted
in its header), plus ``SITE_CSS`` built only from the theme's variables. Fonts come from
the Fontsource npm packages (``npm ci``) and are copied next to the page, so nothing loads
from third-party servers. Data preparation lives in :mod:`apex_market_reader.dashboard`.
"""

import datetime as dt
import math
import os
import re
import shutil
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from importlib.resources import files
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from apex_market_reader import __version__
from apex_market_reader.dashboard import (
    ABOVE,
    BELOW,
    WITHIN,
    Completeness,
    LotRow,
    VsEstimate,
    completeness,
    format_date,
    format_money,
    format_number,
    format_signed_pct,
    lot_row,
    lot_vs_estimate,
    price_extremes,
    result_breakdown,
    result_label,
    row_issues,
    sell_through,
    share_above_estimate,
)
from apex_market_reader.enums import NormalisationStatus, ResultStatus, Steering, TriState
from apex_market_reader.fx import FxQuote, FxTable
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
    money_range,
    price_vs_estimate,
    timeline_events,
)
from apex_market_reader.models import Base, Observation, RawDocument, Source
from apex_market_reader.normalise.schemas import CSV_COLUMNS

# (npm package, stylesheet inside it): the same files the theme README imports.
FONT_STYLESHEETS: tuple[tuple[str, str], ...] = (
    ("@fontsource/libre-caslon-text", "400.css"),
    ("@fontsource-variable/source-sans-3", "wght.css"),
)
_FONT_URL = re.compile(r"url\(\./files/([A-Za-z0-9._-]+)\)")

NOT_STATED = "Not stated in the source"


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


def _label(text: str, kind: str) -> str:
    """A status label. Colour is never the only signal: the word itself says it."""
    return f'<span class="label label--{kind}">{escape(text)}</span>'


def _percent(share: float | None) -> str:
    return "—" if share is None else f"{round(share * 100)}%"


def _tristate(value: TriState) -> str:
    return {TriState.YES: "Yes", TriState.NO: "No"}.get(value, "")


def _words(value: str) -> str:
    return "" if value == "unknown" else value.replace("_", " ").capitalize()


# --------------------------------------------------------------------------- header & KPIs


LOGO_FILE = "apex-logo.svg"
LOGO_ALT = "APEX Collection Care"
# The logo's viewBox is 506.51 x 40.36; width/height let the browser reserve the space.
LOGO_WIDTH, LOGO_HEIGHT = 506, 40


def _header(subtitle: str = "") -> str:
    """The page header: the APEX logo and one line on what the data covers. The page
    name stays available to screen readers as the (visually hidden) h1."""
    sub = f'<p class="kop-sub">{subtitle}</p>' if subtitle else ""
    return f"""
<header class="sectie sectie--kop"><div class="wrap">
<h1 class="visueel-verborgen">APEX Market Reader</h1>
<img class="logo" src="{LOGO_FILE}" alt="{LOGO_ALT}" width="{LOGO_WIDTH}"
  height="{LOGO_HEIGHT}">
{sub}
</div></header>"""


NAV_ITEMS = (
    ("kerncijfers", "Key figures"),
    ("prijzen", "Prices"),
    ("alle-lots", "All lots"),
    ("kwaliteit", "Data quality"),
)


def _nav() -> str:
    links = "".join(f'<li><a href="#{id_}">{escape(text)}</a></li>' for id_, text in NAV_ITEMS)
    return (
        '<nav class="paginanav" aria-label="On this page"><div class="wrap">'
        f"<ul>{links}</ul></div></nav>"
    )


def coverage_line(rows: Sequence[LotRow], updated: dt.datetime | None) -> str:
    """``5 auctions · 25 Jan - 4 Oct 2025 · data updated 3 Dec 2026`` (HTML-escaped).

    An auction is one auction house on one sale date. Parts that are unknown are left out.
    """
    sales = {(r.auction_house, r.sale_date) for r in rows if r.auction_house and r.sale_date}
    dates = sorted(r.sale_date for r in rows if r.sale_date)
    parts = []
    if sales:
        parts.append(f"{len(sales)} {'auction' if len(sales) == 1 else 'auctions'}")
    parts.append(f"{len(rows)} {'lot' if len(rows) == 1 else 'lots'}")
    if dates:
        first, last = dates[0], dates[-1]
        if first == last:
            parts.append(format_date(first))
        elif first.year == last.year:
            parts.append(f"{format_date(first).rsplit(' ', 1)[0]} \u2013 {format_date(last)}")
        else:
            parts.append(f"{format_date(first)} \u2013 {format_date(last)}")
    if updated is not None:
        parts.append(f"data updated {format_date(updated.date())}")
    return " \u00b7 ".join(escape(p) for p in parts)


def _build_line(info: BuildInfo, now: dt.datetime) -> str:
    commit = info.commit[:7] if info.commit else None
    commit_html = _t(commit, "Built outside CI")
    if info.commit and info.repository:
        url = f"https://github.com/{info.repository}/commit/{info.commit}"
        commit_html = f'<a href="{escape(url)}">{escape(commit or "")}</a>'
    built = f"{format_date(now.date())} {now:%H:%M} UTC"
    return (
        f"branch {_t(info.branch, 'Built outside CI')} \u00b7 commit {commit_html} \u00b7 "
        f"v{escape(__version__)} \u00b7 {escape(built)}"
    )


def whole_eur(minor: int | None) -> str:
    """``EUR 1,002,674``: whole euros, rounded half up (converted amounts are
    approximate, so cents would suggest precision that is not there)."""
    if minor is None:
        return ""
    return format_money((minor + 50) // 100 * 100, "EUR")


def _eur_amount(minor: int | None) -> str:
    """A KPI figure in EUR; a million or more reads ``6.63 m`` so the tile stays one line
    (the exact amount is given below it)."""
    if minor is None:
        return ""
    if minor >= 100_000_000:
        amount = f"{minor / 100_000_000:.2f}\u00a0m"
    else:
        amount = whole_eur(minor).removeprefix("EUR ")
    return f'<span class="munt">EUR</span> {escape(amount)}'


def _sup(n: int, target: str) -> str:
    return f'<sup><a href="#{target}" aria-label="footnote {n}">{n}</a></sup>'


def _kpis(rows: Sequence[LotRow]) -> str:
    st = sell_through(rows)
    ex = price_extremes(rows)
    above = share_above_estimate(rows)
    unconverted = ex.sold_with_price - ex.compared

    if ex.compared:
        total = _eur_amount(ex.total_eur_minor)
        total_sub = (
            f"{whole_eur(ex.total_eur_minor)} from {ex.compared} "
            f"{'sale' if ex.compared == 1 else 'sales'}"
        )
        if unconverted:
            total_sub += f" \u00b7 {unconverted} without an exchange rate left out"
    else:
        total, total_sub = _missing("No sale with a price in EUR or an exchange rate"), ""

    if ex.highest is not None and ex.lowest is not None:
        hi = ex.highest
        highest = _eur_amount(hi.price_eur_minor)
        exact = whole_eur(hi.price_eur_minor)
        native = format_money(hi.price_minor, hi.currency)
        highest_sub = escape(hi.title) + (
            f'<span class="blok"><span class="nowrap">{escape(native)}</span> \u2248 '
            f'<span class="nowrap">{escape(exact)}</span></span>'
            if hi.price_is_converted
            else ""
        )
        lowest_sub = (
            f'<span class="blok tegel-noot">Lowest: {escape(whole_eur(ex.lowest.price_eur_minor))}'
            f", {escape(ex.lowest.title)}</span>"
        )
    else:
        highest, highest_sub, lowest_sub = _missing("No sale with a EUR value"), "", ""

    fx_note = (
        "Prices in other currencies are converted to EUR at the European Central Bank "
        "reference rate of the sale date, or of the last business day before it; the "
        'rates used are listed under <a href="#technisch">Technical details</a>.'
    )
    if unconverted:
        fx_note += (
            f" {unconverted} {'sale has' if unconverted == 1 else 'sales have'} no stored "
            f"rate and {'is' if unconverted == 1 else 'are'} not converted or ranked."
        )
    return f"""
<section id="kerncijfers" class="sectie sectie--kpi" aria-labelledby="kpi-titel">
<div class="wrap">
<h2 id="kpi-titel" class="visueel-verborgen">Key figures</h2>
<div class="tegels">
  <div class="kaart tegel"><h3>Sell-through{_sup(1, "vn-sell")}</h3>
    <p class="getal">{_percent(st.rate)}</p>
    <p class="tegel-sub">{st.sold} of {st.offered} lots offered</p></div>
  <div class="kaart tegel"><h3>Total sales{_sup(2, "vn-prijs")}</h3>
    <p class="getal">{total}</p>
    <p class="tegel-sub">{total_sub}</p></div>
  <div class="kaart tegel"><h3>Highest sale{_sup(2, "vn-prijs")}</h3>
    <p class="getal">{highest}</p>
    <p class="tegel-sub">{highest_sub}{lowest_sub}</p></div>
  <div class="kaart tegel"><h3>Above estimate{_sup(3, "vn-boven")}</h3>
    <p class="getal">{_percent(above.share)}</p>
    <p class="tegel-sub">{above.above} of {above.compared} sold lots</p></div>
</div>
<ol class="voetnoten">
  <li id="vn-sell">Sell-through = (sold + sold after sale) \u00f7 lots offered. Withdrawn
  lots were not offered and are left out; lots with an unknown result count as offered but
  not sold.</li>
  <li id="vn-prijs">{fx_note} Prices are as each auction states them: some include the
  buyer's premium, some are hammer prices.</li>
  <li id="vn-boven">Above = sale price above the high estimate, in the currency of the
  estimate. Counted over sold lots whose position against the estimate is known.</li>
</ol>
</div></section>"""


# --------------------------------------------------------------------------- charts


_CATEGORY_WORDS = {
    BELOW: "below the estimate",
    WITHIN: "within the estimate",
    ABOVE: "above the estimate",
}
# Dot plot groups, in reading order: (category, heading). None = only a low estimate.
_VS_GROUPS: tuple[tuple[str | None, str], ...] = (
    (ABOVE, "Above the high estimate"),
    (WITHIN, "Within the estimate"),
    (BELOW, "Below the low estimate"),
    (None, "No high estimate stated"),
)
VS_MIN_SPAN = (-50, 100)  # the axis always covers at least -50 % to +100 %


@dataclass(frozen=True)
class VsAxis:
    """The dot plot's shared axis: always at least -50 % to +100 %, widened in steps of
    50 so every sale is drawn as a real point; at most a handful of ticks."""

    low: int
    high: int
    step: int

    @classmethod
    def fit(cls, pcts: Sequence[float]) -> "VsAxis":
        low = min([VS_MIN_SPAN[0], *(math.floor(p / 50) * 50 for p in pcts)])
        high = max([VS_MIN_SPAN[1], *(math.ceil(p / 50) * 50 for p in pcts)])
        step = 50
        while (high - low) / step > 4:
            step *= 2
        low = math.floor(low / step) * step
        high = math.ceil(high / step) * step
        return cls(low, high, step)

    @property
    def ticks(self) -> list[int]:
        return list(range(self.low, self.high + 1, self.step))

    def x(self, pct: float) -> float:
        """Position in percent of the plot width (clamped to the axis)."""
        return (max(self.low, min(self.high, pct)) - self.low) / (self.high - self.low) * 100


def _category_words(category: str | None) -> str:
    return _CATEGORY_WORDS.get(category or "", "no high estimate, so the category is unknown")


def _short_name(r: LotRow) -> str:
    return " ".join(p for p in (r.make, r.model, f"\u00b7 {r.year}" if r.year else "") if p)


def _vs_row(r: LotRow, vs: VsEstimate, axis: VsAxis) -> str:
    pct = vs.vs_low_pct or 0
    mark = f'<span class="stip-punt" style="left:{axis.x(pct):.2f}%"></span>'
    band = ""
    if vs.band_high_pct is not None:
        band = (
            f'<span class="stip-band" style="left:{axis.x(0):.2f}%;'
            f'width:{axis.x(vs.band_high_pct) - axis.x(0):.2f}%"></span>'
        )
    estimate = _estimate_text(r)
    price = format_money(r.price_minor, r.currency)
    tip = f"{_year_title(r)}: sold for {price}; estimate {estimate or 'not stated'}"
    words = _category_words(vs.category)
    return (
        f'<li class="stiprij stiprij--{vs.category or "onbekend"}" title="{escape(tip)}">'
        f'<span class="stip-naam">{escape(_short_name(r))}</span>'
        f'<span class="stip-vlak" aria-hidden="true">{band}{mark}</span>'
        f'<span class="stip-waarde">{format_signed_pct(pct)}</span>'
        f'<span class="visueel-verborgen">: {escape(words)}. Sold for {escape(price)}, '
        f"estimate {escape(estimate or 'not stated')}.</span></li>"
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
        n = len(members)
        groups.append(
            f'<li class="stipgroep stipgroep--{category or "onbekend"}">'
            f'<h4 class="stipgroep-kop"><span class="stip-sleutel" aria-hidden="true"></span>'
            f'{escape(heading)} <span class="zacht">\u00b7 {n} {"lot" if n == 1 else "lots"}'
            "</span></h4>"
            f'<ul class="stiprijen">{"".join(_vs_row(r, vs, axis) for r, vs in members)}</ul>'
            "</li>"
        )

    no_price = skipped.count("no_price")
    no_low = skipped.count("no_low_estimate")
    notes = []
    if no_price:
        notes.append(f"{no_price} {'lot' if no_price == 1 else 'lots'} without a sale price")
    if no_low:
        notes.append(f"{no_low} without a low estimate")
    note = f'<p class="voetnoot stip-noot">Not shown: {" and ".join(notes)}.</p>' if notes else ""
    ticks = (
        "".join(
            f'<span class="stip-tick" style="left:{axis.x(v):.2f}%">{format_signed_pct(v)}</span>'
            for v in axis.ticks
        )
        + f'<span class="stip-nul" style="left:{axis.x(0):.2f}%">low estimate</span>'
    )
    grid = axis.step / (axis.high - axis.low) * 100
    style = f"--rooster:{grid:.4f}%;--nul:{axis.x(0):.4f}%"
    legend = (
        '<ul class="stip-legenda" aria-label="Legend">'
        '<li><span class="sleutel sleutel--above" aria-hidden="true"></span>Above the high '
        "estimate</li>"
        '<li><span class="sleutel sleutel--within" aria-hidden="true"></span>Within</li>'
        '<li><span class="sleutel sleutel--below" aria-hidden="true"></span>Below the low '
        "estimate</li>"
        '<li><span class="sleutel sleutel--band" aria-hidden="true"></span>Estimate range'
        "</li></ul>"
    )
    body = (
        f'<div class="stip-plot" style="{style}">'
        f'<div class="stip-as" aria-hidden="true"><span></span>'
        f'<span class="stip-schaal">{ticks}</span><span></span></div>'
        f'<ul class="stipgroepen" aria-label="Sold lots by position against the estimate">'
        f"{''.join(groups)}</ul></div>"
        if groups
        else '<p class="leeg-blok">No sold lot has both a sale price and a low estimate.</p>'
    )
    return f"""
<figure class="kaart grafiek grafiek--stippen">
<figcaption><h3>Sale price vs estimate</h3>
<p class="zacht">Each dot is a sale, placed by how far its price is from the low estimate
(0&nbsp;%). The grey bar is the estimate range, from low to high, in the lot's own
currency.</p>{legend}</figcaption>
{body}{note}
</figure>"""


# Results bar: one segment per result, in display order. (CSS modifier, legend words)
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
        words = f"{result_label(status)}: {n} ({share:.0%})"
        if n:
            segments.append(
                f'<span class="stapel-deel stapel-deel--{kind}" style="width:{share:.4%}" '
                f'title="{escape(words)}"></span>'
            )
        legend.append(
            f'<li><span class="sleutel sleutel--{kind}" aria-hidden="true"></span>'
            f"{escape(result_label(status))} <strong>{n}</strong> "
            f'<span class="zacht">({share:.0%})</span></li>'
        )
    return f"""
<figure class="kaart grafiek grafiek--resultaten">
<figcaption><h3>Results</h3>
<p class="zacht">All {len(rows)} lots by result.</p></figcaption>
<div class="stapel" aria-hidden="true">{"".join(segments)}</div>
<ul class="stapel-legenda">{"".join(legend)}</ul>
</figure>"""


# --------------------------------------------------------------------------- lots table

# Result badges: sold filled green, sold after sale outlined green, not sold oxblood,
# withdrawn grey, unknown dashed grey. The word itself always says it too.
_RESULT_KIND = {
    ResultStatus.SOLD: "verkocht-vol",
    ResultStatus.SOLD_AFTER_SALE: "verkocht",
    ResultStatus.NOT_SOLD: "niet-verkocht",
    ResultStatus.WITHDRAWN: "ingetrokken",
    ResultStatus.FOR_SALE: "onbekend",
    ResultStatus.UNKNOWN: "onbekend",
}

_NO_PRICE_WHY = {
    ResultStatus.NOT_SOLD: "No price: the lot was not sold",
    ResultStatus.WITHDRAWN: "No price: the lot was withdrawn",
    ResultStatus.FOR_SALE: "No sale price: still for sale",
    ResultStatus.UNKNOWN: "No price: the result is unknown",
}


def _price_cell(r: LotRow) -> tuple[str, str]:
    """(html, sort key). The price in the currency of the sale, its premium basis below.
    The sort key groups by currency, then amount; the EUR column compares across them."""
    if r.price_minor is None or r.currency is None:
        return _missing(_NO_PRICE_WHY.get(r.result, "Price not stated in the source")), ""
    html = f'<span class="nowrap">{escape(format_money(r.price_minor, r.currency))}</span>'
    html += f'<span class="zacht blok">{escape(r.price_basis or "")}</span>'
    return html, f"{r.currency}|{r.price_minor:020d}"


def _fx_words(r: LotRow) -> str:
    if r.fx is None:
        return "Stored conversion to EUR"
    rate = format(r.fx.eur_rate.normalize(), "f")
    return (
        f"Converted at 1 {r.fx.currency} = EUR {rate}, the rate of "
        f"{format_date(r.fx.rate_date)} ({r.fx.source})"
    )


def _eur_cell(r: LotRow) -> tuple[str, str]:
    """The sale price in EUR: as sold, or muted with \u2248 when converted."""
    if r.price_minor is None:
        return _missing(_NO_PRICE_WHY.get(r.result, "Price not stated in the source")), ""
    if r.price_eur_minor is None:
        why = f"No exchange rate stored for {r.currency} on the sale date"
        return _missing(why), ""
    if r.price_is_converted:
        amount = escape(whole_eur(r.price_eur_minor))
        html = (
            f'<span class="zacht" title="{escape(_fx_words(r))}">\u2248&nbsp;{amount}</span>'
            f'<span class="visueel-verborgen"> ({escape(_fx_words(r))})</span>'
        )
    else:
        html = f'<span class="nowrap">{escape(format_money(r.price_eur_minor, "EUR"))}</span>'
    return html, str(r.price_eur_minor)


def _estimate_text(r: LotRow) -> str:
    """``EUR 550,000\u2013650,000``: the currency once, then low\u2013high."""
    lo, hi = r.estimate_low_minor, r.estimate_high_minor
    if lo is not None and hi is not None:
        high = format_money(hi, r.currency).removeprefix(f"{r.currency} ")
        return f"{format_money(lo, r.currency)}\u2013{high}"
    if lo is not None:
        return f"from {format_money(lo, r.currency)}"
    if hi is not None:
        return f"up to {format_money(hi, r.currency)}"
    return ""


def _estimate_cell(r: LotRow) -> tuple[str, str]:
    lo, hi = r.estimate_low_minor, r.estimate_high_minor
    if lo is None and hi is None:
        return _missing("No estimate stated"), ""
    first = lo if lo is not None else hi
    # Allow a break after the dash, so a wide range wraps instead of being cut.
    html = escape(_estimate_text(r)).replace("\u2013", "\u2013<wbr>")
    return html, f"{r.currency}|{first:020d}"


def _vs_cell(r: LotRow) -> tuple[str, str]:
    vs = lot_vs_estimate(r)
    if vs.vs_low_pct is None:
        if vs.reason == "no_price":
            why = _NO_PRICE_WHY.get(r.result, "No sale price stated in the source")
        else:
            why = "No low estimate stated, so the price cannot be compared"
        return _missing(why), ""
    words = _category_words(vs.category)
    html = (
        f'<span class="vs vs--{vs.category or "onbekend"}" title="{escape(words.capitalize())}">'
        f"{format_signed_pct(vs.vs_low_pct)}</span>"
        f'<span class="visueel-verborgen"> ({escape(words)})</span>'
    )
    return html, f"{vs.vs_low_pct:.6f}"


def _mileage_cell(r: LotRow) -> tuple[str, str]:
    if r.mileage_value is None or r.mileage_unit is None:
        return _missing("Mileage not stated in the source"), ""
    if r.mileage_qualifier == "unknown":
        qualifier = _missing("Not stated whether the reading is indicated, believed or warranted")
    else:
        qualifier = escape(r.mileage_qualifier)
    html = (
        f"{escape(format_number(r.mileage_value))} {escape(r.mileage_unit.value)}"
        f'<span class="zacht blok">{qualifier}</span>'
    )
    return html, str(r.mileage_km)


# (label, sort type, CSS class, column width in %). Each cell carries its sort key in
# data-sort. Mileage, matching numbers and restoration are on the lot pages.
LOT_COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("Lot", "text", "lot", 20),
    ("Price", "text", "bedrag", 14),
    ("EUR", "num", "bedrag", 12),
    ("Estimate", "text", "bedrag", 15),
    ("vs est.", "num", "bedrag", 8),
    ("Result", "text", "", 11),
    ("Sale", "text", "", 20),
)
FICTITIOUS = re.compile(r"\s*\(fictiti(?:ous|eus)\)\s*$", re.IGNORECASE)


def _house_name(name: str | None) -> str:
    """The auction house without the "(fictitious)" marker; the table says it once."""
    return FICTITIOUS.sub("", name or "")


def _lot_cell(r: LotRow, slug: str) -> tuple[str, str]:
    """Make and model as the link (same colour; the model in bold), variant \u00b7 year
    below, muted. Long names wrap instead of being cut."""
    second = " \u00b7 ".join(p for p in (r.variant, str(r.year) if r.year else None) if p)
    html = (
        f'<a class="lot-link" href="{lot_href(slug)}">{escape(r.make)} '
        f'<span class="lot-model">{escape(r.model)}</span></a>'
        f'<span class="zacht blok">{_t(second, "No variant or year stated")}</span>'
    )
    return html, f"{r.make} {r.model} {r.year or 0:04d}"


def _sale_cell(r: LotRow) -> tuple[str, str]:
    """Auction house, then location \u00b7 date; both muted. The full name (with any
    marker) is in the tooltip."""
    second = " \u00b7 ".join(p for p in (r.location, format_date(r.sale_date)) if p)
    house = r.auction_house or ""
    html = (
        f'<span class="blok" title="{escape(house)}">{_t(_house_name(house))}</span>'
        f'<span class="zacht blok">{_t(second, "No location or date stated")}</span>'
    )
    return html, r.sale_date.isoformat() if r.sale_date else ""


def lot_cells(r: LotRow, slug: str) -> list[tuple[str, str]]:
    """The table cells for one lot as (html, sort key)."""
    return [
        _lot_cell(r, slug),
        _price_cell(r),
        _eur_cell(r),
        _estimate_cell(r),
        _vs_cell(r),
        (_label(result_label(r.result), _RESULT_KIND[r.result]), result_label(r.result)),
        _sale_cell(r),
    ]


def _select(id_: str, label: str, options: Sequence[tuple[str, str]]) -> str:
    opts = "".join(f'<option value="{escape(v)}">{escape(t)}</option>' for v, t in options)
    return (
        f'<div class="veld"><label for="{id_}">{escape(label)}</label>'
        f'<select id="{id_}"><option value="">All</option>{opts}</select></div>'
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
    "Lot": "Sorts by make, model and year",
    "Sale": "Sorts by sale date",
    "vs est.": "Sale price relative to the low estimate; lots without one sort last",
    "Price": "Sorts by currency, then amount",
    "EUR": "Sale price in EUR (converted where needed); sorts across currencies",
    "Estimate": "Sorts by currency, then low estimate (currencies are not converted)",
}


def _lots_section(rows: Sequence[LotRow], slugs: dict[int, str]) -> str:
    if not rows:
        return "<p>No lots imported.</p>"
    heads = "".join(
        f'<th scope="col" aria-sort="none" data-type="{kind}"'
        f'{f' class="{css}"' if css else ""}><button type="button" class="sorteer"'
        f"{f' title="{escape(SORT_HINTS[label])}"' if label in SORT_HINTS else ''}>"
        f'{escape(label)}<span class="pijl" aria-hidden="true"></span></button></th>'
        for label, kind, css, _ in LOT_COLUMNS
    )
    cols = "".join(f'<col style="width:{width}%">' for *_, width in LOT_COLUMNS)
    results = [(s.value, result_label(s)) for s, n in result_breakdown(rows) if n]
    makes = sorted({r.make for r in rows})
    decades = sorted({r.decade for r in rows if r.decade})
    currencies = ", ".join(sorted({r.currency for r in rows if r.currency}))
    fictitious = any(FICTITIOUS.search(r.auction_house or "") for r in rows)
    fiction_note = (
        " All auction houses and sales in this sample are fictitious." if fictitious else ""
    )
    return f"""
<p class="tabel-uitleg">Prices are in the currency of the sale ({currencies}); the
<em>EUR</em> column gives the EUR value, marked \u2248 when converted at the ECB rate of
the sale date. <em>vs est.</em> is the sale price relative to the low estimate. Select a
row to open that lot's page.{fiction_note}</p>
<p class="voetnoot">A muted dash (<span aria-hidden="true">\u2014</span>) means the value is
not available; hover over it to see why.</p>
<div class="filterbalk">
<div id="lot-filters" class="filters" hidden>
  <div class="veld veld--zoek"><label for="f-zoek">Search</label>
    <input id="f-zoek" type="search" autocomplete="off"
      placeholder="Search make, model or auction"></div>
  {_select("f-result", "Result", results)}
  {_select("f-make", "Make", [(m, m) for m in makes])}
  {_select("f-decade", "Decade", [(d, d) for d in decades])}
</div>
<div class="tabel-status"><p class="tabel-info" id="lot-telling" aria-live="polite"
  >{len(rows)} lots</p><button type="button" id="f-reset" class="tekstknop" hidden
  >Clear filters</button></div>
</div>
<div class="tabel-wrap tabel-wrap--lots">
<table id="lots" class="tabel tabel--lots">
<caption class="visueel-verborgen">All lots. Use the buttons in the column headers to
sort; each lot links to its own page.</caption>
<colgroup>{cols}</colgroup>
<thead><tr>{heads}</tr></thead>
<tbody>{"".join(_lot_tr(r, slugs[r.id]) for r in rows)}</tbody></table></div>
<p id="lot-leeg" hidden>No lots match these filters.</p>"""


# --------------------------------------------------------------------------- data quality


def _quality_section(session: Session, comp: Completeness) -> str:
    failed = session.scalars(
        select(RawDocument)
        .where(RawDocument.normalisation_status == NormalisationStatus.FAILED)
        .order_by(RawDocument.id)
    ).all()
    issue_rows = [
        f"<tr><td>{_t(i.row, 'Row number unknown')}</td>"
        f"<td>{_t(i.field, 'Field could not be determined')}</td>"
        f"<td>{_t(i.raw_value, 'Empty, or the whole row is affected')}</td>"
        f"<td>{escape(i.reason)}</td></tr>"
        for raw in failed
        for i in row_issues(raw)
    ]
    if issue_rows:
        failed_html = f"""
<div class="tabel-wrap" role="region" aria-label="Rows that could not be read" tabindex="0">
<table class="tabel tabel--fouten"><caption class="visueel-verborgen">Rows that could not be
read</caption>
<thead><tr><th scope="col">Row</th><th scope="col">Field</th><th scope="col">Raw value</th>
<th scope="col">Reason</th></tr></thead><tbody>{"".join(issue_rows)}</tbody></table></div>"""
    else:
        failed_html = "<p>Every row could be read.</p>"

    def line(label: str, missing: int, of: int, note: str = "") -> str:
        extra = f'<span class="zacht blok">{escape(note)}</span>' if note else ""
        return (
            f'<tr><th scope="row">{escape(label)}{extra}</th>'
            f'<td class="bedrag">{missing}</td><td class="bedrag">{of}</td></tr>'
        )

    missing_rows = "".join(
        [
            line("Mileage", comp.total - comp.mileage_known, comp.total),
            line(
                "Sale price",
                comp.sold - comp.sold_with_price,
                comp.sold,
                "Counted over sold lots; unsold and withdrawn lots have no price.",
            ),
            line(
                "Hammer price or incl. premium",
                comp.sold_with_price - comp.premium_basis_known,
                comp.sold_with_price,
                "Counted over sales with a price.",
            ),
            line("Matching numbers", comp.total - comp.matching_known, comp.total),
            line("Restoration status", comp.total - comp.restoration_known, comp.total),
            line("Chassis number", comp.total - comp.chassis_known, comp.total),
        ]
    )
    noun = "row" if len(failed) == 1 else "rows"
    matching = _percent(comp.share(comp.matching_known, comp.total))
    return f"""
<div class="tegels tegels--kwaliteit">
  <div class="kaart tegel"><h3>Lots imported</h3><p class="getal">{comp.total}</p>
    <p class="tegel-sub">from the sample file</p></div>
  <div class="kaart tegel"><h3>Matching numbers known</h3><p class="getal">{matching}</p>
    <p class="tegel-sub">{comp.matching_known} of {comp.total} lots \u00b7 restoration known
    for {comp.restoration_known}</p></div>
</div>
<h3 class="tussenkop">Rows that could not be read</h3>
<p>{len(failed)} {noun} of the file could not be read. They are kept unchanged in
<code>raw_documents</code> and are read again by <code>apex-mr renormalise</code> once the
parser improves. Row numbers are line numbers in the CSV file.</p>
{failed_html}
<h3 class="tussenkop">Missing values in the imported lots</h3>
<div class="tabel-wrap tabel-wrap--smal" role="region" aria-label="Missing values"
  tabindex="0"><table class="tabel"><caption class="visueel-verborgen">Missing values per
field</caption><thead><tr><th scope="col">Field</th><th scope="col" class="bedrag">Missing
</th><th scope="col" class="bedrag">Of</th></tr></thead><tbody>{missing_rows}</tbody>
</table></div>"""


# --------------------------------------------------------------------------- technical


def _schema() -> str:
    parts = []
    for table in Base.metadata.sorted_tables:
        cols = "".join(
            f"<li><code>{escape(c.name)}</code> <span class='zacht'>"
            f"{escape(str(c.type).lower())}{'' if c.nullable else ', required'}</span></li>"
            for c in table.columns
        )
        parts.append(
            f"<details class='schema'><summary><code>{escape(table.name)}</code>"
            f"</summary><ul class='kolommen'>{cols}</ul></details>"
        )
    return "".join(parts)


def _fx_used(rows: Sequence[LotRow]) -> str:
    """The exchange rates the page used, one line per currency and sale date."""
    used: dict[tuple[str, dt.date | None], FxQuote] = {}
    for r in rows:
        if r.fx is not None and r.currency:
            used[(r.currency, r.sale_date)] = r.fx
    if not used:
        return "<p>No exchange rates were used: every price is in EUR or unconverted.</p>"
    lines = "".join(
        f"<tr><td>{escape(cur)}</td><td>{_t(format_date(day), 'No sale date')}</td>"
        f"<td>{escape(format_date(q.rate_date))}</td>"
        f'<td class="bedrag">EUR {escape(format(q.eur_rate.normalize(), "f"))}</td>'
        f"<td>{escape(q.source)}</td></tr>"
        for (cur, day), q in sorted(used.items(), key=lambda i: (i[0][0], i[0][1] or dt.date.min))
    )
    return f"""
<p>Each sale is converted at the rate of its sale date or, when none was published that day
(weekends and holidays), the last business day before it. Rates are loaded with
<code>apex-mr load-fx</code> and stored in <code>fx_rates</code>.</p>
<div class="tabel-wrap" role="region" aria-label="Exchange rates used" tabindex="0">
<table class="tabel tabel--fx"><caption class="visueel-verborgen">Exchange rates used
</caption><thead><tr><th scope="col">Currency</th><th scope="col">Sale date</th>
<th scope="col">Rate date</th><th scope="col" class="bedrag">1 unit =</th>
<th scope="col">Source</th></tr></thead><tbody>{lines}</tbody></table></div>"""


def _technical(
    info: BuildInfo, counts: dict[str, int], now: dt.datetime, rows: Sequence[LotRow] = ()
) -> str:
    if info.tests is None:
        tests, detail = _label("not run", "onbekend"), ""
    else:
        t = info.tests
        tests = _label("passing" if t.ok else "failing", "verkocht" if t.ok else "fout")
        detail = f"{t.passed} passed · {t.failures + t.errors} failed · {t.skipped} skipped"
    lint = {
        "success": _label("clean", "verkocht"),
        "failure": _label("issues found", "fout"),
    }.get(info.lint or "", _label("not run", "onbekend"))
    return f"""
<details class="kaart technisch" id="technisch">
<summary>Technical details</summary>
<dl class="feiten">
  <div><dt>Build</dt><dd>{_build_line(info, now)}</dd></div>
  <div><dt>Tests</dt><dd>{tests} <span class="zacht">{detail}</span></dd></div>
  <div><dt>Lint &amp; format</dt><dd>{lint}</dd></div>
  <div><dt>Raw rows</dt><dd>{counts["raw"]}</dd></div>
  <div><dt>Normalised lots</dt><dd>{counts["lots"]}</dd></div>
  <div><dt>Failed validation</dt><dd>{counts["failed"]}</dd></div>
</dl>
<h3>Exchange rates used</h3>
{_fx_used(rows)}
<h3 class="tussenkop">Schema</h3>
{_schema()}
</details>"""


# --------------------------------------------------------------------------- detail pages


@dataclass(frozen=True)
class SiteData:
    """Everything the pages are rendered from, loaded once per build."""

    lots: list[Observation]  # in the dashboard's default order
    rows: list[LotRow]
    slugs: dict[int, str]  # lot id -> slug
    sources: list[str]
    updated_at: dt.datetime | None = None  # latest raw document received


def load_site_data(session: Session) -> SiteData:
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
    fx = FxTable.load(session)
    updated = session.scalar(select(func.max(RawDocument.fetched_at)))
    return SiteData(lots, [lot_row(lot, fx) for lot in lots], slugs, sources, updated)


def lot_href(slug: str, root: str = "") -> str:
    """Link to a lot page. ``root`` leads back to the site root (``../../`` from a lot)."""
    return f"{root}lots/{slug}/"


def _year_title(r: LotRow) -> str:
    return f"{r.year} {r.title}" if r.year else r.title


def _lot_page_header(
    lot: Observation,
    row: LotRow,
    neighbours: tuple[LotRow | None, LotRow | None],
    slugs: dict[int, str],
) -> str:
    year = f'<span class="titel-jaar">{lot.model_year}</span> ' if lot.model_year else ""
    variant = f' <span class="titel-variant">{escape(lot.variant)}</span>' if lot.variant else ""
    return f"""
<header class="sectie sectie--kop"><div class="wrap">
<nav class="kruimels" aria-label="Breadcrumb"><ol>
<li><a href="../../">Dashboard</a></li>
<li><a href="../../#lots-titel">All lots</a></li>
<li aria-current="page">{escape(_year_title(row))}</li>
</ol></nav>
<p class="kop-badge">{_label("Sample data · fictitious", "voorbeeld")}</p>
<h1 class="lot-titel">{year}{escape(lot.make)} {escape(lot.model)}{variant}</h1>
<p class="lot-status">{_label(result_label(row.result), _RESULT_KIND[row.result])}
<span class="zacht">{_t(row.auction_house)}{
        f" · {escape(format_date(row.sale_date))}" if row.sale_date else ""
    }</span></p>
<p class="nota nota--klein">This lot comes from the <strong>fictitious</strong> test file
<code>tests/fixtures/sample_auction_results.csv</code>. It is not real auction data.</p>
{_pager(neighbours, slugs)}
</div></header>"""


def _pager(neighbours: tuple[LotRow | None, LotRow | None], slugs: dict[int, str]) -> str:
    prev, nxt = neighbours

    def link(r: LotRow | None, rel: str, text: str) -> str:
        if r is None:
            return f'<span class="blader blader--{rel} blader--leeg zacht">No {text.lower()}</span>'
        arrow = "← " if rel == "prev" else ""
        arrow_after = " →" if rel == "next" else ""
        return (
            f'<a class="blader blader--{rel}" rel="{rel}" href="{lot_href(slugs[r.id], "../../")}">'
            f'<span class="zacht blok">{arrow}{text}{arrow_after}</span>'
            f"{escape(_year_title(r))}</a>"
        )

    return (
        '<nav class="bladeren" aria-label="Previous and next lot (dashboard order)">'
        f"{link(prev, 'prev', 'Previous lot')}{link(nxt, 'next', 'Next lot')}</nav>"
    )


def _fact(label: str, value: str) -> str:
    return f"<div><dt>{escape(label)}</dt><dd>{value}</dd></div>"


def _key_facts(lot: Observation, row: LotRow) -> str:
    if row.price_minor is not None and row.currency is not None:
        price = escape(format_money(row.price_minor, row.currency))
        price += f'<span class="zacht blok">{escape(row.price_basis or "")}</span>'
        if row.price_is_converted and row.price_eur_minor is not None:
            eur = whole_eur(row.price_eur_minor)
            price += (
                f'<span class="zacht blok">\u2248 {escape(eur)}</span>'
                f'<span class="zacht blok">{escape(_fx_words(row))}</span>'
            )
        elif row.currency != "EUR":
            price += '<span class="zacht blok">No EUR value: no exchange rate stored</span>'
    else:
        price = _missing(_NO_PRICE_WHY.get(row.result, "Price not stated in the source"))
    estimate = money_range(row.estimate_low_minor, row.estimate_high_minor, row.currency)
    mileage, _ = _mileage_cell(row)
    return f"""
<dl class="feiten feiten--groot">
{_fact("Price", price)}
{_fact("Estimate", _t(estimate, "No estimate stated"))}
{_fact("Mileage", mileage)}
{_fact("Auction house", _t(row.auction_house))}
{_fact("Sale", _t(lot.sale_name))}
{_fact("Location", _t(row.location))}
{_fact("Sale date", _t(format_date(row.sale_date)))}
{_fact("Lot number", _t(lot.lot_number))}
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
            parts.append(f'<text class="as-label" x="{mid:.2f}%" y="96">estimate</text>')
        else:
            parts.append(f'<text class="as-label" x="{_clamp(x0, 6, 94):.2f}%" y="96">low</text>')
            parts.append(f'<text class="as-label" x="{_clamp(x1, 6, 94):.2f}%" y="96">high</text>')
    single = (lo, "low") if hi is None else (hi, "high") if lo is None else (None, "")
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
            f'<text class="prijs-label" x="{_clamp(x, 13, 87):.2f}%" y="22">sale price</text>'
        )
    desc = [pve.summary + "."]
    if lo is not None or hi is not None:
        desc.append(f"Estimate {money_range(lo, hi, pve.currency)}.")
    if pve.price_minor is not None:
        desc.append(f"Sale price {format_money(pve.price_minor, pve.currency)}.")
    return (
        '<svg class="spanne" width="100%" height="104" role="img" '
        'aria-labelledby="pve-titel pve-desc"><title id="pve-titel">Sale price compared with '
        f'the pre-sale estimate</title><desc id="pve-desc">{escape(" ".join(desc))}</desc>'
        f"{''.join(parts)}</svg>"
    )


def _price_vs_estimate(row: LotRow) -> str:
    pve = price_vs_estimate(row)
    if pve.state in ("nothing", "no_estimate"):
        return f'<p class="leeg-blok">{escape(pve.summary)}</p>'
    lines = [
        _fact("Estimate", _t(money_range(pve.low_minor, pve.high_minor, pve.currency))),
        _fact(
            "Sale price",
            escape(format_money(pve.price_minor, pve.currency))
            if pve.price_minor is not None
            else _missing(pve.summary),
        ),
    ]
    if pve.state == "no_price":
        summary = f'<p class="leeg-blok">{escape(pve.summary)} Only the estimate is shown.</p>'
    else:
        summary = f'<p class="uitkomst">{escape(pve.summary)}.</p>'
    basis = ""
    if pve.price_minor is not None and row.price_basis:
        basis = (
            f'<p class="zacht">Price basis: {escape(row.price_basis)}. The record does not say '
            "whether the estimate includes the buyer's premium.</p>"
        )
    legend = (
        '<p class="legenda zacht" aria-hidden="true"><span class="legenda-vlak"></span> estimate, '
        "low to high"
        + (' <span class="legenda-punt"></span> sale price' if pve.price_minor is not None else "")
        + "</p>"
    )
    return f'{summary}{_range_svg(pve)}{legend}<dl class="feiten">{"".join(lines)}</dl>{basis}'


_CHECK_SIGN = {KNOWN: "✓", MISSING: "✗", NOT_APPLICABLE: "—"}
_CHECK_WORD = {KNOWN: "Known", MISSING: "Missing", NOT_APPLICABLE: "Not applicable"}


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
    text = f"{comp.known} of {comp.applicable} key facts known"
    return f"""
<p class="uitkomst">{text} ({_percent(comp.score)})</p>
<div class="meter" role="img" aria-label="{text}"><span style="width:{share:.0%}"></span></div>
<ul class="checklijst">{items}</ul>"""


def _timeline(lot: Observation) -> str:
    events = timeline_events(lot, lot.raw_document)
    if not events:
        return '<p class="leeg-blok">No dates in the data.</p>'
    items = "".join(
        f'<li><time datetime="{e.when.year if len(e.label) == 4 else e.when.isoformat()}">'
        f'{escape(e.label)}</time><span class="tijd-titel">{escape(e.title)}</span>'
        f"{f'<span class="zacht blok">{escape(e.note)}</span>' if e.note else ''}</li>"
        for e in events
    )
    return (
        f'<ol class="tijdlijn">{items}</ol><p class="zacht">Only dates stated in the data are '
        "shown, in order; the spacing is not to scale.</p>"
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
        tip = f"{_year_title(r)}: {format_money(r.price_minor, currency)}"
        if r.id == comps.this.id:
            marks.append(
                f'<circle class="punt punt--dit" cx="{x:.2f}%" cy="50" r="10">'
                f"<title>This lot. {escape(tip)}</title></circle>"
                f'<text class="prijs-label" x="{_clamp(x, 10, 90):.2f}%" y="24">this lot</text>'
            )
        else:
            marks.append(
                f'<circle class="punt" cx="{x:.2f}%" cy="50" r="7"><title>{escape(tip)}</title>'
                "</circle>"
            )
    marks.append(
        f'<text class="as-label as-label--begin" x="2%" y="86">'
        f"{escape(format_money(lo_v, currency))}</text>"
        f'<text class="as-label as-label--eind" x="98%" y="86">'
        f"{escape(format_money(hi_v, currency))}</text>"
    )
    desc = "; ".join(
        f"{_year_title(r)}{' (this lot)' if r.id == comps.this.id else ''}: "
        f"{format_money(r.price_minor, currency)}"
        for r in points
    )
    return (
        '<svg class="stippen" width="100%" height="96" role="img" '
        'aria-labelledby="stip-titel stip-desc"><title id="stip-titel">Sale prices of this '
        f'make and model in {escape(currency or "")}</title><desc id="stip-desc">{escape(desc)}'
        f"</desc>{''.join(marks)}</svg>"
        '<p class="legenda zacht" aria-hidden="true">'
        + (
            '<span class="legenda-punt legenda-punt--dit"></span> this lot '
            if any(r.id == comps.this.id for r in points)
            else ""
        )
        + '<span class="legenda-punt legenda-punt--ander"></span> other lots</p>'
    )


def _comparables(row: LotRow, rows: Sequence[LotRow], slugs: dict[int, str]) -> str:
    comps = comparables(row, rows)
    model = f"{row.make} {row.model}"
    if not comps.lots:
        return (
            f'<p class="leeg-blok">No comparable lots in the data yet (no other {escape(model)}).'
            "</p>"
        )
    trs = "".join(
        f'<tr><th scope="row"><a href="{lot_href(slugs[r.id], "../../")}">{escape(r.title)}</a>'
        f"</th><td>{_t(r.year)}</td>"
        f"<td>{_label(result_label(r.result), _RESULT_KIND[r.result])}</td>"
        f'<td class="bedrag">{_price_cell(r)[0]}</td></tr>'
        for r in comps.lots
    )
    table = f"""
<div class="tabel-wrap" role="region" aria-label="Comparable lots" tabindex="0">
<table class="tabel tabel--vergelijk"><caption class="visueel-verborgen">Other lots of the
same make and model</caption><thead><tr><th scope="col">Lot</th><th scope="col">Year</th>
<th scope="col">Result</th><th scope="col" class="bedrag">Price</th></tr></thead>
<tbody>{trs}</tbody></table></div>"""
    cur = escape(row.currency or "this currency")
    this_priced = any(r.id == row.id for r in comps.plotted)
    same = sum(1 for r in comps.plotted if r.id != row.id)
    others = escape(", ".join(sorted({r.currency or "" for r in comps.other_currency})))
    if comps.can_plot:
        skipped = ""
        if comps.other_currency:
            n = len(comps.other_currency)
            skipped = (
                f" Not plotted: {n} {'sale' if n == 1 else 'sales'} in {others}; no exchange "
                "rates are stored."
            )
        lead = (
            f"Sale prices in {cur}, this lot highlighted."
            if this_priced
            else f"Sale prices in {cur} of the other lots; this lot has no sale price."
        )
        plot = f'<p class="zacht">{lead}{skipped}</p>{_dot_plot(comps)}'
    else:
        if not this_priced and same == 1:
            why = f"this lot has no sale price and only one other lot sold in {cur}."
        elif comps.other_currency:
            why = f"The other prices are in {others}, not {cur}, and no exchange rates are stored."
        else:
            why = f"There is no other sale price in {cur}."
        plot = f'<p class="leeg-blok">No price chart: {why}</p>'
    noun = "lot" if len(comps.lots) == 1 else "lots"
    return f"<p>{len(comps.lots)} other {noun} of the {escape(model)} in the data.</p>{table}{plot}"


_STEERING = {Steering.LHD: "Left-hand drive", Steering.RHD: "Right-hand drive"}


def _condition(lot: Observation) -> str:
    facts = [
        ("Matching numbers", _tristate(lot.matching_numbers)),
        ("Restoration", _words(lot.restoration_status.value)),
        ("Body style", lot.body_style),
        ("Exterior colour", lot.colour_exterior),
        ("Interior colour", lot.colour_interior),
        ("Steering", _STEERING.get(lot.steering, "")),
        ("Transmission", _words(lot.transmission.value)),
        ("Chassis number", lot.chassis_number),
        ("Engine number", lot.engine_number),
        ("First registration", lot.first_registration_year),
        ("Number of owners", lot.number_of_owners),
    ]
    notes = [
        ("Condition notes", lot.condition_notes),
        ("Provenance", lot.provenance_notes),
        ("Documentation", lot.documentation_notes),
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
        f"<td>{_t(payload[k], 'Empty in the source file')}</td></tr>"
        for k in keys
    )
    imported = format_date(raw.fetched_at.date()) if raw.fetched_at else ""
    return f"""
<details class="kaart technisch">
<summary>Source data</summary>
<dl class="feiten">
{_fact("Source", escape(lot.source.name))}
{_fact("Imported", _t(imported))}
{_fact("Origin", _t(raw.origin))}
</dl>
<p class="zacht">The row exactly as it was imported, before normalisation.</p>
<div class="tabel-wrap tabel-wrap--smal" role="region" aria-label="Raw record" tabindex="0">
<table class="tabel tabel--bron"><caption class="visueel-verborgen">Raw record, field by
field</caption><thead><tr><th scope="col">Field</th><th scope="col">Value</th></tr></thead>
<tbody>{trs}</tbody></table></div>
</details>"""


def render_lot_page(data: SiteData, index: int, font_stylesheets: list[str] | None = None) -> str:
    lot, row = data.lots[index], data.rows[index]
    prev = data.rows[index - 1] if index > 0 else None
    nxt = data.rows[index + 1] if index + 1 < len(data.rows) else None
    body = f"""
{_lot_page_header(lot, row, (prev, nxt), data.slugs)}
<main>
<section class="sectie sectie--kpi" aria-labelledby="feiten-titel"><div class="wrap">
<h2 id="feiten-titel">Key facts</h2>
{_key_facts(lot, row)}
</div></section>
<section class="sectie sectie--vlak" aria-label="Price and completeness"><div class="wrap">
<div class="detail-raster">
<section class="kaart" aria-labelledby="pve-kop"><h2 id="pve-kop">Price vs estimate</h2>
{_price_vs_estimate(row)}</section>
<section class="kaart" aria-labelledby="compleet-kop"><h2 id="compleet-kop">Completeness</h2>
{_completeness(lot)}</section>
</div></div></section>
<section class="sectie" aria-labelledby="tijd-titel"><div class="wrap">
<div class="detail-raster">
<section aria-labelledby="tijd-titel"><h2 id="tijd-titel">Timeline</h2>{_timeline(lot)}</section>
<section aria-labelledby="vergelijk-titel"><h2 id="vergelijk-titel">Comparable lots</h2>
{_comparables(row, data.rows, data.slugs)}</section>
</div></div></section>
<section class="sectie sectie--vlak" aria-labelledby="staat-titel"><div class="wrap">
<h2 id="staat-titel">Originality and condition</h2>
{_condition(lot)}
</div></section>
<section class="sectie" aria-label="Source data"><div class="wrap">
{_source_data(lot)}
<p class="terug"><a href="../../#lots-titel">← Back to all lots</a></p>
</div></section>
</main>"""
    return _page(f"{_year_title(row)} · APEX Market Reader", body, "../../", font_stylesheets)


def _page(
    title: str, body: str, root: str, font_stylesheets: list[str] | None, script: str = ""
) -> str:
    links = "".join(
        f'<link rel="stylesheet" href="{escape(root + href)}">\n' for href in font_stylesheets or []
    )
    js = f"<script>{script}</script>\n" if script else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{escape(title)}</title>
{links}<link rel="stylesheet" href="{root}apex-thema.css">
<link rel="stylesheet" href="{root}site.css">
</head>
<body>
{body}
{js}</body></html>
"""


# --------------------------------------------------------------------------- assets

# Page-specific additions. Only theme variables; no new colours (see DESIGN.md).
SITE_CSS = """
html{scroll-padding-top:4rem}
.sectie--kop{padding-bottom:1.25rem}
.logo{display:block;width:min(100%,32rem);height:auto}
.kop-sub{margin:1rem 0 0;color:var(--kleur-tekst-zacht);font-size:1.05rem}
.paginanav{position:sticky;top:0;z-index:10;background:var(--kleur-achtergrond);
  border-bottom:1px solid var(--kleur-lijn)}
.paginanav ul{display:flex;flex-wrap:wrap;gap:0 1.75rem;list-style:none;margin:0;padding:0;
  max-width:none}
.paginanav a{display:block;padding:.55rem 0;color:var(--kleur-tekst);text-decoration:none;
  font-weight:600;font-size:.95rem}
.paginanav a:hover{color:var(--kleur-accent);text-decoration:underline;
  text-underline-offset:.25em}
@media (max-width:40em){.paginanav ul{gap:0 1.1rem}.paginanav a{font-size:.9rem}}
.sectie--kpi{padding-top:2rem}
.kop-badge{margin:0 0 .75rem}
.nota--klein{font-size:1rem;margin-top:1rem}
.zacht{color:var(--kleur-tekst-zacht);font-size:.9rem}
.blok{display:block}
.nowrap{white-space:nowrap}
.leeg{color:var(--kleur-tekst-zacht);cursor:help}
.label{display:inline-block;padding:.05rem .6rem;border:1.5px solid currentColor;
  border-radius:var(--radius);font-size:.9rem;font-weight:600;white-space:nowrap;
  background:var(--kleur-wit)}
.label--verkocht{color:var(--kleur-accent)}
.label--verkocht-vol{color:var(--kleur-op-groen);background:var(--kleur-accent);
  border-color:var(--kleur-accent)}
.label--niet-verkocht{color:var(--kleur-accent-2)}
.label--ingetrokken{color:var(--kleur-tekst-zacht);background:var(--kleur-vlak);
  border-color:var(--kleur-lijn-sterk)}
.label--niet,.label--onbekend{color:var(--kleur-tekst-zacht)}
.label--onbekend{border-style:dashed}
.label--fout{color:var(--kleur-accent-2)}
.label--voorbeeld{color:var(--kleur-accent-2);text-transform:uppercase;letter-spacing:.08em}
.tegels{display:grid;gap:1rem;grid-template-columns:1fr}
@media (min-width:36em){.tegels{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (min-width:64em){.tegels{grid-template-columns:repeat(4,minmax(0,1fr))}}
.tegels--kwaliteit{margin-bottom:2rem;max-width:44rem}
@media (min-width:36em){.tegels--kwaliteit{grid-template-columns:repeat(2,minmax(0,1fr))}}
.tegel{padding:1.25rem 1.4rem;min-width:0}
.tegel h3{font-size:1.1rem;margin-bottom:.4rem}
.tegel sup{font-size:.9rem;margin-left:.2em}
.munt{font-size:.6em;letter-spacing:.04em}
.getal{font-family:var(--font-titel);font-size:clamp(1.6rem,2.2vw,2rem);line-height:1.15;
  color:var(--kleur-accent);margin:0 0 .35rem;white-space:nowrap}
.tegel-sub{color:var(--kleur-tekst-zacht);font-size:.95rem;margin:0}
.tegel-noot{margin-top:.35rem;font-size:.9rem}
/* Caveats: kept, but lighter than the content they qualify. */
.voetnoten{margin:1.25rem 0 0;padding-left:1.2rem;color:var(--kleur-tekst-zacht);
  font-size:.85rem;line-height:1.5;max-width:none}
.voetnoten li{margin-bottom:.3rem;max-width:var(--leesbreedte)}
.voetnoot{color:var(--kleur-tekst-zacht);font-size:.85rem;line-height:1.5}
.voetnoten li:target{outline:3px solid var(--kleur-focus);outline-offset:4px}
.grafieken{display:grid;gap:1.5rem}
/* Results: one stacked bar; the legend carries the numbers. */
.stapel{display:flex;height:2.25rem;margin:1rem 0 .9rem;border-radius:var(--radius);
  overflow:hidden;background:var(--kleur-vlak)}
.stapel-deel{display:block;height:100%;box-shadow:inset -2px 0 0 var(--kleur-wit)}
.stapel-deel:last-child{box-shadow:none}
.stapel-legenda,.stip-legenda{display:flex;flex-wrap:wrap;gap:.4rem 1.6rem;list-style:none;
  padding:0;margin:0;max-width:none}
.stapel-legenda li,.stip-legenda li{display:flex;align-items:center;gap:.45rem}
.stip-legenda{margin-top:.6rem;font-size:.9rem}
.sleutel{display:inline-block;width:1rem;height:1rem;border-radius:2px;flex:none}
.stapel-deel--verkocht,.sleutel--verkocht{background:var(--kleur-accent)}
.stapel-deel--naverkoop,.sleutel--naverkoop{background:repeating-linear-gradient(135deg,
  var(--kleur-accent) 0 3px,var(--kleur-wit) 3px 6px);outline:2px solid var(--kleur-accent);
  outline-offset:-2px}
.stapel-deel--niet,.sleutel--niet{background:var(--kleur-accent-2)}
.stapel-deel--ingetrokken,.sleutel--ingetrokken{background:var(--kleur-lijn-sterk)}
.stapel-deel--onbekend,.sleutel--onbekend{background:var(--kleur-wit);
  outline:2px dashed var(--kleur-lijn-sterk);outline-offset:-2px}
.sleutel--above,.sleutel--within,.sleutel--below{border-radius:50%;width:.8rem;height:.8rem}
.sleutel--above{background:var(--kleur-accent)}
.sleutel--within{background:var(--kleur-tekst-zacht)}
.sleutel--below{background:var(--kleur-accent-2)}
.sleutel--band{background:var(--kleur-lijn);height:.6rem;width:1.4rem;border-radius:0;
  box-shadow:inset 0 0 0 1px var(--kleur-lijn-sterk)}
.grafiek{margin:0}
.grafiek h3{margin-bottom:.4rem}
.groep{font-family:var(--font-tekst);font-size:1rem;font-weight:650;color:var(--kleur-tekst);
  margin:1.5rem 0 .25rem}
.balken{list-style:none;padding:0;margin:0;max-width:none}
.balk{display:grid;gap:.35rem 1rem;grid-template-columns:1fr auto;align-items:baseline;
  padding:.65rem 0;border-bottom:1px solid var(--kleur-lijn)}
.balk:last-child{border-bottom:0}
.balk-naam{line-height:1.35}
.balk-waarde{text-align:right;font-weight:600}
.balk-waarde .zacht{font-weight:400}
.balk-spoor{grid-column:1/-1;position:relative;height:1.1rem;background:var(--kleur-vlak);
  border-radius:2px;margin:.35rem 0 .2rem}
.balk-vulling{position:absolute;inset:0 auto 0 0;background:var(--kleur-accent);border-radius:2px}
.balk--ander .balk-vulling{background:var(--kleur-lijn-sterk)}
/* Results chart: one shared column layout so every track has the same length. */
.balken--kort .balk{grid-template-columns:8.5rem 1fr 5.5rem;align-items:center}
.balken--kort .balk-spoor{grid-column:auto;margin:0}
@media (max-width:40em){
  .balk{grid-template-columns:1fr}
  .balk-waarde{text-align:left}
  .balken--kort .balk{grid-template-columns:1fr 5.5rem}
  .balken--kort .balk-naam{grid-column:1/-1}
  .balken--kort .balk-waarde{text-align:right}
}
.legenda{display:block;margin-top:.4rem}
.tabel-uitleg{margin-bottom:.4rem}
.filterbalk{display:flex;flex-wrap:wrap;gap:.75rem 1rem;align-items:flex-end;
  margin:1.5rem 0 .75rem}
.filters{display:flex;flex-wrap:wrap;gap:.75rem 1rem;align-items:flex-end;flex:1 1 100%}
.filters[hidden]{display:none}
.veld{display:flex;flex-direction:column;gap:.3rem;flex:1 1 8rem;max-width:12rem;margin:0}
.veld--zoek{flex:2 1 17rem;max-width:21rem}
.veld label{display:block;margin:0;font-size:.95rem;line-height:1.3;font-weight:600}
/* .filters raises specificity above the theme's input:not(...) rule. */
.filters .veld input,.filters .veld select{box-sizing:border-box;width:100%;height:2.9rem;
  min-height:0;margin:0;padding:.45rem .75rem;font-size:1rem;line-height:1.3}
.filters .veld input::placeholder{color:var(--kleur-tekst-zacht);opacity:1}
.tabel-status{display:flex;align-items:baseline;gap:1.25rem;flex:1 1 100%}
.tabel-info{margin:0;font-weight:600;white-space:nowrap}
.tekstknop{all:unset;cursor:pointer;color:var(--kleur-accent);font-size:.95rem;
  text-decoration:underline;text-underline-offset:.2em}
.tekstknop[hidden]{display:none}
.tekstknop:hover{color:var(--kleur-accent-2)}
.tekstknop:focus-visible{outline:3px solid var(--kleur-focus);outline-offset:3px}
.tabel-wrap{position:relative;overflow-x:auto;background:var(--kleur-wit);
  border:1px solid var(--kleur-lijn);border-radius:var(--radius)}
.tabel-wrap--smal{max-width:44rem}
.tabel--fouten{min-width:44rem}
/* All lots: fixed layout, so long values are cut short instead of widening the table. */
.tabel--lots{table-layout:fixed}
.tabel.tabel--lots th,.tabel.tabel--lots td{padding:.4rem .6rem;line-height:1.4}
.tabel--lots td>.zacht,.tabel--lots th>.zacht{font-size:.85rem;line-height:1.3}
.tabel--lots .bedrag .blok{font-size:.85rem;line-height:1.3}
.afkap{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tabel--lots .blok{display:block;overflow-wrap:anywhere}
.tabel--lots .label{white-space:normal;text-align:center;font-size:.85rem;padding:.05rem .4rem}
.tabel--lots tbody th{font-weight:400}
.lot-link{color:var(--kleur-tekst);text-decoration:none}
.lot-link:hover,.lot-link:focus-visible{text-decoration:underline;text-underline-offset:.2em}
.lot-model{font-weight:700}
.tabel--lots tbody tr{cursor:pointer}
.tabel--lots tbody tr:hover>*{background:var(--kleur-vlak)}
.tabel--lots tbody tr:focus-within>*{background:var(--kleur-vlak)}
.tabel--lots tbody tr:focus-within>:first-child{box-shadow:inset 4px 0 0 var(--kleur-focus)}
.vs{font-weight:650;white-space:nowrap}
.vs--below{color:var(--kleur-accent-2)}
.vs--within,.vs--onbekend{color:var(--kleur-tekst-zacht)}
.vs--above{color:var(--kleur-accent)}
@media (min-width:56.25em){
  .tabel-wrap--lots{overflow:visible}
  .tabel--lots thead th{position:sticky;top:var(--nav-h,2.75rem);z-index:2;
    background:var(--kleur-wit);
    box-shadow:inset 0 -1px 0 var(--kleur-lijn)}
}
/* Narrow screens: one card per lot, labels before the values; sort buttons wrap. */
@media (max-width:56.24em){
  .tabel--lots,.tabel--lots tbody,.tabel--lots tr,.tabel--lots th,.tabel--lots td{
    display:block;width:auto}
  .tabel--lots colgroup{display:none}
  .tabel--lots thead tr{display:flex;flex-wrap:wrap;gap:.25rem 1rem;padding:.6rem .8rem;
    border-bottom:1px solid var(--kleur-lijn)}
  .tabel.tabel--lots thead th{border:0;padding:.2rem 0}
  .tabel--lots tbody tr{padding:.6rem .8rem;border-bottom:1px solid var(--kleur-lijn)}
  .tabel.tabel--lots tbody tr>*{border:0;padding:.15rem 0;text-align:left}
  .tabel--lots td{display:grid;grid-template-columns:5.5rem minmax(0,1fr);column-gap:.75rem;
    align-items:baseline}
  .tabel--lots td::before{content:attr(data-label);grid-row:1/span 3;
    color:var(--kleur-tekst-zacht);font-size:.9rem}
  .tabel--lots td>*{grid-column:2;justify-self:start}
  .tabel--lots .afkap,.tabel--lots .blok{white-space:normal}
}
/* Dot plot: price vs estimate on one shared axis, grouped by category. */
.stip-as,.stiprij{display:grid;grid-template-columns:minmax(0,14rem) minmax(0,1fr) 4.5rem;
  gap:0 .75rem;align-items:center}
.stip-as{position:sticky;top:var(--nav-h,2.75rem);z-index:3;background:var(--kleur-wit);
  padding-top:.5rem}
.stip-schaal{position:relative;height:3rem}
.stip-tick,.stip-nul{position:absolute;transform:translateX(-50%);white-space:nowrap;
  font-size:.85rem;color:var(--kleur-tekst-zacht);line-height:1.3}
.stip-tick{top:0}
.stip-tick:first-child{transform:none}
.stip-tick:nth-last-child(2){transform:translateX(-100%)}
.stip-nul{top:1.35rem;font-weight:600;color:var(--kleur-tekst)}
.stipgroepen,.stiprijen{list-style:none;padding:0;margin:0;max-width:none}
.stipgroep+.stipgroep{margin-top:.75rem}
.stipgroep-kop{display:flex;align-items:center;gap:.5rem;margin:.75rem 0 .25rem;
  font-family:var(--font-tekst);font-size:1rem;font-weight:650;color:var(--kleur-tekst)}
.stipgroep-kop .zacht{font-weight:400}
.stip-sleutel{width:.8rem;height:.8rem;border-radius:50%;background:var(--kleur-tekst-zacht)}
.stipgroep--above .stip-sleutel{background:var(--kleur-accent)}
.stipgroep--below .stip-sleutel{background:var(--kleur-accent-2)}
.stipgroep--onbekend .stip-sleutel{background:var(--kleur-wit);
  border:2px solid var(--kleur-tekst-zacht)}
.stiprij{height:26px}
.stip-naam{font-size:.9rem;line-height:26px;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}
.stip-vlak{position:relative;height:26px;background:linear-gradient(to right,
  var(--kleur-lijn) 1px,transparent 1px) 0 0/var(--rooster,25%) 100%;
  box-shadow:inset -1px 0 0 var(--kleur-lijn)}
.stip-vlak::after{content:"";position:absolute;left:var(--nul,50%);top:0;bottom:0;width:2px;
  margin-left:-1px;background:var(--kleur-tekst-zacht)}
.stip-band{position:absolute;top:7px;height:12px;background:var(--kleur-lijn);
  box-shadow:inset 0 0 0 1px var(--kleur-lijn-sterk)}
.stip-punt{position:absolute;top:50%;z-index:1;width:12px;height:12px;margin:-6px 0 0 -6px;
  border-radius:50%;background:var(--kleur-tekst-zacht);box-shadow:0 0 0 2px var(--kleur-wit)}
.stiprij--below .stip-punt{background:var(--kleur-accent-2)}
.stiprij--above .stip-punt{background:var(--kleur-accent)}
.stiprij--onbekend .stip-punt{background:var(--kleur-wit);
  box-shadow:0 0 0 2px var(--kleur-tekst-zacht)}
.stip-waarde{font-size:.9rem;font-weight:650;text-align:right;white-space:nowrap}
.stiprij--below .stip-waarde{color:var(--kleur-accent-2)}
.stiprij--within .stip-waarde,.stiprij--onbekend .stip-waarde{color:var(--kleur-tekst-zacht)}
.stiprij--above .stip-waarde{color:var(--kleur-accent)}
.stip-noot{margin:.75rem 0 0}
@media (max-width:40em){
  .stip-as,.stiprij{grid-template-columns:minmax(0,1fr) 3.75rem}
  .stip-as>span:first-child{display:none}
  .stiprij{height:auto;margin-bottom:.15rem}
  .stip-naam{grid-column:1/-1;line-height:1.3}
}
.tabel{border-collapse:collapse;width:100%}
.tabel th,.tabel td{padding:.8rem .85rem;border-bottom:1px solid var(--kleur-lijn);
  text-align:left;vertical-align:top}
.tabel thead th{font-size:.9rem;font-weight:600;color:var(--kleur-tekst-zacht);
  white-space:nowrap}
.tabel tbody th{font-weight:650}
.tabel tbody th .zacht{font-weight:400}
.tabel tbody tr:last-child>*{border-bottom:0}
.tabel .bedrag{text-align:right;white-space:nowrap}
.sorteer{all:unset;cursor:pointer;display:inline-flex;gap:.3rem;align-items:center;
  padding:.15rem 0}
.sorteer:hover{text-decoration:underline;text-underline-offset:.2em}
.sorteer:focus-visible{outline:3px solid var(--kleur-focus);outline-offset:3px}
.pijl{display:inline-block;width:.8em;text-align:center}
th[aria-sort="ascending"] .pijl::after{content:"\\2191"}
th[aria-sort="descending"] .pijl::after{content:"\\2193"}
th[aria-sort="ascending"],th[aria-sort="descending"]{color:var(--kleur-accent)}
.tussenkop{margin-top:2.5rem}
.technisch summary{cursor:pointer;font-weight:650;font-size:1.1rem;color:var(--kleur-accent)}
.technisch[open] summary{margin-bottom:1rem}
.feiten{display:grid;gap:.5rem 2rem;grid-template-columns:repeat(auto-fit,minmax(11rem,1fr));
  margin:0 0 1.5rem;max-width:none}
.feiten dt{font-size:.9rem;color:var(--kleur-tekst-zacht)}
.feiten dd{margin:0;font-weight:600}
.schema{border-top:1px solid var(--kleur-lijn);padding:.6rem 0}
.schema summary{cursor:pointer;font-weight:600}
.kolommen{columns:2;margin:.75rem 0 0;max-width:none}
@media (max-width:40em){.kolommen{columns:1}}
code{font-size:.9em;overflow-wrap:anywhere}
/* Lot detail pages */
.kruimels ol{list-style:none;display:flex;flex-wrap:wrap;gap:.25rem .5rem;padding:0;
  margin:0 0 1.25rem;max-width:none;font-size:1rem}
.kruimels li+li::before{content:"/";margin-right:.5rem;color:var(--kleur-tekst-zacht)}
.kruimels [aria-current]{color:var(--kleur-tekst-zacht)}
.lot-titel{margin-bottom:.5rem}
.titel-jaar{color:var(--kleur-tekst-zacht)}
.titel-variant{display:block;font-size:.6em;line-height:1.3;color:var(--kleur-tekst-zacht)}
.lot-status{display:flex;flex-wrap:wrap;gap:.25rem .75rem;align-items:baseline}
.bladeren{display:grid;gap:.75rem 1.5rem;grid-template-columns:1fr 1fr;margin-top:1.5rem;
  max-width:none}
.blader{display:block;padding:.6rem .9rem;border:1px solid var(--kleur-lijn);
  border-radius:var(--radius);background:var(--kleur-wit)}
.blader--next{text-align:right}
.blader--leeg{border-style:dashed;background:none}
@media (max-width:40em){.bladeren{grid-template-columns:1fr}.blader--next{text-align:left}}
.feiten--groot dd{font-size:1.1rem}
.feiten--groot dd .zacht{font-weight:400}
.feiten--notities{grid-template-columns:1fr}
.feiten--notities dd{font-weight:400}
.detail-raster{display:grid;gap:1.5rem}
.detail-raster>*{min-width:0}
@media (min-width:64em){.detail-raster{grid-template-columns:1fr 1fr;align-items:start}}
.detail-raster>section>h2,.detail-raster .kaart>h2{font-size:1.5rem}
.uitkomst{font-weight:650;color:var(--kleur-accent)}
.leeg-blok{color:var(--kleur-tekst-zacht);border:1px dashed var(--kleur-lijn-sterk);
  border-radius:var(--radius);padding:.75rem 1rem}
.spanne,.stippen{display:block;overflow:visible;margin:.5rem 0}
.spanne text,.stippen text{font-family:var(--font-tekst);font-size:16px;
  fill:var(--kleur-tekst);text-anchor:middle}
.spanne .as-label,.stippen .as-label{fill:var(--kleur-tekst-zacht)}
.stippen .as-label--begin{text-anchor:start}
.stippen .as-label--eind{text-anchor:end}
.spanne .prijs-label,.stippen .prijs-label{font-weight:650}
.as{stroke:var(--kleur-lijn-sterk);stroke-width:2}
.schatting{fill:var(--kleur-vlak);stroke:var(--kleur-accent-2);stroke-width:2}
.grens{stroke:var(--kleur-accent-2);stroke-width:3}
.prijs-lijn{stroke:var(--kleur-accent);stroke-width:3}
.prijs-punt{fill:var(--kleur-accent);stroke:var(--kleur-wit);stroke-width:2}
.punt{fill:var(--kleur-wit);stroke:var(--kleur-tekst-zacht);stroke-width:2}
.punt--dit{fill:var(--kleur-accent);stroke:var(--kleur-accent)}
.legenda-vlak,.legenda-punt{display:inline-block;vertical-align:middle}
.legenda-vlak{width:1.6rem;height:.9rem;background:var(--kleur-vlak);
  border:2px solid var(--kleur-accent-2)}
.legenda-punt{width:.9rem;height:.9rem;border-radius:50%;background:var(--kleur-accent);
  margin-left:.75rem}
.legenda-punt--dit{margin-left:0}
.legenda-punt--ander{background:var(--kleur-wit);border:2px solid var(--kleur-tekst-zacht)}
.meter{height:.9rem;background:var(--kleur-vlak);border:1px solid var(--kleur-lijn);
  border-radius:2px;margin:.5rem 0 1rem}
.meter span{display:block;height:100%;background:var(--kleur-accent)}
.checklijst{list-style:none;padding:0;margin:0;max-width:none}
.check{display:grid;grid-template-columns:1.5rem 1fr auto;gap:.5rem;align-items:baseline;
  padding:.45rem 0;border-bottom:1px solid var(--kleur-lijn)}
.check:last-child{border-bottom:0}
.check-teken{font-weight:700;text-align:center}
.check--known .check-teken{color:var(--kleur-accent)}
.check--missing .check-teken{color:var(--kleur-accent-2)}
.check--not_applicable{color:var(--kleur-tekst-zacht)}
.check-woord{font-size:.95rem;font-weight:600}
.tijdlijn{list-style:none;padding:0 0 0 1.5rem;margin:0 0 1rem;border-left:2px solid
  var(--kleur-lijn-sterk);max-width:none}
.tijdlijn li{position:relative;padding:0 0 1rem}
.tijdlijn li::before{content:"";position:absolute;left:calc(-1.5rem - 7px);top:.45rem;
  width:12px;height:12px;border-radius:50%;background:var(--kleur-wit);
  border:2px solid var(--kleur-accent)}
.tijdlijn time{display:block;font-weight:650;color:var(--kleur-accent)}
.tijd-titel{display:block}
.tabel--vergelijk{min-width:30rem}
.tabel--bron td{overflow-wrap:anywhere}
.terug{margin-top:1.5rem}
"""

# Sorting, search and filters for the lots table: plain JS, inlined in the page, no
# dependencies. Without JS the full table is still shown (the filter controls stay hidden).
SITE_JS = """
(function () {
  /* Sticky table and chart headers sit just below the sticky page navigation. */
  var nav = document.querySelector('.paginanav');
  function navHeight() {
    if (nav) document.documentElement.style.setProperty('--nav-h', nav.offsetHeight + 'px');
  }
  navHeight();
  window.addEventListener('resize', navHeight);
})();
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
    count.textContent = shown === total ? 'Showing all ' + total + ' lots'
      : 'Showing ' + shown + ' of ' + total + ' lots';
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
          : ka.localeCompare(kb, undefined, { numeric: true, sensitivity: 'base' });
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


# --------------------------------------------------------------------------- page


def render_site(
    session: Session,
    info: BuildInfo,
    font_stylesheets: list[str] | None = None,
    now: dt.datetime | None = None,
    data: SiteData | None = None,
) -> str:
    now = now or dt.datetime.now(dt.UTC)
    data = data or load_site_data(session)
    rows = data.rows
    comp = completeness(rows, data.lots)
    counts = {
        "lots": len(rows),
        "raw": session.scalar(select(func.count()).select_from(RawDocument)) or 0,
        "failed": session.scalar(
            select(func.count())
            .select_from(RawDocument)
            .where(RawDocument.normalisation_status == NormalisationStatus.FAILED)
        )
        or 0,
    }
    body = f"""
{_header(coverage_line(rows, data.updated_at))}
{_nav()}
<main>
{_kpis(rows)}
<section id="prijzen" class="sectie sectie--vlak" aria-labelledby="grafieken-titel">
<div class="wrap">
<h2 id="grafieken-titel">Prices and results</h2>
<div class="grafieken">{_results_chart(rows)}{_vs_chart(rows)}</div>
</div></section>
<section id="alle-lots" class="sectie" aria-labelledby="lots-titel"><div class="wrap">
<h2 id="lots-titel">All lots</h2>
{_lots_section(rows, data.slugs)}
</div></section>
<section id="kwaliteit" class="sectie sectie--vlak" aria-labelledby="kwaliteit-titel">
<div class="wrap">
<h2 id="kwaliteit-titel">Data quality</h2>
{_quality_section(session, comp)}
</div></section>
<section class="sectie" aria-label="Technical details"><div class="wrap">
{_technical(info, counts, now, rows)}
</div></section>
</main>"""
    return _page("APEX Market Reader", body, "", font_stylesheets, SITE_JS)


def build_site(
    session: Session, out_dir: Path, info: BuildInfo, node_modules: Path | None = None
) -> tuple[Path, bool]:
    """Write the site. Returns (index path, whether the web fonts were included)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    fonts = copy_fonts(node_modules or Path("node_modules"), out_dir)
    theme = files("apex_market_reader").joinpath("static/apex-thema.css")
    (out_dir / "apex-thema.css").write_text(theme.read_text(encoding="utf-8"), encoding="utf-8")
    (out_dir / "site.css").write_text(SITE_CSS.lstrip(), encoding="utf-8")
    logo = files("apex_market_reader").joinpath(f"static/{LOGO_FILE}")
    (out_dir / LOGO_FILE).write_bytes(logo.read_bytes())
    data = load_site_data(session)
    index = out_dir / "index.html"
    index.write_text(render_site(session, info, fonts, data=data), encoding="utf-8")
    # One page per normalised lot. Rows that failed validation have no lot, so no page.
    lots_dir = out_dir / "lots"
    if lots_dir.exists():
        shutil.rmtree(lots_dir)  # drop pages of lots that no longer exist
    for i, lot in enumerate(data.lots):
        page = lots_dir / data.slugs[lot.id] / "index.html"
        page.parent.mkdir(parents=True)
        page.write_text(render_lot_page(data, i, fonts), encoding="utf-8")
    # Cloudflare Pages: keep previews out of search engines.
    (out_dir / "_headers").write_text("/*\n  X-Robots-Tag: noindex\n", encoding="utf-8")
    return index, bool(fonts)
