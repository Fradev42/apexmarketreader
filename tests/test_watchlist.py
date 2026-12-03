"""The watchlist: loading and validation, the matcher, the request planner, and
watchlist-aware ingestion (only-watchlist skipping, request budgets, rematch)."""

import datetime as dt
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.enums import AccessMethod, IngestRunStatus, NormalisationStatus, SourceType
from apex_market_reader.models import IngestRun, Observation, RawDocument
from apex_market_reader.sources import CsvSource, Fetched, Item, SourceAdapter
from apex_market_reader.sources.http import PoliteHttpClient
from apex_market_reader.sources.planner import plan_requests
from apex_market_reader.sources.runner import ingest
from apex_market_reader.watchlist import (
    Watchlist,
    WatchlistEntry,
    WatchlistError,
    find_match,
    load_watchlist,
    match_watchlist,
    normalise_text,
    rematch,
)
from tests.conftest import FIXTURES, ROOT
from tests.test_ingest import FIXTURE_REGISTRY, SITE, http_client
from tests.test_sources_http import FakeWeb

WATCHLIST = ROOT / "config" / "watchlist.yaml"


@pytest.fixture(scope="module")
def wl() -> Watchlist:
    return load_watchlist(WATCHLIST)


def match_id(wl: Watchlist, title: str, year: int | None = None) -> str | None:
    found = match_watchlist(None, None, None, year, title, wl)
    return found.id if found else None


# --------------------------------------------------------------------------- file


def test_the_watchlist_file_has_25_entries_across_tiers_a_to_d(wl: Watchlist) -> None:
    tiers = {t: sum(e.tier == t for e in wl.entries) for t in "ABCD"}
    assert len(wl.entries) == 25
    assert tiers == {"A": 7, "B": 13, "C": 3, "D": 2}
    assert wl.version >= 1
    for e in wl.entries:  # the priorities given per tier
        assert e.priority == {"A": 2, "B": 1, "C": 3, "D": 3}[e.tier], e.id
        assert e.year_from <= e.year_to
        assert e.source_refs


def _write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "watchlist.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def _valid_entry(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "test-model",
        "make": "Testmake",
        "model": "Model",
        "year_from": 1990,
        "year_to": 1995,
        "tier": "B",
        "priority": 1,
        "aliases": ["Model"],
    }
    base.update(over)
    return base


def test_a_minimal_file_loads(tmp_path: Path) -> None:
    wl = load_watchlist(_write(tmp_path, {"version": 3, "entries": [_valid_entry()]}))
    assert wl.version == 3 and wl.entries[0].id == "test-model"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"version": 1, "entries": [_valid_entry(tier="E")]}, "entry 0 (test-model).tier"),
        ({"version": 1, "entries": [_valid_entry(priority=4)]}, "entry 0 (test-model).priority"),
        (
            {"version": 1, "entries": [_valid_entry(year_from=1999, year_to=1990)]},
            "year_from 1999 is after year_to 1990",
        ),
        ({"version": 1, "entries": [_valid_entry(aliases=[])]}, "aliases"),
        ({"version": 1, "entries": [_valid_entry(aliases=["--"])]}, "empty once normalised"),
        ({"version": 1, "entries": [_valid_entry(colour="red")]}, "colour"),
        ({"version": 1, "entries": [_valid_entry(id="Not A Slug")]}, "entry 0 (Not A Slug).id"),
        ({"version": 1, "entries": [_valid_entry(), _valid_entry()]}, "repeats"),
        ({"version": 1, "entries": []}, "entries"),
        ({"entries": [_valid_entry()]}, "version"),
        (
            {"version": 1, "entries": [_valid_entry(exclude_keywords=["model"])]},
            "also excluded",
        ),
    ],
)
def test_invalid_files_fail_loudly(tmp_path: Path, data: object, message: str) -> None:
    with pytest.raises(WatchlistError) as err:
        load_watchlist(_write(tmp_path, data))
    assert message in str(err.value)
    assert "watchlist.yaml" in str(err.value)


