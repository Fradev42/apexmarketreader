"""Belgian HICP from Eurostat: JSON-stat parsing, refresh with revisions and rebasing
(fake transport on a real-shaped response, no network), deflate and real_return."""

import copy
import datetime as dt
import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.hicp import (
    SERIES_ID,
    EurostatClient,
    HicpError,
    deflate,
    parse_jsonstat,
    real_return,
    refresh_hicp,
)
from apex_market_reader.models import PriceIndex, PriceIndexFetch
from apex_market_reader.sources.http import TransportResponse
from tests.conftest import FIXTURES

# A real response of prc_hicp_minr (BE, TOTAL, all units, since 2025-10), trimmed metadata.
REAL = json.loads((FIXTURES / "hicp" / "prc_hicp_minr_BE_TOTAL_2025-10.json").read_text())
NOW = dt.datetime(2026, 12, 4, 8, 0, tzinfo=dt.UTC)


def m(text: str) -> dt.date:
    return dt.datetime.strptime(text, "%Y-%m").date()


def revised(body: dict[str, Any], period: str, value: float) -> dict[str, Any]:
    """A copy of ``body`` with the I25 value of ``period`` changed."""
    out = copy.deepcopy(body)
    units, times = (
        out["dimension"]["unit"]["category"]["index"],
        out["dimension"]["time"]["category"]["index"],
    )
    flat = units["I25"] * len(times) + times[period]
    out["value"][str(flat)] = value
    return out


