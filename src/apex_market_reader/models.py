"""SQLAlchemy ORM models. See ``docs/data-model.md`` for the concept behind them.

* ``sources``                - where data comes from, and on what terms.
* ``raw_documents``          - every incoming document exactly as received (a CSV row, an API
                               response, a page), deduplicated by content hash. Never
                               modified by normalisation, so parsing can be re-run.
* ``ingest_runs``            - one row per ``apex-mr ingest`` run: counts and errors.
* ``observations``           - one sighting of a car on the market: an auction lot, a
                               listing or a private sale, as the source reported it. Unsold
                               and withdrawn ones are kept.
* ``observation_attributes`` - originality/condition/history facts, each with how it was
                               obtained and a confidence.
* ``price_changes``          - asking-price history of listings.
* ``vehicles``               - one row per physical car; observations are matched to it.
* ``taxonomy_nodes``         - make > model > generation > variant > trim, with stable keys.
* ``fx_rates``, ``cpi_index``- reference data for price normalisation.
* ``clients``, ``holdings``, ``holding_valuations``, ``holding_images``,
  ``holding_advice``      - APEX clients' collections, valued like a portfolio.
* ``vehicle_valuations``     - monthly automated valuations of held cars (AutoUncle), kept
                               as history.

No personal data of sellers, bidders or owners in the market data. Client data is kept
to what the advice needs (a display name, a region, the cars); the repository and the
public preview only ever hold fictitious clients (``clients.fictitious``).
"""

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from apex_market_reader.enums import (
    AccessMethod,
    AdviceType,
    Assessor,
    AttributeKey,
    AttributeMethod,
    Channel,
    HoldingStatus,
    IdentifierType,
    IngestRunStatus,
    MileageQualifier,
    MileageUnit,
    NormalisationStatus,
    PriceType,
    RecordType,
    ReserveStatus,
    RestorationStatus,
    ResultStatus,
    SourceType,
    Steering,
    TaxonomyLevel,
    Transmission,
    TriState,
    ValuationMethod,
    VehicleDecodeStatus,
    VehicleSegment,
    VehicleValuationStatus,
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


def _updated_col() -> Mapped[dt.datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


# --------------------------------------------------------------------------- sources & raw


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    type: Mapped[SourceType] = mapped_column(text_enum(SourceType, "source_type"))
    base_url: Mapped[str | None] = mapped_column(Text)
    access_method: Mapped[AccessMethod] = mapped_column(
        text_enum(AccessMethod, "access_method"),
        default=AccessMethod.MANUAL,
        server_default=AccessMethod.MANUAL.value,
    )
    # When someone last read the site's terms / robots.txt; NULL = not checked yet.
    terms_checked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    robots_checked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    licence_notes: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = _now_col()

    raw_documents: Mapped[list["RawDocument"]] = relationship(back_populates="source")


class RawDocument(Base):
    __tablename__ = "raw_documents"
    __table_args__ = (
        CheckConstraint("content IS NOT NULL OR content_text IS NOT NULL", name="has_content"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="content_hash_sha256"),
        CheckConstraint(
            "http_status IS NULL OR http_status BETWEEN 100 AND 599", name="http_status_range"
        ),
        Index("ix_raw_documents_source_id", "source_id"),
        # Fetched documents are looked up by URL so a re-run does not fetch them again.
        Index("ix_raw_documents_source_id_url", "source_id", "url"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="RESTRICT"))
    record_type: Mapped[RecordType] = mapped_column(text_enum(RecordType, "record_type"))
    url: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[dt.datetime] = _now_col()
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    content_type: Mapped[str | None] = mapped_column(String(100))
    # Structured documents (a CSV row, an API response) go in `content`; text bodies
    # (HTML, plain text) in `content_text`. At least one is set.
    content: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    content_text: Mapped[str | None] = mapped_column(Text)
    # sha256 hex of the canonical JSON of `content` (or of `content_text`). Unique: the
    # same document is stored once, whichever source delivers it first.
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # Where the document came from in a file, e.g. "sample_auction_results.csv:row 7".
    origin: Mapped[str | None] = mapped_column(Text)
    parser_version_applied: Mapped[str | None] = mapped_column(String(40))
    normalisation_status: Mapped[NormalisationStatus] = mapped_column(
        text_enum(NormalisationStatus, "normalisation_status"),
        default=NormalisationStatus.PENDING,
        server_default=NormalisationStatus.PENDING.value,
    )
    normalisation_error: Mapped[str | None] = mapped_column(Text)
    normalised_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    source: Mapped[Source] = relationship(back_populates="raw_documents")
    observation: Mapped["Observation | None"] = relationship(back_populates="raw_document")


class IngestRun(Base):
    """One ``apex-mr ingest`` run of a source adapter (see ``sources/``).

    Dry runs are rolled back, so they leave no row. ``errors`` holds per-item failures
    as ``[{"item": ..., "reason": ...}]`` (capped); ``error`` the reason a run stopped.
    """

    __tablename__ = "ingest_runs"
    __table_args__ = (
        CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at", name="finished_after_start"
        ),
        CheckConstraint(
            "items_discovered >= 0 AND http_requests >= 0 AND cache_hits >= 0"
            " AND documents_stored >= 0 AND duplicates >= 0 AND observations_created >= 0"
            " AND observations_updated >= 0 AND items_failed >= 0",
            name="counts_non_negative",
        ),
        CheckConstraint("item_limit IS NULL OR item_limit > 0", name="item_limit_positive"),
        CheckConstraint(
            "records_matched >= 0 AND records_unmatched >= 0 AND records_skipped >= 0"
            " AND (request_budget IS NULL OR request_budget > 0)"
            " AND (requests_planned IS NULL OR requests_planned >= 0)",
            name="watchlist_counts_non_negative",
        ),
        Index("ix_ingest_runs_source_id", "source_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="RESTRICT"))
    adapter: Mapped[str] = mapped_column(String(40))  # the CLI name, e.g. "csv"
    started_at: Mapped[dt.datetime] = _now_col()
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[IngestRunStatus] = mapped_column(
        text_enum(IngestRunStatus, "status"),
        default=IngestRunStatus.RUNNING,
        server_default=IngestRunStatus.RUNNING.value,
    )
    item_limit: Mapped[int | None] = mapped_column(Integer)
    items_discovered: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    http_requests: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    cache_hits: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    documents_stored: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    duplicates: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    observations_created: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    observations_updated: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    items_failed: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    errors: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    error: Mapped[str | None] = mapped_column(Text)
    # Watchlist and request budget (migration 0007). `http_requests` is what was spent.
    watchlist_version: Mapped[int | None] = mapped_column(Integer)
    request_budget: Mapped[int | None] = mapped_column(Integer)  # NULL: no network
    requests_planned: Mapped[int | None] = mapped_column(Integer)  # NULL: no query planning
    # Watchlist queries run, [{"watchlist_id", "requests"}]; the planner reads it back to
    # see when each entry was last queried.
    queries: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    records_matched: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    records_unmatched: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    records_skipped: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))

    source: Mapped[Source] = relationship()


# --------------------------------------------------------------------------- taxonomy & cars


class TaxonomyNode(Base):
    """One level of make > model > generation > variant > trim.

    ``key`` is the stable identifier (a slug path such as
    ``porsche/911/g-series/carrera-3-2/coupe``): it is the same in every database, so
    seeds, links and later imports can refer to it; ``id`` is only a local surrogate.
    """

    __tablename__ = "taxonomy_nodes"
    __table_args__ = (
        CheckConstraint("(level = 'make') = (parent_id IS NULL)", name="make_is_root"),
        CheckConstraint("key ~ '^[a-z0-9-]+(/[a-z0-9-]+)*$'", name="key_format"),
        CheckConstraint(
            "production_start IS NULL OR production_end IS NULL "
            "OR production_start <= production_end",
            name="production_order",
        ),
        CheckConstraint("units_produced IS NULL OR units_produced >= 0", name="units_non_negative"),
        UniqueConstraint("parent_id", "name", postgresql_nulls_not_distinct=True),
        Index("ix_taxonomy_nodes_parent_id", "parent_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("taxonomy_nodes.id", ondelete="RESTRICT")
    )
    level: Mapped[TaxonomyLevel] = mapped_column(text_enum(TaxonomyLevel, "level"))
    key: Mapped[str] = mapped_column(String(300), unique=True)
    name: Mapped[str] = mapped_column(String(150))
    aliases: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'::text[]")
    )
    production_start: Mapped[int | None] = mapped_column(SmallInteger)  # year
    production_end: Mapped[int | None] = mapped_column(SmallInteger)  # year
    units_produced: Mapped[int | None] = mapped_column(Integer)
    engine: Mapped[str | None] = mapped_column(String(150))  # mainly on trims
    created_at: Mapped[dt.datetime] = _now_col()

    parent: Mapped["TaxonomyNode | None"] = relationship(remote_side=[id])


class Vehicle(Base):
    """One physical car. Observations of it are linked once they are matched."""

    __tablename__ = "vehicles"
    __table_args__ = (
        CheckConstraint(
            "build_year IS NULL OR build_year BETWEEN 1880 AND 2100", name="build_year_range"
        ),
        # Not unique: chassis numbers are only unique within a make (and sometimes not even
        # that for very early cars), so matching decides, not a constraint.
        Index("ix_vehicles_chassis_no", "chassis_no"),
        Index("ix_vehicles_taxonomy_node_id", "taxonomy_node_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chassis_no: Mapped[str | None] = mapped_column(String(100))  # chassis number or VIN
    engine_no: Mapped[str | None] = mapped_column(String(100))
    taxonomy_node_id: Mapped[int | None] = mapped_column(
        ForeignKey("taxonomy_nodes.id", ondelete="RESTRICT")
    )
    build_year: Mapped[int | None] = mapped_column(SmallInteger)
    first_registration_date: Mapped[dt.date | None] = mapped_column(Date)
    body: Mapped[str | None] = mapped_column(String(100))
    steering: Mapped[Steering] = mapped_column(
        text_enum(Steering, "steering"), server_default=Steering.UNKNOWN.value
    )
    transmission: Mapped[Transmission] = mapped_column(
        text_enum(Transmission, "transmission"), server_default=Transmission.UNKNOWN.value
    )
    exterior_colour: Mapped[str | None] = mapped_column(String(100))
    interior_colour: Mapped[str | None] = mapped_column(String(100))
    original_exterior_colour: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[dt.datetime] = _now_col()
    updated_at: Mapped[dt.datetime] = _updated_col()

    taxonomy_node: Mapped[TaxonomyNode | None] = relationship()
    observations: Mapped[list["Observation"]] = relationship(back_populates="vehicle")


# --------------------------------------------------------------------------- observations


class Observation(Base):
    """One sighting of a car on the market, as the source reported it.

    The identity columns (make, model, chassis_number, ...) are what *this source* said;
    the agreed truth about the car lives in ``vehicles`` once the observation is matched.
    """

    __tablename__ = "observations"
    __table_args__ = (
        CheckConstraint(
            "estimate_low_minor IS NULL OR estimate_high_minor IS NULL "
            "OR estimate_low_minor <= estimate_high_minor",
            name="estimate_range",
        ),
        CheckConstraint(
            "(estimate_low_minor IS NULL AND estimate_high_minor IS NULL "
            "AND price_amount_minor IS NULL) OR currency IS NOT NULL",
            name="money_has_currency",
        ),
        CheckConstraint(
            "(price_amount_minor IS NULL OR price_amount_minor >= 0) "
            "AND (estimate_low_minor IS NULL OR estimate_low_minor >= 0) "
            "AND (estimate_high_minor IS NULL OR estimate_high_minor >= 0)",
            name="amounts_non_negative",
        ),
        CheckConstraint("currency IS NULL OR currency ~ '^[A-Z]{3}$'", name="currency_iso"),
        CheckConstraint("country IS NULL OR country ~ '^[A-Z]{2}$'", name="country_iso"),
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
        CheckConstraint(
            "(bid_count IS NULL OR bid_count >= 0)"
            " AND (watcher_count IS NULL OR watcher_count >= 0)"
            " AND (view_count IS NULL OR view_count >= 0)"
            " AND (comment_count IS NULL OR comment_count >= 0)",
            name="counts_non_negative",
        ),
        CheckConstraint("first_seen_at <= last_seen_at", name="seen_order"),
        UniqueConstraint("source_id", "lot_or_listing_id"),
        Index("ix_observations_make_model_variant", "make", "model", "variant"),
        Index("ix_observations_model_year", "model_year"),
        Index("ix_observations_event_date", "event_date"),
        Index("ix_observations_source_id", "source_id"),
        Index("ix_observations_vehicle_id", "vehicle_id"),
        Index("ix_observations_watchlist_id", "watchlist_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    record_type: Mapped[RecordType] = mapped_column(text_enum(RecordType, "record_type"))
    channel: Mapped[Channel | None] = mapped_column(text_enum(Channel, "channel"))

    # --- lineage ------------------------------------------------------------------
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="RESTRICT"))
    raw_document_id: Mapped[int] = mapped_column(
        ForeignKey("raw_documents.id", ondelete="CASCADE"), unique=True
    )
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id", ondelete="SET NULL"))
    # The watchlist entry (config/watchlist.yaml) this observation matched, the watchlist
    # version it was matched against, and the variant flag that matched; NULL = no match.
    # Set at normalise time; `apex-mr rematch` recomputes them.
    watchlist_id: Mapped[str | None] = mapped_column(String(80))
    watchlist_version: Mapped[int | None] = mapped_column(Integer)
    watchlist_variant: Mapped[str | None] = mapped_column(String(80))
    # The source's own id for the lot or listing; unique within the source.
    lot_or_listing_id: Mapped[str | None] = mapped_column(String(200))
    first_seen_at: Mapped[dt.datetime] = _now_col()
    last_seen_at: Mapped[dt.datetime] = _now_col()

    # --- where and when -----------------------------------------------------------
    venue: Mapped[str | None] = mapped_column(String(200))  # auction house, dealer, platform
    sale_name: Mapped[str | None] = mapped_column(String(300))
    event_date: Mapped[dt.date | None] = mapped_column(Date)
    sale_city: Mapped[str | None] = mapped_column(String(120))
    country: Mapped[str | None] = mapped_column(String(2))  # ISO 3166-1 alpha-2
    lot_number: Mapped[str | None] = mapped_column(String(40))
    lot_url: Mapped[str | None] = mapped_column(Text)

    # --- the car as reported ------------------------------------------------------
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
    mileage_tmu: Mapped[bool | None] = mapped_column(Boolean)  # "true mileage unknown"

    # --- price (integer minor units + ISO 4217) -----------------------------------
    status: Mapped[ResultStatus] = mapped_column(
        text_enum(ResultStatus, "status"), server_default=ResultStatus.UNKNOWN.value
    )
    currency: Mapped[str | None] = mapped_column(String(3))
    estimate_low_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimate_high_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_type: Mapped[PriceType | None] = mapped_column(text_enum(PriceType, "price_type"))
    buyer_premium_included: Mapped[bool | None] = mapped_column(Boolean)  # NULL = not stated
    buyers_premium_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))  # percent
    reserve_status: Mapped[ReserveStatus | None] = mapped_column(
        text_enum(ReserveStatus, "reserve_status")
    )
    bid_count: Mapped[int | None] = mapped_column(Integer)
    watcher_count: Mapped[int | None] = mapped_column(Integer)
    view_count: Mapped[int | None] = mapped_column(Integer)
    comment_count: Mapped[int | None] = mapped_column(Integer)
    # Filled by a later normalisation step (FX at the sale date, Belgian CPI); NULL until then.
    price_all_in_eur_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_real_eur_minor: Mapped[int | None] = mapped_column(BigInteger)
    price_normalised_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    # EUR at the ECB reference rate of the sale date (fx.py, migration 0009). The original
    # amount and currency above are never changed. fx_rate is EUR per unit of currency;
    # fx_rate_date is the ECB date used (the last one on or before the sale date).
    price_eur: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    fx_rate_date: Mapped[dt.date | None] = mapped_column(Date)
    fx_provider: Mapped[str | None] = mapped_column(String(20))

    # --- condition & history as structured CSV fields -----------------------------
    # Facts from other sources and methods go in observation_attributes.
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
    number_of_owners: Mapped[int | None] = mapped_column(Integer)
    provenance_notes: Mapped[str | None] = mapped_column(Text)
    documentation_notes: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[dt.datetime] = _now_col()
    updated_at: Mapped[dt.datetime] = _updated_col()

    source: Mapped[Source] = relationship()
    raw_document: Mapped[RawDocument] = relationship(back_populates="observation")
    vehicle: Mapped[Vehicle | None] = relationship(back_populates="observations")
    attributes: Mapped[list["ObservationAttribute"]] = relationship(
        back_populates="observation", cascade="all, delete-orphan"
    )
    price_changes: Mapped[list["PriceChange"]] = relationship(
        back_populates="observation", cascade="all, delete-orphan"
    )


class ObservationAttribute(Base):
    """One fact about the observed car, with how it was obtained and how sure we are."""

    __tablename__ = "observation_attributes"
    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        UniqueConstraint("observation_id", "key", "method"),
        Index("ix_observation_attributes_key", "key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    observation_id: Mapped[int] = mapped_column(ForeignKey("observations.id", ondelete="CASCADE"))
    key: Mapped[AttributeKey] = mapped_column(text_enum(AttributeKey, "key"))
    value: Mapped[Any] = mapped_column(JSONB)  # bool, int or str depending on the key
    method: Mapped[AttributeMethod] = mapped_column(text_enum(AttributeMethod, "method"))
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3))
    assessor: Mapped[Assessor | None] = mapped_column(text_enum(Assessor, "assessor"))
    created_at: Mapped[dt.datetime] = _now_col()

    observation: Mapped[Observation] = relationship(back_populates="attributes")


