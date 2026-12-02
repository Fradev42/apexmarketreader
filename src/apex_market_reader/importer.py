"""CSV import and re-normalisation.

Import flow per row:
  1. hash the row exactly as read; if (source, hash) exists -> skipped as duplicate
  2. store it in ``raw_records`` (always, even if it later fails validation)
  3. normalise it; on success upsert ``vehicle_records``, on failure record the reason
     on the raw record and report it. A bad row never aborts the import.
"""

import csv
import datetime as dt
import hashlib
import io
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.enums import NormalisationStatus, RecordType, SourceType
from apex_market_reader.models import RawRecord, Source, VehicleRecord
from apex_market_reader.normalise.schemas import (
    CSV_COLUMNS,
    REQUIRED_COLUMNS,
    NormalisationError,
    normalise_row,
)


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
    failures: list[RowFailure] = field(default_factory=list)

    @property
    def failed(self) -> int:
        return len(self.failures)


def content_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_or_create_source(
    session: Session, name: str, source_type: SourceType = SourceType.MANUAL
) -> Source:
    source = session.scalar(select(Source).where(Source.name == name))
    if source is None:
        source = Source(name=name, type=source_type)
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


def _apply(record: VehicleRecord, raw: RawRecord, data: dict[str, object]) -> None:
    for key, value in data.items():
        setattr(record, key, value)
    record.source_id = raw.source_id
    record.raw_record_id = raw.id


def _normalise_raw(session: Session, raw: RawRecord) -> tuple[bool, str | None]:
    """(Re)build the vehicle record for ``raw``. Returns (created, error)."""
    now = dt.datetime.now(dt.UTC)
    raw.normalised_at = now
    try:
        if "__malformed__" in raw.payload:
            raise NormalisationError("wrong number of columns for the header")
        normalised = normalise_row(raw.payload)
    except NormalisationError as exc:
        raw.normalisation_status = NormalisationStatus.FAILED
        raw.normalisation_error = str(exc)
        return False, str(exc)

    data = normalised.model_dump()
    existing = session.scalar(select(VehicleRecord).where(VehicleRecord.raw_record_id == raw.id))
    created = existing is None
    record = existing or VehicleRecord()
    _apply(record, raw, data)
    if created:
        session.add(record)
    raw.record_type = normalised.record_type
    raw.normalisation_status = NormalisationStatus.OK
    raw.normalisation_error = None
    return created, None


def import_csv(
    session: Session,
    path: Path,
    source_name: str,
    source_type: SourceType = SourceType.MANUAL,
) -> ImportSummary:
    """Import a CSV file. Commits once at the end; each row runs in a savepoint."""
    header, rows = read_csv_rows(path)
    summary = ImportSummary(unknown_columns=[c for c in header if c not in CSV_COLUMNS])
    source = get_or_create_source(session, source_name, source_type)

    for row_number, row in rows:
        digest = content_hash(row)
        exists = session.scalar(
            select(RawRecord.id).where(
                RawRecord.source_id == source.id, RawRecord.content_hash == digest
            )
        )
        if exists is not None:
            summary.duplicates += 1
            continue

        raw = RawRecord(
            source_id=source.id,
            record_type=_record_type_hint(row),
            payload=row,
            content_hash=digest,
            origin=f"{path.name}:row {row_number}",
        )
        session.add(raw)
        session.flush()  # raw row is stored before normalisation is attempted

        savepoint = session.begin_nested()
        try:
            _, error = _normalise_raw(session, raw)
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


def renormalise(session: Session, source_name: str) -> RenormaliseSummary:
    """Rebuild normalised records for every raw record of a source.

    Raw records are only read. A record that now fails validation keeps its previous
    normalised version (if any) and is reported, so nothing is lost.
    """
    source = session.scalar(select(Source).where(Source.name == source_name))
    if source is None:
        raise LookupError(f"unknown source {source_name!r}")

    summary = RenormaliseSummary()
    raws = session.scalars(
        select(RawRecord).where(RawRecord.source_id == source.id).order_by(RawRecord.id)
    )
    for raw in raws:
        summary.processed += 1
        savepoint = session.begin_nested()
        try:
            created, error = _normalise_raw(session, raw)
            session.flush()
        except Exception as exc:
            savepoint.rollback()
            error = f"database rejected record: {exc.__class__.__name__}"
            created = False
        else:
            savepoint.commit()
        if error is not None:
            summary.failures.append(RowFailure(_row_from_origin(raw.origin), error))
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
