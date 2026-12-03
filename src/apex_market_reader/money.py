"""Every amount on the site goes through this module.

Server side, amounts are rendered in EUR (so a page without JavaScript is complete). Each
amount is a ``<span class="money">`` that carries its stored amount (in minor units) and
currency, so ``assets/valuta.js`` can show the page in another currency chosen in the top
bar::

    <span class="money" data-amount="8250000" data-currency="GBP" data-kind="original">
      <span class="money-main">€ 94.545</span>
      <span class="money-orig">(£ 82.500)</span>
    </span>

- ``original``: one amount with a true currency of its own (a sale price, an estimate, an
  acquisition price, a valuation). The parenthetical shows it whenever the displayed
  currency differs.
- ``aggregate``: totals, medians, sums and changes. Computed in EUR, so
  ``data-currency="EUR"``, and never a parenthetical.

Conversions use one **indicative** rate per currency (:class:`DisplayRates`: the latest
stored ECB reference rate), the same on the server and in the browser, so that the
server's EUR figures and the browser's are identical. It is not the rate of the sale date,
and the pages say so (:func:`disclosure`).

The number format (``formatting.py``) is exactly what ``Intl.NumberFormat('nl-BE',
{style: 'currency', currency, maximumFractionDigits: 0})`` produces (``€ 1.234.567``, ``US$ 1.234``,
``€ -2.500``); ``tests/fixtures/money_format.json`` holds the shared examples that both the
Python and the JavaScript tests check.
"""

import datetime as dt
import json
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from html import escape

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.formatting import (
    exponent,
    format_axis,
    format_date_long,
    format_minor,
    round_half_away,
)
from apex_market_reader.fx import FxQuote, FxTable
from apex_market_reader.models import FxRate

# How the selector names each currency ("EUR €", "GBP £", "CHF", "USD $").
OPTION_SYMBOLS = {"EUR": "€", "GBP": "£", "USD": "$", "JPY": "¥"}
SOURCE_LABELS = {"ECB euro foreign exchange reference rates": "ECB-referentiekoers"}
ORIGINAL = "original"
AGGREGATE = "aggregate"


# --------------------------------------------------------------------------- rates


@dataclass(frozen=True)
class DisplayRates:
    """One indicative EUR rate per currency, for showing amounts in another currency."""

    as_of: dt.date | None = None
    source: str = ""
    eur: dict[str, Decimal] = field(default_factory=lambda: {"EUR": Decimal(1)})
    currencies: tuple[str, ...] = ("EUR",)  # the selector's options, EUR first

    @property
    def source_label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)

    def to_eur_minor(self, minor: int, currency: str) -> int | None:
        rate = self.eur.get(currency)
        if rate is None:
            return None
        major = Decimal(minor) / Decimal(10) ** exponent(currency)
        return round_half_away(major * rate * 100)

    def as_json(self) -> str:
        data = {
            "asOf": self.as_of.isoformat() if self.as_of else None,
            "source": self.source_label,
            "rates": {c: format(r.normalize(), "f") for c, r in sorted(self.eur.items())},
            "exponents": {c: exponent(c) for c in sorted(self.eur)},
            "currencies": list(self.currencies),
        }
        # "</" never appears in this data, but keep the script element safe regardless.
        return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


def load_display_rates(session: Session, currencies: Iterable[str]) -> DisplayRates:
    """The latest stored rate of each currency in ``currencies`` (those with no stored
    rate are left out). ``as_of`` is the oldest of those dates, so the disclosure never
    claims a fresher rate than was used."""
    wanted = sorted({c for c in currencies if c and c != "EUR"})
    latest = (
        select(FxRate.currency, func.max(FxRate.date).label("date"))
        .where(FxRate.currency.in_(wanted))
        .group_by(FxRate.currency)
        .subquery()
    )
    rows = session.execute(
        select(FxRate).join(
            latest, (FxRate.currency == latest.c.currency) & (FxRate.date == latest.c.date)
        )
    ).scalars()
    eur: dict[str, Decimal] = {"EUR": Decimal(1)}
    dates: list[dt.date] = []
    sources: set[str] = set()
    for rate in rows:
        eur[rate.currency] = rate.eur_rate
        dates.append(rate.date)
        sources.add(rate.source)
    return DisplayRates(
        as_of=min(dates, default=None),
        source=" / ".join(sorted(sources)),
        eur=eur,
        currencies=("EUR", *(c for c in wanted if c in eur)),
    )


