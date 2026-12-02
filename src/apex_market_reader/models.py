"""SQLAlchemy ORM models.

Three tables:

* ``sources``          - where data comes from (an auction house, a manual file, ...).
* ``raw_records``      - every incoming row exactly as received (JSONB), deduplicated by
                         content hash per source. Never modified by normalisation.
* ``vehicle_records``  - one normalised record per raw record. Holds both auction lots and
                         (later) classified/dealer listings, distinguished by ``record_type``.
"""

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from apex_market_reader.enums import (
    MileageQualifier,
    MileageUnit,
    NormalisationStatus,
    RecordType,
    RestorationStatus,
    ResultStatus,
    SourceType,
    Steering,
    Transmission,
    TriState,
)

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def text_enum(enum_cls: type[StrEnum], name: str) -> SAEnum:
    """Store an enum as VARCHAR + CHECK constraint (not a native Postgres enum).

    Adding a value later is a plain constraint swap in a migration, instead of
    ``ALTER TYPE ... ADD VALUE`` with its transaction restrictions.
    """
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


def _now_col() -> Mapped[dt.datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    type: Mapped[SourceType] = mapped_column(text_enum(SourceType, "source_type"))
    base_url: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = _now_col()

    raw_records: Mapped[list["RawRecord"]] = relationship(back_populates="source")


class RawRecord(Base):
    __tablename__ = "raw_records"
    __table_args__ = (UniqueConstraint("source_id", "content_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="RESTRICT"))
    record_type: Mapped[RecordType] = mapped_column(text_enum(RecordType, "record_type"))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # sha256 hex of the canonical JSON of `payload`; dedupe key within a source.
    content_hash: Mapped[str] = mapped_column(String(64))
    # Where the row came from, e.g. "sample_auction_results.csv:row 7".
    origin: Mapped[str | None] = mapped_column(Text)
    imported_at: Mapped[dt.datetime] = _now_col()
    normalisation_status: Mapped[NormalisationStatus] = mapped_column(
        text_enum(NormalisationStatus, "normalisation_status"),
        default=NormalisationStatus.PENDING,
        server_default=NormalisationStatus.PENDING.value,
    )
    normalisation_error: Mapped[str | None] = mapped_column(Text)
    normalised_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    source: Mapped[Source] = relationship(back_populates="raw_records")
    vehicle_record: Mapped["VehicleRecord | None"] = relationship(back_populates="raw_record")


class VehicleRecord(Base):
    __tablename__ = "vehicle_records"
    __table_args__ = (
        CheckConstraint(
            "estimate_low_minor IS NULL OR estimate_high_minor IS NULL "
            "OR estimate_low_minor <= estimate_high_minor",
            name="estimate_range",
        ),
        CheckConstraint(
            "(estimate_low_minor IS NULL AND estimate_high_minor IS NULL "
            "AND result_price_minor IS NULL) OR currency IS NOT NULL",
            name="money_has_currency",
        ),
        CheckConstraint(
            "mileage_value IS NULL OR mileage_unit IS NOT NULL", name="mileage_has_unit"
        ),
        CheckConstraint("mileage_value IS NULL OR mileage_value >= 0", name="mileage_non_negative"),
        CheckConstraint(
            "buyers_premium_rate IS NULL OR (buyers_premium_rate >= 0 "
            "AND buyers_premium_rate < 100)",
            name="premium_rate_range",
        ),
        CheckConstraint(
            "number_of_owners IS NULL OR number_of_owners >= 0", name="owners_non_negative"
        ),
        Index("ix_vehicle_records_make_model_variant", "make", "model", "variant"),
        Index("ix_vehicle_records_model_year", "model_year"),
        Index("ix_vehicle_records_sale_date", "sale_date"),
        Index("ix_vehicle_records_source_id", "source_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    record_type: Mapped[RecordType] = mapped_column(text_enum(RecordType, "record_type"))

    # --- source & lineage -------------------------------------------------------
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="RESTRICT"))
    raw_record_id: Mapped[int] = mapped_column(
        ForeignKey("raw_records.id", ondelete="CASCADE"), unique=True
    )
    source_record_id: Mapped[str | None] = mapped_column(String(200))

    # --- auction context (null for listings) --------------------------------------
    auction_house: Mapped[str | None] = mapped_column(String(200))
    sale_name: Mapped[str | None] = mapped_column(String(300))
    sale_date: Mapped[dt.date | None] = mapped_column(Date)
    sale_city: Mapped[str | None] = mapped_column(String(120))
    sale_country: Mapped[str | None] = mapped_column(String(2))  # ISO 3166-1 alpha-2
    lot_number: Mapped[str | None] = mapped_column(String(40))
    lot_url: Mapped[str | None] = mapped_column(Text)

    # --- vehicle identity ---------------------------------------------------------
    make: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(150))
    variant: Mapped[str | None] = mapped_column(String(200))
    body_style: Mapped[str | None] = mapped_column(String(100))
    model_year: Mapped[int | None] = mapped_column(Integer)
    first_registration_year: Mapped[int | None] = mapped_column(Integer)
    chassis_number: Mapped[str | None] = mapped_column(String(100))
    engine_number: Mapped[str | None] = mapped_column(String(100))

    # --- mileage ------------------------------------------------------------------
    mileage_value: Mapped[int | None] = mapped_column(Integer)
    mileage_unit: Mapped[MileageUnit | None] = mapped_column(text_enum(MileageUnit, "mileage_unit"))
    mileage_qualifier: Mapped[MileageQualifier] = mapped_column(
        text_enum(MileageQualifier, "mileage_qualifier"),
        server_default=MileageQualifier.UNKNOWN.value,
    )

    # --- price (integer minor units + ISO 4217) -------------------------------------
    currency: Mapped[str | None] = mapped_column(String(3))
    estimate_low_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimate_high_minor: Mapped[int | None] = mapped_column(BigInteger)
    result_status: Mapped[ResultStatus] = mapped_column(
        text_enum(ResultStatus, "result_status"), server_default=ResultStatus.UNKNOWN.value
    )
    result_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_includes_premium: Mapped[TriState] = mapped_column(
        text_enum(TriState, "price_includes_premium"), server_default=TriState.UNKNOWN.value
    )
    buyers_premium_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))  # percent
    # Filled by a later FX step; null until then.
    result_price_eur_minor: Mapped[int | None] = mapped_column(BigInteger)
    fx_converted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    # --- condition & originality ----------------------------------------------------
    matching_numbers: Mapped[TriState] = mapped_column(
        text_enum(TriState, "matching_numbers"), server_default=TriState.UNKNOWN.value
    )
    restoration_status: Mapped[RestorationStatus] = mapped_column(
        text_enum(RestorationStatus, "restoration_status"),
        server_default=RestorationStatus.UNKNOWN.value,
    )
    condition_notes: Mapped[str | None] = mapped_column(Text)
    colour_exterior: Mapped[str | None] = mapped_column(String(100))
    colour_interior: Mapped[str | None] = mapped_column(String(100))
    steering: Mapped[Steering] = mapped_column(
        text_enum(Steering, "steering"), server_default=Steering.UNKNOWN.value
    )
    transmission: Mapped[Transmission] = mapped_column(
        text_enum(Transmission, "transmission"), server_default=Transmission.UNKNOWN.value
    )

    # --- history --------------------------------------------------------------------
    number_of_owners: Mapped[int | None] = mapped_column(Integer)
    provenance_notes: Mapped[str | None] = mapped_column(Text)
    documentation_notes: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[dt.datetime] = _now_col()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    source: Mapped[Source] = relationship()
    raw_record: Mapped[RawRecord] = relationship(back_populates="vehicle_record")
