"""Runs a source adapter: discover -> fetch -> store raw -> parse/normalise -> upsert.

* Every fetched document is stored in ``raw_documents`` before it is parsed, so a parse
  failure never loses data and ``reparse`` can rebuild observations later.
* A document already stored for the same (source, URL) is not fetched again; content
  already stored (same hash, any source) is a duplicate and skipped.
* Observations are upserted on (source, lot id) by ``importer.normalise_raw``, so
  running an ingest twice creates no duplicates.
* Each run is logged in ``ingest_runs``. ``dry_run`` does all of it inside a transaction
  and rolls it back: nothing is written to the database (the HTTP cache on disk still
  fills, so a following real run does not fetch the same pages again).
* ``RobotsDisallowed`` stops the run at once; other per-item errors are recorded and the
  run carries on.
"""

import datetime as dt
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.enums import IngestRunStatus, NormalisationStatus
from apex_market_reader.importer import (
    ImportFileError,
    RenormaliseSummary,
    content_hash,
    get_or_create_source,
    normalise_raw,
    renormalise,
)
from apex_market_reader.models import IngestRun, RawDocument, Source
from apex_market_reader.sources.base import Fetched, Item, SourceAdapter
from apex_market_reader.sources.http import (
    FetchError,
    HttpClientError,
    PoliteHttpClient,
    RobotsDisallowed,
)
from apex_market_reader.sources.registry import REGISTRY, RegistryEntry, fetch_refusal

MAX_LOGGED_ERRORS = 100


class SourceRefused(Exception):
    """The source registry does not allow fetching from this source: nothing is fetched."""


@dataclass
class IngestResult:
    adapter: str
    source_name: str
    dry_run: bool
    status: IngestRunStatus = IngestRunStatus.RUNNING
    run_id: int | None = None
    items_discovered: int = 0
    http_requests: int = 0
    cache_hits: int = 0
    documents_stored: int = 0
    duplicates: int = 0
    observations_created: int = 0
    observations_updated: int = 0
    failures: list[tuple[str, str]] = field(default_factory=list)  # (item, reason)
    error: str | None = None

    @property
    def failed(self) -> int:
        return len(self.failures)


def _digest(fetched: Fetched) -> str:
    if fetched.content is not None:
        return content_hash(fetched.content)
    return hashlib.sha256((fetched.content_text or "").encode("utf-8")).hexdigest()


def _at(day: dt.date | None) -> dt.datetime | None:
    return None if day is None else dt.datetime.combine(day, dt.time(), dt.UTC)


def _source_for(
    session: Session, adapter: SourceAdapter, registry: Mapping[str, RegistryEntry]
) -> Source:
    entry: RegistryEntry | None = None
    if adapter.uses_network:
        # Before anything else, so a refused source never touches the database or network.
        entry = registry.get(adapter.name)
        refusal = fetch_refusal(entry, adapter.name)
        if refusal is not None:
            raise SourceRefused(f"{adapter.name}: {refusal}")
    source = get_or_create_source(
        session, adapter.source_name, adapter.source_type, adapter.access_method
    )
    if source.base_url is None and adapter.base_url:
        source.base_url = adapter.base_url
    if entry is not None:
        # The check dates live in the registry (docs/sources.md); mirror them on the row.
        source.robots_checked_at = _at(entry.robots_checked_at)
        source.terms_checked_at = _at(entry.terms_checked_at)
    return source


def _already_fetched(session: Session, source: Source, item: Item) -> bool:
    if item.url is None:
        return False
    found = session.scalar(
        select(RawDocument.id)
        .where(RawDocument.source_id == source.id, RawDocument.url == item.url)
        .limit(1)
    )
    return found is not None


