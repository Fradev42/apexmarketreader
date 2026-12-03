"""The source-adapter interface.

An adapter knows one source. The runner (``sources/runner.py``) drives it:

1. ``discover(client, limit)`` - the items to fetch (lot pages, CSV rows, ...);
2. ``fetch(client, item)``     - the raw document for one item; the runner stores it
                                 in ``raw_documents`` before anything is parsed;
3. ``parse(raw)``              - the stored document -> a source-specific record. For the
                                 adapters here that is a row in the CSV column vocabulary
                                 (``docs/csv-import.md``), as strings, with ``None`` for
                                 anything the source does not state clearly: never guess;
4. ``normalise(record)``       - the record -> a validated ``NormalisedRecord``, which the
                                 shared upsert (``importer.normalise_raw``) writes to
                                 ``observations``, keyed on (source, source_record_id).

``parse`` and ``normalise`` read only the stored document, so ``apex-mr reparse`` can
rebuild every observation without network access.

Adapters that fetch over HTTP (``uses_network = True``) must use the client they are
given (robots.txt, rate limit, cache) and state when the source's terms and robots.txt
were checked; the runner refuses to fetch from a source without both dates.
"""

import datetime as dt
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from apex_market_reader.enums import AccessMethod, RecordType, SourceType
from apex_market_reader.models import RawDocument
from apex_market_reader.normalise.schemas import NormalisedRecord, normalise_row
from apex_market_reader.sources.http import PoliteHttpClient


@dataclass(frozen=True)
class Item:
    """One thing to fetch. ``key`` identifies it in reports (a lot id, "row 7")."""

    key: str
    url: str | None = None
    payload: Mapping[str, Any] | None = None  # for items that are already data (CSV rows)
    origin: str | None = None


@dataclass(frozen=True)
class Fetched:
    """A raw document as received; exactly one of ``content`` / ``content_text`` is set."""

    url: str | None
    content_type: str | None
    content: dict[str, Any] | None = None
    content_text: str | None = None
    http_status: int | None = None
    fetched_at: dt.datetime | None = None
    origin: str | None = None
    from_cache: bool = False


class SourceAdapter(ABC):
    #: The name used on the command line: ``apex-mr ingest <name>``.
    name: ClassVar[str]
    #: Written to ``raw_documents.parser_version_applied``; bump when parse/normalise change.
    parser_version: ClassVar[str]
    source_type: ClassVar[SourceType]
    access_method: ClassVar[AccessMethod]
    record_type: ClassVar[RecordType] = RecordType.AUCTION_LOT
    uses_network: ClassVar[bool] = False
    base_url: ClassVar[str | None] = None
    #: When the source's terms of use and robots.txt were last read (see docs/sources.md).
    terms_checked: ClassVar[dt.date | None] = None
    robots_checked: ClassVar[dt.date | None] = None

    def __init__(self, source_name: str) -> None:
        #: The ``sources.name`` this adapter writes to.
        self.source_name = source_name

    @abstractmethod
    def discover(self, client: PoliteHttpClient | None, limit: int | None) -> Iterator[Item]:
        """Items to fetch, newest first where the source has an order. Stop at ``limit``."""

    @abstractmethod
    def fetch(self, client: PoliteHttpClient | None, item: Item) -> Fetched:
        """The raw document for ``item``."""

    @abstractmethod
    def parse(self, raw: RawDocument) -> Mapping[str, str | None]:
        """A stored raw document -> a record in the CSV column vocabulary.

        Raise ``NormalisationError`` when the document cannot be read at all.
        """

    def normalise(self, record: Mapping[str, str | None]) -> NormalisedRecord:
        """A parsed record -> a validated ``NormalisedRecord`` (``NormalisationError``)."""
        return normalise_row(record)

    def to_record(self, raw: RawDocument) -> NormalisedRecord:
        return self.normalise(self.parse(raw))
