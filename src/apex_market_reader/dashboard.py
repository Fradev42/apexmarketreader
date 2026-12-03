"""Data preparation for the dashboard page (no HTML here).

Everything is derived from ``observations``, ``raw_documents`` and ``fx_rates``; nothing
is estimated. A price is expressed in EUR when the lot was sold in EUR, a stored conversion
(``price_all_in_eur_minor``) exists, or a published exchange rate for the sale date is
stored (see :mod:`apex_market_reader.fx`). Otherwise it stays in its own currency.
"""

import datetime as dt
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from apex_market_reader.enums import MileageUnit, ResultStatus, TriState
from apex_market_reader.fx import FxQuote, FxTable, to_eur_minor
from apex_market_reader.models import Observation, RawDocument
from apex_market_reader.normalise.parsing import CURRENCY_EXPONENTS

KM_PER_MILE = Decimal("1.609344")
SOLD_STATUSES = (ResultStatus.SOLD, ResultStatus.SOLD_AFTER_SALE)
# Display order for the results breakdown.
RESULT_ORDER = (
    ResultStatus.SOLD,
    ResultStatus.SOLD_AFTER_SALE,
    ResultStatus.NOT_SOLD,
    ResultStatus.WITHDRAWN,
    ResultStatus.FOR_SALE,
    ResultStatus.UNKNOWN,
)

# --------------------------------------------------------------------------- formatting

# Locale-ready: add a locale here and pass it to the format functions.
LOCALES: dict[str, dict[str, Any]] = {
    "en": {
        "thousands": ",",
        "decimal": ".",
        "months": (
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        ),
        "result_labels": {
            ResultStatus.SOLD: "Sold",
            ResultStatus.SOLD_AFTER_SALE: "Sold after sale",
            ResultStatus.NOT_SOLD: "Not sold",
            ResultStatus.WITHDRAWN: "Withdrawn",
            ResultStatus.FOR_SALE: "For sale",
            ResultStatus.UNKNOWN: "Unknown",
        },
    }
}
DEFAULT_LOCALE = "en"


def format_number(value: int, locale: str = DEFAULT_LOCALE) -> str:
    return f"{value:,}".replace(",", LOCALES[locale]["thousands"])


def format_money(minor: int | None, currency: str | None, locale: str = DEFAULT_LOCALE) -> str:
    """``EUR 621,000`` / ``GBP 98,500.50``. Empty string if there is no amount."""
    if minor is None or currency is None:
        return ""
    exponent = CURRENCY_EXPONENTS.get(currency, 2)
    whole, fraction = divmod(minor, 10**exponent) if exponent else (minor, 0)
    text = format_number(whole, locale)
    if fraction:
        text += f"{LOCALES[locale]['decimal']}{fraction:0{exponent}d}"
    return f"{currency} {text}"


def format_date(value: dt.date | None, locale: str = DEFAULT_LOCALE) -> str:
    """``12 Mar 2025``."""
    if value is None:
        return ""
    return f"{value.day} {LOCALES[locale]['months'][value.month - 1]} {value.year}"


def result_label(status: ResultStatus, locale: str = DEFAULT_LOCALE) -> str:
    return str(LOCALES[locale]["result_labels"][status])


# --------------------------------------------------------------------------- lot rows


@dataclass(frozen=True)
class LotRow:
    """One lot, flattened into the separate fields the table shows."""

    id: int
    make: str
    model: str
    variant: str | None
    year: int | None
    decade: str | None
    auction_house: str | None
    location: str | None
    sale_date: dt.date | None
    result: ResultStatus
    currency: str | None
    price_minor: int | None
    price_basis: str | None  # "incl. 15% premium" / "hammer price" / "premium basis unknown"
    price_eur_minor: int | None  # native EUR, a stored conversion, or converted at fx_rate
    price_is_converted: bool
    fx: FxQuote | None  # the rate used, when the price was converted here
    estimate_low_minor: int | None
    estimate_high_minor: int | None
    mileage_value: int | None
    mileage_unit: MileageUnit | None
    mileage_qualifier: str
    mileage_km: int | None  # for sorting only (unit conversion, not an estimate)
    matching_numbers: TriState
    restoration: str

    @property
    def title(self) -> str:
        return " ".join(p for p in (self.make, self.model, self.variant) if p)

    @property
    def is_sold(self) -> bool:
        return self.result in SOLD_STATUSES


def _price_basis(lot: Observation) -> str | None:
    if lot.price_amount_minor is None:
        return None
    if lot.buyer_premium_included is True:
        if lot.buyers_premium_rate is not None:
            rate = format(lot.buyers_premium_rate.normalize(), "f")
            return f"incl. {rate}% premium"
        return "incl. premium"
    if lot.buyer_premium_included is False:
        return "hammer price"
    return "premium basis unknown"


