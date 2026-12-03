from decimal import Decimal

import pytest

from apex_market_reader.enums import (
    MileageQualifier,
    MileageUnit,
    RestorationStatus,
    ResultStatus,
    Steering,
    Transmission,
    TriState,
)
from apex_market_reader.normalise import parsing as p
from apex_market_reader.normalise.aliases import normalise_make, normalise_model

# --------------------------------------------------------------------------- money


@pytest.mark.parametrize(
    ("raw", "currency", "expected"),
    [
        ("98,500", "GBP", 9_850_000),
        ("£98,500", "GBP", 9_850_000),
        ("£ 98,500.50", "GBP", 9_850_050),
        ("1,234,567", "USD", 123_456_700),
        ("$96,800", "USD", 9_680_000),
        ("US$ 96,800", "USD", 9_680_000),
        ("18.500", "EUR", 1_850_000),
        ("€ 621.000", "EUR", 62_100_000),
        ("18.500,25", "EUR", 1_850_025),
        ("1 234 567", "EUR", 123_456_700),
        ("CHF 145'000", "CHF", 14_500_000),
        ("71\u2019300", "CHF", 7_130_000),  # typographic apostrophe
        ("12.5", "EUR", 1_250),
        ("1500000", "JPY", 1_500_000),
        ("0", "EUR", 0),
    ],
)
def test_parse_money(raw: str, currency: str, expected: int) -> None:
    assert p.parse_money(raw, currency) == expected


@pytest.mark.parametrize("raw", [None, "", "  ", "unknown", "n/a"])
def test_parse_money_blank_is_none(raw: str | None) -> None:
    assert p.parse_money(raw, "EUR") is None


@pytest.mark.parametrize(
    ("raw", "currency", "fragment"),
    [
        ("about thirty thousand", "EUR", "cannot read"),
        ("£10,000", "EUR", "is in GBP"),
        ("CHF 10'000", "EUR", "is in CHF"),
        ("10,000", None, "without a currency"),
        ("12.345", "JPY", None),  # thousands separator: fine, 12345
        ("12.5", "JPY", "more decimals"),
        ("1,23,456", "EUR", "inconsistent"),
        ("-5,000", "EUR", "cannot read"),
    ],
)
def test_parse_money_errors(raw: str, currency: str | None, fragment: str | None) -> None:
    if fragment is None:
        assert p.parse_money(raw, currency) == 12_345
        return
    with pytest.raises(ValueError, match=fragment):
        p.parse_money(raw, currency)


def test_money_returns_int_not_float() -> None:
    value = p.parse_money("0.10", "EUR")
    assert value == 10
    assert type(value) is int


@pytest.mark.parametrize(
    ("raw", "expected"), [("eur", "EUR"), (" GBP ", "GBP"), ("£", "GBP"), ("€", "EUR"), ("", None)]
)
def test_parse_currency(raw: str, expected: str | None) -> None:
    assert p.parse_currency(raw) == expected


def test_parse_currency_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="unknown currency"):
        p.parse_currency("XYZ")


# --------------------------------------------------------------------------- mileage


@pytest.mark.parametrize(
    ("value", "unit", "qualifier", "expected"),
    [
        ("89,500 km", None, None, (89_500, MileageUnit.KM, MileageQualifier.UNKNOWN)),
        ("89,500 km", None, "indicated", (89_500, MileageUnit.KM, MileageQualifier.INDICATED)),
        ("61,200 miles believed", None, None, (61_200, MileageUnit.MI, MileageQualifier.BELIEVED)),
        ("believed 12,400 miles", None, None, (12_400, MileageUnit.MI, MileageQualifier.BELIEVED)),
        ("38,900", "miles", "believed", (38_900, MileageUnit.MI, MileageQualifier.BELIEVED)),
        ("12.400", "km", None, (12_400, MileageUnit.KM, MileageQualifier.UNKNOWN)),
        ("74'000 km warranted", None, None, (74_000, MileageUnit.KM, MileageQualifier.WARRANTED)),
        ("c. 1,250 mi", None, None, (1_250, MileageUnit.MI, MileageQualifier.UNKNOWN)),
        ("0 km", None, None, (0, MileageUnit.KM, MileageQualifier.UNKNOWN)),
        ("", None, None, (None, None, MileageQualifier.UNKNOWN)),
        ("unknown", None, None, (None, None, MileageQualifier.UNKNOWN)),
        ("TMU", None, None, (None, None, MileageQualifier.UNKNOWN)),
        ("", None, "believed", (None, None, MileageQualifier.BELIEVED)),
    ],
)
def test_parse_mileage(
    value: str,
    unit: str | None,
    qualifier: str | None,
    expected: tuple[int | None, MileageUnit | None, MileageQualifier],
) -> None:
    m = p.parse_mileage(value, unit, qualifier)
    assert (m.value, m.unit, m.qualifier) == expected