def rebased(body: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(body)
    labels = out["dimension"]["unit"]["category"]["label"]
    labels["I25"] = "Index, 2030=100"  # pretend Eurostat moved to a new base
    return out


class FakeEurostat:
    def __init__(self, *bodies: dict[str, Any]) -> None:
        self.bodies = list(bodies)
        self.urls: list[str] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> TransportResponse:
        self.urls.append(url)
        assert headers["User-Agent"].startswith("APEXMarketReader/")
        body = self.bodies.pop(0) if len(self.bodies) > 1 else self.bodies[0]
        return TransportResponse(200, {}, json.dumps(body).encode(), url)

    def params(self, i: int) -> dict[str, str]:
        parts = urlsplit(self.urls[i])
        assert parts.path.endswith("/data/prc_hicp_minr")
        return {k: v[0] for k, v in parse_qs(parts.query).items()}


def client(web: FakeEurostat) -> EurostatClient:
    return EurostatClient(base_url="https://eurostat.example.invalid/1.0", transport=web)


def loaded(session: Session, body: dict[str, Any] = REAL) -> None:
    refresh_hicp(session, client(FakeEurostat(body)), now=NOW)


# --------------------------------------------------------------------------- parsing


def test_parse_picks_the_most_recent_base_and_keeps_flags() -> None:
    s = parse_jsonstat(REAL)
    assert (s.unit, s.base_year) == ("I25", 2025)  # not I15, and not hardcoded
    assert [p.period for p in s.points][:2] == [m("2025-10"), m("2025-11")]
    assert s.points[-1].period == m("2026-11") and s.points[-1].flag == "e"
    assert s.points[0].value == Decimal("100.56") and s.points[0].flag is None
    assert s.flag_labels == {"e": "estimated"}
    assert len(s.points) == 14


def test_parse_rejects_responses_without_an_index_unit() -> None:
    with pytest.raises(HicpError, match="not a JSON-stat"):
        parse_jsonstat({"error": "x"})
    body = copy.deepcopy(REAL)
    body["dimension"]["unit"]["category"]["label"] = {"I25": "Something else"}
    with pytest.raises(HicpError, match="no index unit"):
        parse_jsonstat(body)


# --------------------------------------------------------------------------- refresh


def test_first_refresh_loads_the_full_series(session: Session) -> None:
    web = FakeEurostat(REAL)
    s = refresh_hicp(session, client(web), now=NOW)
    assert (s.inserted, s.updated, s.since, s.http_requests) == (14, 0, None, 1)
    q = web.params(0)
    assert q == {"lang": "EN", "freq": "M", "geo": "BE", "coicop18": "TOTAL"}
    assert (s.latest_period, s.latest_flag, s.base_year) == (m("2026-11"), "e", 2025)
    fetch = session.scalar(select(PriceIndexFetch))
    assert fetch is not None and fetch.raw_response == REAL
    assert fetch.dataset_updated == "2026-12-01T11:00:00+0100"
    row = session.scalar(select(PriceIndex).where(PriceIndex.period == m("2026-10")))
    assert row is not None and row.series_id == SERIES_ID and row.value == Decimal("105.82")


def test_refresh_rereads_13_months_and_applies_revisions(session: Session) -> None:
    loaded(session)
    later = revised(revised(REAL, "2026-10", 105.9), "2026-11", 106.1)
    later["status"] = {}  # November is final now
    web = FakeEurostat(later)
    s = refresh_hicp(session, client(web), now=NOW)
    assert web.params(0)["sinceTimePeriod"] == "2025-11"  # 13 months up to 2026-11
    assert (s.inserted, s.updated, s.unchanged) == (0, 2, 12)
    nov = session.scalar(select(PriceIndex).where(PriceIndex.period == m("2026-11")))
    assert nov is not None and (nov.value, nov.flag) == (Decimal("106.1"), None)


def test_a_rebase_replaces_the_whole_series(session: Session) -> None:
    loaded(session)
    web = FakeEurostat(rebased(REAL))
    s = refresh_hicp(session, client(web), now=NOW)
    assert s.rebased and s.base_year == 2030 and s.http_requests == 2
    assert "sinceTimePeriod" in web.params(0) and "sinceTimePeriod" not in web.params(1)
    bases = session.scalars(select(PriceIndex.base_year).distinct()).all()
    assert bases == [2030]


# --------------------------------------------------------------------------- deflate


def test_deflate_to_the_latest_month_is_provisional_when_it_is_an_estimate(
    session: Session,
) -> None:
    loaded(session)
    d = deflate(session, Decimal("100000"), dt.date(2025, 10, 18))
    assert (d.price_month, d.target_month) == (m("2025-10"), m("2026-11"))
    assert (d.index_price, d.index_target) == (Decimal("100.56"), Decimal("106"))
    assert d.real_eur == (Decimal(100000) * Decimal("106") / Decimal("100.56")).quantize(
        Decimal("0.01")
    )
    assert d.real_eur == Decimal("105409.71")
    assert d.provisional and "flagged 'e'" in d.notes[0]


def test_deflate_to_a_final_month_is_not_provisional(session: Session) -> None:
    loaded(session)
    d = deflate(session, 50000, dt.date(2026, 1, 31), target_month=dt.date(2026, 10, 1))
    assert not d.provisional and d.index_price == Decimal("99.54")
    assert d.real_eur == Decimal("53154.51")


def test_a_price_newer_than_the_index_uses_the_latest_and_is_provisional(
    session: Session,
) -> None:
    loaded(session)
    d = deflate(session, 1000, dt.date(2027, 1, 5))
    assert d.price_month == m("2026-11") and d.real_eur == Decimal("1000.00")
    assert d.provisional and any("no index yet" in n for n in d.notes)


def test_months_before_the_series_and_an_empty_series_raise(session: Session) -> None:
    with pytest.raises(HicpError, match="empty"):
        deflate(session, 1, dt.date(2025, 10, 1))
    loaded(session)
    with pytest.raises(HicpError, match="before the HICP series starts"):
        deflate(session, 1, dt.date(2024, 5, 1))


def test_real_return(session: Session) -> None:
    loaded(session)
    r = real_return(session, 100000, dt.date(2025, 10, 1), 110000, dt.date(2026, 10, 20))
    assert r.nominal_pct == Decimal("10.00")
    # 110000 / (100000 * 105.82 / 100.56) - 1 = 4.53 %
    assert r.real_pct == Decimal("4.53")
    assert (r.index_start, r.index_end) == (Decimal("100.56"), Decimal("105.82"))
    assert not r.provisional


def test_cli_refresh_hicp(session: Session, test_database_url: str, capsys, monkeypatch) -> None:
    web = FakeEurostat(REAL)
    monkeypatch.setattr(EurostatClient, "from_settings", classmethod(lambda cls: client(web)))
    assert main(["--database-url", test_database_url, "refresh-hicp"]) == 0
    out = capsys.readouterr().out
    assert "unit:          I25 (base 2025=100)" in out
    assert "series:        2025-10 .. 2026-11 [e: estimated]" in out
    assert session.scalar(select(func.count()).select_from(PriceIndex)) == 14
