"""Monthly AutoUncle valuations, with a fake HTTP layer (no network) and a TEST-ONLY
contract. The request and response shapes of ``FAKE_CONTRACT`` are invented for these
tests; they are not AutoUncle's schema (see docs/autouncle.md)."""

import datetime as dt
import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.enums import HoldingStatus, MileageUnit, VehicleValuationStatus
from apex_market_reader.fx import FxTable
from apex_market_reader.models import Client, FxRate, Holding, VehicleValuation
from apex_market_reader.sources.http import TransportError, TransportResponse
from apex_market_reader.valuations.autouncle import (
    UNVERIFIED_CONTRACT,
    AutoUncleClient,
    Contract,
    ContractNotVerified,
    ParsedValuation,
    VehicleInput,
)
from apex_market_reader.valuations.job import latest_valuation, run_valuations

NOW = dt.datetime(2026, 12, 1, 5, 0, tzinfo=dt.UTC)
DEC = dt.date(2026, 12, 1)
OK = VehicleValuationStatus.OK
NONE = VehicleValuationStatus.NO_VALUATION
ERROR = VehicleValuationStatus.ERROR
SKIPPED = VehicleValuationStatus.SKIPPED_UNSUPPORTED


# --------------------------------------------------------------------------- fakes


def _fake_payload(v: VehicleInput, market: str | None) -> dict[str, Any]:
    return {"market": market, "car": [v.make, v.model, v.model_year], "km": v.mileage}


def _fake_parse(status: int, body: Any) -> ParsedValuation | None:
    if status != 200 or not isinstance(body, dict):
        return None
    if body.get("result") == "refused":
        return ParsedValuation(NONE, reason=body.get("reason"))
    d = lambda k: Decimal(str(body[k]))  # noqa: E731
    return ParsedValuation(
        OK,
        estimated_value=d("value"),
        currency=body["currency"],
        ranges={80: (d("lo80"), d("hi80")), 95: (d("lo95"), d("hi95"))},
        precision_grade=body.get("grade"),
    )


FAKE_CONTRACT = Contract(
    name="fake-for-tests",
    verified=True,
    path="/v1/valuations",
    required=("make", "model", "model_year", "mileage", "mileage_unit"),
    build_payload=_fake_payload,
    auth_headers=lambda key: {"X-Test-Key": key},
    parse=_fake_parse,
)


def valued(value: int = 45000, currency: str = "EUR") -> dict[str, Any]:
    return {
        "result": "ok",
        "value": value,
        "currency": currency,
        "lo80": value - 2000,
        "hi80": value + 2000,
        "lo95": value - 4000,
        "hi95": value + 4000,
        "grade": "B",
        "comparables": [{"price": value + 1000}],  # kept in raw_response only
    }


REFUSED = {"result": "refused", "reason": "too few comparable cars"}


class FakeApi:
    """Answers from a script: per request the next (status, body) or an exception."""

    def __init__(self, *script: tuple[int, Any] | Exception) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> TransportResponse:
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "json": json.loads(body or b""),
            }
        )
        step = self.script.pop(0) if self.script else (200, valued())
        if isinstance(step, Exception):
            raise step
        status, payload = step
        headers_out = {"Retry-After": "3"} if status == 429 else {}
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return TransportResponse(status, headers_out, data, url)


def client(api: FakeApi, sleeps: list[float] | None = None) -> AutoUncleClient:
    log = sleeps if sleeps is not None else []
    return AutoUncleClient(
        api_key="test-key-not-real",
        base_url="https://api.example.invalid",
        http=api,
        sleep=log.append,
        clock=lambda: 0.0,
        min_interval=0.0,
        max_retries=2,
    )


