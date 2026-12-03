"""Every number, percentage, date, amount and exchange rate a reader sees is written here.

One module, so the pages never disagree (``static/opmaak.js`` is its JavaScript twin; the
shared examples in ``tests/fixtures/money_format.json`` and ``formatting_cases.json`` keep
the two identical).

Conventions (nl-BE):

- **Change in percent** (:func:`format_pct_change`): signed, one decimal, decimal comma,
  a narrow no-break space (U+202F) before ``%``: ``+15,3 %``, ``\u22124,0 %`` (a real minus,
  U+2212), ``0,0 %`` (no sign when it rounds to zero).
- **Share** (:func:`format_pct`): unsigned, whole percent: ``87 %``. Takes a share between 0
  and 1, not a percentage.
- **Date** (:func:`format_date`): ``15 nov. 2025`` everywhere on the page;
  :func:`format_date_long` (``15 november 2025``) only in tooltips. The month table is
  written out below rather than taken from a locale library, whose output differs between
  ICU/Babel versions. Every month is abbreviated to three or four letters with a period,
  except ``mei`` (already short): ``jan. feb. mrt. apr. mei jun. jul. aug. sep. okt. nov.
  dec.``
- **Money** (:func:`format_money`, :func:`format_minor`): exactly what
  ``Intl.NumberFormat('nl-BE', {style: 'currency', currency, maximumFractionDigits: 0})``
  writes: ``€ 1.234.567``, ``£ 82.500``, ``US$ 1.234``, ``€ -2.500``. Whole units, rounded
  half away from zero: valuations are indicative, cents would suggest false precision.
- **Exchange rate** (:func:`format_fx_rate`): four decimals, decimal comma: ``1,0737``.
- **Count** (:func:`format_number`): ``1.234.567``.

Rounding is always half away from zero, on the decimal value (``Decimal(str(x))``), so
``0,05`` rounds to ``0,1`` as a reader expects, not to ``0,0`` as binary floats would.
"""

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apex_market_reader.normalise.parsing import CURRENCY_EXPONENTS

NBSP = "\u00a0"  # between a currency symbol and its amount (as Intl writes it)
NNBSP = "\u202f"  # narrow no-break space, before the percent sign
MINUS = "\u2212"
EMPTY = "—"  # what a missing percentage reads as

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

# What Intl.NumberFormat('nl-BE') writes for each currency (ICU data); others: the code.
SYMBOLS = {
    "EUR": "€",
    "GBP": "£",
    "USD": "US$",
    "JPY": "JP¥",
    "AUD": "AU$",
    "CAD": "C$",
    "HKD": "HK$",
}

Number = int | float | Decimal


def _decimal(value: Number) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def round_half_away(value: Number) -> int:
    return int(_decimal(value).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _digits(value: int) -> str:
    return f"{abs(value):,}".replace(",", ".")


# --------------------------------------------------------------------------- numbers


def format_number(value: int) -> str:
    """``1.234.567``; ``\u22125`` for a negative number."""
    return f"{MINUS}{_digits(value)}" if value < 0 else _digits(value)


def format_pct_change(pct: Number | None) -> str:
    """A change in percent (``15.3`` means 15,3 %): ``+15,3 %``, ``\u22124,0 %``, ``0,0 %``."""
    if pct is None:
        return EMPTY
    tenths = round_half_away(_decimal(pct) * 10)
    text = f"{abs(tenths) // 10},{abs(tenths) % 10}{NNBSP}%"
    if tenths == 0:
        return text
    return ("+" if tenths > 0 else MINUS) + text


def format_pct(share: Number | None, *, decimals: int = 0) -> str:
    """A share between 0 and 1 as a percentage, whole by default: ``0.87`` reads ``87 %``.

    ``decimals=1`` only where a whole number would misstate a stated rate (a buyer's
    premium of 12,5 %)."""
    if share is None:
        return EMPTY
    scaled = round_half_away(_decimal(share) * 100 * 10**decimals)
    digits = str(abs(scaled)).rjust(decimals + 1, "0")
    text = digits if not decimals else f"{digits[:-decimals]},{digits[-decimals:]}"
    return f"{MINUS if scaled < 0 else ''}{text}{NNBSP}%"


def format_fx_rate(rate: Number) -> str:
    """An exchange rate with four decimals: ``1,0737``."""
    text = f"{_decimal(rate).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP):.4f}"
    return text.replace("-", MINUS).replace(".", ",")


# --------------------------------------------------------------------------- dates


def format_date(value: dt.date | None) -> str:
    """``15 nov. 2025``; ``""`` when unknown. The date format of every page."""
    if value is None:
        return ""
    return f"{value.day} {MONTHS_SHORT[value.month - 1]} {value.year}"


def format_date_long(value: dt.date | None) -> str:
    """``15 november 2025``, for tooltips only."""
    if value is None:
        return ""
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}"