def lot_row(lot: Observation, fx: FxTable | None = None) -> LotRow:
    """Flatten a lot. With ``fx``, a price in another currency gets its EUR equivalent at
    the stored rate of the sale date (or the last rate before it)."""
    price_eur: int | None = None
    converted = False
    quote: FxQuote | None = None
    if lot.price_amount_minor is not None and lot.currency is not None:
        if lot.currency == "EUR":
            price_eur = lot.price_amount_minor
        elif lot.price_all_in_eur_minor is not None:
            price_eur, converted = lot.price_all_in_eur_minor, True
        elif fx is not None:
            quote = fx.quote(lot.currency, lot.event_date)
            if quote is not None:
                price_eur = to_eur_minor(lot.price_amount_minor, lot.currency, quote.eur_rate)
                converted = True
    km: int | None = None
    if lot.mileage_value is not None and lot.mileage_unit is not None:
        factor = KM_PER_MILE if lot.mileage_unit is MileageUnit.MI else Decimal(1)
        km = int(lot.mileage_value * factor)
    location = ", ".join(p for p in (lot.sale_city, lot.country) if p) or None
    return LotRow(
        id=lot.id,
        make=lot.make,
        model=lot.model,
        variant=lot.variant,
        year=lot.model_year,
        decade=f"{lot.model_year // 10 * 10}s" if lot.model_year else None,
        auction_house=lot.venue,
        location=location,
        sale_date=lot.event_date,
        result=lot.status,
        currency=lot.currency,
        price_minor=lot.price_amount_minor,
        price_basis=_price_basis(lot),
        price_eur_minor=price_eur,
        price_is_converted=converted,
        fx=quote,
        estimate_low_minor=lot.estimate_low_minor,
        estimate_high_minor=lot.estimate_high_minor,
        mileage_value=lot.mileage_value,
        mileage_unit=lot.mileage_unit,
        mileage_qualifier=lot.mileage_qualifier.value,
        mileage_km=km,
        matching_numbers=lot.matching_numbers,
        restoration=lot.restoration_status.value,
    )


# --------------------------------------------------------------------------- KPIs


@dataclass(frozen=True)
class SellThrough:
    sold: int  # sold + sold after sale
    offered: int  # all lots except withdrawn

    @property
    def rate(self) -> float | None:
        return self.sold / self.offered if self.offered else None


def sell_through(rows: Sequence[LotRow]) -> SellThrough:
    """(sold + sold after sale) / lots offered, where offered = all lots except withdrawn.

    Lots with an unknown result count as offered and not sold.
    """
    sold = sum(1 for r in rows if r.is_sold)
    offered = sum(1 for r in rows if r.result is not ResultStatus.WITHDRAWN)
    return SellThrough(sold=sold, offered=offered)


@dataclass(frozen=True)
class PriceExtremes:
    highest: LotRow | None
    lowest: LotRow | None
    compared: int  # sold lots with a EUR value
    sold_with_price: int  # all sold lots with a price, any currency
    total_eur_minor: int = 0  # sum of the EUR values of the compared lots


def price_extremes(rows: Sequence[LotRow]) -> PriceExtremes:
    """Highest and lowest sale and the total, in EUR (native, stored conversion or
    converted at a stored rate). Lots without a EUR value are counted, not ranked."""
    sold = [r for r in rows if r.is_sold and r.price_minor is not None]
    comparable = [r for r in sold if r.price_eur_minor is not None]
    if not comparable:
        return PriceExtremes(None, None, 0, len(sold))

    def eur(r: LotRow) -> int:
        return r.price_eur_minor or 0

    return PriceExtremes(
        highest=max(comparable, key=eur),
        lowest=min(comparable, key=eur),
        compared=len(comparable),
        sold_with_price=len(sold),
        total_eur_minor=sum(eur(r) for r in comparable),
    )


@dataclass(frozen=True)
class Completeness:
    total: int
    matching_known: int
    restoration_known: int
    mileage_known: int
    sold: int
    sold_with_price: int
    premium_basis_known: int  # among sold lots with a price
    chassis_known: int

    @staticmethod
    def share(part: int, whole: int) -> float | None:
        return part / whole if whole else None


def completeness(rows: Sequence[LotRow], lots: Sequence[Observation]) -> Completeness:
    priced = [r for r in rows if r.is_sold and r.price_minor is not None]
    return Completeness(
        total=len(rows),
        matching_known=sum(1 for r in rows if r.matching_numbers is not TriState.UNKNOWN),
        restoration_known=sum(1 for r in rows if r.restoration != "unknown"),
        mileage_known=sum(1 for r in rows if r.mileage_value is not None),
        sold=sum(1 for r in rows if r.is_sold),
        sold_with_price=len(priced),
        premium_basis_known=sum(1 for r in priced if r.price_basis != "premium basis unknown"),
        chassis_known=sum(1 for lot in lots if lot.chassis_number),
    )


