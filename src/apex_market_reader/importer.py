"""CSV import and re-normalisation.

Import flow per row:
  1. hash the row exactly as read; if that hash is already stored (from any source)
     -> skipped as duplicate
  2. store it in ``raw_documents`` (always, even if it later fails validation)
  3. normalise it; on success upsert the ``observations`` row, on failure record the
     reason on the raw document and report it. A bad row never aborts the import.

An observation is keyed by its raw document and, when the source gives one, by
(source, lot_or_listing_id). A later sighting of the same lot or listing updates the
observation (and records a price change for listings); an older one never overwrites
a newer one.
"""

import csv
import datetime as dt
import hashlib
import io
import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.enums import (
    AccessMethod,
    Channel,
    NormalisationStatus,
    PriceType,
    RecordType,
    SourceType,
    TriState,
)
from apex_market_reader.fx import eur_fields
from apex_market_reader.models import Observation, PriceChange, RawDocument, Source
from apex_market_reader.normalise.schemas import (
    CSV_COLUMNS,
    REQUIRED_COLUMNS,
    NormalisationError,
    NormalisedRecord,
    normalise_row,
)
from apex_market_reader.watchlist import Watchlist, get_watchlist, match_fields

# Written to raw_documents.parser_version_applied; bump when normalisation changes so
# documents parsed by an older version can be found and re-run.
PARSER_VERSION = "csv-3"
CSV_CONTENT_TYPE = "text/csv"


class ImportFileError(Exception):
    """The file as a whole cannot be imported (missing columns, unreadable, ...)."""


@dataclass(frozen=True)
class RowFailure:
    row: int
    reason: str


@dataclass
class ImportSummary:
    imported: int = 0
    duplicates: int = 0
    failures: list[RowFailure] = field(default_factory=list)
    unknown_columns: list[str] = field(default_factory=list)

    @property
    def failed(self) -> int:
        return len(self.failures)


@dataclass
class RenormaliseSummary:
    processed: int = 0
    created: int = 0
    updated: int = 0
    skipped: int = 0  # not on the watchlist while only watchlist models are kept
    failures: list[RowFailure] = field(default_factory=list)

    @property
    def failed(self) -> int:
        return len(self.failures)


def content_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_or_create_source(
    session: Session,
    name: str,
    source_type: SourceType = SourceType.APEX_INTERNAL,
    access_method: AccessMethod = AccessMethod.MANUAL,
) -> Source:
    source = session.scalar(select(Source).where(Source.name == name))
    if source is None:
        source = Source(name=name, type=source_type, access_method=access_method)
        session.add(source)
        session.flush()
    return source


