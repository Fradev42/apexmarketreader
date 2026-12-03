"""CSV source: auction results collected by hand, in the format of ``docs/csv-import.md``
(template: ``docs/csv_template.csv``). Each row is one item; nothing is fetched."""

from collections.abc import Iterator, Mapping
from pathlib import Path

from apex_market_reader.enums import AccessMethod, SourceType
from apex_market_reader.importer import CSV_CONTENT_TYPE, PARSER_VERSION, read_csv_rows
from apex_market_reader.models import RawDocument
from apex_market_reader.normalise.schemas import CSV_COLUMNS, NormalisationError
from apex_market_reader.sources.base import Fetched, Item, SourceAdapter
from apex_market_reader.sources.http import PoliteHttpClient

DEFAULT_SOURCE_NAME = "Manual CSV"


class CsvSource(SourceAdapter):
    name = "csv"
    parser_version = PARSER_VERSION  # same parser as `apex-mr import-csv`
    source_type = SourceType.APEX_INTERNAL
    access_method = AccessMethod.MANUAL

    def __init__(self, source_name: str = DEFAULT_SOURCE_NAME, path: Path | None = None) -> None:
        super().__init__(source_name)
        self.path = path
        self.unknown_columns: list[str] = []

    def discover(self, client: PoliteHttpClient | None, limit: int | None) -> Iterator[Item]:
        if self.path is None:
            raise ValueError("the csv source needs a file: apex-mr ingest csv <file>")
        header, rows = read_csv_rows(self.path)  # ImportFileError for a bad file
        self.unknown_columns = [c for c in header if c not in CSV_COLUMNS]
        for count, (row_number, row) in enumerate(rows):
            if limit is not None and count >= limit:
                return
            yield Item(
                key=f"row {row_number}",
                payload=row,
                origin=f"{self.path.name}:row {row_number}",
            )

    def fetch(self, client: PoliteHttpClient | None, item: Item) -> Fetched:
        return Fetched(
            url=None,
            content_type=CSV_CONTENT_TYPE,
            content=dict(item.payload or {}),
            origin=item.origin,
        )

    def parse(self, raw: RawDocument) -> Mapping[str, str | None]:
        content = raw.content or {}
        if "__malformed__" in content:
            raise NormalisationError("wrong number of columns for the header")
        return content