@pytest.mark.parametrize(
    ("value", "unit", "qualifier", "fragment"),
    [
        ("61,000", None, None, "no unit"),
        ("61,000 km", "mi", None, "contradicts unit"),
        ("61,000 km believed", None, "warranted", "contradicts qualifier"),
        ("61,000 km 40,000 mi", None, None, "ambiguous"),
        ("61,000 km / 38,000", None, None, "more than one number"),
        ("lots", None, None, "cannot read"),
        ("1000", "furlongs", None, "unknown mileage unit"),
        ("1000 km", None, "probably", "unknown mileage qualifier"),
    ],
)
def test_parse_mileage_errors(
    value: str, unit: str | None, qualifier: str | None, fragment: str
) -> None:
    with pytest.raises(ValueError, match=fragment):
        p.parse_mileage(value, unit, qualifier)


# --------------------------------------------------------------------------- vocabularies


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Sold", ResultStatus.SOLD),
        ("SOLD", ResultStatus.SOLD),
        ("not sold", ResultStatus.NOT_SOLD),
        ("Unsold", ResultStatus.NOT_SOLD),
        ("no sale", ResultStatus.NOT_SOLD),
        ("Withdrawn", ResultStatus.WITHDRAWN),
        ("sold after sale", ResultStatus.SOLD_AFTER_SALE),
        ("Post-sale", ResultStatus.SOLD_AFTER_SALE),
        ("", ResultStatus.UNKNOWN),
        ("unknown", ResultStatus.UNKNOWN),
    ],
)
def test_parse_result_status(raw: str, expected: ResultStatus) -> None:
    assert p.parse_result_status(raw) == expected


def test_parse_result_status_rejects_unrecognised() -> None:
    with pytest.raises(ValueError, match="unknown result status"):
        p.parse_result_status("hammered")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("yes", TriState.YES), ("N", TriState.NO), ("", TriState.UNKNOWN), ("?", TriState.UNKNOWN)],
)
def test_parse_tristate(raw: str, expected: TriState) -> None:
    assert p.parse_tristate(raw, "matching_numbers") == expected


def test_other_vocabularies() -> None:
    assert p.parse_restoration_status("Fully Restored") is RestorationStatus.FULLY_RESTORED
    assert p.parse_restoration_status("resto-mod") is RestorationStatus.RESTOMOD
    assert p.parse_restoration_status("Concours") is RestorationStatus.CONCOURS
    assert p.parse_restoration_status(" project ") is RestorationStatus.PROJECT
    assert p.parse_restoration_status("") is RestorationStatus.UNKNOWN
    assert p.parse_steering("RHD") is Steering.RHD
    assert p.parse_transmission("5-speed manual") is Transmission.MANUAL
    assert p.parse_transmission("DCT") is Transmission.SEMI_AUTOMATIC
    assert p.parse_transmission("Automatic") is Transmission.AUTOMATIC
    assert p.parse_country("UK") == "GB"
    assert p.parse_country("be") == "BE"
    assert p.parse_percent("12.5%", "rate") == Decimal("12.50")


# --------------------------------------------------------------------------- aliases


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Mercedes", "Mercedes-Benz"),
        ("mercedes benz", "Mercedes-Benz"),
        ("MERCEDES-BENZ", "Mercedes-Benz"),
        ("vw", "Volkswagen"),
        ("bmw", "BMW"),
        ("  aston   martin ", "Aston Martin"),
        ("rolls-royce", "Rolls-Royce"),
        ("Citroen", "Citroën"),
        ("facel vega", "Facel Vega"),  # not in the list: tidy case only
        ("DeLorean", "DeLorean"),  # mixed case kept as written
    ],
)
def test_normalise_make(raw: str, expected: str) -> None:
    assert normalise_make(raw) == expected


def test_normalise_model() -> None:
    assert normalise_model("Mercedes-Benz", "300sl") == "300 SL"
    assert normalise_model("Jaguar", "E Type") == "E-Type"
    assert normalise_model("Ferrari", "  308   GTB ") == "308 GTB"
    assert normalise_model("Porsche", "300sl") == "300sl"  # aliases are per make
