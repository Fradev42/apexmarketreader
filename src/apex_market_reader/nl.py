"""Dutch (Flemish) wording and number/date formats for the pages.

``€ 1.234.567``, ``3 december 2026``, ``+12%``. Amounts on the pages are whole units
(rounded half up): valuations are indicative and converted prices approximate, so cents
would suggest a precision that is not there. Code and identifiers stay English; only what
a reader sees is Dutch.
"""

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from apex_market_reader.enums import (
    AdviceType,
    HoldingStatus,
    RestorationStatus,
    ResultStatus,
    TriState,
)
from apex_market_reader.normalise.parsing import CURRENCY_EXPONENTS

NBSP = "\u00a0"
MINUS = "\u2212"
MONTHS = (
    "januari",
    "februari",
    "maart",
    "april",
    "mei",
    "juni",
    "juli",
    "augustus",
    "september",
    "oktober",
    "november",
    "december",
)
MONTHS_SHORT = (
    "jan.",
    "feb.",
    "mrt.",
    "apr.",
    "mei",
    "jun.",
    "jul.",
    "aug.",
    "sep.",
    "okt.",
    "nov.",
    "dec.",
)

RESULT_LABELS = {
    ResultStatus.SOLD: "Verkocht",
    ResultStatus.SOLD_AFTER_SALE: "Verkocht na veiling",
    ResultStatus.NOT_SOLD: "Niet verkocht",
    ResultStatus.WITHDRAWN: "Ingetrokken",
    ResultStatus.FOR_SALE: "Te koop",
    ResultStatus.UNKNOWN: "Onbekend",
}
HOLDING_STATUS_LABELS = {
    HoldingStatus.IN_COLLECTION: "In collectie",
    HoldingStatus.FOR_SALE: "Te koop",
    HoldingStatus.SOLD: "Verkocht",
}
ADVICE_LABELS = {
    AdviceType.KEEP: "Behouden",
    AdviceType.PLAN_MAINTENANCE: "Onderhoud plannen",
    AdviceType.CONSIDER_SELLING: "Verkoop overwegen",
    AdviceType.ACQUISITION_OPPORTUNITY: "Aankoop-opportuniteit",
}
TRISTATE_LABELS = {TriState.YES: "Ja", TriState.NO: "Nee", TriState.UNKNOWN: "Onbekend"}
RESTORATION_LABELS = {
    RestorationStatus.ORIGINAL: "Origineel",
    RestorationStatus.PARTIALLY_RESTORED: "Gedeeltelijk gerestaureerd",
    RestorationStatus.FULLY_RESTORED: "Volledig gerestaureerd",
    RestorationStatus.RESTOMOD: "Restomod",
    RestorationStatus.UNKNOWN: "Onbekend",
}


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def number(value: int) -> str:
    """``1.234.567`` (a minus sign, not a hyphen, for negative numbers)."""
    text = f"{abs(value):,}".replace(",", ".")
    return f"{MINUS}{text}" if value < 0 else text


def whole_units(minor: int, currency: str) -> int:
    """An amount in minor units as whole units of its currency, rounded half up."""
    exponent = CURRENCY_EXPONENTS.get(currency, 2)
    return _round(Decimal(minor) / Decimal(10) ** exponent)


def money(minor: int | None, currency: str | None) -> str:
    """``€ 1.234.567`` for EUR, ``GBP 82.500`` for other currencies; ``""`` if unknown."""
    if minor is None or currency is None:
        return ""
    amount = number(whole_units(minor, currency))
    return f"€{NBSP}{amount}" if currency == "EUR" else f"{currency}{NBSP}{amount}"


def eur(minor: int | None) -> str:
    return money(minor, "EUR")


def signed_eur(minor: int) -> str:
    """``+€ 20.000`` / ``\u2212€ 2.500`` / ``€ 0``: the sign is always written out."""
    whole = whole_units(abs(minor), "EUR")
    if whole == 0:
        return f"€{NBSP}0"
    return f"{'+' if minor > 0 else MINUS}€{NBSP}{number(whole)}"


def compact_eur(minor: int) -> str:
    """``€ 1,23 mln`` from a million up, else the full amount (for KPI tiles)."""
    whole = whole_units(minor, "EUR")
    if abs(whole) >= 1_000_000:
        millions = Decimal(whole) / Decimal(1_000_000)
        text = f"{millions.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"
        return f"€{NBSP}{text.replace('.', ',')}{NBSP}mln"
    return eur(minor)


def percent(share: float | None) -> str:
    """``21%`` from a share between 0 and 1; ``—`` when there is none."""
    if share is None:
        return "—"
    return f"{_round(Decimal(str(share * 100)))}%"


def signed_percent(pct: float) -> str:
    """``+12%`` / ``\u22124%`` / ``0%`` from a percentage (not a share)."""
    whole = _round(Decimal(str(abs(pct))))
    if whole == 0:
        return "0%"
    return f"{'+' if pct > 0 else MINUS}{whole}%"


def signed_percent_precise(pct: float) -> str:
    """``+12,4 %`` / ``\u22126,1 %`` / ``0,0 %``: one decimal, decimal comma, for the movers."""
    tenths = _round(Decimal(str(abs(pct))) * 10)
    if tenths == 0:
        return f"0,0{NBSP}%"
    text = f"{tenths // 10},{tenths % 10}"
    return f"{'+' if pct > 0 else MINUS}{text}{NBSP}%"


def date(value: dt.date | None) -> str:
    """``3 december 2026``; ``""`` if unknown."""
    if value is None:
        return ""
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}"


def short_date(value: dt.date | None) -> str:
    """``3 dec. 2026``, for tight table cells and chart axes."""
    if value is None:
        return ""
    return f"{value.day} {MONTHS_SHORT[value.month - 1]} {value.year}"


def month_year(value: dt.date) -> str:
    return f"{MONTHS_SHORT[value.month - 1]} {value.year}"


def lots(n: int) -> str:
    return f"{n} {'lot' if n == 1 else 'lots'}"


def cars(n: int) -> str:
    return f"{n} {'wagen' if n == 1 else 'wagens'}"