def _store_and_normalise(
    session: Session,
    adapter: SourceAdapter,
    source: Source,
    fetched: Fetched,
    result: IngestResult,
    key: str,
) -> None:
    digest = _digest(fetched)
    if session.scalar(select(RawDocument.id).where(RawDocument.content_hash == digest)):
        result.duplicates += 1
        return
    raw = RawDocument(
        source_id=source.id,
        record_type=adapter.record_type,
        url=fetched.url,
        http_status=fetched.http_status,
        content_type=(fetched.content_type or "")[:100] or None,
        content=fetched.content,
        content_text=fetched.content_text,
        content_hash=digest,
        origin=fetched.origin,
    )
    if fetched.fetched_at is not None:
        raw.fetched_at = fetched.fetched_at
    session.add(raw)
    session.flush()  # the raw document is stored before parsing is attempted
    result.documents_stored += 1

    savepoint = session.begin_nested()
    try:
        created, error = normalise_raw(session, raw, adapter.to_record, adapter.parser_version)
        session.flush()
    except Exception as exc:  # a database-level rejection: keep the raw document
        savepoint.rollback()
        raw.normalisation_status = NormalisationStatus.FAILED
        raw.normalisation_error = f"database rejected record: {exc.__class__.__name__}"
        created, error = False, raw.normalisation_error
    else:
        savepoint.commit()
    if error is not None:
        result.failures.append((key, error))
    elif created:
        result.observations_created += 1
    else:
        result.observations_updated += 1


def ingest(
    session: Session,
    adapter: SourceAdapter,
    *,
    client: PoliteHttpClient | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    registry: Mapping[str, RegistryEntry] = REGISTRY,
) -> IngestResult:
    """Run ``adapter`` once. Commits at the end (or rolls everything back for a dry run).

    An HTTP adapter runs only when the source registry allows it (``registry.py``).
    Raises ``SourceRefused`` or ``UserAgentMissing`` before anything is fetched.
    """
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")
    source = _source_for(session, adapter, registry)
    if adapter.uses_network and client is None:
        client = PoliteHttpClient.from_settings()
    result = IngestResult(adapter.name, source.name, dry_run)
    requests_before = client.stats.requests if client else 0
    hits_before = client.stats.cache_hits if client else 0
    run = IngestRun(
        source_id=source.id,
        adapter=adapter.name,
        item_limit=limit,
        started_at=dt.datetime.now(dt.UTC),
    )
    session.add(run)
    session.flush()

    try:
        for item in adapter.discover(client, limit):
            if limit is not None and result.items_discovered >= limit:
                break
            result.items_discovered += 1
            if _already_fetched(session, source, item):
                result.cache_hits += 1
                continue
            try:
                fetched = adapter.fetch(client, item)
            except RobotsDisallowed:
                raise
            except FetchError as exc:
                result.failures.append((item.key, str(exc)))
                continue
            _store_and_normalise(session, adapter, source, fetched, result, item.key)
    except (HttpClientError, ImportFileError) as exc:
        result.error = str(exc)

    if client is not None:
        result.http_requests = client.stats.requests - requests_before
        result.cache_hits += client.stats.cache_hits - hits_before
    if result.error is not None:
        result.status = IngestRunStatus.FAILED
    elif result.failures:
        result.status = IngestRunStatus.PARTIAL
    else:
        result.status = IngestRunStatus.OK

    run.status = result.status
    run.finished_at = dt.datetime.now(dt.UTC)
    run.items_discovered = result.items_discovered
    run.http_requests = result.http_requests
    run.cache_hits = result.cache_hits
    run.documents_stored = result.documents_stored
    run.duplicates = result.duplicates
    run.observations_created = result.observations_created
    run.observations_updated = result.observations_updated
    run.items_failed = result.failed
    run.errors = [
        {"item": key, "reason": reason} for key, reason in result.failures[:MAX_LOGGED_ERRORS]
    ]
    run.error = result.error
    if dry_run:
        session.rollback()
    else:
        session.flush()
        result.run_id = run.id
        session.commit()
    return result


def reparse(session: Session, adapter: SourceAdapter) -> RenormaliseSummary:
    """Rebuild the observations of the adapter's source from stored raw documents only.

    No HTTP client is created, so this cannot touch the network.
    """
    return renormalise(session, adapter.source_name, adapter.to_record, adapter.parser_version)
