"""ObservationIn / ObservationAttributeIn: what a connector may hand to the store."""

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from apex_market_reader.enums import AttributeKey, AttributeMethod, PriceType, ResultStatus
from apex_market_reader.observation_schemas import ObservationAttributeIn, ObservationIn


def _sample(**overrides: Any) -> dict[str, Any]:
    """A fictitious observation with attributes; no real prices."""
    data: dict[str, Any] = {
        "record_type": "auction_lot",
        "channel": "auction",
        "lot_or_listing_id": "LOT-0001",
        "venue": "Example auction (fictitious)",
        "event_date": "2026-05-01",
        "country": "BE",
        "make": "Porsche",
        "model": "911",
        "variant": "Carrera 3.2",
        "model_year": 1987,
        "mileage_value": 98_000,
        "mileage_unit": "km",
        "status": "sold",
        "currency": "EUR",
        "estimate_low_minor": 100_00,
        "estimate_high_minor": 200_00,
        "price_amount_minor": 150_00,
        "price_type": "hammer_incl_premium",
        "buyer_premium_included": True,
        "bid_count": 12,
        "attributes": [
            {"key": "matching_numbers", "value": True, "method": "structured_field",
             "confidence": "0.9", "assessor": "source"},
            {"key": "restoration_level", "value": "partial", "method": "text_extraction_llm",
             "confidence": 0.6},
            {"key": "condition_class", "value": 2, "method": "manual_inspection",
             "confidence": 1, "assessor": "apex"},
        ],
    }  # fmt: skip
    data.update(overrides)
    return data


def test_valid_sample_with_attributes() -> None:
    obs = ObservationIn.model_validate(_sample())
    assert obs.status is ResultStatus.SOLD
    assert obs.price_type is PriceType.HAMMER_INCL_PREMIUM
    assert [a.key for a in obs.attributes] == [
        AttributeKey.MATCHING_NUMBERS,
        AttributeKey.RESTORATION_LEVEL,
        AttributeKey.CONDITION_CLASS,
    ]
    assert obs.attributes[0].confidence == Decimal("0.9")
    # unsold and for-sale records are valid observations too
    assert ObservationIn.model_validate(_sample(status="not_sold", price_amount_minor=None))
    assert ObservationIn.model_validate(_sample(status="for_sale", record_type="listing"))


@pytest.mark.parametrize("status", ["hammered", "SOLD", "", "sold_maybe"])
def test_invalid_status_is_rejected(status: str) -> None:
    with pytest.raises(ValidationError, match="status"):
        ObservationIn.model_validate(_sample(status=status))


@pytest.mark.parametrize(
    "field", ["price_amount_minor", "estimate_low_minor", "estimate_high_minor", "bid_count"]
)
def test_negative_amounts_are_rejected(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        ObservationIn.model_validate(_sample(**{field: -1}))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"estimate_low_minor": 300_00}, "estimate_low_minor is above"),
        ({"currency": None}, "an amount needs a currency"),
        ({"currency": "eur"}, "currency"),
        ({"country": "BEL"}, "country"),
        ({"mileage_unit": None}, "mileage_value needs mileage_unit"),
        ({"price_type": "best_offer"}, "price_type"),
        ({"seller_name": "A. Person"}, "seller_name"),  # no personal data fields
    ],
)
def test_inconsistent_observations_are_rejected(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ObservationIn.model_validate(_sample(**overrides))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("condition_class", 0),
        ("condition_class", 5),
        ("condition_class", "2"),
        ("condition_class", True),
        ("matching_numbers", "yes"),
        ("restoration_year", 1700),
        ("restoration_level", "concours"),
        ("owners_count", -1),
        ("restoration_by", " "),
    ],
)
def test_attribute_value_must_fit_its_key(key: str, value: object) -> None:
    with pytest.raises(ValidationError, match=key):
        ObservationAttributeIn(key=key, value=value, method="manual_inspection", confidence=1)


@pytest.mark.parametrize("confidence", [-0.1, 1.01])
def test_attribute_confidence_range(confidence: float) -> None:
    with pytest.raises(ValidationError, match="confidence"):
        ObservationAttributeIn(
            key=AttributeKey.MODIFIED,
            value=False,
            method=AttributeMethod.STRUCTURED_FIELD,
            confidence=confidence,
        )


def test_attribute_twice_for_the_same_method_is_rejected() -> None:
    twice = {"key": "modified", "value": False, "method": "structured_field", "confidence": 1}
    with pytest.raises(ValidationError, match="given twice"):
        ObservationIn.model_validate(_sample(attributes=[twice, twice]))
