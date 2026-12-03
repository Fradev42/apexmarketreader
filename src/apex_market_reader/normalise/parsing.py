"""Parsers for the messy text fields found in auction results.

Each parser takes a raw string and either returns a normalised value or raises
``ValueError`` with a message that is safe to show to a user. Empty input means
"not stated" and yields ``None`` / an ``unknown`` member, never a guess.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from apex_market_reader.enums import (
    MileageQualifier,
    MileageUnit,
    RestorationStatus,
    ResultStatus,
    Steering,
    Transmission,
    TriState,
)
from apex_market_reader.normalise.aliases import collapse_ws

# ISO 4217 code -> number of minor-unit digits. Extend as new currencies show up.
CURRENCY_EXPONENTS: dict[str, int] = {
    "AUD": 2,
    "CAD": 2,
    "CHF": 2,
    "DKK": 2,
    "EUR": 2,
    "GBP": 2,
    "HKD": 2,
    "JPY": 0,
    "NOK": 2,
    "SEK": 2,
    "USD": 2,
}

# Symbols that identify exactly one currency. "$" is ambiguous (USD, AUD, CAD, ...),
# so it is accepted with any currency and never used to decide one.
_UNAMBIGUOUS_SYMBOLS: dict[str, str] = {"£": "GBP", "€": "EUR", "¥": "JPY"}
_AMBIGUOUS_SYMBOLS: tuple[str, ...] = ("US$", "A$", "C$", "$", "Fr.", "fr.", "kr")

_UNKNOWN_WORDS = {"", "unknown", "n/a", "na", "-", "?", "not stated", "tbc"}


def is_blank(value: str | None) -> bool:
    return value is None or collapse_ws(value).casefold() in _UNKNOWN_WORDS


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = collapse_ws(value)
    return cleaned or None


# --------------------------------------------------------------------------- currency


def parse_currency(value: str | None) -> str | None:
    if is_blank(value):
        return None
    assert value is not None
    code = value.strip().upper()
    if code in CURRENCY_EXPONENTS:
        return code
    symbol_code = _UNAMBIGUOUS_SYMBOLS.get(value.strip())
    if symbol_code:
        return symbol_code
    raise ValueError(f"unknown currency {value!r} (expected an ISO 4217 code such as EUR)")


# --------------------------------------------------------------------------- money


_AMOUNT_CHARS = re.compile(r"^[0-9][0-9 .,'\u2019\u00a0\u202f]*$")


def _parse_amount(text: str) -> Decimal:
    """Parse "1,234,567", "1.234.567", "1 234 567", "1'234'567.50", "18.500,00", ...

    Separator rule: when both "," and "." occur, the last one is the decimal separator.
    When only one kind occurs, it is a thousands separator if it repeats or is followed
    by exactly three digits; otherwise it is the decimal separator.
    """
    if not _AMOUNT_CHARS.match(text):
        raise ValueError(f"cannot read an amount from {text!r}")
    compact = re.sub(r"[ '\u2019\u00a0\u202f]", "", text)
    has_comma, has_dot = "," in compact, "." in compact
    if has_comma and has_dot:
        decimal_sep = "," if compact.rfind(",") > compact.rfind(".") else "."
        thousands_sep = "." if decimal_sep == "," else ","
        compact = compact.replace(thousands_sep, "").replace(decimal_sep, ".")
    elif has_comma or has_dot:
        sep = "," if has_comma else "."
        parts = compact.split(sep)
        if len(parts) > 2 or len(parts[-1]) == 3:
            if any(len(p) != 3 for p in parts[1:]):
                raise ValueError(f"inconsistent thousands separators in {text!r}")
            compact = "".join(parts)
        else:
            compact = compact.replace(sep, ".")
    try:
        return Decimal(compact)
    except InvalidOperation as exc:  # pragma: no cover - guarded by the regex
        raise ValueError(f"cannot read an amount from {text!r}") from exc


def parse_money(value: str | None, currency: str | None) -> int | None:
    """Return the amount in integer minor units of ``currency`` (e.g. cents)."""
    if is_blank(value):
        return None
    assert value is not None
    if currency is None:
        raise ValueError(f"amount {value!r} given without a currency")
    text = collapse_ws(value)

    # Strip a leading/trailing currency code or symbol, checking it agrees with `currency`.
    for symbol, code in _UNAMBIGUOUS_SYMBOLS.items():
        if symbol in text:
            if code != currency:
                raise ValueError(f"amount {value!r} is in {code}, but currency is {currency}")
            text = text.replace(symbol, "")
    for code in CURRENCY_EXPONENTS:
        if re.search(rf"\b{code}\b", text, flags=re.IGNORECASE):
            if code != currency:
                raise ValueError(f"amount {value!r} is in {code}, but currency is {currency}")
            text = re.sub(rf"\b{code}\b", "", text, flags=re.IGNORECASE)
    for symbol in _AMBIGUOUS_SYMBOLS:
        text = text.replace(symbol, "")
    text = text.strip()

    amount = _parse_amount(text)
    exponent = CURRENCY_EXPONENTS[currency]
    minor = amount * (10**exponent)
    if minor != minor.to_integral_value():
        raise ValueError(f"amount {value!r} has more decimals than {currency} allows")
    return int(minor)


# --------------------------------------------------------------------------- mileage


@dataclass(frozen=True)
class Mileage:
    value: int | None
    unit: MileageUnit | None
    qualifier: MileageQualifier


_UNIT_WORDS: dict[str, MileageUnit] = {
    "km": MileageUnit.KM,
    "kms": MileageUnit.KM,
    "kilometres": MileageUnit.KM,
    "kilometers": MileageUnit.KM,
    "mi": MileageUnit.MI,
    "mile": MileageUnit.MI,
    "miles": MileageUnit.MI,
}

_QUALIFIER_WORDS: dict[str, MileageQualifier] = {
    "indicated": MileageQualifier.INDICATED,
    "showing": MileageQualifier.INDICATED,
    "displayed": MileageQualifier.INDICATED,
    "believed": MileageQualifier.BELIEVED,
    "warranted": MileageQualifier.WARRANTED,
    "certified": MileageQualifier.WARRANTED,
    "unknown": MileageQualifier.UNKNOWN,
    "unwarranted": MileageQualifier.UNKNOWN,
    "tmu": MileageQualifier.UNKNOWN,  # "true mileage unknown"
}


def parse_mileage_unit(value: str | None) -> MileageUnit | None:
    if is_blank(value):
        return None
    assert value is not None
    unit = _UNIT_WORDS.get(value.strip().casefold())
    if unit is None:
        raise ValueError(f"unknown mileage unit {value!r} (expected km or mi)")
    return unit


def parse_mileage_qualifier(value: str | None) -> MileageQualifier | None:
    if is_blank(value):
        return None
    assert value is not None
    qualifier = _QUALIFIER_WORDS.get(
        collapse_ws(value).casefold().replace("believed genuine", "believed")
    )
    if qualifier is None:
        raise ValueError(f"unknown mileage qualifier {value!r}")
    return qualifier


_MILEAGE_NUMBER = re.compile(r"\d[\d,.' \u2019\u00a0\u202f]*\d|\d")


def parse_mileage(
    value: str | None, unit: str | None = None, qualifier: str | None = None
) -> Mileage:
    """Parse e.g. ("48,500 km", None, None) or ("31500", "miles", "believed").

    The unit and qualifier may sit in their own columns or inside the text. If both
    are given they must agree. A number without a unit is rejected: guessing km vs
    miles would silently corrupt the data. No qualifier means ``unknown``.
    """
    column_unit = parse_mileage_unit(unit)
    column_qualifier = parse_mileage_qualifier(qualifier)
    if is_blank(value):
        return Mileage(None, column_unit, column_qualifier or MileageQualifier.UNKNOWN)
    assert value is not None

    # "believed genuine" is a common way to write "believed".
    text = collapse_ws(value).casefold().replace("believed genuine", "believed")
    words = re.findall(r"[a-z]+", text)
    text_units = {_UNIT_WORDS[w] for w in words if w in _UNIT_WORDS}
    text_qualifiers = {_QUALIFIER_WORDS[w] for w in words if w in _QUALIFIER_WORDS}
    unknown_words = [
        w
        for w in words
        if w not in _UNIT_WORDS and w not in _QUALIFIER_WORDS and w not in {"c", "ca", "approx"}
    ]
    if unknown_words:
        raise ValueError(f"cannot read mileage {value!r}")
    if len(text_units) > 1 or len(text_qualifiers) > 1:
        raise ValueError(f"mileage {value!r} is ambiguous")

    text_unit = next(iter(text_units), None)
    if text_unit and column_unit and text_unit != column_unit:
        raise ValueError(f"mileage {value!r} contradicts unit column {unit!r}")
    text_qualifier = next(iter(text_qualifiers), None)
    if text_qualifier and column_qualifier and text_qualifier != column_qualifier:
        raise ValueError(f"mileage {value!r} contradicts qualifier column {qualifier!r}")

    numbers = _MILEAGE_NUMBER.findall(text)
    resolved_unit = text_unit or column_unit
    resolved_qualifier = text_qualifier or column_qualifier or MileageQualifier.UNKNOWN
    if not numbers:
        # e.g. "unknown" / "TMU": no reading, but the qualifier is still informative.
        return Mileage(None, resolved_unit, resolved_qualifier)
    if len(numbers) > 1:
        raise ValueError(f"mileage {value!r} contains more than one number")
    if resolved_unit is None:
        raise ValueError(f"mileage {value!r} has no unit (km or mi)")
    amount = _parse_amount(numbers[0])
    if amount != amount.to_integral_value():
        raise ValueError(f"mileage {value!r} is not a whole number")
    return Mileage(int(amount), resolved_unit, resolved_qualifier)


# --------------------------------------------------------------------------- vocabularies


_STATUS_WORDS: dict[str, ResultStatus] = {
    "sold": ResultStatus.SOLD,
    "not sold": ResultStatus.NOT_SOLD,
    "not_sold": ResultStatus.NOT_SOLD,
    "unsold": ResultStatus.NOT_SOLD,
    "no sale": ResultStatus.NOT_SOLD,
    "passed": ResultStatus.NOT_SOLD,
    "bought in": ResultStatus.NOT_SOLD,
    "withdrawn": ResultStatus.WITHDRAWN,
    "sold after sale": ResultStatus.SOLD_AFTER_SALE,
    "sold_after_sale": ResultStatus.SOLD_AFTER_SALE,
    "sold after auction": ResultStatus.SOLD_AFTER_SALE,
    "post-sale": ResultStatus.SOLD_AFTER_SALE,
    "post sale": ResultStatus.SOLD_AFTER_SALE,
    # Not sold; the price given is the highest bid, not a sale price (see is_high_bid).
    "bid to": ResultStatus.NOT_SOLD,
    "high bid": ResultStatus.NOT_SOLD,
    "highest bid": ResultStatus.NOT_SOLD,
}
_HIGH_BID_WORDS = frozenset({"bid to", "high bid", "highest bid"})


def is_high_bid(value: str | None) -> bool:
    """True for "bid to" and its synonyms: the lot did not sell, the price is the high bid."""
    return not is_blank(value) and collapse_ws(value or "").casefold() in _HIGH_BID_WORDS


def parse_result_status(value: str | None) -> ResultStatus:
    if is_blank(value):
        return ResultStatus.UNKNOWN
    assert value is not None
    status = _STATUS_WORDS.get(collapse_ws(value).casefold())
    if status is None:
        raise ValueError(f"unknown result status {value!r}")
    return status


_TRI_WORDS: dict[str, TriState] = {
    "yes": TriState.YES,
    "y": TriState.YES,
    "true": TriState.YES,
    "1": TriState.YES,
    "no": TriState.NO,
    "n": TriState.NO,
    "false": TriState.NO,
    "0": TriState.NO,
}


def parse_tristate(value: str | None, field: str) -> TriState:
    if is_blank(value):
        return TriState.UNKNOWN
    assert value is not None
    result = _TRI_WORDS.get(value.strip().casefold())
    if result is None:
        raise ValueError(f"{field}: expected yes/no/unknown, got {value!r}")
    return result


_RESTORATION_WORDS: dict[str, RestorationStatus] = {
    "original": RestorationStatus.ORIGINAL,
    "unrestored": RestorationStatus.ORIGINAL,
    "original/unrestored": RestorationStatus.ORIGINAL,
    "partially restored": RestorationStatus.PARTIALLY_RESTORED,
    "partial restoration": RestorationStatus.PARTIALLY_RESTORED,
    "fully restored": RestorationStatus.FULLY_RESTORED,
    "full restoration": RestorationStatus.FULLY_RESTORED,
    "restored": RestorationStatus.FULLY_RESTORED,
    "restomod": RestorationStatus.RESTOMOD,
    "resto-mod": RestorationStatus.RESTOMOD,
    "modified": RestorationStatus.RESTOMOD,
    "concours": RestorationStatus.CONCOURS,
    "project": RestorationStatus.PROJECT,
}


def parse_restoration_status(value: str | None) -> RestorationStatus:
    if is_blank(value):
        return RestorationStatus.UNKNOWN
    assert value is not None
    key = collapse_ws(value).casefold().replace("_", " ")
    result = _RESTORATION_WORDS.get(key)
    if result is None:
        raise ValueError(f"unknown restoration status {value!r}")
    return result


def parse_steering(value: str | None) -> Steering:
    if is_blank(value):
        return Steering.UNKNOWN
    assert value is not None
    key = value.strip().casefold()
    if key in {"lhd", "left", "left-hand drive", "left hand drive"}:
        return Steering.LHD
    if key in {"rhd", "right", "right-hand drive", "right hand drive"}:
        return Steering.RHD
    raise ValueError(f"unknown steering {value!r} (expected LHD or RHD)")


def parse_transmission(value: str | None) -> Transmission:
    if is_blank(value):
        return Transmission.UNKNOWN
    assert value is not None
    key = collapse_ws(value).casefold().replace("_", " ").replace("-", " ")
    if "semi" in key or key in {"dct", "pdk", "smg", "f1", "sequential"}:
        return Transmission.SEMI_AUTOMATIC
    if "manual" in key:
        return Transmission.MANUAL
    if "auto" in key:
        return Transmission.AUTOMATIC
    raise ValueError(f"unknown transmission {value!r}")


_COUNTRY_NAMES: dict[str, str] = {
    "uk": "GB",
    "united kingdom": "GB",
    "great britain": "GB",
    "england": "GB",
    "belgium": "BE",
    "belgië": "BE",
    "belgique": "BE",
    "france": "FR",
    "germany": "DE",
    "deutschland": "DE",
    "italy": "IT",
    "monaco": "MC",
    "netherlands": "NL",
    "switzerland": "CH",
    "usa": "US",
    "united states": "US",
}


def parse_country(value: str | None) -> str | None:
    """Return an ISO 3166-1 alpha-2 code."""
    if is_blank(value):
        return None
    assert value is not None
    key = collapse_ws(value).casefold()
    if key in _COUNTRY_NAMES:
        return _COUNTRY_NAMES[key]
    if re.fullmatch(r"[a-z]{2}", key):
        return key.upper()
    raise ValueError(f"unknown country {value!r} (use an ISO 3166-1 alpha-2 code such as BE)")


def parse_int(value: str | None, field: str) -> int | None:
    if is_blank(value):
        return None
    assert value is not None
    text = value.strip()
    if not re.fullmatch(r"\d+", text):
        raise ValueError(f"{field}: expected a whole number, got {value!r}")
    return int(text)


def parse_percent(value: str | None, field: str) -> Decimal | None:
    if is_blank(value):
        return None
    assert value is not None
    text = value.strip().rstrip("%").strip().replace(",", ".")
    try:
        rate = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{field}: expected a percentage, got {value!r}") from exc
    if not (0 <= rate < 100):
        raise ValueError(f"{field}: {value!r} is out of range")
    return rate.quantize(Decimal("0.01"))