def test_unreadable_or_non_yaml_files_fail_loudly(tmp_path: Path) -> None:
    with pytest.raises(WatchlistError, match="cannot read"):
        load_watchlist(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: [1\n", encoding="utf-8")
    with pytest.raises(WatchlistError, match="not valid YAML"):
        load_watchlist(bad)
    bad.write_text("- just a list\n", encoding="utf-8")
    with pytest.raises(WatchlistError, match="expected a mapping"):
        load_watchlist(bad)


# --------------------------------------------------------------------------- matcher


def test_normalise_text() -> None:
    assert normalise_text("  Flügeltürer GT-R, 2.7 ") == "flugelturer gt r 2 7"
    assert normalise_text("MX-5") == normalise_text("mx 5") == "mx 5"
    assert normalise_text(None) == ""


@pytest.mark.parametrize(
    ("title", "year", "expected"),
    [
        # Tier A
        ("1990 Ferrari F40", None, "ferrari-f40"),
        ("1996 Ferrari F50", None, "ferrari-f50"),
        ("1985 Ferrari 288 GTO", None, "ferrari-288-gto"),
        ("2005 Porsche Carrera GT", None, "porsche-carrera-gt"),
        ("1973 Porsche 911 Carrera RS 2.7 Touring", None, "porsche-911-carrera-rs-2-7"),
        ("1955 Mercedes-Benz 300 SL Gullwing", None, "mercedes-benz-300-sl-gullwing"),
        ("1958 Mercedes-Benz 300SL Roadster", None, "mercedes-benz-300-sl-roadster"),
        ("Mercedes 300 SL Flügeltürer", 1956, "mercedes-benz-300-sl-gullwing"),
        # Tier B
        ("1995 Porsche 911 Carrera 2 (993)", 1995, "porsche-911-993"),
        ("1991 Porsche 911 Carrera 4 (964)", None, "porsche-911-964"),
        ("1999 Porsche 911 (996) Carrera 2 3.4 Coupé", None, "porsche-911-996-carrera-2-3-4"),
        ("1988 BMW M3 (E30)", None, "bmw-m3-e30"),
        ("2007 BMW M5 E61 Touring V10", None, "bmw-m5-e60-e61"),
        ("2006 Ferrari F430 F1 Coupé", None, "ferrari-f430-coupe"),
        ("2008 Ferrari 430 Scuderia", None, "ferrari-f430-coupe"),
        ("2009 Ferrari Scuderia Spider 16M", None, "ferrari-f430-spider"),
        ("1991 Acura NSX", None, "honda-nsx-na1-na2"),
        ("1994 Toyota Supra Twin Turbo (A80)", None, "toyota-supra-a80"),
        ("1997 Nissan Skyline GT-R V-Spec (BCNR33)", None, "nissan-skyline-gt-r-r33"),
        ("1995 Audi S6 Plus Avant", None, "audi-s6-c4-4-2-v8"),
        ("1995 Volvo 850 T-5R", None, None),  # "T-5R" is not one of the written aliases
        ("1995 Volvo 850 T5-R Estate", None, "volvo-850-t5-r"),
        ("1993 Ford Escort RS2000 4x4", None, "ford-escort-rs2000-4x4"),
        # Tier C
        ("1989 Volkswagen Golf GTI Mk2 16V", None, "volkswagen-golf-gti-mk2"),
        ("1996 VW Golf VR6 Highline", None, "volkswagen-golf-vr6-mk3"),
        ("2001 Mazda MX-5 NB 1.8", None, "mazda-mx-5-nb"),
        # Tier D
        ("1970 Alfa Romeo 1750 GT Veloce", None, "alfa-romeo-gtv-1750-2000-bertone"),
        ("1972 Alfa Romeo GTV 2000 Bertone", None, "alfa-romeo-gtv-1750-2000-bertone"),
        ("1978 Alfa Romeo Spider 2000 Veloce", None, "alfa-romeo-spider-2000-veloce"),
    ],
)
def test_positive_titles(wl: Watchlist, title: str, year: int | None, expected: str) -> None:
    assert match_id(wl, title, year) == expected


@pytest.mark.parametrize(
    ("title", "year"),
    [
        # Tier A
        ("1963 Ferrari 250 GTO", None),  # the GTO alias, but outside 1984-1987
        ("1974 Porsche 911 Carrera RS 3.0", None),
        ("1973 Porsche 911 Carrera RS 2.7 Replica", None),
        ("1957 Mercedes-Benz 300 SL", None),  # neither coupé nor roadster stated: no guess
        ("2011 Mercedes-Benz SLS AMG Gullwing", None),
        ("2015 Porsche 918 Spyder", None),
        # Tier B
        ("2001 Porsche 996 Turbo", 2001),
        ("2000 Porsche 911 (996) Carrera 4", None),
        ("2004 Porsche 996 GT3 RS", None),
        ("1999 Nissan Skyline GT-R V-Spec (R34)", None),
        ("1996 Nissan Skyline GTS-t (R33)", None),
        ("2017 Acura NSX", None),
        ("1994 Audi S6 2.2 20V Turbo", None),
        ("1996 BMW M3 (E36) Coupé", None),
        ("1990 Porsche 911 Carrera 4 (964) backdate", None),
        ("2010 Ferrari F430 Challenge", None),
        ("2020 Toyota GR Supra", None),
        # Tier C
        ("2015 Volkswagen Golf GTI Mk7", None),
        ("Volkswagen Golf GTI Mk7", None),  # no year: still excluded by name
        ("1980 Volkswagen Golf GTI Mk1", None),
        ("1999 VW Golf IV VR6", None),
        ("1991 Mazda MX-5 NA", None),
        # Tier D
        ("1966 Alfa Romeo Spider Duetto", None),
        ("1984 Alfa Romeo GTV6", None),
        ("1968 Alfa Romeo Spider 1750 Veloce", None),
        ("1990 Alfa Romeo Spider 2000 Veloce", None),  # alias, but after 1982
    ],
)
def test_negative_titles(wl: Watchlist, title: str, year: int | None) -> None:
    assert match_id(wl, title, year) is None


def test_996_turbo_is_not_the_996_c2_and_mk7_is_not_mk2(wl: Watchlist) -> None:
    assert match_id(wl, "2001 Porsche 996 Turbo") != "porsche-911-996-carrera-2-3-4"
    assert match_id(wl, "Golf GTI Mk7", 2015) != "volkswagen-golf-gti-mk2"
    assert match_id(wl, "Golf GTI Mk7", 1990) != "volkswagen-golf-gti-mk2"


@pytest.mark.parametrize(
    ("year", "expected"),
    [
        (1993, None),
        (1994, "porsche-911-993"),
        (1998, "porsche-911-993"),
        (1999, None),
    ],
)
def test_year_bounds_are_inclusive(wl: Watchlist, year: int, expected: str | None) -> None:
    assert match_id(wl, "Porsche 911 Carrera (993)", year) == expected


def test_the_year_comes_from_the_parameter_before_the_title(wl: Watchlist) -> None:
    assert match_id(wl, "1999 Porsche 911 (993)", 1996) == "porsche-911-993"
    assert match_id(wl, "1999 Porsche 911 (993)") is None
    # No year anywhere: the year check is skipped, everything else still applies.
    assert match_id(wl, "Porsche 911 (993) Carrera") == "porsche-911-993"


def test_structured_fields_match_like_a_title(wl: Watchlist) -> None:
    found = match_watchlist("Mercedes Benz", "300SL", "Gullwing", 1955, None, wl)
    assert found is not None and found.id == "mercedes-benz-300-sl-gullwing"
    assert match_watchlist("Porsche", "911", "Carrera 3.2", 1987, None, wl) is None
    # The make must appear: "M3" on its own is not enough.
    assert match_watchlist(None, None, None, 1988, "Lancer M3 E30", wl) is None


def test_variants_are_flags_on_the_entry(wl: Watchlist) -> None:
    scuderia = find_match(None, None, None, 2008, "Ferrari 430 Scuderia", wl)
    assert scuderia is not None and scuderia.variant is not None
    assert (scuderia.entry.id, scuderia.variant.id) == ("ferrari-f430-coupe", "scuderia")
    plain = find_match(None, None, None, 2006, "Ferrari F430 Coupé", wl)
    assert plain is not None and plain.variant is None
    touring = find_match("Porsche", "911", "Carrera RS 2.7 Touring", 1973, None, wl)
    assert touring is not None and touring.variant is not None
    assert touring.variant.id == "touring"


def test_two_equally_specific_entries_give_no_match(tmp_path: Path) -> None:
    wl = load_watchlist(
        _write(
            tmp_path,
            {
                "version": 1,
                "entries": [
                    _valid_entry(id="one", aliases=["Alpha"]),
                    _valid_entry(id="two", aliases=["Alpha"]),
                    _valid_entry(id="three", aliases=["Alpha Beta"]),
                ],
            },
        )
    )
    assert match_id(wl, "1992 Testmake Alpha") is None
    assert match_id(wl, "1992 Testmake Alpha Beta") == "three"  # the longer alias wins


def test_changing_the_file_changes_matching_without_code(tmp_path: Path, wl: Watchlist) -> None:
    data = yaml.safe_load(WATCHLIST.read_text(encoding="utf-8"))
    for raw in data["entries"]:
        if raw["id"] == "porsche-911-996-carrera-2-3-4":
            raw["exclude_keywords"] = [k for k in raw["exclude_keywords"] if k != "Turbo"]
    edited = load_watchlist(_write(tmp_path, data))
    assert match_id(wl, "2001 Porsche 996 Turbo") is None
    assert match_id(edited, "2001 Porsche 996 Turbo") == "porsche-911-996-carrera-2-3-4"


# --------------------------------------------------------------------------- planner

NOW = dt.datetime(2026, 12, 3, 6, 0, tzinfo=dt.UTC)


def _entries(*spec: tuple[str, int]) -> list[WatchlistEntry]:
    return [
        WatchlistEntry.model_validate(_valid_entry(id=i, priority=p, aliases=[i])) for i, p in spec
    ]


def test_planner_respects_the_budget_and_priority_order() -> None:
    entries = _entries(("c", 3), ("a", 2), ("b1", 1), ("b2", 1))
    plan = plan_requests(entries, budget=3, now=NOW, last_queried={})
    assert [q.entry.id for q in plan.queries] == ["b1", "b2", "a"]
    assert plan.planned == 3 and plan.over_budget == ["c"] and plan.not_due == []
    assert plan_requests(entries, budget=0, now=NOW, last_queried={}).queries == []


def test_planner_counts_the_cost_per_query() -> None:
    plan = plan_requests(
        _entries(("a", 1), ("b", 1), ("c", 1)),
        budget=5,
        now=NOW,
        last_queried={},
        cost_per_query=2,
    )
    assert [q.entry.id for q in plan.queries] == ["a", "b"]
    assert plan.planned == 4 and plan.over_budget == ["c"]


@pytest.mark.parametrize(
    ("priority", "days_ago", "due"),
    [
        (1, 0, True),  # every run
        (2, 3, False),
        (2, 7, True),  # weekly
        (3, 20, False),
        (3, 30, True),  # monthly
    ],
)
def test_planner_cadence(priority: int, days_ago: int, due: bool) -> None:
    entries = _entries(("x", priority))
    last = {"x": NOW - dt.timedelta(days=days_ago)}
    plan = plan_requests(entries, budget=10, now=NOW, last_queried=last)
    assert ([q.entry.id for q in plan.queries] == ["x"]) is due
    assert (plan.not_due == ["x"]) is not due


def test_a_small_budget_rotates_least_recently_queried_first() -> None:
    entries = _entries(("a", 1), ("b", 1), ("c", 1))
    last: dict[str, dt.datetime] = {}
    seen = []
    for run in range(3):
        now = NOW + dt.timedelta(hours=run)
        plan = plan_requests(entries, budget=1, now=now, last_queried=last)
        (query,) = plan.queries
        seen.append(query.entry.id)
        last[query.entry.id] = now
    assert sorted(seen) == ["a", "b", "c"]


def test_planner_rejects_nonsense() -> None:
    with pytest.raises(ValueError):
        plan_requests([], budget=-1, now=NOW, last_queried={})
    with pytest.raises(ValueError):
        plan_requests([], budget=1, now=NOW, last_queried={}, cost_per_query=0)


# --------------------------------------------------------------------------- ingestion

LOTS = {
    "porsche-911-993": [("Q-1", "Porsche", "911", "Carrera 2 (993)", "1995")],
    "porsche-911-964": [
        ("Q-2", "Porsche", "911", "Carrera 4 (964)", "1991"),
        ("Q-3", "Porsche", "911", "Carrera 3.2", "1987"),  # the search was too broad
    ],
}


class FixtureApi(SourceAdapter):
    """A test-only paid search API: one search request per watchlist entry."""

    name = "fixture-house"
    parser_version = "fixture-api-1"
    source_type = SourceType.AUCTION_HOUSE
    access_method = AccessMethod.LICENSED_API
    uses_network = True
    base_url = SITE
    paid = True
    supports_queries = True

    def __init__(self, source_name: str = "Fixture API (fictitious)") -> None:
        super().__init__(source_name)
        self.asked: list[str] = []

    def discover(self, client: PoliteHttpClient | None, limit: int | None) -> Iterator[Item]:
        raise AssertionError("a query source is never asked for everything")

    def discover_watchlist(
        self, client: PoliteHttpClient | None, entry: WatchlistEntry, limit: int | None
    ) -> Iterator[Item]:
        assert client is not None
        self.asked.append(entry.id)
        client.get(f"{SITE}/search?q={entry.id}")
        for lot_id, make, model, variant, year in LOTS.get(entry.id, [])[:limit]:
            yield Item(
                key=lot_id,
                payload={
                    "id": lot_id,
                    "make": make,
                    "model": model,
                    "variant": variant,
                    "year": year,
                },
            )

    def fetch(self, client: PoliteHttpClient | None, item: Item) -> Fetched:
        return Fetched(url=None, content_type="application/json", content=dict(item.payload or {}))

    def parse(self, raw: RawDocument) -> Mapping[str, str | None]:
        c = raw.content or {}
        return {
            "source_record_id": c["id"],
            "auction_house": "Fixture API (fictitious)",
            "sale_date": "2026-11-01",
            "make": c["make"],
            "model": c["model"],
            "variant": c["variant"],
            "model_year": c["year"],
            "currency": "EUR",
            "result_status": "sold",
            "result_price": "100000",
            "price_type": "hammer",
        }


def api_web(wl: Watchlist) -> FakeWeb:
    pages: dict[str, object] = {f"{SITE}/robots.txt": b"User-agent: *\nAllow: /\n"}
    for e in wl.entries:
        pages[f"{SITE}/search?q={e.id}"] = b"{}"
    return FakeWeb(pages)


def test_a_query_source_asks_only_about_planned_entries_within_budget(
    session: Session, tmp_path: Path, wl: Watchlist
) -> None:
    adapter = FixtureApi()
    web = api_web(wl)
    r = ingest(
        session,
        adapter,
        client=http_client(tmp_path, web),
        registry=FIXTURE_REGISTRY,
        watchlist=wl,
        budget=6,
        now=NOW,
    )
    # Budget 6: one request kept for robots.txt, five searches, priority 1 (tier B) first.
    assert r.request_budget == 6 and r.requests_planned == 5
    assert len(adapter.asked) == 5
    assert all(wl.by_id()[i].priority == 1 for i in adapter.asked)
    assert r.http_requests <= 6
    assert all(url.startswith(f"{SITE}/search") or url.endswith("robots.txt") for url in web.urls())

    run = session.get(IngestRun, r.run_id)
    assert run is not None
    assert (run.request_budget, run.requests_planned, run.http_requests) == (6, 5, r.http_requests)
    assert [q["watchlist_id"] for q in run.queries] == adapter.asked
    # robots.txt is fetched during the first search and counts towards it.
    assert sum(q["requests"] for q in run.queries) == run.http_requests == 6
    assert run.watchlist_version == wl.version


def test_paid_sources_keep_only_watchlist_records_but_never_drop_raw(
    session: Session, tmp_path: Path, wl: Watchlist
) -> None:
    r = ingest(
        session,
        FixtureApi(),
        client=http_client(tmp_path, api_web(wl)),
        registry=FIXTURE_REGISTRY,
        watchlist=wl,
        budget=30,
        now=NOW,
    )
    assert r.status is IngestRunStatus.OK
    assert (r.records_matched, r.records_unmatched, r.records_skipped) == (2, 0, 1)
    obs = {o.lot_or_listing_id: o for o in session.scalars(select(Observation))}
    assert {k: o.watchlist_id for k, o in obs.items()} == {
        "Q-1": "porsche-911-993",
        "Q-2": "porsche-911-964",
    }
    assert obs["Q-2"].watchlist_variant == "carrera-4"
    raw = {(d.content or {})["id"]: d for d in session.scalars(select(RawDocument))}
    assert set(raw) == {"Q-1", "Q-2", "Q-3"}  # the skipped record's raw document stays
    assert raw["Q-3"].normalisation_status is NormalisationStatus.SKIPPED
    assert "not on the watchlist" in (raw["Q-3"].normalisation_error or "")


def test_only_watchlist_can_be_turned_off(session: Session, tmp_path: Path, wl: Watchlist) -> None:
    r = ingest(
        session,
        FixtureApi(),
        client=http_client(tmp_path, api_web(wl)),
        registry=FIXTURE_REGISTRY,
        watchlist=wl,
        budget=30,
        now=NOW,
        only_watchlist=False,
    )
    assert (r.records_matched, r.records_unmatched, r.records_skipped) == (2, 1, 0)
    q3 = session.scalar(select(Observation).where(Observation.lot_or_listing_id == "Q-3"))
    assert q3 is not None and q3.watchlist_id is None


def test_the_client_stops_at_the_budget_even_if_the_estimate_is_low(
    session: Session, tmp_path: Path, wl: Watchlist
) -> None:
    class Greedy(FixtureApi):
        requests_per_query = 1  # each search actually costs two requests

        def discover_watchlist(self, client, entry, limit):  # type: ignore[no-untyped-def]
            assert client is not None
            client.get(f"{SITE}/search?q={entry.id}&page=2")
            yield from super().discover_watchlist(client, entry, limit)

    pages = {f"{SITE}/robots.txt": b"User-agent: *\nAllow: /\n"}
    for e in wl.entries:
        pages[f"{SITE}/search?q={e.id}"] = b"{}"
        pages[f"{SITE}/search?q={e.id}&page=2"] = b"{}"
    r = ingest(
        session,
        Greedy(),
        client=http_client(tmp_path, FakeWeb(pages)),
        registry=FIXTURE_REGISTRY,
        watchlist=wl,
        budget=5,
        now=NOW,
    )
    assert r.http_requests == 5 and r.budget_reached
    assert r.status is IngestRunStatus.PARTIAL
    run = session.get(IngestRun, r.run_id)
    assert run is not None and run.error == "request budget of 5 reached"


def test_cadence_across_runs(session: Session, tmp_path: Path, wl: Watchlist) -> None:
    def run(now: dt.datetime) -> list[str]:
        adapter = FixtureApi()
        ingest(
            session,
            adapter,
            client=http_client(tmp_path, api_web(wl)),
            registry=FIXTURE_REGISTRY,
            watchlist=wl,
            budget=100,
            now=now,
        )
        return adapter.asked

    first = run(NOW)
    assert len(first) == 25  # everything is due once
    by_priority = {p: {e.id for e in wl.entries if e.priority == p} for p in (1, 2, 3)}
    assert set(run(NOW + dt.timedelta(days=1))) == by_priority[1]
    assert set(run(NOW + dt.timedelta(days=8))) == by_priority[1] | by_priority[2]
    assert set(run(NOW + dt.timedelta(days=31))) == set(first)


def test_csv_imports_everything_and_marks_matches(session: Session, wl: Watchlist) -> None:
    r = ingest(session, CsvSource("Template (fictitious)", ROOT / "docs" / "csv_template.csv"))
    assert r.records_skipped == 0
    assert r.records_matched + r.records_unmatched == r.observations_created == 4
    by_id = {o.lot_or_listing_id: o.watchlist_id for o in session.scalars(select(Observation))}
    assert by_id["TPL-0004"] == "mercedes-benz-300-sl-roadster"
    assert by_id["TPL-0001"] is None  # a 911 Carrera 3.2 is not on the list


def test_rematch_sets_watchlist_ids_on_existing_rows(session: Session, wl: Watchlist) -> None:
    ingest(session, CsvSource("Sample (fictitious)", FIXTURES / "sample_auction_results.csv"))
    session.execute(Observation.__table__.update().values(watchlist_id=None))
    session.commit()
    s = rematch(session, watchlist=wl)
    assert s.total == s.matched + s.unmatched > 0
    assert s.matched == 2 and s.changed == s.matched
    assert s.by_entry is not None
    assert {"porsche-911-carrera-rs-2-7", "mercedes-benz-300-sl-gullwing"} <= set(s.by_entry)
    again = rematch(session, watchlist=wl)
    assert again.changed == 0
    with pytest.raises(LookupError):
        rematch(session, "no such source", wl)


# --------------------------------------------------------------------------- CLI


def test_cli_watchlist_list_and_match(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["watchlist", "list"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "Watchlist version 1: 25 entries (A 7, B 13, C 3, D 2)"
    assert len(out.splitlines()) == 26

    assert main(["watchlist", "match", "1995 Porsche 911 Carrera 2 (993)", "--year", "1995"]) == 0
    assert capsys.readouterr().out.startswith("match: porsche-911-993 ")
    assert main(["watchlist", "match", "2001 Porsche 996 Turbo", "--year", "2001"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("no match")
    assert "porsche-911-996-carrera-2-3-4: excluded by 'turbo'" in out


def test_cli_rematch(session: Session, test_database_url: str, capsys) -> None:
    ingest(session, CsvSource("Template (fictitious)", ROOT / "docs" / "csv_template.csv"))
    assert main(["--database-url", test_database_url, "rematch"]) == 0
    out = capsys.readouterr().out
    assert "observations:  4" in out and "mercedes-benz-300-sl-roadster" in out
