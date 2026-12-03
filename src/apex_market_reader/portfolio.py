"""Client portfolios: values, results, allocation, value history and market comparables.

No HTML here. Every figure is derived from the stored valuations, acquisitions and market
results; nothing is estimated. Amounts in another currency are converted to EUR at the
stored ECB reference rate of their own date (see :mod:`apex_market_reader.fx`) and marked
as converted, so the pages can say "omgerekend, indicatief". An amount without a usable
rate stays out of the totals, and the pages say which cars that concerns.
"""

import datetime as dt
import os
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from apex_market_reader.dashboard import SOLD_STATUSES, LotRow
from apex_market_reader.enums import HoldingStatus
from apex_market_reader.fx import FxQuote, FxTable, to_eur_minor
from apex_market_reader.models import Client, Holding, HoldingAdvice, HoldingImage

ALLOW_PRIVATE_ENV = "APEX_ALLOW_PRIVATE_CLIENT_PAGES"
COMPARABLE_YEARS = 3
COMPARABLE_LIMIT = 5
ERAS = (
    ("pre-1970", "Vóór 1970", None, 1969),
    ("1970-1989", "1970\u20131989", 1970, 1989),
    ("1990-2009", "1990\u20132009", 1990, 2009),
    ("2010+", "2010 en later", 2010, None),
)
ERA_UNKNOWN = ("unknown", "Bouwjaar onbekend")


# --------------------------------------------------------------------------- privacy guard


class PrivateClientDataError(RuntimeError):
    """Client data that is not marked fictitious would be published."""


def private_pages_allowed(environ: dict[str, str] | None = None) -> bool:
    value = (environ if environ is not None else os.environ).get(ALLOW_PRIVATE_ENV, "")
    return value.strip().lower() in {"1", "true", "yes"}


def check_publishable(clients: Iterable[Client], environ: dict[str, str] | None = None) -> None:
    """Refuse to publish pages of clients that are not marked fictitious.

    The preview is public. Real client pages need access control first; until then the
    build stops unless ``APEX_ALLOW_PRIVATE_CLIENT_PAGES`` is set on purpose.
    """
    real = [c.slug for c in clients if not c.fictitious]
    if real and not private_pages_allowed(environ):
        raise PrivateClientDataError(
            f"{len(real)} client(s) are not marked fictitious ({', '.join(real)}); "
            f"their pages would be public. Set {ALLOW_PRIVATE_ENV}=1 only for a build that "
            "is not published, or mark the data as fictitious."
        )


# --------------------------------------------------------------------------- EUR amounts


@dataclass(frozen=True)
class EurAmount:
    """An amount in EUR cents, with the original amount and the rate when converted."""

    minor: int
    original_minor: int
    original_currency: str
    fx: FxQuote | None = None  # set when converted

    @property
    def converted(self) -> bool:
        return self.fx is not None


def to_eur(
    minor: int | None, currency: str | None, on: dt.date | None, fx: FxTable
) -> EurAmount | None:
    """``minor`` in EUR: as is for EUR, else at the stored rate of ``on`` (or the last one
    before it, within a week). ``None`` when there is no amount or no usable rate."""
    if minor is None or currency is None:
        return None
    if currency == "EUR":
        return EurAmount(minor, minor, currency)
    quote = fx.quote(currency, on)
    if quote is None:
        return None
    return EurAmount(to_eur_minor(minor, currency, quote.eur_rate), minor, currency, quote)


# --------------------------------------------------------------------------- holdings


@dataclass(frozen=True)
class ValuePoint:
    date: dt.date
    value: EurAmount | None  # None: the valuation's currency could not be converted
    note: str | None = None