def read_csv_rows(path: Path) -> tuple[list[str], Iterator[tuple[int, dict[str, Any]]]]:
    """Return (header, iterator of (row_number, row)).

    Lines starting with ``#`` before the header are comments. Row numbers are physical
    line numbers in the file (as a spreadsheet would show them), so they stay correct
    with comments and quoted multi-line cells.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ImportFileError(f"cannot read {path}: {exc}") from exc

    lines = text.splitlines(keepends=True)
    offset = 0
    while offset < len(lines) and (lines[offset].startswith("#") or not lines[offset].strip()):
        offset += 1
    reader = csv.reader(io.StringIO("".join(lines[offset:]), newline=""))
    try:
        header = [h.strip() for h in next(reader)]
    except StopIteration as exc:
        raise ImportFileError(f"{path} has no header row") from exc

    if len(set(header)) != len(header):
        raise ImportFileError(f"{path} has duplicate column names")
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ImportFileError(f"{path} is missing required column(s): {', '.join(missing)}")

    def rows() -> Iterator[tuple[int, dict[str, Any]]]:
        for values in reader:
            row_number = offset + reader.line_num
            if not any(v.strip() for v in values):
                continue  # blank line
            if len(values) != len(header):
                yield row_number, {"__malformed__": values}
                continue
            yield row_number, dict(zip(header, values, strict=True))

    return header, rows()


# NormalisedRecord field -> Observation column, where the names differ.
_RENAMED = {
    "source_record_id": "lot_or_listing_id",
    "auction_house": "venue",
    "sale_date": "event_date",
    "sale_country": "country",
    "result_status": "status",
    "result_price_minor": "price_amount_minor",
}
_CHANNEL = {RecordType.AUCTION_LOT: Channel.AUCTION, RecordType.PRIVATE_SALE: Channel.PRIVATE}


def observation_values(data: dict[str, Any]) -> dict[str, Any]:
    """Map a normalised CSV record onto observation columns.

    The CSV states whether the price includes the premium as yes/no/unknown; that becomes
    ``buyer_premium_included`` (true/false/NULL) and, for auction lots, the price type.
    Listings carry an asking price; a "bid to" lot its highest bid. The channel of a
    listing (dealer or private) is not in the CSV, so it stays NULL.
    """
    values = {_RENAMED.get(k, k): v for k, v in data.items()}
    premium = values.pop("price_includes_premium")
    high_bid = values.pop("result_is_high_bid")
    values["buyer_premium_included"] = (
        None if premium is TriState.UNKNOWN else (premium is TriState.YES)
    )
    record_type = values["record_type"]
    values["channel"] = _CHANNEL.get(record_type)
    price_type: PriceType | None = None
    if values["price_amount_minor"] is not None:
        if record_type is RecordType.LISTING:
            price_type = PriceType.ASKING
        elif record_type is RecordType.PRIVATE_SALE:
            price_type = PriceType.PRIVATE_REPORTED
        elif high_bid:
            price_type = PriceType.HIGH_BID
        elif values["buyer_premium_included"] is not None:
            price_type = (
                PriceType.HAMMER_INCL_PREMIUM
                if values["buyer_premium_included"]
                else PriceType.HAMMER
            )
    values["price_type"] = price_type
    return values


def _find_observation(session: Session, raw: RawDocument, lot_id: str | None) -> Observation | None:
    found = session.scalar(select(Observation).where(Observation.raw_document_id == raw.id))
    if found is None and lot_id is not None:
        found = session.scalar(
            select(Observation).where(
                Observation.source_id == raw.source_id, Observation.lot_or_listing_id == lot_id
            )
        )
    return found


# Turns a stored raw document into a validated record. Source adapters supply their own
# (parse + normalise, see sources/base.py); the default reads a stored CSV row.
RecordBuilder = Callable[[RawDocument], NormalisedRecord]


def csv_record(raw: RawDocument) -> NormalisedRecord:
    """The normalised record of a stored CSV row. Raises :class:`NormalisationError`."""
    content = raw.content or {}
    if "__malformed__" in content:
        raise NormalisationError("wrong number of columns for the header")
    return normalise_row(content)


def normalise_raw(
    session: Session,
    raw: RawDocument,
    to_record: RecordBuilder = csv_record,
    parser_version: str = PARSER_VERSION,
    *,
    only_watchlist: bool = False,
    watchlist: Watchlist | None = None,
) -> tuple[bool, str | None]:
    """(Re)build the observation for ``raw``. Returns (created, error).

    Every observation is matched against the watchlist (``watchlist_*`` columns). With
    ``only_watchlist``, a record that matches no entry gets no observation: its raw
    document stays, marked ``skipped`` (an observation that already exists is kept).

    The upsert every source goes through: keyed on the raw document and, when the source
    gives one, on (source, lot_or_listing_id), so running it again creates no duplicates.
    """
    now = dt.datetime.now(dt.UTC)
    raw.normalised_at = now
    raw.parser_version_applied = parser_version
    try:
        normalised = to_record(raw)
    except NormalisationError as exc:
        raw.normalisation_status = NormalisationStatus.FAILED
        raw.normalisation_error = str(exc)
        return False, str(exc)

    values = observation_values(normalised.model_dump())
    wl = watchlist or get_watchlist()
    values.update(
        match_fields(
            values["make"],
            values["model"],
            values["variant"],
            values["body_style"],
            values["model_year"],
            values["first_registration_year"],
            wl,
        )
    )
    # EUR at the ECB rate of the sale date, from stored rates only (no network here;
    # `apex-mr fx-backfill` and the ingest commands fetch missing rates).
    values.update(
        eur_fields(session, values["price_amount_minor"], values["currency"], values["event_date"])
    )
    seen = raw.fetched_at or now
    existing = _find_observation(session, raw, values["lot_or_listing_id"])
    created = existing is None
    if only_watchlist and existing is None and values["watchlist_id"] is None:
        raw.record_type = normalised.record_type
        raw.normalisation_status = NormalisationStatus.SKIPPED
        raw.normalisation_error = f"not on the watchlist (version {wl.version})"
        return False, None
    raw.record_type = normalised.record_type
    raw.normalisation_status = NormalisationStatus.OK
    raw.normalisation_error = None

    if existing is None:
        session.add(
            Observation(
                **values,
                source_id=raw.source_id,
                raw_document_id=raw.id,
                first_seen_at=seen,
                last_seen_at=seen,
            )
        )
        return True, None

    obs = existing
    if obs.raw_document_id != raw.id:
        # Another sighting of the same lot or listing.
        current = session.get(RawDocument, obs.raw_document_id)
        current_seen = current.fetched_at if current is not None else obs.last_seen_at
        obs.first_seen_at = min(obs.first_seen_at, seen)
        if seen < current_seen:
            return False, None  # older than what is stored: keep the newer version
        old_price = obs.price_amount_minor
        new_price = values["price_amount_minor"]
        if (
            obs.record_type is RecordType.LISTING
            and old_price is not None
            and new_price is not None
            and old_price != new_price
        ):
            session.add(
                PriceChange(
                    observation_id=obs.id,
                    changed_at=seen,
                    old_amount_minor=old_price,
                    new_amount_minor=new_price,
                )
            )
        obs.raw_document_id = raw.id
        obs.last_seen_at = max(obs.last_seen_at, seen)
    for key, value in values.items():
        setattr(obs, key, value)
    return created, None


def import_csv(
    session: Session,
    path: Path,
    source_name: str,
    source_type: SourceType = SourceType.APEX_INTERNAL,
) -> ImportSummary:
    """Import a CSV file. Commits once at the end; each row runs in a savepoint.

    A row whose exact content is already stored is a duplicate, whichever source it was
    imported under: the same evidence is kept once.
    """
    header, rows = read_csv_rows(path)
    summary = ImportSummary(unknown_columns=[c for c in header if c not in CSV_COLUMNS])
    source = get_or_create_source(session, source_name, source_type)

    for row_number, row in rows:
        digest = content_hash(row)
        exists = session.scalar(select(RawDocument.id).where(RawDocument.content_hash == digest))
        if exists is not None:
            summary.duplicates += 1
            continue

        raw = RawDocument(
            source_id=source.id,
            record_type=_record_type_hint(row),
            content=row,
            content_type=CSV_CONTENT_TYPE,
            content_hash=digest,
            origin=f"{path.name}:row {row_number}",
        )
        session.add(raw)
        session.flush()  # raw row is stored before normalisation is attempted

        savepoint = session.begin_nested()
        try:
            _, error = normalise_raw(session, raw)
            session.flush()
        except Exception as exc:  # database-level rejection: keep raw, report the row
            savepoint.rollback()
            raw.normalisation_status = NormalisationStatus.FAILED
            raw.normalisation_error = f"database rejected record: {exc.__class__.__name__}"
            error = raw.normalisation_error
        else:
            savepoint.commit()

        if error is None:
            summary.imported += 1
        else:
            summary.failures.append(RowFailure(row_number, error))

    session.commit()
    return summary


def renormalise(
    session: Session,
    source_name: str,
    to_record: RecordBuilder = csv_record,
    parser_version: str = PARSER_VERSION,
    *,
    only_watchlist: bool = False,
) -> RenormaliseSummary:
    """Rebuild observations from every raw document of a source, without fetching.

    Raw content is only read. A record that now fails validation keeps its previous
    normalised version (if any) and is reported, so nothing is lost.
    """
    source = session.scalar(select(Source).where(Source.name == source_name))
    if source is None:
        raise LookupError(f"unknown source {source_name!r}")

    summary = RenormaliseSummary()
    raws = session.scalars(
        select(RawDocument)
        .where(RawDocument.source_id == source.id)
        .order_by(RawDocument.fetched_at, RawDocument.id)
    )
    for raw in raws:
        summary.processed += 1
        savepoint = session.begin_nested()
        try:
            created, error = normalise_raw(
                session, raw, to_record, parser_version, only_watchlist=only_watchlist
            )
            session.flush()
        except Exception as exc:
            savepoint.rollback()
            error = f"database rejected record: {exc.__class__.__name__}"
            created = False
        else:
            savepoint.commit()
        if error is not None:
            summary.failures.append(RowFailure(_row_from_origin(raw.origin), error))
        elif raw.normalisation_status is NormalisationStatus.SKIPPED:
            summary.skipped += 1
        elif created:
            summary.created += 1
        else:
            summary.updated += 1
    session.commit()
    return summary


def _record_type_hint(row: Mapping[str, Any]) -> RecordType:
    value = str(row.get("record_type") or "").strip().casefold()
    return RecordType(value) if value in RecordType._value2member_map_ else RecordType.AUCTION_LOT


def _row_from_origin(origin: str | None) -> int:
    if origin and ":row " in origin:
        tail = origin.rsplit(":row ", 1)[1]
        if tail.isdigit():
            return int(tail)
    return 0
