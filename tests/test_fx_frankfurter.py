"""EUR conversion at the ECB rate of the sale date: Frankfurter client (fake transport, no
network), the rate cache, weekend fallback, EUR identity, unknown currencies, backfill."""

import datetime as dt
import json
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.fx import FxError, convert_to_eur
from apex_market_reader.fx_frankfurter import FrankfurterClient, backfill_eur, plan_ranges
from apex_market_reader.importer import import_csv
from apex_market_reader.models import FxFetch, FxRate, Observation
from apex_market_reader.sources.http import TransportResponse

NOW = dt.datetime(2026, 12, 4, 8, 0, tzinfo=dt.UTC)
# AUD is left out on purpose: it plays a currency the ECB does not publish.
# Real-shaped ECB records (values as Frankfurter returned them for these dates).
ECB = {
    "2025-01-03": {"USD": 1.0299, "GBP": 0.82993},  # Friday
    "2025-01-06": {"USD": 1.0426, "GBP": 0.83098},  # Monday
    "2025-01-07": {"USD": 1.0393, "GBP": 0.82915},
}
CURRENCIES = [
    {"iso_code": c, "start_date": "1999-01-04", "end_date": "2026-12-03"}
    for c in ("USD", "GBP", "CHF", "EUR")
]


class FakeFrankfurter:
    """Serves /currencies and /providers/ECB/rates from ``ECB``; records every URL."""

    def __init__(self, fail: list[int] | None = None) -> None:
        self.urls: list[str] = []
        self.fail = list(fail or [])

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> TransportResponse:
        self.urls.append(url)
        assert headers["User-Agent"].startswith("APEXMarketReader/")
        if self.fail:
            return TransportResponse(self.fail.pop(0), {}, b'{"status":503}', url)
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path.endswith("/currencies"):
            assert q == {"providers": "ECB"}
            return TransportResponse(200, {}, json.dumps(CURRENCIES).encode(), url)
        assert parts.path.endswith("/providers/ECB/rates") and q["base"] == "EUR"
        quotes = q["quotes"].split(",")
        for c in quotes:
            if c not in {x["iso_code"] for x in CURRENCIES}:
                body = {"status": 422, "message": f"invalid currency: {c}"}
                return TransportResponse(422, {}, json.dumps(body).encode(), url)
        start, end = dt.date.fromisoformat(q["from"]), dt.date.fromisoformat(q["to"])
        out = [
            {"date": d, "base": "EUR", "quote": c, "rate": r}
            for d, rates in sorted(ECB.items())
            if start <= dt.date.fromisoformat(d) <= end
            for c, r in sorted(rates.items())
            if c in quotes
        ]
        return TransportResponse(200, {}, json.dumps(out).encode(), url)

    @property
    def rate_requests(self) -> int:
        return sum("/rates" in u for u in self.urls)


def client(web: FakeFrankfurter) -> FrankfurterClient:
    return FrankfurterClient(
        base_url="https://fx.example.invalid/v2", transport=web, sleep=lambda s: None
    )


def import_prices(session: Session, tmp_path: Path, rows: list[tuple[str, str, str]]) -> None:
    """rows: (lot id, sale date, "CUR amount")."""
    lines = [
        "source_record_id,auction_house,sale_date,make,model,currency,result_status,result_price"
    ]
    for lot, day, price in rows:
        currency, amount = price.split()
        lines.append(f"{lot},Test house (fictitious),{day},Porsche,911,{currency},sold,{amount}")
    path = tmp_path / "prices.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = import_csv(session, path, "FX test (fictitious)")
    assert summary.failed == 0, summary.failures


def obs(session: Session, lot: str) -> Observation:
    found = session.scalar(select(Observation).where(Observation.lot_or_listing_id == lot))
    assert found is not None
    return found


def test_weekday_conversion_fetches_a_range_and_converts(session: Session, tmp_path: Path) -> None:
    import_prices(session, tmp_path, [("US-1", "2025-01-06", "USD 100000")])
    assert obs(session, "US-1").price_eur is None  # no rate stored yet
    web = FakeFrankfurter()
    s = backfill_eur(session, client(web), now=NOW)
    assert (s.converted, s.http_requests, s.range_requests) == (1, 2, 1)  # currencies + 1 range
    o = obs(session, "US-1")
    assert o.fx_rate_date == dt.date(2025, 1, 6) and o.fx_provider == "ECB"
    assert o.fx_rate == Decimal("0.95914061")  # 1 / 1.0426
    assert o.price_eur == Decimal("95914.06")
    assert (o.price_amount_minor, o.currency) == (10_000_000, "USD")  # original untouched
    rate = session.get(FxRate, (dt.date(2025, 1, 6), "USD"))
    assert rate is not None and rate.rate == Decimal("1.0426") and rate.provider == "ECB"
    fetch = session.scalar(select(FxFetch))
    assert fetch is not None and fetch.raw_response and fetch.http_status == 200
    assert (fetch.from_date, fetch.to_date, fetch.quotes) == (
        dt.date(2024, 12, 30),
        dt.date(2025, 1, 6),
        ["USD"],
    )