def add_cars(session: Session) -> list[Holding]:
    c = Client(slug="klant-test", display_name="Testklant (fictitious)", fictitious=True)
    cars = [
        Holding(
            slug="porsche-993",
            make="Porsche",
            model="911",
            variant="Carrera 2 (993)",
            model_year=1995,
            mileage_value=88000,
            mileage_unit=MileageUnit.KM,
        ),
        Holding(
            slug="jaguar-e-type",
            make="Jaguar",
            model="E-Type",
            model_year=1965,
            mileage_value=41800,
            mileage_unit=MileageUnit.MI,
        ),
        Holding(slug="no-mileage", make="Lancia", model="Delta", model_year=1992),
        Holding(
            slug="sold-car",
            make="BMW",
            model="M3",
            model_year=1988,
            mileage_value=1,
            mileage_unit=MileageUnit.KM,
            status=HoldingStatus.SOLD,
        ),
    ]
    c.holdings.extend(cars)
    session.add(c)
    session.commit()
    return cars


def rows(session: Session) -> dict[int, VehicleValuation]:
    return {v.holding_id: v for v in session.scalars(select(VehicleValuation))}


def run(session: Session, api: FakeApi, **kw: Any):  # type: ignore[no-untyped-def]
    kw.setdefault("client", client(api))
    return run_valuations(session, contract=FAKE_CONTRACT, market="XX", now=NOW, fx=FxTable(), **kw)


# --------------------------------------------------------------------------- the job


def test_a_run_values_every_active_car_once(session: Session) -> None:
    porsche, jaguar, lancia, _sold = add_cars(session)
    api = FakeApi((200, valued(45000)), (200, REFUSED))
    s = run(session, api)
    assert (s.processed, s.ok, s.no_valuation, s.errors, s.skipped) == (3, 1, 1, 0, 1)
    assert s.api_calls == 2 and len(api.requests) == 2
    by = rows(session)
    assert set(by) == {porsche.id, jaguar.id, lancia.id}  # the sold car is not valued

    ok = by[porsche.id]
    assert ok.status is OK and ok.source == "autouncle" and ok.valuation_month == DEC
    assert (ok.estimated_value, ok.currency, ok.value_eur) == (
        Decimal("45000.00"),
        "EUR",
        Decimal("45000.00"),
    )
    assert (ok.range_80_low, ok.range_95_high, ok.range_99_low) == (
        Decimal("43000.00"),
        Decimal("49000.00"),
        None,
    )
    assert ok.precision_grade == "B" and ok.market == "XX"
    assert (ok.mileage_used, ok.mileage_unit_used) == (88000, MileageUnit.KM)
    assert ok.input_payload == {"market": "XX", "car": ["Porsche", "911", 1995], "km": 88000}
    assert ok.raw_response is not None and ok.raw_response["comparables"]
    assert ok.http_status == 200 and ok.api_calls == 1

    none = by[jaguar.id]
    assert none.status is NONE and none.estimated_value is None
    assert none.error_message == "too few comparable cars"
    assert none.raw_response == REFUSED

    skipped = by[lancia.id]
    assert skipped.status is SKIPPED and skipped.api_calls == 0
    assert skipped.error_message == "missing input: mileage, mileage_unit"

    sent = api.requests[0]
    assert sent["method"] == "POST" and sent["url"] == "https://api.example.invalid/v1/valuations"
    assert sent["headers"]["X-Test-Key"] == "test-key-not-real"
    assert sent["headers"]["Idempotency-Key"] == f"apex-{porsche.id}-2026-12-20261201T050000"
    assert sent["headers"]["User-Agent"].startswith("APEXMarketReader/")


def test_a_second_run_makes_zero_calls(session: Session) -> None:
    add_cars(session)
    run(session, FakeApi((200, valued()), (200, REFUSED)))
    api = FakeApi()
    s = run(session, api)
    assert api.requests == [] and s.api_calls == 0
    assert s.already_done == 2  # ok and no_valuation are final for the month
    assert s.skipped == 1  # the car without mileage is retried, but still lacks input
    assert session.scalar(select(func.count()).select_from(VehicleValuation)) == 3


