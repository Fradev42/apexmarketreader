from decimal import Decimal

import pytest

from apex_market_reader.enums import MileageUnit, RecordType, ResultStatus, TriState
from apex_market_reader.normalise import normalise_row
from apex_market_reader.normalise.schemas import NormalisationError


def _row(**overrides: str) -> dict[str, str]:
    row = {
        "auction_house": "Test House (fictitious)",
        "sale_date": "2025-04-12",
        "sale_country": "BE",
        "make": "mercedes",
        "model": "280sl",
        "model_year": "1969",
        "mileage": "61,200 miles believed",
        "currency": "GBP",
        "estimate_low": "90,000",
        "estimate_high": "110,000",
        "result_status": "Sold",
        "result_price": "£98,500",
        "price_includes_premium": "yes",
        "buyers_premium_rate": "12.5",
    }
    row.update(overrides)
    return row


def test_full_row_is_normalised() -> None:
    rec = normalise_row(_row())
    assert rec.record_type is RecordType.AUCTION_LOT
    assert (rec.make, rec.model) == ("Mercedes-Benz", "280 SL")
    assert rec.mileage_unit is MileageUnit.MI
    assert rec.estimate_low_minor == 9_000_000
    assert rec.result_price_minor == 9_850_000
    assert rec.result_status is ResultStatus.SOLD
    assert rec.price_includes_premium is TriState.YES
    assert rec.buyers_premium_rate == Decimal("12.50")
    assert rec.matching_numbers is TriState.UNKNOWN  # not stated -> unknown, not guessed


def test_unknown_columns_are_ignored() -> None:
    rec = normalise_row(_row(some_future_column="x"))
    assert rec.make == "Mercedes-Benz"


def test_missing_required_fields() -> None:
    with pytest.raises(NormalisationError, match="make is required"):
        normalise_row(_row(make=""))


def test_all_errors_are_reported_together() -> None:
    with pytest.raises(NormalisationError) as exc_info:
        normalise_row(_row(currency="XYZ", mileage="61,000", model_year="sixty-nine"))
    message = str(exc_info.value)
    assert "unknown currency" in message
    assert "no unit" in message
    assert "model_year" in message


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"estimate_low": "120,000"}, "estimate_low is higher"),
        ({"result_status": "not sold"}, "result_price given for a lot with status not_sold"),
        ({"model_year": "1700"}, "out of range"),
        ({"sale_date": "12/04/2025"}, "not an ISO date"),
        ({"auction_house": ""}, "auction_house is required"),
        ({"record_type": "rumour"}, "unknown record_type"),
    ],
)
def test_consistency_rules(overrides: dict[str, str], fragment: str) -> None:
    with pytest.raises(NormalisationError, match=fragment):
        normalise_row(_row(**overrides))


def test_listing_does_not_need_auction_house() -> None:
    rec = normalise_row(_row(record_type="listing", auction_house="", result_status=""))
    assert rec.record_type is RecordType.LISTING
    assert rec.auction_house is None


def test_unsold_lot_without_price() -> None:
    rec = normalise_row(_row(result_status="Not sold", result_price=""))
    assert rec.result_status is ResultStatus.NOT_SOLD
    assert rec.result_price_minor is None