def test_weekend_uses_the_last_ecb_rate_before_it(session: Session, tmp_path: Path) -> None:
    import_prices(session, tmp_path, [("GB-SAT", "2025-01-04", "GBP 142000")])  # Saturday
    backfill_eur(session, client(FakeFrankfurter()), now=NOW)
    o = obs(session, "GB-SAT")
    assert o.fx_rate_date == dt.date(2025, 1, 3)  # Friday's rate, and it says so
    assert o.fx_rate == Decimal("1.20492090")  # 1 / 0.82993, EUR per GBP
    assert o.price_eur == Decimal("171098.77")


def test_eur_is_the_identity_without_any_request(session: Session, tmp_path: Path) -> None:
    import_prices(session, tmp_path, [("EU-1", "2025-01-04", "EUR 98900")])
    o = obs(session, "EU-1")  # converted at import already: no rate needed
    assert (o.price_eur, o.fx_rate, o.fx_rate_date, o.fx_provider) == (
        Decimal("98900.00"),
        Decimal(1),
        dt.date(2025, 1, 4),
        "identity",
    )
    web = FakeFrankfurter()
    s = backfill_eur(session, client(web), now=NOW)
    assert s.pending == 0 and web.urls == []


def test_unknown_currency_is_skipped_and_never_sent(session: Session, tmp_path: Path) -> None:
    import_prices(
        session,
        tmp_path,
        [("AU-1", "2025-01-06", "AUD 500000"), ("US-1", "2025-01-06", "USD 1000")],
    )
    web = FakeFrankfurter()
    s = backfill_eur(session, client(web), now=NOW)
    assert s.converted == 1 and dict(s.skipped) == {"currency_not_published_by_ecb": 1}
    assert all("AUD" not in u for u in web.urls)  # a 422 would fail the whole request
    assert obs(session, "AU-1").price_eur is None


def test_cached_rates_mean_no_http_at_all(session: Session, tmp_path: Path) -> None:
    import_prices(session, tmp_path, [("US-1", "2025-01-06", "USD 1000")])
    backfill_eur(session, client(FakeFrankfurter()), now=NOW)
    # New records on covered dates convert at normalise time, from the cache.
    import_prices(session, tmp_path, [("US-2", "2025-01-05", "USD 2000")])
    assert obs(session, "US-2").fx_rate_date == dt.date(2025, 1, 3)
    web = FakeFrankfurter()
    s = backfill_eur(session, client(web), all_records=True, now=NOW)
    assert web.urls == [] and s.http_requests == 0 and s.converted == 2


def test_a_range_already_asked_is_not_asked_again(session: Session, tmp_path: Path) -> None:
    import_prices(session, tmp_path, [("US-OLD", "2024-06-15", "USD 1000")])  # no ECB data
    backfill_eur(session, client(FakeFrankfurter()), now=NOW)
    assert dict(backfill_eur(session, client(FakeFrankfurter()), now=NOW).skipped) == {"no_rate": 1}
    web = FakeFrankfurter()
    backfill_eur(session, client(web), now=NOW)
    assert web.rate_requests == 0


def test_dates_are_merged_into_few_range_requests() -> None:
    days = [dt.date(2025, 1, 6), dt.date(2025, 1, 20), dt.date(2025, 6, 1)]
    ranges = plan_ranges({"USD": days[:2], "GBP": [days[0], days[2]]})
    assert ranges == [
        (dt.date(2024, 12, 30), dt.date(2025, 1, 20), {"USD", "GBP"}),
        (dt.date(2025, 5, 25), dt.date(2025, 6, 1), {"GBP"}),
    ]


def test_server_errors_are_retried(session: Session, tmp_path: Path) -> None:
    import_prices(session, tmp_path, [("US-1", "2025-01-07", "USD 1000")])
    web = FakeFrankfurter(fail=[503])
    s = backfill_eur(session, client(web), now=NOW)
    assert s.converted == 1 and s.http_requests == 3  # 503, then /currencies, then rates


def test_no_rate_within_seven_days_is_a_clear_error(session: Session) -> None:
    with pytest.raises(FxError, match="no ECB rate for USD between 2025-01-01 and 2025-01-08"):
        convert_to_eur(session, 100, "USD", dt.date(2025, 1, 8))
    with pytest.raises(FxError) as err:
        convert_to_eur(session, 100, None, dt.date(2025, 1, 8))
    assert err.value.reason == "no_currency"


def test_cli_backfill_without_fetching(
    session: Session, tmp_path: Path, test_database_url: str, capsys
) -> None:
    import_prices(session, tmp_path, [("US-1", "2025-01-06", "USD 1000")])
    assert main(["--database-url", test_database_url, "fx-backfill", "--no-fetch"]) == 0
    out = capsys.readouterr().out
    assert "converted:                  0" in out and "no_rate" in out
    assert "HTTP requests:              0" in out
    assert session.scalar(select(func.count()).select_from(FxFetch)) == 0
