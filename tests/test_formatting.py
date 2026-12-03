"""The formatting module: percentages, dates, money and exchange rates (nl-BE).

The expectations are hand-written in ``tests/fixtures/formatting_cases.json`` and shared
with the JavaScript twin (``tests/js/opmaak.test.js``), so both write the same strings.
"""

import datetime as dt
import json
from decimal import Decimal

from apex_market_reader.formatting import (
    MONTHS,
    MONTHS_SHORT,
    NNBSP,
    format_axis,
    format_date,
    format_date_long,
    format_datetime_utc,
    format_fx_rate,
    format_minor,
    format_money,
    format_month_year,
    format_number,
    format_pct,
    format_pct_change,
)
from tests.conftest import FIXTURES

CASES = json.loads((FIXTURES / "formatting_cases.json").read_text(encoding="utf-8"))
MONEY = json.loads((FIXTURES / "money_format.json").read_text(encoding="utf-8"))


def test_pct_change_is_signed_with_one_decimal() -> None:
    for value, text in CASES["pct_change"]:
        assert format_pct_change(value) == text, value
    assert format_pct_change(Decimal("15.25")) == f"+15,3{NNBSP}%"
    assert "\u2212" in format_pct_change(-1) and "-" not in format_pct_change(-1)


def test_pct_is_an_unsigned_whole_share() -> None:
    for value, text in CASES["pct"]:
        assert format_pct(value) == text, value
    for value, decimals, text in CASES["pct_decimals"]:
        assert format_pct(value, decimals=decimals) == text, value


def test_fx_rate_has_four_decimals() -> None:
    for value, text in CASES["fx_rate"]:
        assert format_fx_rate(value) == text, value
    assert format_fx_rate(Decimal("1.07365257")) == "1,0737"


def test_numbers() -> None:
    for value, text in CASES["number"]:
        assert format_number(value) == text, value


def test_all_twelve_months() -> None:
    assert len(MONTHS) == len(MONTHS_SHORT) == 12
    for iso, short, long in CASES["date"]:
        day = dt.date.fromisoformat(iso)
        assert format_date(day) == short
        assert format_date_long(day) == long
    assert format_date(None) == format_date_long(None) == ""
    assert format_month_year(dt.date(2025, 5, 1)) == "mei 2025"
    assert format_month_year(dt.date(2025, 11, 1)) == "nov. 2025"


def test_datetime_utc() -> None:
    at = dt.datetime(2026, 12, 3, 9, 5, tzinfo=dt.UTC)
    assert format_datetime_utc(at) == "3 dec. 2026, 09:05 UTC"
    cet = dt.timezone(dt.timedelta(hours=1))
    assert format_datetime_utc(dt.datetime(2026, 1, 1, 0, 30, tzinfo=cet)) == (
        "31 dec. 2025, 23:30 UTC"
    )


def test_money_matches_intl() -> None:
    for case in MONEY["format"]:
        assert format_minor(case["minor"], case["currency"]) == case["text"], case
    for case in MONEY["signed"]:
        assert format_minor(case["minor"], case["currency"], signed=True) == case["text"]
    for case in MONEY["axis"]:
        assert format_axis(case["minor"], case["currency"]) == case["text"], case
    assert format_money(1_234_567, "EUR") == "€\u00a01.234.567"
    assert format_money(Decimal("2.5"), "GBP") == "£\u00a03"  # half away from zero
    assert format_money(-2_500, "EUR") == "€\u00a0-2.500"  # as Intl writes it
    assert format_money(0, "CHF") == "CHF\u00a00"
