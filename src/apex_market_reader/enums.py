"""Controlled vocabularies. Stored as check-constrained text in Postgres.

Every vocabulary that describes a fact a source may not state has an explicit
`unknown` member: unknown is a valid answer and must never be guessed away.
"""

from enum import StrEnum


class SourceType(StrEnum):
    AUCTION_HOUSE = "auction_house"
    CLASSIFIEDS = "classifieds"
    DEALER = "dealer"
    MANUAL = "manual"


class RecordType(StrEnum):
    AUCTION_LOT = "auction_lot"
    LISTING = "listing"


class NormalisationStatus(StrEnum):
    PENDING = "pending"
    OK = "ok"
    FAILED = "failed"


class MileageUnit(StrEnum):
    KM = "km"
    MI = "mi"


class MileageQualifier(StrEnum):
    INDICATED = "indicated"
    BELIEVED = "believed"
    WARRANTED = "warranted"
    UNKNOWN = "unknown"


class ResultStatus(StrEnum):
    SOLD = "sold"
    NOT_SOLD = "not_sold"
    WITHDRAWN = "withdrawn"
    SOLD_AFTER_SALE = "sold_after_sale"
    UNKNOWN = "unknown"


class TriState(StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class RestorationStatus(StrEnum):
    ORIGINAL = "original"
    PARTIALLY_RESTORED = "partially_restored"
    FULLY_RESTORED = "fully_restored"
    RESTOMOD = "restomod"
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