def test_429_is_retried_then_succeeds(session: Session) -> None:
    porsche, *_ = add_cars(session)
    sleeps: list[float] = []
    api = FakeApi((429, {"error": "rate"}), (200, valued()), (200, REFUSED))
    s = run(session, api, client=client(api, sleeps), holding_id=porsche.id)
    assert s.ok == 1 and s.api_calls == 2
    assert sleeps == [3.0]  # Retry-After honoured (more than the 2 s backoff)
    assert rows(session)[porsche.id].api_calls == 2


def test_5xx_gives_up_records_an_error_and_the_run_goes_on(session: Session) -> None:
    porsche, jaguar, *_ = add_cars(session)
    api = FakeApi((503, {"error": "down"}), (503, b"down"), (502, b""), (200, valued()))
    s = run(session, api)
    assert (s.ok, s.errors) == (1, 1) and s.api_calls == 4  # 3 tries, then the next car
    by = rows(session)
    assert by[porsche.id].status is ERROR and by[porsche.id].http_status == 502
    assert "HTTP 502 after 3 tries" in (by[porsche.id].error_message or "")
    assert by[jaguar.id].status is OK

    # The error is retried on the next run (same month), and the row replaced.
    s = run(session, FakeApi((200, valued(50000))))
    assert s.ok == 1 and s.api_calls == 1
    assert rows(session)[porsche.id].status is OK


def test_network_errors_and_unexpected_answers_do_not_stop_the_run(session: Session) -> None:
    porsche, jaguar, *_ = add_cars(session)
    api = FakeApi(
        TransportError("timeout"),
        TransportError("timeout"),
        TransportError("timeout"),
        (400, {"error": "bad input"}),
    )
    s = run(session, api)
    assert s.errors == 2 and s.ok == 0
    by = rows(session)
    assert "network error" in (by[porsche.id].error_message or "")
    assert by[jaguar.id].http_status == 400
    assert (by[jaguar.id].error_message or "").startswith("HTTP 400")


def test_force_replaces_this_months_row_only(session: Session) -> None:
    # Job mechanics over several months: routing (quarterly limit for an oldtimer) is
    # tested in test_routing.py.
    porsche, *_ = add_cars(session)
    nov = dt.date(2026, 11, 1)
    run(session, FakeApi((200, valued(40000))), holding_id=porsche.id, route=False, month=nov)
    run(session, FakeApi((200, valued(45000))), holding_id=porsche.id, route=False)
    api = FakeApi((200, valued(47000)))
    s = run(session, api, holding_id=porsche.id, route=False, force=True)
    assert s.api_calls == 1 and s.ok == 1
    history = {
        v.valuation_month: v.estimated_value
        for v in session.scalars(
            select(VehicleValuation).where(VehicleValuation.holding_id == porsche.id)
        )
    }
    assert history == {nov: Decimal("40000.00"), DEC: Decimal("47000.00")}


def test_month_rerun_is_idempotent(session: Session) -> None:
    porsche, *_ = add_cars(session)
    nov = dt.date(2026, 11, 1)
    run(session, FakeApi((200, valued())), holding_id=porsche.id, month=nov)
    api = FakeApi()
    assert run(session, api, holding_id=porsche.id, month=nov).api_calls == 0


def test_dry_run_makes_no_calls_writes_nothing_and_flags_missing_input(
    session: Session,
) -> None:
    porsche, _jaguar, lancia, _ = add_cars(session)
    api = FakeApi()
    s = run(session, api, dry_run=True)
    assert api.requests == [] and s.api_calls == 0
    assert session.scalar(select(func.count()).select_from(VehicleValuation)) == 0
    items = {i.holding_id: i for i in s.items}
    assert items[porsche.id].action == "call"
    assert items[porsche.id].payload["car"] == ["Porsche", "911", 1995]
    assert items[lancia.id].missing == ["mileage", "mileage_unit"]
    assert (s.processed, s.skipped) == (2, 1)