@dataclass(frozen=True)
class HoldingView:
    """One car, with the figures its card, row and detail page show."""

    holding: Holding
    acquisition: EurAmount | None
    history: list[ValuePoint]
    sold: EurAmount | None = None

    @property
    def slug(self) -> str:
        return self.holding.slug

    @property
    def title(self) -> str:
        return f"{self.holding.make} {self.holding.model}"

    @property
    def full_title(self) -> str:
        h = self.holding
        return " ".join(p for p in (h.make, h.model, h.variant) if p)

    @property
    def is_held(self) -> bool:
        return self.holding.status != HoldingStatus.SOLD

    @property
    def latest(self) -> ValuePoint | None:
        """The most recent valuation that could be expressed in EUR."""
        known = [p for p in self.history if p.value is not None]
        return known[-1] if known else None

    @property
    def value(self) -> EurAmount | None:
        latest = self.latest
        return latest.value if latest else None

    @property
    def end_value(self) -> EurAmount | None:
        """What the result is measured against: the sale price once sold, else the
        latest valuation."""
        return self.sold if not self.is_held else self.value

    @property
    def change_minor(self) -> int | None:
        end = self.end_value
        if end is None or self.acquisition is None:
            return None
        return end.minor - self.acquisition.minor

    @property
    def change_pct(self) -> float | None:
        change = self.change_minor
        if change is None or self.acquisition is None or self.acquisition.minor == 0:
            return None
        return change / self.acquisition.minor * 100

    @property
    def primary_image(self) -> HoldingImage | None:
        images = list(self.holding.images)
        primary = [i for i in images if i.is_primary]
        return (primary or images or [None])[0]

    @property
    def open_advice(self) -> list[HoldingAdvice]:
        """Open advice, newest first."""
        items = [a for a in self.holding.advice if a.closed_on is None]
        return sorted(items, key=lambda a: (a.advice_date, a.id or 0), reverse=True)

    @property
    def advice_history(self) -> list[HoldingAdvice]:
        return sorted(self.holding.advice, key=lambda a: (a.advice_date, a.id or 0), reverse=True)

    @property
    def latest_advice(self) -> HoldingAdvice | None:
        open_items = self.open_advice
        return open_items[0] if open_items else None

    @property
    def uses_conversion(self) -> bool:
        amounts = [self.acquisition, self.sold, *(p.value for p in self.history)]
        return any(a is not None and a.converted for a in amounts)


def holding_view(holding: Holding, fx: FxTable) -> HoldingView:
    history = [
        ValuePoint(
            v.valuation_date, to_eur(v.value_minor, v.currency, v.valuation_date, fx), v.note
        )
        for v in sorted(holding.valuations, key=lambda v: v.valuation_date)
    ]
    acquisition = to_eur(
        holding.acquisition_price_minor,
        holding.acquisition_currency,
        holding.acquisition_date,
        fx,
    )
    sold = to_eur(holding.sold_price_minor, holding.sold_currency, holding.sold_date, fx)
    return HoldingView(holding, acquisition, history, sold)


# --------------------------------------------------------------------------- portfolio


@dataclass(frozen=True)
class AllocationRow:
    key: str
    label: str
    value_minor: int
    share: float  # 0..1, exact
    display_pct: int  # whole percent; the rows of one allocation add up to 100


@dataclass(frozen=True)
class Summary:
    total_value_minor: int  # latest valuations of the cars still held
    total_cost_minor: int  # acquisition prices of the cars counted in the result
    unrealised_minor: int  # value minus cost, over cars with both
    unrealised_pct: float | None
    cars: int  # still held (in the collection or for sale)
    valued: int  # held cars with a value in EUR
    compared: int  # held cars with both a value and an acquisition price
    last_valuation: dt.date | None
    best: HoldingView | None  # highest change since acquisition, in %
    without_value: list[HoldingView] = field(default_factory=list)
    without_cost: list[HoldingView] = field(default_factory=list)


