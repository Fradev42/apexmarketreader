"""Pydantic schemas mirroring ``observations`` and ``observation_attributes``.

Every connector (CSV, auction pages, listings, registers, APEX's own inspections) builds
an :class:`ObservationIn` and hands it to the store. The schema enforces the same rules
as the database constraints, so a bad record is rejected before it reaches Postgres:
known vocabularies, non-negative amounts, an amount needs a currency, ISO codes, and
attribute values of the right type for their key.

No personal data: there are no fields for seller, bidder or owner names or contacts,
and ``extra="forbid"`` keeps a connector from slipping them in.
"""

import datetime as dt
from decimal import Decimal
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from apex_market_reader.enums import (
    Assessor,
    AttributeKey,
    AttributeMethod,
    Channel,
    MileageQualifier,
    MileageUnit,
    PriceType,
    RecordType,
    ReserveStatus,
    RestorationStatus,
    ResultStatus,
    Steering,
    Transmission,
    TriState,
)

Amount = Annotated[int, Field(ge=0)]  # minor units (cents)
Count = Annotated[int, Field(ge=0)]

_BOOL_KEYS = {
    AttributeKey.MATCHING_NUMBERS,
    AttributeKey.ORIGINAL_PAINT,
    AttributeKey.RESTORED,
    AttributeKey.MODIFIED,
    AttributeKey.ENGINE_SWAP,
    AttributeKey.DOCUMENTED_HISTORY,
    AttributeKey.CERTIFICATE,
    AttributeKey.RACE_HISTORY,
}
RESTORATION_LEVELS = ("partial", "full", "restomod")
CONDITION_CLASSES = range(1, 5)  # 1 = best ... 4 = poorest


def _check_value(key: AttributeKey, value: Any) -> None:
    """Raise ValueError when ``value`` is not the type ``key`` needs."""
    is_int = isinstance(value, int) and not isinstance(value, bool)
    if key in _BOOL_KEYS:
        ok, need = isinstance(value, bool), "true or false"
    elif key is AttributeKey.RESTORATION_YEAR:
        ok, need = is_int and 1880 <= value <= 2100, "a year (1880-2100)"
    elif key is AttributeKey.OWNERS_COUNT:
        ok, need = is_int and value >= 0, "a whole number >= 0"
    elif key is AttributeKey.CONDITION_CLASS:
        ok, need = is_int and value in CONDITION_CLASSES, "a whole number from 1 to 4"
    elif key is AttributeKey.RESTORATION_LEVEL:
        ok, need = value in RESTORATION_LEVELS, f"one of {', '.join(RESTORATION_LEVELS)}"
    elif key is AttributeKey.RESTORATION_BY:
        ok, need = isinstance(value, str) and value.strip() != "", "a workshop name"
    else:  # pragma: no cover - every key is handled above
        ok, need = True, ""
    if not ok:
        raise ValueError(f"{key.value} must be {need}, got {value!r}")


class ObservationAttributeIn(BaseModel):
    """One assessed fact about the car, with how it was found and how sure we are.

    ``restoration_by`` names a workshop, never a private person.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: AttributeKey
    value: bool | int | str
    method: AttributeMethod
    confidence: Decimal = Field(ge=0, le=1, max_digits=4, decimal_places=3)
    assessor: Assessor | None = None

    @model_validator(mode="after")
    def _value_fits_key(self) -> Self:
        _check_value(self.key, self.value)
        return self


class ObservationIn(BaseModel):
    """One observation: an auction lot, a listing or a private sale, sold or not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # identity and lineage
    record_type: RecordType = RecordType.AUCTION_LOT
    channel: Channel | None = None
    lot_or_listing_id: str | None = Field(default=None, max_length=200)
    first_seen_at: dt.datetime | None = None
    last_seen_at: dt.datetime | None = None

    # where and when
    venue: str | None = Field(default=None, max_length=200)
    sale_name: str | None = None
    event_date: dt.date | None = None
    sale_city: str | None = None
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    lot_number: str | None = None
    lot_url: str | None = None

    # the car as reported
    make: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=150)
    variant: str | None = None
    body_style: str | None = None
    model_year: int | None = Field(default=None, ge=1880, le=2100)
    first_registration_year: int | None = Field(default=None, ge=1880, le=2100)
    chassis_number: str | None = None
    engine_number: str | None = None

    # mileage
    mileage_value: int | None = Field(default=None, ge=0)
    mileage_unit: MileageUnit | None = None
    mileage_qualifier: MileageQualifier = MileageQualifier.UNKNOWN
    mileage_tmu: bool | None = None

    # result and price
    status: ResultStatus = ResultStatus.UNKNOWN
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    estimate_low_minor: Amount | None = None
    estimate_high_minor: Amount | None = None
    price_amount_minor: Amount | None = None
    price_type: PriceType | None = None
    buyer_premium_included: bool | None = None
    buyers_premium_rate: Decimal | None = Field(default=None, ge=0, le=100)
    reserve_status: ReserveStatus | None = None

    # market signals
    bid_count: Count | None = None
    watcher_count: Count | None = None
    view_count: Count | None = None
    comment_count: Count | None = None

    # structured condition fields (as stated by the source)
    matching_numbers: TriState = TriState.UNKNOWN
    restoration_status: RestorationStatus = RestorationStatus.UNKNOWN
    condition_notes: str | None = None
    colour_exterior: str | None = None
    colour_interior: str | None = None
    steering: Steering = Steering.UNKNOWN
    transmission: Transmission = Transmission.UNKNOWN
    number_of_owners: Count | None = None
    provenance_notes: str | None = None
    documentation_notes: str | None = None

    attributes: list[ObservationAttributeIn] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        problems: list[str] = []
        lo, hi = self.estimate_low_minor, self.estimate_high_minor
        if lo is not None and hi is not None and lo > hi:
            problems.append("estimate_low_minor is above estimate_high_minor")
        has_money = any(v is not None for v in (lo, hi, self.price_amount_minor))
        if has_money and self.currency is None:
            problems.append("an amount needs a currency")
        if self.mileage_value is not None and self.mileage_unit is None:
            problems.append("mileage_value needs mileage_unit")
        if (
            self.first_seen_at is not None
            and self.last_seen_at is not None
            and self.first_seen_at > self.last_seen_at
        ):
            problems.append("first_seen_at is after last_seen_at")
        keys = [(a.key, a.method) for a in self.attributes]
        if len(set(keys)) != len(keys):
            problems.append("an attribute key is given twice for the same method")
        if problems:
            raise ValueError("; ".join(problems))
        return self