def test_non_eur_values_are_converted_with_the_fx_table(session: Session) -> None:
    porsche, *_ = add_cars(session)
    rate = FxRate(
        date=dt.date(2026, 11, 30), currency="CHF", eur_rate=Decimal("1.05"), source="test"
    )
    fx = FxTable([rate])
    run_valuations(
        session,
        contract=FAKE_CONTRACT,
        client=client(FakeApi((200, valued(100000, "CHF")))),
        market="XX",
        now=NOW,
        fx=fx,
        holding_id=porsche.id,
    )
    row = rows(session)[porsche.id]
    assert (row.estimated_value, row.currency, row.value_eur) == (
        Decimal("100000.00"),
        "CHF",
        Decimal("105000.00"),
    )
    # No rate: the original currency is kept and value_eur stays empty.
    run(session, FakeApi((200, valued(90000, "SEK"))), holding_id=porsche.id, force=True)
    row = rows(session)[porsche.id]
    session.refresh(row)
    assert (row.currency, row.value_eur) == ("SEK", None)


def test_latest_valuation_skips_months_without_a_value(session: Session) -> None:
    porsche, jaguar, *_ = add_cars(session)  # route=False: see the test above
    oct_, nov = dt.date(2026, 10, 1), dt.date(2026, 11, 1)
    run(session, FakeApi((200, valued(40000))), holding_id=porsche.id, route=False, month=oct_)
    run(session, FakeApi((200, valued(42000))), holding_id=porsche.id, route=False, month=nov)
    run(session, FakeApi((200, REFUSED)), holding_id=porsche.id, route=False)  # December: no value
    latest = latest_valuation(session, porsche.id)
    assert latest is not None
    assert (latest.valuation_month, latest.estimated_value) == (nov, Decimal("42000.00"))
    assert latest_valuation(session, jaguar.id) is None


def test_the_unverified_contract_never_sends_anything(session: Session) -> None:
    add_cars(session)
    api = FakeApi()
    with pytest.raises(ContractNotVerified):
        run_valuations(session, client=client(api), market="XX", now=NOW)
    assert api.requests == []
    s = run_valuations(session, dry_run=True, now=NOW)  # the dry run works without a key
    assert s.contract == UNVERIFIED_CONTRACT.name and len(s.items) == 3
    assert s.items[0].payload["_draft"]


def test_a_real_run_needs_a_market_and_a_key(session: Session, monkeypatch) -> None:
    from apex_market_reader.valuations.autouncle import AutoUncleConfigError

    add_cars(session)
    monkeypatch.delenv("AUTOUNCLE_MARKET", raising=False)
    with pytest.raises(AutoUncleConfigError, match="AUTOUNCLE_MARKET"):
        run_valuations(session, contract=FAKE_CONTRACT, client=client(FakeApi()), now=NOW)
    with pytest.raises(AutoUncleConfigError, match="AUTOUNCLE_API_KEY"):
        AutoUncleClient.from_settings(
            __import__("apex_market_reader.config", fromlist=["Settings"]).Settings(
                autouncle_api_key=None, _env_file=None
            )
        )


# --------------------------------------------------------------------------- CLI


def test_cli_dry_run_lists_every_car(session: Session, test_database_url: str, capsys) -> None:
    _, _, lancia, _ = add_cars(session)
    assert main(["--database-url", test_database_url, "valuations", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry run: no requests, nothing written" in out
    assert "Porsche 911 Carrera 2 (993) (1995)" in out
    assert f"#{lancia.id} klant-test: Lancia Delta (1992) [missing: mileage, mileage_unit]" in out
    assert "API calls:    0" in out
    assert main(["--database-url", test_database_url, "valuations", "--month", "2026-13"]) == 2
    assert main(["--database-url", test_database_url, "valuations"]) == 2  # unverified
    assert "not verified" in capsys.readouterr().err
