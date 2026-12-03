"""Pydantic model that turns one raw row (column -> string) into a normalised record."""

import datetime as dt
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from apex_market_reader.enums import (
    MileageQualifier,
    MileageUnit,
    RecordType,
    RestorationStatus,
    ResultStatus,
    Steering,
    Transmission,
    TriState,
)
from apex_market_reader.normalise import parsing as p
from apex_market_reader.normalise.aliases import normalise_make, normalise_model

# The documented CSV column set (see docs/csv-import.md). Order is the recommended order.
CSV_COLUMNS: tuple[str, ...] = (
    "source_record_id",
    "record_type",
    "auction_house",
    "sale_name",
    "sale_date",
    "sale_city",
    "sale_country",
    "lot_number",
    "lot_url",
    "make",
    "model",
    "variant",
    "body_style",
    "model_year",
    "first_registration_year",
    "chassis_number",
    "engine_number",
    "mileage",
    "mileage_unit",
    "mileage_qualifier",
    "currency",
    "estimate_low",
    "estimate_high",
    "result_status",
    "result_price",
    "price_includes_premium",
    "buyers_premium_rate",
    "matching_numbers",
    "restoration_status",
    "condition_notes",
    "colour_exterior",
    "colour_interior",
    "steering",
    "transmission",
    "number_of_owners",
    "provenance_notes",
    "documentation_notes",
)
REQUIRED_COLUMNS: tuple[str, ...] = ("make", "model")

EARLIEST_YEAR = 1885

_PRICED_STATUSES = {ResultStatus.SOLD, ResultStatus.SOLD_AFTER_SALE, ResultStatus.UNKNOWN}


class NormalisationError(ValueError):
    """A row could not be normalised. ``str(err)`` is a user-facing reason."""


