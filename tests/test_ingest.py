"""Ingestion framework: the CSV source, an HTTP source on saved HTML fixtures (fake
transport, no network), idempotent re-runs, the run log, dry runs and reparse."""

import datetime as dt
from collections.abc import Iterator, Mapping
from html.parser import HTMLParser
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.enums import (
    AccessMethod,
    IngestRunStatus,
    MileageQualifier,
    MileageUnit,
    NormalisationStatus,
    PriceType,
    ResultStatus,
    SourceType,
)
from apex_market_reader.models import IngestRun, Observation, RawDocument
from apex_market_reader.normalise.schemas import NormalisationError
from apex_market_reader.sources import CsvSource, Fetched, Item, SourceAdapter
from apex_market_reader.sources.http import PoliteHttpClient, TransportResponse
from apex_market_reader.sources.runner import SourceNotCleared, ingest, reparse
from tests.conftest import FIXTURES, ROOT
from tests.test_sources_http import Clock, FakeWeb

TEMPLATE = ROOT / "docs" / "csv_template.csv"
PAGES = FIXTURES / "ingest"
SITE = "https://auctions.example"


def count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


# --------------------------------------------------------------------------- CSV


def test_csv_template_imports_every_example_row(session: Session) -> None:
    r = ingest(session, CsvSource("Template (fictitious)", TEMPLATE))
    assert (r.status, r.items_discovered, r.documents_stored) == (IngestRunStatus.OK, 4, 4)
    assert (r.observations_created, r.failed, r.http_requests) == (4, 0, 0)
    assert count(session, Observation) == 4

    by_id = {o.lot_or_listing_id: o for o in session.scalars(select(Observation))}
    sold, bid, withdrawn, unsold = (by_id[f"TPL-000{i}"] for i in range(1, 5))
    assert (sold.status, sold.price_type, sold.price_amount_minor) == (
        ResultStatus.SOLD,
        PriceType.HAMMER_INCL_PREMIUM,
        9_890_000,
    )
    # "bid to": not sold, the amount is kept as the high bid, in the original currency.
    assert (bid.status, bid.price_type, bid.currency, bid.price_amount_minor) == (
        ResultStatus.NOT_SOLD,
        PriceType.HIGH_BID,
        "GBP",
        14_200_000,
    )
    assert (bid.mileage_value, bid.mileage_unit, bid.mileage_qualifier) == (
        51_000,
        MileageUnit.MI,
        MileageQualifier.BELIEVED,
    )
    assert (withdrawn.status, withdrawn.price_amount_minor) == (ResultStatus.WITHDRAWN, None)
    assert (unsold.currency, unsold.estimate_low_minor) == ("CHF", 110_000_000)
    assert unsold.mileage_value is None and unsold.mileage_qualifier is MileageQualifier.UNKNOWN
    assert withdrawn.chassis_number is None  # not stated: left empty, never guessed

    run = session.scalars(select(IngestRun)).one()
    assert (run.adapter, run.status, run.observations_created) == ("csv", "ok", 4)
    assert run.finished_at is not None and run.errors == []


def test_rerunning_an_ingest_adds_no_duplicates(session: Session) -> None:
    ingest(session, CsvSource("Template (fictitious)", TEMPLATE))
    again = ingest(session, CsvSource("Template (fictitious)", TEMPLATE))
    assert (again.documents_stored, again.duplicates, again.observations_created) == (0, 4, 0)
    assert count(session, Observation) == 4 and count(session, RawDocument) == 4
    assert count(session, IngestRun) == 2


def test_dry_run_writes_nothing(session: Session) -> None:
    r = ingest(session, CsvSource("Template (fictitious)", TEMPLATE), dry_run=True)
    assert (r.dry_run, r.observations_created, r.run_id) == (True, 4, None)
    assert count(session, Observation) == count(session, RawDocument) == 0
    assert count(session, IngestRun) == 0


def test_limit(session: Session) -> None:
    r = ingest(session, CsvSource("Template (fictitious)", TEMPLATE), limit=2)
    assert (r.items_discovered, r.observations_created) == (2, 2)
    with pytest.raises(ValueError):
        ingest(session, CsvSource("Template (fictitious)", TEMPLATE), limit=0)