class IndicativeFx(FxTable):
    """An :class:`FxTable` that answers every date with the indicative rate, so every
    figure the site derives (totals, medians, changes) uses the rate the pages show."""

    def __init__(self, rates: DisplayRates) -> None:
        super().__init__()
        self._display = rates

    def __bool__(self) -> bool:
        return len(self._display.eur) > 1

    def quote(self, currency: str | None, on: dt.date | None) -> FxQuote | None:
        rates = self._display
        if currency is None or currency == "EUR" or rates.as_of is None:
            return None
        rate = rates.eur.get(currency)
        if rate is None:
            return None
        return FxQuote(currency, rates.as_of, rate, rates.source)


_RATES: ContextVar[DisplayRates] = ContextVar("display_rates", default=DisplayRates())  # noqa: B039


def current_rates() -> DisplayRates:
    return _RATES.get()


@contextmanager
def using_rates(rates: DisplayRates) -> Iterator[DisplayRates]:
    """Render pages with ``rates`` (``build_site`` wraps the whole build in this)."""
    token = _RATES.set(rates)
    try:
        yield rates
    finally:
        _RATES.reset(token)


def disclosure(rates: DisplayRates | None = None) -> str:
    rates = rates or current_rates()
    day = format_date_long(rates.as_of) if rates.as_of else "onbekende datum"
    return f"Omgerekend aan indicatieve koers van {day}; niet de koers op de verkoopdatum."


def currency_note(root: str) -> str:
    """The one sentence every page uses to explain converted amounts, with a link to the
    rates on the system page (HTML; ``root`` leads back to the site root)."""
    rates = current_rates()
    day = format_date_long(rates.as_of) if rates.as_of else "onbekende datum"
    return (
        "Bedragen in een andere munt zijn omgerekend aan \u00e9\u00e9n indicatieve koers per "
        f"munt ({escape(day)}), niet aan de koers op de verkoopdatum; zie "
        f'<a href="{root}systeem/#koersen">de gebruikte wisselkoersen</a>.'
    )


# --------------------------------------------------------------------------- HTML


def _attrs(**values: str | int | None) -> str:
    return "".join(
        f' data-{k.replace("_", "-")}="{escape(str(v))}"'
        for k, v in values.items()
        if v is not None
    )


def money(
    minor: int | None,
    currency: str | None,
    *,
    kind: str = ORIGINAL,
    signed: bool = False,
    tag: str = "span",
    css: str = "",
    missing: str = "",
) -> str:
    """One amount. ``original``: shown in EUR with the stored amount in parentheses when
    that is another currency (or as stored, when no rate is known). ``aggregate``: an EUR
    figure, never a parenthetical. ``tag="text"`` for SVG labels (one line, no
    parenthetical element; the browser still converts it)."""
    if minor is None or currency is None:
        return missing
    cls = f"money {css}".strip()
    if kind == AGGREGATE:
        currency = "EUR"
    shown_minor, shown_currency = minor, currency
    if kind == ORIGINAL and currency != "EUR":
        eur = current_rates().to_eur_minor(minor, currency)
        if eur is not None:
            shown_minor, shown_currency = eur, "EUR"
    main = format_minor(shown_minor, shown_currency, signed=signed)
    data = _attrs(amount=minor, currency=currency, kind=kind, sign="always" if signed else None)
    if tag == "text":
        return f'<tspan class="{cls}"{data}>{main}</tspan>'
    orig = ""
    if kind == ORIGINAL:
        hidden = "" if shown_currency != currency else " hidden"
        orig = f'<span class="money-orig"{hidden}>({format_minor(minor, currency)})</span>'
    return f'<{tag} class="{cls}"{data}><span class="money-main">{main}</span>{orig}</{tag}>'


def aggregate(minor: int | None, *, signed: bool = False, css: str = "", missing: str = "") -> str:
    return money(minor, "EUR", kind=AGGREGATE, signed=signed, css=css, missing=missing)


def range_main(low: str | None, high: str | None) -> str:
    if low and high:
        return f"{low} \u2013 {high}"
    if low:
        return f"vanaf {low}"
    return f"tot {high}" if high else ""


