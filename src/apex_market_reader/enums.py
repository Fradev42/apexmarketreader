"""Controlled vocabularies. Stored as check-constrained text in Postgres.

Every vocabulary that describes a fact a source may not state has an explicit
`unknown` member: unknown is a valid answer and must never be guessed away.
"""

from enum import StrEnum


class SourceType(StrEnum):
    AUCTION_HOUSE = "auction_house"
    ONLINE_AUCTION = "online_auction"
    MARKETPLACE = "marketplace"
    DEALER = "dealer"
    REGISTER = "register"
    INDEX = "index"
    APEX_INTERNAL = "apex_internal"


class AccessMethod(StrEnum):
    """How data from a source is obtained. Scraping-type access needs terms/robots checks."""

    LICENSED_API = "licensed_api"
    PUBLIC_PAGE = "public_page"
    OPEN_DATA = "open_data"
    MANUAL = "manual"


class RecordType(StrEnum):
    """What one observation is."""

    AUCTION_LOT = "auction_lot"
    LISTING = "listing"
    PRIVATE_SALE = "private_sale"


class Channel(StrEnum):
    """Who sells: through an auction, a dealer, or privately."""

    AUCTION = "auction"
    DEALER = "dealer"
    PRIVATE = "private"


class NormalisationStatus(StrEnum):
    PENDING = "pending"
    OK = "ok"
    FAILED = "failed"
    # Read fine, but matches no watchlist entry while only watchlist models are kept
    # (APEX_ONLY_WATCHLIST). The raw document stays; no observation is made.
    SKIPPED = "skipped"


class IngestRunStatus(StrEnum):
    """Outcome of one ``apex-mr ingest`` run (stored in ``ingest_runs``)."""

    RUNNING = "running"
    OK = "ok"  # every item stored and normalised
    PARTIAL = "partial"  # finished, but some items failed
    FAILED = "failed"  # stopped early (robots.txt disallowed, unreadable file, ...)


class MileageUnit(StrEnum):
    KM = "km"
    MI = "mi"


class MileageQualifier(StrEnum):
    INDICATED = "indicated"
    BELIEVED = "believed"
    WARRANTED = "warranted"
    UNKNOWN = "unknown"


class ResultStatus(StrEnum):
    """Status of an observation (stored as ``observations.status``)."""

    SOLD = "sold"
    NOT_SOLD = "not_sold"
    FOR_SALE = "for_sale"
    WITHDRAWN = "withdrawn"
    SOLD_AFTER_SALE = "sold_after_sale"
    UNKNOWN = "unknown"


class PriceType(StrEnum):
    """What ``observations.price_amount_minor`` is."""

    HAMMER = "hammer"
    HAMMER_INCL_PREMIUM = "hammer_incl_premium"
    ASKING = "asking"
    HIGH_BID = "high_bid"
    PRIVATE_REPORTED = "private_reported"


class ReserveStatus(StrEnum):
    NO_RESERVE = "no_reserve"
    RESERVE_MET = "reserve_met"
    RESERVE_NOT_MET = "reserve_not_met"


class TriState(StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class RestorationStatus(StrEnum):
    CONCOURS = "concours"  # restored or kept to concours standard, as the source says
    ORIGINAL = "original"
    PARTIALLY_RESTORED = "partially_restored"
    FULLY_RESTORED = "fully_restored"
    RESTOMOD = "restomod"
    PROJECT = "project"  # needs restoration
    UNKNOWN = "unknown"


class Steering(StrEnum):
    LHD = "lhd"
    RHD = "rhd"
    UNKNOWN = "unknown"


class Transmission(StrEnum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"
    SEMI_AUTOMATIC = "semi_automatic"
    UNKNOWN = "unknown"


class TaxonomyLevel(StrEnum):
    """make -> model -> generation -> variant -> trim."""

    MAKE = "make"
    MODEL = "model"
    GENERATION = "generation"
    VARIANT = "variant"
    TRIM = "trim"


TAXONOMY_ORDER = tuple(TaxonomyLevel)


class AttributeKey(StrEnum):
    """Facts about an observed car that sources state in many different ways."""

    MATCHING_NUMBERS = "matching_numbers"  # bool
    ORIGINAL_PAINT = "original_paint"  # bool
    RESTORED = "restored"  # bool
    RESTORATION_YEAR = "restoration_year"  # int (year)
    RESTORATION_BY = "restoration_by"  # str: a workshop, never a private person
    RESTORATION_LEVEL = "restoration_level"  # str: partial / full / restomod
    MODIFIED = "modified"  # bool
    ENGINE_SWAP = "engine_swap"  # bool
    DOCUMENTED_HISTORY = "documented_history"  # bool
    OWNERS_COUNT = "owners_count"  # int >= 0
    CERTIFICATE = "certificate"  # str: e.g. a marque certificate
    RACE_HISTORY = "race_history"  # bool
    CONDITION_CLASS = "condition_class"  # int 1..4 (1 = concours, 4 = driver)


class AttributeMethod(StrEnum):
    STRUCTURED_FIELD = "structured_field"
    TEXT_EXTRACTION_LLM = "text_extraction_llm"
    MANUAL_INSPECTION = "manual_inspection"


class Assessor(StrEnum):
    """Who made an assessment (a role, never a person's name: no personal data)."""

    SOURCE = "source"
    APEX = "apex"
    THIRD_PARTY = "third_party"


# --------------------------------------------------------------------------- client portfolios


class HoldingStatus(StrEnum):
    """Where a car in a client's collection stands (shown in Dutch on the pages)."""

    IN_COLLECTION = "in_collection"
    FOR_SALE = "for_sale"
    SOLD = "sold"


class ValuationMethod(StrEnum):
    """How an indicative value was arrived at. Only advisor valuations exist for now."""

    ADVISOR = "advisor"


class VehicleValuationStatus(StrEnum):
    """Outcome of one automated valuation request (``vehicle_valuations.status``)."""

    OK = "ok"  # a value was returned
    NO_VALUATION = "no_valuation"  # the service answered but could not value the car
    ERROR = "error"  # the request failed (after retries); retried on the next run
    SKIPPED_UNSUPPORTED = "skipped_unsupported"  # not sent: input missing or unsupported


class AdviceType(StrEnum):
    KEEP = "keep"
    PLAN_MAINTENANCE = "plan_maintenance"
    CONSIDER_SELLING = "consider_selling"
    ACQUISITION_OPPORTUNITY = "acquisition_opportunity"


class IdentifierType(StrEnum):
    """What a car's identifier is (``holdings.identifier_type``)."""

    VIN17 = "vin17"  # 17 characters, none of I/O/Q: a standard VIN (about 1981 onwards)
    CHASSIS = "chassis"  # anything else: a maker's own (often pre-1981) chassis number
    UNKNOWN = "unknown"  # no identifier recorded


class VehicleDecodeStatus(StrEnum):
    """Outcome of one decode of an identifier (``vehicle_decodes.status``)."""

    OK = "ok"  # decoded cleanly
    PARTIAL = "partial"  # some fields decoded, with warnings (e.g. a European check digit)
    NOT_DECODABLE = "not_decodable"  # nothing to decode (pre-standard chassis, unknown VIN)
    ERROR = "error"  # the request failed; retried on the next run


class VehicleSegment(StrEnum):
    """Age segment of a client car (``holdings.segment_*``; ``valuations/segments.py``)."""

    OLDTIMER = "oldtimer"  # 25 years or older (configurable)
    YOUNGTIMER = "youngtimer"  # 15 to 24 years
    MODERN_EXCLUSIVE = "modern_exclusive"  # younger than 15 years
