"""Ingestion: source adapters, the polite HTTP client and the runner.

``ADAPTERS`` lists the adapters ``apex-mr ingest`` / ``reparse`` know by name. Only
sources whose robots.txt and terms permit automated access get an HTTP adapter; see
``docs/sources.md`` for the research behind that.
"""

from apex_market_reader.sources.base import Fetched, Item, SourceAdapter
from apex_market_reader.sources.csv_source import CsvSource

ADAPTERS: dict[str, type[SourceAdapter]] = {CsvSource.name: CsvSource}

__all__ = ["ADAPTERS", "CsvSource", "Fetched", "Item", "SourceAdapter"]