@dataclass(frozen=True)
class Portfolio:
    client: Client
    holdings: list[HoldingView]  # held cars first, highest value first

    @property
    def held(self) -> list[HoldingView]:
        return [h for h in self.holdings if h.is_held]

    @property
    def sold(self) -> list[HoldingView]:
        return [h for h in self.holdings if not h.is_held]

    def summary(self) -> Summary:
        return summarise(self.holdings)

    def history(self) -> list[tuple[dt.date, int]]:
        return value_history(self.holdings)

    def held_trend(self) -> list[tuple[dt.date, int]]:
        return held_value_trend(self.holdings)

    def by_marque(self) -> list[AllocationRow]:
        return allocation(self.held, lambda h: (h.holding.make, h.holding.make))

    def by_era(self) -> list[AllocationRow]:
        return allocation(self.held, era_of, order=[e[0] for e in ERAS] + [ERA_UNKNOWN[0]])

    def open_advice(self) -> list[tuple[HoldingView, HoldingAdvice]]:
        items = [(h, a) for h in self.holdings for a in h.open_advice]
        return sorted(items, key=lambda i: (i[1].advice_date, i[1].id or 0), reverse=True)

    @property
    def uses_conversion(self) -> bool:
        return any(h.uses_conversion for h in self.holdings)


def portfolio(client: Client, fx: FxTable) -> Portfolio:
    views = [holding_view(h, fx) for h in client.holdings]

    def order(v: HoldingView) -> tuple[bool, int, str]:
        end = v.end_value
        return (not v.is_held, -(end.minor if end else -1), v.slug)

    return Portfolio(client, sorted(views, key=order))


def summarise(holdings: Sequence[HoldingView]) -> Summary:
    held = [h for h in holdings if h.is_held]
    valued = [h for h in held if h.value is not None]
    compared = [h for h in valued if h.acquisition is not None]
    value = sum(h.value.minor for h in valued if h.value)
    value_compared = sum(h.value.minor for h in compared if h.value)
    cost = sum(h.acquisition.minor for h in compared if h.acquisition)
    unrealised = value_compared - cost
    dates = [p.date for h in held for p in h.history if p.value is not None]
    ranked = [h for h in held if h.change_pct is not None]
    best = max(ranked, key=lambda h: (h.change_pct or 0, h.slug), default=None)
    return Summary(
        total_value_minor=value,
        total_cost_minor=cost,
        unrealised_minor=unrealised,
        unrealised_pct=(unrealised / cost * 100) if cost else None,
        cars=len(held),
        valued=len(valued),
        compared=len(compared),
        last_valuation=max(dates, default=None),
        best=best,
        without_value=[h for h in held if h.value is None],
        without_cost=[h for h in valued if h.acquisition is None],
    )


def value_history(holdings: Sequence[HoldingView]) -> list[tuple[dt.date, int]]:
    """Total value of the collection on every date something changed.

    On each date, every car in the collection counts with its latest valuation on or
    before that date (carried forward until the next one). A car counts from its first
    valuation and stops counting on the day it was sold.
    """
    dates: set[dt.date] = set()
    for h in holdings:
        dates.update(p.date for p in h.history if p.value is not None)
        if not h.is_held and h.holding.sold_date:
            dates.add(h.holding.sold_date)
    out: list[tuple[dt.date, int]] = []
    for day in sorted(dates):
        total = 0
        for h in holdings:
            sold_on = h.holding.sold_date if not h.is_held else None
            if sold_on is not None and day >= sold_on:
                continue
            known = [p for p in h.history if p.value is not None and p.date <= day]
            if known and known[-1].value is not None:
                total += known[-1].value.minor
        out.append((day, total))
    return out


def held_value_trend(holdings: Sequence[HoldingView]) -> list[tuple[dt.date, int]]:
    """Total value of the cars now in the collection, from the first date on which every
    one of them had a valuation. The composition is fixed over that period, so the change
    shows revaluation only, not purchases or sales. Cars that were never valued are left
    out."""
    held = [h for h in holdings if h.is_held and any(p.value is not None for p in h.history)]
    if not held:
        return []
    start = max(min(p.date for p in h.history if p.value is not None) for h in held)
    return [(day, total) for day, total in value_history(held) if day >= start]