def result_breakdown(rows: Sequence[LotRow]) -> list[tuple[ResultStatus, int]]:
    """Count per result, in display order. "For sale" (open listings) only appears when
    there are any, so an auction-only dataset keeps its familiar breakdown."""
    counts = Counter(r.result for r in rows)
    return [
        (status, counts.get(status, 0))
        for status in RESULT_ORDER
        if status is not ResultStatus.FOR_SALE or counts.get(status)
    ]


# --------------------------------------------------------------------------- price vs estimate

BELOW, WITHIN, ABOVE = "below", "within", "above"


@dataclass(frozen=True)
class VsEstimate:
    """A sale price relative to the low estimate, in percent.

    ``vs_low_pct = (price / estimate_low - 1) * 100``; the estimate band runs from 0 to
    ``band_high_pct = (estimate_high / estimate_low - 1) * 100``. Price and estimate are
    always in the lot's own currency, so this compares lots across currencies without FX.
    ``reason`` says why ``vs_low_pct`` is ``None`` (``"no_price"`` / ``"no_low_estimate"``).
    """

    vs_low_pct: float | None
    band_high_pct: float | None
    category: str | None  # BELOW | WITHIN | ABOVE; None if it cannot be told
    reason: str | None = None


def vs_estimate(price: int | None, low: int | None, high: int | None) -> VsEstimate:
    """Pure helper. ``price`` must be a sale price (``None`` for unsold lots).

    Bounds count as within. With a low estimate but no high one, the percentage is still
    known; the category only if the price is below the low estimate.
    """
    if price is None:
        return VsEstimate(None, None, None, "no_price")
    if not low:  # missing (or zero, which cannot be divided by)
        return VsEstimate(None, None, None, "no_low_estimate")
    # Same as (price / low - 1) * 100, but exact for round numbers: 182,000 against a low
    # estimate of 140,000 is 30.0, not 30.000000000000004 (which would leave the axis).
    pct = (price - low) * 100 / low
    band = (high - low) * 100 / low if high is not None else None
    if price < low:
        category: str | None = BELOW
    elif high is None:
        category = None
    else:
        category = WITHIN if price <= high else ABOVE
    return VsEstimate(pct, band, category)


def lot_vs_estimate(row: LotRow) -> VsEstimate:
    """:func:`vs_estimate` for a lot; only sold lots have a sale price."""
    price = row.price_minor if row.is_sold else None
    return vs_estimate(price, row.estimate_low_minor, row.estimate_high_minor)


@dataclass(frozen=True)
class AboveEstimate:
    above: int
    compared: int  # sold lots whose category is known

    @property
    def share(self) -> float | None:
        return self.above / self.compared if self.compared else None


def share_above_estimate(rows: Sequence[LotRow]) -> AboveEstimate:
    """Sold lots priced above their high estimate, out of the sold lots whose position
    against the estimate is known (same currency as the estimate, so no FX)."""
    categories = [lot_vs_estimate(r).category for r in rows if r.is_sold]
    known = [c for c in categories if c is not None]
    return AboveEstimate(above=known.count(ABOVE), compared=len(known))


def format_signed_pct(pct: float) -> str:
    """``+10\u00a0%`` / ``\u221215\u00a0%`` / ``0\u00a0%``: whole percent, half away from zero."""
    whole = int(Decimal(str(abs(pct))).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    sign = "+" if pct > 0 and whole else "\u2212" if pct < 0 and whole else ""
    return f"{sign}{whole}\u00a0%"


# --------------------------------------------------------------------------- data quality


@dataclass(frozen=True)
class RowIssue:
    row: int | None
    field: str | None
    raw_value: str | None
    reason: str


_ORIGIN_ROW = re.compile(r":row (\d+)$")
_QUOTED = re.compile(r"'([^']*)'")
_FIELD_PREFIX = re.compile(r"^([a-z_]+)(?::| is required)")


def _field_for(reason: str, payload: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Best-effort link from an error message to the CSV column it is about.

    Presentation only: messages quote the offending raw value, so we look for the column
    holding it. Falls back to a leading ``field:`` / ``field is required``.
    """
    columns = {k: str(v) for k, v in payload.items() if isinstance(v, str)}
    for quoted in _QUOTED.findall(reason):
        if not quoted.strip():
            continue
        for column, value in columns.items():
            if value.strip() == quoted.strip():
                return column, value
        for column, value in columns.items():
            if quoted in value:
                return column, value
    match = _FIELD_PREFIX.match(reason)
    if match and match.group(1) in columns:
        return match.group(1), columns[match.group(1)] or None
    if match:
        return match.group(1), None
    return None, None


def row_issues(raw: RawDocument) -> list[RowIssue]:
    """Split a failed raw document's error into one issue per problem."""
    match = _ORIGIN_ROW.search(raw.origin or "")
    row = int(match.group(1)) if match else None
    issues = []
    for reason in (raw.normalisation_error or "").split("; "):
        reason = reason.strip()
        if not reason:
            continue
        column, value = _field_for(reason, raw.content or {})
        issues.append(RowIssue(row=row, field=column, raw_value=value, reason=reason))
    return issues
