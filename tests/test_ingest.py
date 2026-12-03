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
    RestorationStatus,
    ResultStatus,
    SourceType,
)
from apex_market_reader.models import IngestRun, Observation, RawDocument
from apex_market_reader.normalise.schemas import NormalisationError
from apex_market_reader.sources import CsvSource, Fetched, Item, SourceAdapter
from apex_market_reader.sources.http import PoliteHttpClient, TransportResponse
from apex_market_reader.sources.registry import (
    REGISTRY,
    Permission,
    RegistryEntry,
    RegistryError,
    SourceStatus,
    validate,
)
from apex_market_reader.sources.runner import SourceRefused, ingest, reparse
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


CHECKED = dt.date(2026, 12, 3)


def entry(status: SourceStatus, permission: Permission = Permission.NONE) -> RegistryEntry:
    return RegistryEntry(
        "fixture-house",
        "Fixture house (fictitious)",
        "auctions.example",
        status,
        "fictitious test entry",
        robots_checked_at=CHECKED,
        terms_checked_at=CHECKED,
        permission=permission,
    )


FIXTURE_REGISTRY = {"fixture-house": entry(SourceStatus.ELIGIBLE)}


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
    r = ingest(
        session,
        FixtureHouse(),
        registry=FIXTURE_REGISTRY,
        client=http_client(tmp_path, web),
        limit=20,
    )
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
    ingest(
        session,
        FixtureHouse(),
        registry=FIXTURE_REGISTRY,
        client=http_client(tmp_path, FakeWeb(site_pages())),
    )
    web = FakeWeb(site_pages())
    again = ingest(
        session, FixtureHouse(), registry=FIXTURE_REGISTRY, client=http_client(tmp_path, web)
    )
    assert web.calls == [] and again.http_requests == 0
    # 3 lots already stored + the results page from disk (no request, so no robots.txt).
    assert again.cache_hits == 4
    assert (again.documents_stored, again.observations_created) == (0, 0)
    assert count(session, Observation) == 2 and count(session, RawDocument) == 3


def test_reparse_rebuilds_from_raw_without_network(session: Session, tmp_path: Path) -> None:
    ingest(
        session,
        FixtureHouse(),
        registry=FIXTURE_REGISTRY,
        client=http_client(tmp_path, FakeWeb(site_pages())),
    )
    session.execute(Observation.__table__.delete())
    session.commit()
    summary = reparse(session, FixtureHouse())  # no client exists, so no network
    assert (summary.processed, summary.created, summary.failed) == (3, 2, 1)
    assert count(session, Observation) == 2


def test_robots_disallow_stops_the_run(session: Session, tmp_path: Path) -> None:
    web = FakeWeb(site_pages(**{f"{SITE}/robots.txt": b"User-agent: *\nDisallow: /lots/\n"}))
    r = ingest(
        session, FixtureHouse(), registry=FIXTURE_REGISTRY, client=http_client(tmp_path, web)
    )
    assert r.status is IngestRunStatus.FAILED and "robots.txt" in (r.error or "")
    assert not any("/lots/" in u for u in web.urls())
    assert count(session, RawDocument) == 0
    assert session.scalars(select(IngestRun.status)).one() == "failed"


def test_a_failed_page_is_reported_and_the_run_carries_on(session: Session, tmp_path: Path) -> None:
    gone = TransportResponse(404, {}, b"", "x")
    web = FakeWeb(site_pages(**{f"{SITE}/lots/L-101": gone}))
    r = ingest(
        session, FixtureHouse(), registry=FIXTURE_REGISTRY, client=http_client(tmp_path, web)
    )
    assert r.status is IngestRunStatus.PARTIAL
    assert [k for k, _ in r.failures] == ["L-101", "L-103"]
    assert r.observations_created == 1


@pytest.mark.parametrize(
    ("registry", "message"),
    [
        ({"fixture-house": entry(SourceStatus.EXCLUDED)}, "excluded: fictitious test entry"),
        # Excluded stays excluded, even with permission recorded.
        (
            {"fixture-house": entry(SourceStatus.EXCLUDED, Permission.GRANTED)},
            "excluded: fictitious test entry",
        ),
        ({"fixture-house": entry(SourceStatus.UNVERIFIED)}, "unverified: fictitious test entry"),
        (
            {"fixture-house": entry(SourceStatus.NOT_ELIGIBLE, Permission.REQUESTED)},
            "not eligible: fictitious test entry (permission: requested)",
        ),
        ({}, "not in the source registry"),
    ],
)
def test_the_registry_refuses_before_any_request(
    session: Session, tmp_path: Path, registry: dict, message: str
) -> None:
    web = FakeWeb(site_pages())
    with pytest.raises(SourceRefused, match=message.replace("(", r"\(").replace(")", r"\)")):
        ingest(session, FixtureHouse(), client=http_client(tmp_path, web), registry=registry)
    assert web.calls == []
    assert count(session, IngestRun) == 0