def era_of(h: HoldingView) -> tuple[str, str]:
    year = h.holding.model_year
    if year is None:
        return ERA_UNKNOWN
    for key, label, start, end in ERAS:
        if (start is None or year >= start) and (end is None or year <= end):
            return key, label
    return ERA_UNKNOWN  # pragma: no cover - the eras cover every year


def allocation(
    holdings: Sequence[HoldingView],
    group: Callable[[HoldingView], tuple[str, str]],
    order: Sequence[str] | None = None,
) -> list[AllocationRow]:
    """Share of the total value per group. Cars without a value in EUR are left out.

    Whole percentages are assigned with the largest-remainder method, so the rows always
    add up to exactly 100. Without ``order`` the largest group comes first.
    """
    totals: dict[str, int] = defaultdict(int)
    labels: dict[str, str] = {}
    for h in holdings:
        if h.value is None:
            continue
        key, label = group(h)
        totals[key] += h.value.minor
        labels[key] = label
    grand = sum(totals.values())
    if not grand:
        return []
    keys = list(totals)
    if order is not None:
        keys.sort(key=lambda k: order.index(k) if k in order else len(order))
    else:
        keys.sort(key=lambda k: (-totals[k], labels[k]))
    exact = {k: totals[k] * 100 / grand for k in keys}
    floors = {k: int(exact[k]) for k in keys}
    left = 100 - sum(floors.values())
    for k in sorted(keys, key=lambda k: (-(exact[k] - floors[k]), keys.index(k)))[:left]:
        floors[k] += 1
    return [AllocationRow(k, labels[k], totals[k], totals[k] / grand, floors[k]) for k in keys]


# --------------------------------------------------------------------------- movers

PERIOD_3M = "3m"
PERIOD_12M = "12m"
PERIOD_SINCE_PURCHASE = "aankoop"
PERIODS = (PERIOD_3M, PERIOD_12M, PERIOD_SINCE_PURCHASE)
DEFAULT_PERIOD = PERIOD_12M
_PERIOD_MONTHS = {PERIOD_3M: 3, PERIOD_12M: 12}
MOVERS_LIMIT = 5


def months_before(day: dt.date, months: int) -> dt.date:
    """The same day ``months`` calendar months earlier (31 March - 1 month = 28/29 Feb)."""
    index = day.year * 12 + day.month - 1 - months
    year, month = divmod(index, 12)
    month += 1
    for d in (day.day, 30, 29, 28):
        try:
            return dt.date(year, month, d)
        except ValueError:
            continue
    raise AssertionError("unreachable")  # pragma: no cover


@dataclass(frozen=True)
class Mover:
    """One held car's change in indicative value over a period."""

    client: Client
    view: HoldingView
    start_date: dt.date
    start: EurAmount  # a valuation, or the acquisition price for "since purchase"
    end_date: dt.date
    end: EurAmount  # the latest valuation
    change_minor: int
    change_pct: float

    @property
    def converted(self) -> bool:
        return self.start.converted or self.end.converted

    @property
    def name(self) -> str:
        year = self.view.holding.model_year
        return f"{year} {self.view.full_title}" if year else self.view.full_title


@dataclass(frozen=True)
class Movers:
    period: str
    as_of: dt.date
    period_start: dt.date | None  # None for "since purchase"
    risers: list[Mover]  # change > 0, highest % first
    fallers: list[Mover]  # change < 0, lowest % first
    compared: int  # held cars with a valid start and end value in this period
    total_value_minor: int  # latest values of all held cars, all collections
    start_total_minor: int  # sum of the start values of the compared cars
    change_minor: int  # sum of the changes of the compared cars

    @property
    def change_pct(self) -> float | None:
        return self.change_minor / self.start_total_minor * 100 if self.start_total_minor else None

    @property
    def converted(self) -> bool:
        return any(m.converted for m in (*self.risers, *self.fallers))