def money_range(low: int | None, high: int | None, currency: str | None) -> str:
    """An estimate: one unit (``€ 550.000 \u2013 € 650.000``) with one parenthetical."""
    if currency is None or (low is None and high is None):
        return ""
    rates = current_rates()
    target = "EUR" if currency in rates.eur else currency

    def shown(v: int | None) -> str | None:
        if v is None:
            return None
        if target == currency:
            return format_minor(v, currency)
        return format_minor(rates.to_eur_minor(v, currency) or 0, "EUR")

    def orig(v: int | None) -> str | None:
        return format_minor(v, currency) if v is not None else None

    main = range_main(shown(low), shown(high))
    hidden = "" if target != currency else " hidden"
    data = _attrs(low=low, high=high, currency=currency, kind=ORIGINAL)
    return (
        f'<span class="money money--bereik"{data}><span class="money-main">{main}</span>'
        f'<span class="money-orig"{hidden}>({range_main(orig(low), orig(high))})</span></span>'
    )


def axis_label(minor: int, css: str = "", **svg: str) -> str:
    """An SVG ``<text>`` axis label for an EUR value (aggregate, compact: ``€ 450k``)."""
    attrs = "".join(f' {k.replace("_", "-")}="{escape(v)}"' for k, v in svg.items())
    data = _attrs(amount=minor, currency="EUR", kind=AGGREGATE, format="axis")
    cls = f"money {css}".strip()
    return f'<text class="{cls}"{data}{attrs}>{format_axis(minor, "EUR")}</text>'


def text_template(template: str, amounts: Sequence[tuple[int | None, str | None, str]]) -> str:
    """Plain text with amounts, for places that cannot hold a ``<span>`` (an SVG
    ``<title>`` or ``<desc>``, a ``title`` attribute). ``{0}``, ``{1}``, ... in
    ``template`` are replaced by the amounts, each ``(minor, currency, kind)``. Returns
    the text in EUR; :func:`template_attrs` lets the browser redo it in another currency."""
    return template.format(*(_plain(m, c, k) for m, c, k in amounts))


def _plain(minor: int | None, currency: str | None, kind: str) -> str:
    if minor is None or currency is None:
        return ""
    if kind == AGGREGATE or currency == "EUR":
        return format_minor(minor, "EUR")
    eur = current_rates().to_eur_minor(minor, currency)
    if eur is None:
        return format_minor(minor, currency)
    return f"{format_minor(eur, 'EUR')} ({format_minor(minor, currency)})"


def template_attrs(
    template: str,
    amounts: Sequence[tuple[int | None, str | None, str]],
    target: str = "text",
) -> str:
    """The data attributes for :func:`text_template` (``target``: ``text`` or an
    attribute name such as ``title``)."""
    values = json.dumps([[m, c, k] for m, c, k in amounts])
    return (
        f' data-money-template="{escape(template)}" data-money-values="{escape(values)}"'
        f' data-money-target="{escape(target)}"'
    )


def titled(tag: str, template: str, amounts: Sequence[tuple[int | None, str | None, str]]) -> str:
    """``<title>`` / ``<desc>`` (or any text element) whose text holds amounts."""
    return (
        f"<{tag}{template_attrs(template, amounts)}>{escape(text_template(template, amounts))}"
        f"</{tag}>"
    )


def title_attr(template: str, amounts: Sequence[tuple[int | None, str | None, str]]) -> str:
    """A ``title="…"`` attribute whose text holds amounts."""
    text = escape(text_template(template, amounts))
    return f' title="{text}"{template_attrs(template, amounts, "title")}'


# --------------------------------------------------------------------------- selector


def option_label(currency: str) -> str:
    sym = OPTION_SYMBOLS.get(currency)
    return f"{currency} {sym}" if sym else currency


def selector(rates: DisplayRates | None = None) -> str:
    """The "Valuta" setting on the system page (behind the gear in the top bar). Shown
    only when JavaScript runs (it does nothing without); a short note says the prices are
    in EUR instead. Described by its helper text, which includes the disclosure."""
    rates = rates or current_rates()
    options = "".join(
        f'<option value="{c}"{" selected" if c == "EUR" else ""}>{escape(option_label(c))}</option>'
        for c in rates.currencies
    )
    return (
        '<div class="valuta"><label for="valuta-keuze">Valuta</label>'
        '<select id="valuta-keuze" name="valuta" aria-describedby="valuta-hulp">'
        f"{options}</select>"
        '<p class="valuta-hulp" id="valuta-hulp">Prijzen worden in deze valuta getoond. '
        f"{escape(disclosure(rates))}</p></div>"
        '<p class="valuta-zonder-js">Prijzen worden in EUR getoond. Een andere valuta kiezen '
        "kan alleen met JavaScript aan.</p>"
    )


def rates_script(rates: DisplayRates | None = None) -> str:
    rates = rates or current_rates()
    return f'<script type="application/json" id="fx-rates">{rates.as_json()}</script>'