@pytest.mark.parametrize("permission", [Permission.GRANTED, Permission.LICENCE])
def test_permission_or_licence_lifts_unverified(
    session: Session, tmp_path: Path, permission: Permission
) -> None:
    registry = {"fixture-house": entry(SourceStatus.UNVERIFIED, permission)}
    r = ingest(
        session,
        FixtureHouse(),
        client=http_client(tmp_path, FakeWeb(site_pages())),
        registry=registry,
    )
    assert r.observations_created == 2


def test_registry_records_the_2026_12_03_findings() -> None:
    status = {k: e.status for k, e in REGISTRY.items()}
    assert status == {
        "artcurial": SourceStatus.EXCLUDED,
        "catawiki": SourceStatus.EXCLUDED,
        "gooding": SourceStatus.NOT_ELIGIBLE,
        "rm-sothebys": SourceStatus.UNVERIFIED,
        "bonhams": SourceStatus.UNVERIFIED,
        "broad-arrow": SourceStatus.UNVERIFIED,
        "collecting-cars": SourceStatus.UNVERIFIED,
        "bring-a-trailer": SourceStatus.UNVERIFIED,
    }
    assert (REGISTRY["artcurial"].robots_checked_at, REGISTRY["artcurial"].terms_checked_at) == (
        CHECKED,
        None,
    )
    assert REGISTRY["catawiki"].terms_checked_at == CHECKED
    assert REGISTRY["gooding"].robots_checked_at == CHECKED
    assert REGISTRY["gooding"].terms_checked_at is None
    assert all(e.permission is Permission.NONE for e in REGISTRY.values())
    unverified = [e for e in REGISTRY.values() if e.status is SourceStatus.UNVERIFIED]
    assert all(e.robots_checked_at is e.terms_checked_at is None for e in unverified)


def test_registry_rejects_an_eligible_source_without_both_checks() -> None:
    half = RegistryEntry(
        "x", "X", "x.example", SourceStatus.ELIGIBLE, "r", robots_checked_at=CHECKED
    )
    with pytest.raises(RegistryError):
        validate((half,))


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("artcurial", "artcurial: excluded: robots.txt disallows /motorcars"),
        ("catawiki", "catawiki: excluded: General Terms (valid from 2026-09-15), Article 9"),
        ("rm-sothebys", "rm-sothebys: unverified: robots.txt and terms of use could not be"),
        ("gooding", "gooding: not eligible: robots.txt allows everything"),
    ],
)
def test_cli_refuses_registered_sources_without_any_request(
    test_database_url: str, capsys, monkeypatch, key: str, message: str
) -> None:
    def no_client(*args: object, **kwargs: object) -> None:
        raise AssertionError("an HTTP client was created")

    monkeypatch.setattr(PoliteHttpClient, "__init__", no_client)
    assert main(["--database-url", test_database_url, "ingest", key, "--limit", "5"]) == 2
    assert message in capsys.readouterr().err


def test_csv_restoration_status_concours_and_project(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "restoration.csv"
    path.write_text(
        "# FICTITIOUS test rows\n"
        "source_record_id,auction_house,make,model,restoration_status\n"
        "R-1,House (fictitious),Porsche,356,Concours\n"
        "R-2,House (fictitious),Jaguar,XK120,PROJECT\n"
        "R-3,House (fictitious),Ferrari,250 GT,restored\n",
        encoding="utf-8",
    )
    r = ingest(session, CsvSource("Restoration (fictitious)", path))
    assert (r.observations_created, r.failed) == (3, 0)
    stored = dict(
        session.execute(select(Observation.lot_or_listing_id, Observation.restoration_status)).all()
    )
    assert stored == {
        "R-1": RestorationStatus.CONCOURS,
        "R-2": RestorationStatus.PROJECT,
        "R-3": RestorationStatus.FULLY_RESTORED,
    }