def mover(client: Client, view: HoldingView, period: str, as_of: dt.date) -> Mover | None:
    """The car's change over ``period`` up to ``as_of``, or ``None`` when it has no
    valid start and end value (or is sold).

    End: the latest valuation on or before ``as_of``. Start: the latest valuation on or
    before the period start (``as_of`` minus 3 or 12 months), or the acquisition price for
    "since purchase". A single valuation is never both start and end.
    """
    if not view.is_held:
        return None
    known = [p for p in view.history if p.value is not None and p.date <= as_of]
    if not known:
        return None
    end = known[-1]
    assert end.value is not None
    if period == PERIOD_SINCE_PURCHASE:
        acquisition, bought = view.acquisition, view.holding.acquisition_date
        if acquisition is None or bought is None or bought >= end.date:
            return None
        start_date, start = bought, acquisition
    else:
        cutoff = months_before(as_of, _PERIOD_MONTHS[period])
        before = [p for p in known if p.date <= cutoff]
        if not before or before[-1] is end:
            return None
        start_date, start = before[-1].date, before[-1].value  # type: ignore[assignment]
        assert start is not None
    if start.minor <= 0:
        return None
    change = end.value.minor - start.minor
    return Mover(
        client, view, start_date, start, end.date, end.value, change, change / start.minor * 100
    )


def movers(
    portfolios: Sequence[Portfolio],
    period: str = DEFAULT_PERIOD,
    as_of: dt.date | None = None,
    *,
    limit: int = MOVERS_LIMIT,
) -> Movers:
    """Largest rises and falls in indicative value across all collections.

    Risers: change above zero, highest % first; fallers: below zero, lowest % first. Ties
    go to the larger change in EUR, then the name, so the lists are deterministic. A car
    without change is in neither list.
    """
    if period not in PERIODS:
        raise ValueError(f"unknown period {period!r}; expected one of {', '.join(PERIODS)}")
    as_of = as_of or dt.date.today()
    held = [(pf.client, v) for pf in portfolios for v in pf.held]
    found = [m for c, v in held if (m := mover(c, v, period, as_of)) is not None]

    def key(m: Mover) -> tuple[float, int, str, str]:
        return (-abs(m.change_pct), -abs(m.change_minor), m.name, m.client.slug)

    total = 0
    for _, v in held:
        latest = [p for p in v.history if p.value is not None and p.date <= as_of]
        if latest and latest[-1].value is not None:
            total += latest[-1].value.minor
    return Movers(
        period=period,
        as_of=as_of,
        period_start=(
            months_before(as_of, _PERIOD_MONTHS[period]) if period in _PERIOD_MONTHS else None
        ),
        risers=sorted((m for m in found if m.change_minor > 0), key=key)[:limit],
        fallers=sorted((m for m in found if m.change_minor < 0), key=key)[:limit],
        compared=len(found),
        total_value_minor=total,
        start_total_minor=sum(m.start.minor for m in found),
        change_minor=sum(m.change_minor for m in found),
    )


# --------------------------------------------------------------------------- comparables


def _key(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def holding_comparables(
    holding: Holding,
    rows: Sequence[LotRow],
    *,
    years: int = COMPARABLE_YEARS,
    match_variant: bool = False,
    limit: int = COMPARABLE_LIMIT,
) -> list[LotRow]:
    """Recent market sales of the same car: same make and model (case- and
    space-insensitive), model year within ``years`` of the holding's, sold with a price.
    With ``match_variant`` the variant must match too. Most recent sale first; ties by
    lot id, so the result is deterministic. A holding without a model year has none.
    """
    if holding.model_year is None:
        return []
    found = [
        r
        for r in rows
        if _key(r.make) == _key(holding.make)
        and _key(r.model) == _key(holding.model)
        and r.year is not None
        and abs(r.year - holding.model_year) <= years
        and r.result in SOLD_STATUSES
        and r.price_minor is not None
        and (not match_variant or _key(r.variant) == _key(holding.variant))
    ]
    found.sort(key=lambda r: (-(r.sale_date or dt.date.min).toordinal(), r.id))
    return found[:limit]