def format_month_year(value: dt.date) -> str:
    """``nov. 2025``, for chart axes."""
    return f"{MONTHS_SHORT[value.month - 1]} {value.year}"


def format_datetime_utc(value: dt.datetime) -> str:
    """``3 dec. 2026, 09:05 UTC`` (the build time on the system page)."""
    utc = value.astimezone(dt.UTC) if value.tzinfo else value
    return f"{format_date(utc.date())}, {utc.hour:02d}:{utc.minute:02d} UTC"


def local_time(value: dt.datetime) -> dt.datetime:
    """``value`` in Belgian time (Europe/Brussels); UTC if the zone data is missing."""
    utc = value if value.tzinfo else value.replace(tzinfo=dt.UTC)
    try:
        return utc.astimezone(ZoneInfo("Europe/Brussels"))
    except ZoneInfoNotFoundError:  # pragma: no cover - only without system tz data
        return utc.astimezone(dt.UTC)


def format_datetime_short(value: dt.datetime) -> str:
    """``3 dec. 18:10``, Belgian time (the status chip in the header)."""
    t = local_time(value)
    return f"{t.day} {MONTHS_SHORT[t.month - 1]} {t.hour:02d}:{t.minute:02d}"


def format_datetime_local(value: dt.datetime) -> str:
    """``3 dec. 2026, 18:10``, Belgian time (the status chip's explanation)."""
    t = local_time(value)
    return f"{format_date(t.date())}, {t.hour:02d}:{t.minute:02d}"


# --------------------------------------------------------------------------- money


def exponent(currency: str) -> int:
    return CURRENCY_EXPONENTS.get(currency, 2)


def whole(minor: int, currency: str) -> int:
    """Minor units as whole units, rounded half away from zero (as Intl does)."""
    return round_half_away(Decimal(minor) / Decimal(10) ** exponent(currency))


def symbol(currency: str) -> str:
    return SYMBOLS.get(currency, currency)


def format_money(amount: Number, currency: str) -> str:
    """Whole units of a currency: ``€ 1.234.567`` / ``€ -2.500`` / ``CHF 98.500``.

    Identical to Intl nl-BE (which writes a hyphen-minus after the symbol)."""
    value = round_half_away(amount)
    return f"{symbol(currency)}{NBSP}{'-' if value < 0 else ''}{_digits(value)}"


def format_minor(minor: int, currency: str, *, signed: bool = False) -> str:
    """An amount in minor units. ``signed`` writes ``+€ 20.000`` / ``\u2212€ 2.500``."""
    amount = whole(minor, currency)
    if not signed:
        return format_money(amount, currency)
    if amount == 0:
        return format_money(0, currency)
    return f"{'+' if amount > 0 else MINUS}{format_money(abs(amount), currency)}"


def format_axis(minor: int, currency: str) -> str:
    """Chart axis labels: ``€ 450k``, ``€ 1,5 mln``, ``€ 800``."""
    amount = whole(minor, currency)
    sign = "-" if amount < 0 else ""
    head = f"{symbol(currency)}{NBSP}{sign}"
    if abs(amount) >= 1_000_000:
        units, tenth = divmod(abs(round_half_away(Decimal(amount) / 100_000)), 10)
        return f"{head}{units},{tenth}{NBSP}mln" if tenth else f"{head}{units}{NBSP}mln"
    if abs(amount) >= 1_000:
        return f"{head}{_digits(round_half_away(Decimal(amount) / 1000))}k"
    return f"{head}{_digits(amount)}"