def test_cli_ingest_and_reparse_csv(session: Session, test_database_url: str, capsys) -> None:
    db = ["--database-url", test_database_url]
    assert main([*db, "ingest", "csv", str(TEMPLATE), "--source-name", "T (fictitious)"]) == 0
    out = capsys.readouterr().out
    assert "observations created:  4" in out and ": ok" in out
    assert main([*db, "reparse", "csv", "--source-name", "T (fictitious)"]) == 0
    assert "observations updated:    4" in capsys.readouterr().out
    assert main([*db, "ingest", "csv"]) == 2  # the csv source needs a file
    session.expire_all()
    assert count(session, Observation) == 4


# --------------------------------------------------------------------------- HTTP source


class _Fields(HTMLParser):
    """Collects <a class="lot" href> links and <dd data-field> texts."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.fields: dict[str, str] = {}
        self.lot_id: str | None = None
        self._field: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "a" and a.get("class") == "lot" and a.get("href"):
            self.links.append(a["href"] or "")
        if a.get("data-lot-id"):
            self.lot_id = a["data-lot-id"]
        self._field = a.get("data-field") if tag == "dd" else None
        if self._field:
            self.fields[self._field] = ""

    def handle_data(self, data: str) -> None:
        if self._field:
            self.fields[self._field] += data

    def handle_endtag(self, tag: str) -> None:
        self._field = None


class FixtureHouse(SourceAdapter):
    """A test-only adapter for the fictitious pages in tests/fixtures/ingest/."""

    name = "fixture-house"
    parser_version = "fixture-1"
    source_type = SourceType.AUCTION_HOUSE
    access_method = AccessMethod.PUBLIC_PAGE
    uses_network = True
    base_url = SITE
    terms_checked = dt.date(2026, 12, 3)
    robots_checked = dt.date(2026, 12, 3)

    def __init__(self, source_name: str = "Fixture house (fictitious)") -> None:
        super().__init__(source_name)

    def discover(self, client: PoliteHttpClient | None, limit: int | None) -> Iterator[Item]:
        assert client is not None
        page = client.get(f"{SITE}/results", max_age=dt.timedelta(hours=24))
        parser = _Fields()
        parser.feed(page.text)
        for href in parser.links[:limit]:
            yield Item(key=href.rsplit("/", 1)[1], url=SITE + href)

    def fetch(self, client: PoliteHttpClient | None, item: Item) -> Fetched:
        assert client is not None and item.url is not None
        resp = client.get(item.url)  # lot pages of past sales: cached for good
        return Fetched(
            url=item.url,
            content_type=resp.content_type,
            content_text=resp.text,
            http_status=resp.status,
            fetched_at=resp.fetched_at,
        )

    def parse(self, raw: RawDocument) -> Mapping[str, str | None]:
        parser = _Fields()
        parser.feed(raw.content_text or "")
        if parser.lot_id is None:
            raise NormalisationError("no lot on the page")
        return {
            **{k: (v.strip() or None) for k, v in parser.fields.items()},
            "source_record_id": parser.lot_id,
            "auction_house": "Fixture house (fictitious)",
            "lot_url": raw.url,
        }


def site_pages(**extra: object) -> dict[str, object]:
    pages: dict[str, object] = {
        f"{SITE}/robots.txt": b"User-agent: *\nDisallow: /account/\n",
        f"{SITE}/results": (PAGES / "results.html").read_bytes(),
    }
    for lot in ("L-101", "L-102", "L-103"):
        pages[f"{SITE}/lots/{lot}"] = (PAGES / f"lot-{lot}.html").read_bytes()
    pages.update(extra)
    return pages


def http_client(tmp_path: Path, web: FakeWeb) -> PoliteHttpClient:
    clock = Clock()
    return PoliteHttpClient(
        user_agent="APEXMarketReader-test/0.1",
        cache_dir=tmp_path / "cache",
        transport=web,
        sleep=clock.sleep,
        clock=clock,
    )


def test_http_source_fetches_stores_raw_and_normalises(session: Session, tmp_path: Path) -> None:
    web = FakeWeb(site_pages())
    r = ingest(session, FixtureHouse(), client=http_client(tmp_path, web), limit=20)
    # robots.txt + results + 3 lots; lot 103 has no model, so it is stored but fails.
    assert (r.http_requests, r.documents_stored, r.observations_created) == (5, 3, 2)
    assert r.status is IngestRunStatus.PARTIAL and r.failures[0][0] == "L-103"
    raws = session.scalars(select(RawDocument).order_by(RawDocument.url)).all()
    assert [x.url for x in raws] == [f"{SITE}/lots/L-10{i}" for i in (1, 2, 3)]
    assert all(x.http_status == 200 and x.content_text for x in raws)
    assert raws[2].normalisation_status is NormalisationStatus.FAILED
    obs = {o.lot_or_listing_id: o for o in session.scalars(select(Observation))}
    assert obs["L-101"].price_type is PriceType.HAMMER_INCL_PREMIUM
    assert obs["L-101"].lot_url == f"{SITE}/lots/L-101"
    assert (obs["L-102"].status, obs["L-102"].price_type) == (
        ResultStatus.NOT_SOLD,
        PriceType.HIGH_BID,
    )
    run = session.scalars(select(IngestRun)).one()
    assert (run.status, run.http_requests, run.items_failed) == ("partial", 5, 1)
    assert run.errors[0]["item"] == "L-103"


def test_http_rerun_makes_no_requests_and_adds_no_duplicates(
    session: Session, tmp_path: Path
) -> None:
    ingest(session, FixtureHouse(), client=http_client(tmp_path, FakeWeb(site_pages())))
    web = FakeWeb(site_pages())
    again = ingest(session, FixtureHouse(), client=http_client(tmp_path, web))
    assert web.calls == [] and again.http_requests == 0
    # 3 lots already stored + the results page from disk (no request, so no robots.txt).
    assert again.cache_hits == 4
    assert (again.documents_stored, again.observations_created) == (0, 0)
    assert count(session, Observation) == 2 and count(session, RawDocument) == 3


def test_reparse_rebuilds_from_raw_without_network(session: Session, tmp_path: Path) -> None:
    ingest(session, FixtureHouse(), client=http_client(tmp_path, FakeWeb(site_pages())))
    session.execute(Observation.__table__.delete())
    session.commit()
    summary = reparse(session, FixtureHouse())  # no client exists, so no network
    assert (summary.processed, summary.created, summary.failed) == (3, 2, 1)
    assert count(session, Observation) == 2


def test_robots_disallow_stops_the_run(session: Session, tmp_path: Path) -> None:
    web = FakeWeb(site_pages(**{f"{SITE}/robots.txt": b"User-agent: *\nDisallow: /lots/\n"}))
    r = ingest(session, FixtureHouse(), client=http_client(tmp_path, web))
    assert r.status is IngestRunStatus.FAILED and "robots.txt" in (r.error or "")
    assert not any("/lots/" in u for u in web.urls())
    assert count(session, RawDocument) == 0
    assert session.scalars(select(IngestRun.status)).one() == "failed"


def test_a_failed_page_is_reported_and_the_run_carries_on(session: Session, tmp_path: Path) -> None:
    gone = TransportResponse(404, {}, b"", "x")
    web = FakeWeb(site_pages(**{f"{SITE}/lots/L-101": gone}))
    r = ingest(session, FixtureHouse(), client=http_client(tmp_path, web))
    assert r.status is IngestRunStatus.PARTIAL
    assert [k for k, _ in r.failures] == ["L-101", "L-103"]
    assert r.observations_created == 1


def test_no_fetching_from_a_source_whose_terms_are_unchecked(
    session: Session, tmp_path: Path
) -> None:
    class Unchecked(FixtureHouse):
        terms_checked = None

    web = FakeWeb(site_pages())
    with pytest.raises(SourceNotCleared):
        ingest(session, Unchecked("Unchecked (fictitious)"), client=http_client(tmp_path, web))
    assert web.calls == []