class PriceChange(Base):
    """A change of a listing's asking price, as seen between two fetches."""

    __tablename__ = "price_changes"
    __table_args__ = (
        CheckConstraint(
            "old_amount_minor >= 0 AND new_amount_minor >= 0", name="amounts_non_negative"
        ),
        CheckConstraint("old_amount_minor <> new_amount_minor", name="is_a_change"),
        UniqueConstraint("observation_id", "changed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    observation_id: Mapped[int] = mapped_column(ForeignKey("observations.id", ondelete="CASCADE"))
    changed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    old_amount_minor: Mapped[int] = mapped_column(BigInteger)  # in the observation's currency
    new_amount_minor: Mapped[int] = mapped_column(BigInteger)

    observation: Mapped[Observation] = relationship(back_populates="price_changes")


# --------------------------------------------------------------------------- reference data


class FxRate(Base):
    """EUR value of one unit of ``currency`` on ``date`` (e.g. USD on a day -> 0.92).

    ``source`` names where the rate was published (e.g. the ECB reference rates), so
    every converted price can say which rate it used.
    """

    __tablename__ = "fx_rates"
    __table_args__ = (
        CheckConstraint("eur_rate > 0", name="rate_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso"),
    )

    date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    eur_rate: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    source: Mapped[str] = mapped_column(String(200))
    # Migration 0009: the rate as published (``rate`` units of ``currency`` per one
    # ``base``), the provider (always ECB: no blended rates), and where it came from.
    base: Mapped[str] = mapped_column(String(3), server_default=text("'EUR'"))
    rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    provider: Mapped[str] = mapped_column(String(20), server_default=text("'ECB'"))
    fetched_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    fetch_id: Mapped[int | None] = mapped_column(ForeignKey("fx_fetches.id", ondelete="SET NULL"))


class FxFetch(Base):
    """One request for exchange rates, with its raw response (``fx_frankfurter.py``).

    Kept so every stored rate can be traced to the response it came from, and so a date
    range already asked about is not asked again.
    """

    __tablename__ = "fx_fetches"
    __table_args__ = (CheckConstraint("to_date >= from_date", name="range_order"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(20))
    url: Mapped[str] = mapped_column(Text)
    from_date: Mapped[dt.date] = mapped_column(Date)
    to_date: Mapped[dt.date] = mapped_column(Date)
    quotes: Mapped[list[str]] = mapped_column(ARRAY(String(3)))
    requested_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    rate_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    raw_response: Mapped[Any | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)


class CpiIndex(Base):
    """Consumer price index value for a country and month, against a stated base."""

    __tablename__ = "cpi_index"
    __table_args__ = (
        CheckConstraint("value > 0", name="value_positive"),
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country_iso"),
        CheckConstraint("EXTRACT(DAY FROM period) = 1", name="period_is_month"),
    )

    country: Mapped[str] = mapped_column(String(2), primary_key=True)
    period: Mapped[dt.date] = mapped_column(Date, primary_key=True)  # first day of the month
    base: Mapped[str] = mapped_column(String(40), primary_key=True)  # e.g. "2013=100"
    value: Mapped[Decimal] = mapped_column(Numeric(10, 4))


class PriceIndexFetch(Base):
    """One request for a price index series, with its raw JSON-stat response (hicp.py)."""

    __tablename__ = "price_index_fetches"

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[str] = mapped_column(String(60))
    url: Mapped[str] = mapped_column(Text)
    requested_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    dataset_updated: Mapped[str | None] = mapped_column(String(40))  # the source's "updated"
    raw_response: Mapped[Any | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)


class PriceIndex(Base):
    """A monthly price index value (e.g. Belgian HICP from Eurostat; see hicp.py).

    One base per series: when the source rebases, the series is replaced as a whole, so
    values of different bases are never mixed. ``flag`` is the source's status flag
    (Eurostat: ``e`` = estimated, ``p`` = provisional, ...); NULL when none.
    """

    __tablename__ = "price_index"
    __table_args__ = (
        UniqueConstraint("series_id", "period"),
        CheckConstraint("value > 0", name="value_positive"),
        CheckConstraint("extract(day from period) = 1", name="period_is_month"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[str] = mapped_column(String(60))  # e.g. eurostat_hicp_BE_TOTAL
    period: Mapped[dt.date] = mapped_column(Date)  # first day of the month
    value: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    base_year: Mapped[int] = mapped_column(SmallInteger)  # from the unit, e.g. 2025=100
    unit: Mapped[str] = mapped_column(String(20))  # the source's unit code, e.g. I25
    flag: Mapped[str | None] = mapped_column(String(8))
    fetched_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    fetch_id: Mapped[int | None] = mapped_column(
        ForeignKey("price_index_fetches.id", ondelete="SET NULL")
    )


# --------------------------------------------------------------------------- client portfolios

SLUG_PATTERN = "^[a-z0-9]+(-[a-z0-9]+)*$"


class Client(Base):
    """An APEX client whose collection is followed like a portfolio.

    ``fictitious`` marks sample data. The site build only publishes clients that are
    fictitious, unless ``APEX_ALLOW_PRIVATE_CLIENT_PAGES`` is set (see ``site.py``).
    """

    __tablename__ = "clients"
    __table_args__ = (CheckConstraint(f"slug ~ '{SLUG_PATTERN}'", name="slug_format"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    region: Mapped[str | None] = mapped_column(String(120))
    advisor_note: Mapped[str | None] = mapped_column(Text)
    fictitious: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[dt.datetime] = _now_col()

    holdings: Mapped[list["Holding"]] = relationship(
        back_populates="client", cascade="all, delete-orphan", order_by="Holding.id"
    )


class Holding(Base):
    """One car in a client's collection. Identity and originality fields follow
    ``observations`` so a holding can be compared with market results."""

    __tablename__ = "holdings"
    __table_args__ = (
        CheckConstraint(f"slug ~ '{SLUG_PATTERN}'", name="slug_format"),
        CheckConstraint(
            "acquisition_currency IS NULL OR acquisition_currency ~ '^[A-Z]{3}$'",
            name="acquisition_currency_iso",
        ),
        CheckConstraint(
            "sold_currency IS NULL OR sold_currency ~ '^[A-Z]{3}$'", name="sold_currency_iso"
        ),
        CheckConstraint(
            "acquisition_price_minor IS NULL OR acquisition_currency IS NOT NULL",
            name="acquisition_price_has_currency",
        ),
        CheckConstraint(
            "sold_price_minor IS NULL OR sold_currency IS NOT NULL",
            name="sold_price_has_currency",
        ),
        CheckConstraint(
            "(acquisition_price_minor IS NULL OR acquisition_price_minor >= 0) "
            "AND (sold_price_minor IS NULL OR sold_price_minor >= 0)",
            name="amounts_non_negative",
        ),
        CheckConstraint(
            "status = 'sold' OR (sold_price_minor IS NULL AND sold_date IS NULL)",
            name="sold_fields_only_when_sold",
        ),
        CheckConstraint(
            "mileage_value IS NULL OR mileage_unit IS NOT NULL", name="mileage_has_unit"
        ),
        CheckConstraint("mileage_value IS NULL OR mileage_value >= 0", name="mileage_non_negative"),
        UniqueConstraint("client_id", "slug"),
        Index("ix_holdings_make_model", "make", "model"),
        Index("ix_holdings_identifier_normalised", "identifier_normalised"),
        CheckConstraint(
            "segment_override IS NULL OR segment_override_reason IS NOT NULL",
            name="segment_override_has_reason",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(150))  # unique within the client

    make: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(150))
    variant: Mapped[str | None] = mapped_column(String(200))
    model_year: Mapped[int | None] = mapped_column(Integer)
    chassis_number: Mapped[str | None] = mapped_column(String(100))
    # The car's VIN or chassis number as recorded, and its classification
    # (``identifiers.classify``): set together with :meth:`set_identifier`.
    identifier: Mapped[str | None] = mapped_column(String(100))
    identifier_type: Mapped[IdentifierType] = mapped_column(
        text_enum(IdentifierType, "identifier_type"),
        default=IdentifierType.UNKNOWN,
        server_default=IdentifierType.UNKNOWN.value,
    )
    identifier_normalised: Mapped[str | None] = mapped_column(String(100))
    first_registration_year: Mapped[int | None] = mapped_column(Integer)
    # Age segment (valuations/segments.py): computed from the age, an override (with a
    # reason) wins, and segment_effective is what routing uses.
    segment_computed: Mapped[VehicleSegment | None] = mapped_column(
        text_enum(VehicleSegment, "segment_computed")
    )
    segment_override: Mapped[VehicleSegment | None] = mapped_column(
        text_enum(VehicleSegment, "segment_override")
    )
    segment_override_reason: Mapped[str | None] = mapped_column(Text)
    segment_effective: Mapped[VehicleSegment | None] = mapped_column(
        text_enum(VehicleSegment, "segment_effective")
    )

    mileage_value: Mapped[int | None] = mapped_column(Integer)
    mileage_unit: Mapped[MileageUnit | None] = mapped_column(text_enum(MileageUnit, "mileage_unit"))
    matching_numbers: Mapped[TriState] = mapped_column(
        text_enum(TriState, "matching_numbers"),
        default=TriState.UNKNOWN,
        server_default=TriState.UNKNOWN.value,
    )
    restoration_status: Mapped[RestorationStatus] = mapped_column(
        text_enum(RestorationStatus, "restoration_status"),
        default=RestorationStatus.UNKNOWN,
        server_default=RestorationStatus.UNKNOWN.value,
    )
    condition_notes: Mapped[str | None] = mapped_column(Text)

    acquisition_date: Mapped[dt.date | None] = mapped_column(Date)
    acquisition_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    acquisition_currency: Mapped[str | None] = mapped_column(String(3))
    status: Mapped[HoldingStatus] = mapped_column(
        text_enum(HoldingStatus, "status"),
        default=HoldingStatus.IN_COLLECTION,
        server_default=HoldingStatus.IN_COLLECTION.value,
    )
    sold_date: Mapped[dt.date | None] = mapped_column(Date)
    sold_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    sold_currency: Mapped[str | None] = mapped_column(String(3))
    created_at: Mapped[dt.datetime] = _now_col()

    client: Mapped[Client] = relationship(back_populates="holdings")

    def set_identifier(self, raw: str | None) -> None:
        """Record a VIN or chassis number together with its classification."""
        from apex_market_reader.identifiers import classify

        self.identifier = raw.strip() if raw and raw.strip() else None
        self.identifier_type, self.identifier_normalised = classify(self.identifier)

    valuations: Mapped[list["HoldingValuation"]] = relationship(
        back_populates="holding",
        cascade="all, delete-orphan",
        order_by="HoldingValuation.valuation_date",
    )
    valuation_decisions: Mapped[list["ValuationDecision"]] = relationship(
        order_by="ValuationDecision.valuation_month",
        viewonly=True,
    )
    images: Mapped[list["HoldingImage"]] = relationship(
        back_populates="holding",
        cascade="all, delete-orphan",
        order_by="(HoldingImage.sort_order, HoldingImage.id)",
    )
    advice: Mapped[list["HoldingAdvice"]] = relationship(
        back_populates="holding", cascade="all, delete-orphan", order_by="HoldingAdvice.advice_date"
    )


class HoldingValuation(Base):
    """An indicative value of a holding on a date: together they form its value history."""

    __tablename__ = "holding_valuations"
    __table_args__ = (
        CheckConstraint("value_minor >= 0", name="value_non_negative"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso"),
        UniqueConstraint("holding_id", "valuation_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    holding_id: Mapped[int] = mapped_column(ForeignKey("holdings.id", ondelete="CASCADE"))
    valuation_date: Mapped[dt.date] = mapped_column(Date)
    value_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    method: Mapped[ValuationMethod] = mapped_column(
        text_enum(ValuationMethod, "method"),
        default=ValuationMethod.ADVISOR,
        server_default=ValuationMethod.ADVISOR.value,
    )
    note: Mapped[str | None] = mapped_column(Text)

    holding: Mapped[Holding] = relationship(back_populates="valuations")


class HoldingImage(Base):
    """A photo of a holding. ``file_path`` is relative to ``media/holdings/``."""

    __tablename__ = "holding_images"
    __table_args__ = (
        CheckConstraint(
            "left(file_path, 1) <> '/' AND strpos(file_path, '..') = 0", name="file_path_relative"
        ),
        Index(
            "uq_holding_images_one_primary",
            "holding_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
        Index("ix_holding_images_holding_id", "holding_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    holding_id: Mapped[int] = mapped_column(ForeignKey("holdings.id", ondelete="CASCADE"))
    file_path: Mapped[str] = mapped_column(String(300))
    caption: Mapped[str | None] = mapped_column(String(300))
    sort_order: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    holding: Mapped[Holding] = relationship(back_populates="images")


class HoldingAdvice(Base):
    """An advice item for a holding. Open until ``closed_on`` is set."""

    __tablename__ = "holding_advice"
    __table_args__ = (
        CheckConstraint("closed_on IS NULL OR closed_on >= advice_date", name="closed_after"),
        Index("ix_holding_advice_holding_id", "holding_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    holding_id: Mapped[int] = mapped_column(ForeignKey("holdings.id", ondelete="CASCADE"))
    advice_date: Mapped[dt.date] = mapped_column(Date)
    advice_type: Mapped[AdviceType] = mapped_column(text_enum(AdviceType, "advice_type"))
    text: Mapped[str] = mapped_column(Text)
    closed_on: Mapped[dt.date | None] = mapped_column(Date)

    holding: Mapped[Holding] = relationship(back_populates="advice")


class VehicleValuation(Base):
    """One automated valuation of a client's car for one month (``valuations/``).

    History: one row per (holding, source, month), never overwritten except by an
    explicit ``--force`` for that month. The full request and response are kept so the
    parsing can be re-run. Money is NUMERIC in the currency the service returned, plus
    ``value_eur`` when it could be converted. ``vehicle`` here is the client's car, i.e.
    a ``holdings`` row (``vehicles`` is the market-side identity table).
    """

    __tablename__ = "vehicle_valuations"
    __table_args__ = (
        UniqueConstraint("holding_id", "source", "valuation_month"),
        CheckConstraint("extract(day from valuation_month) = 1", name="month_first_day"),
        CheckConstraint("currency IS NULL OR currency ~ '^[A-Z]{3}$'", name="currency_iso"),
        CheckConstraint(
            "status <> 'ok' OR (estimated_value IS NOT NULL AND currency IS NOT NULL)",
            name="ok_has_value",
        ),
        CheckConstraint(
            "(estimated_value IS NULL OR estimated_value >= 0)"
            " AND (value_eur IS NULL OR value_eur >= 0)",
            name="values_non_negative",
        ),
        CheckConstraint("mileage_used IS NULL OR mileage_used >= 0", name="mileage_non_negative"),
        Index("ix_vehicle_valuations_holding_month", "holding_id", "valuation_month"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    holding_id: Mapped[int] = mapped_column(ForeignKey("holdings.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(40))  # 'autouncle'
    valuation_month: Mapped[dt.date] = mapped_column(Date)  # first day of the month
    requested_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[VehicleValuationStatus] = mapped_column(
        text_enum(VehicleValuationStatus, "status")
    )
    market: Mapped[str | None] = mapped_column(String(10))
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    value_eur: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    range_80_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    range_80_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    range_95_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    range_95_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    range_99_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    range_99_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    precision_grade: Mapped[str | None] = mapped_column(String(20))
    price_rating: Mapped[str | None] = mapped_column(String(40))
    mileage_used: Mapped[int | None] = mapped_column(Integer)
    mileage_unit_used: Mapped[MileageUnit | None] = mapped_column(
        text_enum(MileageUnit, "mileage_unit_used")
    )
    input_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    raw_response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    api_calls: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    error_message: Mapped[str | None] = mapped_column(Text)
    # Hash of the car's input (make, model, variant, years, mileage): a change lifts the
    # no_valuation cooldown (valuations/routing.py).
    input_fingerprint: Mapped[str | None] = mapped_column(String(64))

    holding: Mapped[Holding] = relationship()


class VehicleDecode(Base):
    """One decode of a client car's identifier by one provider (``vin.py``).

    History: rows are only added. ``decoded`` holds suggestions (make, model, model_year,
    body, engine, ...) that never overwrite the manual fields on ``holdings``; applying
    one is an explicit ``decode-vin --apply-field``. ``identifier`` is the normalised
    identifier that was decoded, so a later change of identifier is visible.
    """

    __tablename__ = "vehicle_decodes"
    __table_args__ = (
        Index("ix_vehicle_decodes_identifier_provider", "identifier", "provider"),
        Index("ix_vehicle_decodes_holding_requested", "holding_id", "requested_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    holding_id: Mapped[int] = mapped_column(ForeignKey("holdings.id", ondelete="CASCADE"))
    identifier: Mapped[str] = mapped_column(String(100))
    identifier_type: Mapped[IdentifierType] = mapped_column(
        text_enum(IdentifierType, "identifier_type")
    )
    provider: Mapped[str] = mapped_column(String(20))  # offline / vpic / eu
    requested_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[VehicleDecodeStatus] = mapped_column(text_enum(VehicleDecodeStatus, "status"))
    decoded: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    request_url: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    raw_response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_message: Mapped[str | None] = mapped_column(Text)

    holding: Mapped[Holding] = relationship()


class ValuationDecision(Base):
    """The routing decision and combined result for one client car and month
    (``valuations/routing.py``). One row per (holding, month), rewritten when the month
    is run again. Values are never blended: ``value_used_eur`` is the primary source's
    value and ``other_value_eur`` the other source's, shown alongside."""

    __tablename__ = "valuation_decisions"
    __table_args__ = (
        UniqueConstraint("holding_id", "valuation_month"),
        CheckConstraint("extract(day from valuation_month) = 1", name="month_first_day"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    holding_id: Mapped[int] = mapped_column(ForeignKey("holdings.id", ondelete="CASCADE"))
    valuation_month: Mapped[dt.date] = mapped_column(Date)
    decided_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    segment: Mapped[VehicleSegment | None] = mapped_column(text_enum(VehicleSegment, "segment"))
    autouncle_action: Mapped[str] = mapped_column(String(20))  # call / skip / reuse
    reason: Mapped[str] = mapped_column(Text)
    comps_count: Mapped[int] = mapped_column(Integer)
    comps_value_eur: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    autouncle_status: Mapped[str | None] = mapped_column(String(32))
    autouncle_value_eur: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    primary_source: Mapped[str | None] = mapped_column(String(40))
    value_used_eur: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    other_source: Mapped[str | None] = mapped_column(String(40))
    other_value_eur: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    result_reason: Mapped[str | None] = mapped_column(Text)
    input_fingerprint: Mapped[str] = mapped_column(String(64))

    holding: Mapped[Holding] = relationship()