class NormalisedRecord(BaseModel):
    """A validated record from a CSV row, ready to store in ``observations``.

    Build one from a raw row with :func:`normalise_row`. Fields mirror ``Observation``
    columns.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    record_type: RecordType = RecordType.AUCTION_LOT
    source_record_id: str | None = None

    auction_house: str | None = None
    sale_name: str | None = None
    sale_date: dt.date | None = None
    sale_city: str | None = None
    sale_country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    lot_number: str | None = None
    lot_url: str | None = None

    make: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=150)
    variant: str | None = None
    body_style: str | None = None
    model_year: int | None = None
    first_registration_year: int | None = None
    chassis_number: str | None = None
    engine_number: str | None = None

    mileage_value: int | None = Field(default=None, ge=0)
    mileage_unit: MileageUnit | None = None
    mileage_qualifier: MileageQualifier = MileageQualifier.UNKNOWN

    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    estimate_low_minor: int | None = Field(default=None, ge=0)
    estimate_high_minor: int | None = Field(default=None, ge=0)
    result_status: ResultStatus = ResultStatus.UNKNOWN
    result_price_minor: int | None = Field(default=None, ge=0)
    # "bid to": not sold, and result_price is the highest bid rather than a sale price.
    result_is_high_bid: bool = False
    price_includes_premium: TriState = TriState.UNKNOWN
    buyers_premium_rate: Decimal | None = None

    matching_numbers: TriState = TriState.UNKNOWN
    restoration_status: RestorationStatus = RestorationStatus.UNKNOWN
    condition_notes: str | None = None
    colour_exterior: str | None = None
    colour_interior: str | None = None
    steering: Steering = Steering.UNKNOWN
    transmission: Transmission = Transmission.UNKNOWN

    number_of_owners: int | None = Field(default=None, ge=0)
    provenance_notes: str | None = None
    documentation_notes: str | None = None

    @classmethod
    def from_raw(cls, row: Mapping[str, str | None]) -> Self:
        """Parse a raw row (CSV column -> string) and validate the result.

        All field problems are collected so one failed row reports every reason at once.
        Raises ``ValueError`` (parsing) or ``pydantic.ValidationError`` (validation).
        """
        errors: list[str] = []
        out: dict[str, Any] = {}

        def put(field: str, fn: Callable[[], Any]) -> None:
            try:
                out[field] = fn()
            except ValueError as exc:
                errors.append(str(exc))

        def col(name: str) -> str | None:
            return row.get(name)

        for name in REQUIRED_COLUMNS:
            if p.is_blank(col(name)):
                errors.append(f"{name} is required")

        put("record_type", lambda: _parse_record_type(col("record_type")))
        for name in (
            "source_record_id",
            "auction_house",
            "sale_name",
            "sale_city",
            "lot_number",
            "lot_url",
            "variant",
            "body_style",
            "condition_notes",
            "colour_exterior",
            "colour_interior",
            "provenance_notes",
            "documentation_notes",
        ):
            out[name] = p.clean_text(col(name))
        for name in ("chassis_number", "engine_number"):
            out[name] = None if p.is_blank(col(name)) else p.clean_text(col(name))

        put("sale_date", lambda: _parse_date(col("sale_date")))
        put("sale_country", lambda: p.parse_country(col("sale_country")))

        if not p.is_blank(col("make")) and not p.is_blank(col("model")):
            make = normalise_make(col("make") or "")
            out["make"] = make
            out["model"] = normalise_model(make, col("model") or "")
        put("model_year", lambda: p.parse_int(col("model_year"), "model_year"))
        put(
            "first_registration_year",
            lambda: p.parse_int(col("first_registration_year"), "first_registration_year"),
        )

        try:
            mileage = p.parse_mileage(col("mileage"), col("mileage_unit"), col("mileage_qualifier"))
            out["mileage_value"] = mileage.value
            out["mileage_unit"] = mileage.unit
            out["mileage_qualifier"] = mileage.qualifier
        except ValueError as exc:
            errors.append(str(exc))

        currency: str | None = None
        try:
            currency = p.parse_currency(col("currency"))
            out["currency"] = currency
        except ValueError as exc:
            errors.append(str(exc))
        else:
            for raw_name, field in (
                ("estimate_low", "estimate_low_minor"),
                ("estimate_high", "estimate_high_minor"),
                ("result_price", "result_price_minor"),
            ):
                put(field, lambda raw_name=raw_name: p.parse_money(col(raw_name), currency))

        put("result_status", lambda: p.parse_result_status(col("result_status")))
        out["result_is_high_bid"] = p.is_high_bid(col("result_status"))
        put(
            "price_includes_premium",
            lambda: p.parse_tristate(col("price_includes_premium"), "price_includes_premium"),
        )
        put(
            "buyers_premium_rate",
            lambda: p.parse_percent(col("buyers_premium_rate"), "buyers_premium_rate"),
        )
        put(
            "matching_numbers",
            lambda: p.parse_tristate(col("matching_numbers"), "matching_numbers"),
        )
        put("restoration_status", lambda: p.parse_restoration_status(col("restoration_status")))
        put("steering", lambda: p.parse_steering(col("steering")))
        put("transmission", lambda: p.parse_transmission(col("transmission")))
        put("number_of_owners", lambda: p.parse_int(col("number_of_owners"), "number_of_owners"))

        if errors:
            raise ValueError("; ".join(errors))
        return cls.model_validate(out)

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        errors: list[str] = []
        latest_year = dt.date.today().year + 1
        for name in ("model_year", "first_registration_year"):
            year = getattr(self, name)
            if year is not None and not (EARLIEST_YEAR <= year <= latest_year):
                errors.append(f"{name} {year} is out of range")
        if (
            self.estimate_low_minor is not None
            and self.estimate_high_minor is not None
            and self.estimate_low_minor > self.estimate_high_minor
        ):
            errors.append("estimate_low is higher than estimate_high")
        if (
            self.result_price_minor is not None
            and self.result_status not in _PRICED_STATUSES
            and not self.result_is_high_bid
        ):
            errors.append(f"result_price given for a lot with status {self.result_status.value}")
        if self.record_type is RecordType.AUCTION_LOT and self.auction_house is None:
            errors.append("auction_house is required for an auction_lot")
        if errors:
            raise ValueError("; ".join(errors))
        return self


def _parse_record_type(value: str | None) -> RecordType:
    if p.is_blank(value):
        return RecordType.AUCTION_LOT
    assert value is not None
    try:
        return RecordType(value.strip().casefold())
    except ValueError as exc:
        raise ValueError(f"unknown record_type {value!r}") from exc


def _parse_date(value: str | None) -> dt.date | None:
    if p.is_blank(value):
        return None
    assert value is not None
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(f"sale_date {value!r} is not an ISO date (YYYY-MM-DD)") from exc


def _format_validation_error(exc: ValidationError) -> str:
    messages = []
    for err in exc.errors():
        msg = err["msg"].removeprefix("Value error, ")
        loc = ".".join(str(part) for part in err["loc"])
        messages.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(messages)


def normalise_row(row: Mapping[str, str | None]) -> NormalisedRecord:
    """Validate and normalise one raw row. Raises :class:`NormalisationError`."""
    try:
        return NormalisedRecord.from_raw(row)
    except ValidationError as exc:
        raise NormalisationError(_format_validation_error(exc)) from exc
    except ValueError as exc:
        raise NormalisationError(str(exc)) from exc
