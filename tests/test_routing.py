"""Segments and valuation routing: age boundaries, overrides, the per-segment policy,
fallbacks, the no_valuation cooldown with its input fingerprint, the quarterly limit for
oldtimers, and ``valuations --explain`` (no requests). No network: the AutoUncle client
is the fake from test_valuations."""

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.enums import MileageUnit, VehicleSegment, VehicleValuationStatus
from apex_market_reader.fx import FxTable
from apex_market_reader.importer import import_csv
from apex_market_reader.models import Client, Holding, ValuationDecision, VehicleValuation
from apex_market_reader.valuations.job import run_valuations
from apex_market_reader.valuations.routing import (
    AUTOUNCLE,
    MARKET,
    RoutingConfig,
    combine,
    input_fingerprint,
    route,
)
from apex_market_reader.valuations.segments import (
    Thresholds,
    classify_holding,
    segment_for_age,
    set_override,
)
from tests.test_valuations import FAKE_CONTRACT, REFUSED, FakeApi, client, valued

DEC = dt.date(2026, 12, 1)
NOW = dt.datetime(2026, 12, 1, 5, 0, tzinfo=dt.UTC)
CFG = RoutingConfig()
T = Thresholds()
OLD, YOUNG, MODERN = (
    VehicleSegment.OLDTIMER,
    VehicleSegment.YOUNGTIMER,
    VehicleSegment.MODERN_EXCLUSIVE,
)


def car(session: Session, make: str, model: str, year: int, **kw: Any) -> Holding:
    c = session.scalar(select(Client).where(Client.slug == "klant-route"))
    if c is None:
        c = Client(slug="klant-route", display_name="Testklant (fictitious)", fictitious=True)
        session.add(c)
    h = Holding(
        client=c,
        slug=f"car-{len(c.holdings) + 1}",
        make=make,
        model=model,
        model_year=year,
        mileage_value=kw.pop("mileage", 50000),
        mileage_unit=MileageUnit.KM,
        **kw,
    )
    session.add(h)
    session.commit()
    return h


def comps(session: Session, tmp_path: Path, make: str, model: str, year: int, *prices: int):
    """Sold lots in EUR (converted at import, no rate needed), one per month back."""
    lines = [
        "source_record_id,auction_house,sale_date,make,model,model_year,currency,"
        "result_status,result_price"
    ]
    for i, price in enumerate(prices):
        day = dt.date(2026, 11 - i, 15)
        lines.append(
            f"{model}-{i},Test house (fictitious),{day},{make},{model},{year},EUR,sold,{price}"
        )
    path = tmp_path / f"{model}.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert import_csv(session, path, "Route test (fictitious)").failed == 0


def au(
    session: Session, h: Holding, month: dt.date, status: str, value: int | None = None, **kw: Any
) -> VehicleValuation:
    row = VehicleValuation(
        holding_id=h.id,
        source="autouncle",
        valuation_month=month,
        requested_at=NOW,
        status=VehicleValuationStatus(status),
        estimated_value=Decimal(value) if value else None,
        currency="EUR" if value else None,
        value_eur=Decimal(value) if value else None,
        input_fingerprint=kw.pop("fingerprint", input_fingerprint(h)),
        **kw,
    )
    session.add(row)
    session.commit()
    return row


def run(session: Session, api: FakeApi, **kw: Any):  # type: ignore[no-untyped-def]
    return run_valuations(
        session,
        contract=FAKE_CONTRACT,
        client=client(api),
        market="XX",
        now=NOW,
        fx=FxTable(),
        routing=CFG,
        **kw,
    )


# --------------------------------------------------------------------------- segments


@pytest.mark.parametrize(
    ("age", "segment"),
    [(25, OLD), (24, YOUNG), (15, YOUNG), (14, MODERN), (0, MODERN), (None, None)],
)
def test_age_boundaries(age: int | None, segment: VehicleSegment | None) -> None:
    assert segment_for_age(age, T) == segment


def test_first_registration_wins_over_model_year_and_thresholds_are_configurable() -> None:
    h = Holding(make="Porsche", model="911", model_year=2001, first_registration_year=2002)
    classify_holding(h, 2026, T)
    assert h.segment_computed == YOUNG  # 24 years since registration, not 25
    classify_holding(h, 2026, Thresholds(oldtimer_min_age=20, youngtimer_min_age=10))
    assert h.segment_computed == OLD
    with pytest.raises(ValueError):
        Thresholds(oldtimer_min_age=10, youngtimer_min_age=15)


def test_override_wins_needs_a_reason_and_can_be_cleared() -> None:
    h = Holding(make="Land Rover", model="Defender", model_year=2014)
    with pytest.raises(ValueError, match="reason"):
        set_override(h, OLD, " ", 2026, T)
    set_override(h, OLD, "Works car with racing history", 2026, T)
    assert (h.segment_computed, h.segment_override, h.segment_effective) == (MODERN, OLD, OLD)
    set_override(h, None, None, 2026, T)
    assert (h.segment_effective, h.segment_override_reason) == (MODERN, None)


# --------------------------------------------------------------------------- routing


def test_oldtimer_with_enough_comps_skips_autouncle(session: Session, tmp_path: Path) -> None:
    h = car(session, "Jaguar", "E-Type", 1965)
    comps(session, tmp_path, "Jaguar", "E-Type", 1965, 100_000, 110_000, 120_000)
    r = route(session, h, DEC, CFG)
    assert (r.segment, r.call_autouncle, r.comps.count) == (OLD, False, 3)
    assert r.comps.median_eur == Decimal("110000.00")
    api = FakeApi()
    s = run(session, api)
    assert api.requests == [] and s.routed == 1 and s.api_calls == 0
    d = session.scalar(select(ValuationDecision))
    assert d is not None and (d.primary_source, d.value_used_eur) == (MARKET, Decimal("110000.00"))
    assert d.autouncle_action == "skip" and "market comps are enough" in d.reason


def test_oldtimer_with_few_comps_asks_autouncle_but_keeps_comps_primary_if_short(
    session: Session, tmp_path: Path
) -> None:
    h = car(session, "Citroën", "DS 21", 1972)
    comps(session, tmp_path, "Citroën", "DS 21", 1972, 40_000)
    api = FakeApi((200, valued(45000)))
    s = run(session, api)
    assert s.api_calls == 1
    d = session.scalar(select(ValuationDecision).where(ValuationDecision.holding_id == h.id))
    assert d is not None
    # Comps fall short (1 < 3), AutoUncle answered: AutoUncle is used, comps alongside.
    assert (d.primary_source, d.value_used_eur) == (AUTOUNCLE, Decimal("45000.00"))
    assert (d.other_source, d.other_value_eur) == (MARKET, Decimal("40000.00"))
    assert "fallback to autouncle" in (d.result_reason or "")


def test_oldtimer_autouncle_at_most_once_per_quarter(session: Session) -> None:
    h = car(session, "BMW", "3.0 CSL", 1973)
    au(session, h, dt.date(2026, 10, 1), "ok", 130_000)
    r = route(session, h, DEC, CFG)
    assert (r.call_autouncle, r.action) == (False, "reuse") and "2026-10" in r.reason
    c = combine(session, r, CFG)  # the October value is reused for December
    assert (c.primary_source, c.value_used_eur) == (AUTOUNCLE, Decimal("130000"))
    assert route(session, h, dt.date(2027, 1, 1), CFG).call_autouncle  # a new quarter


def test_youngtimer_both_monthly_never_blended(session: Session, tmp_path: Path) -> None:
    h = car(session, "Porsche", "911", 2010)
    comps(session, tmp_path, "Porsche", "911", 2010, 90_000, 95_000, 100_000)
    au(session, h, dt.date(2026, 11, 1), "ok", 99_000)
    r = route(session, h, DEC, CFG)
    assert (r.segment, r.call_autouncle) == (YOUNG, True)  # every month, despite comps
    run(session, FakeApi((200, valued(97000))))
    d = session.scalar(select(ValuationDecision))
    assert d is not None
    assert (d.primary_source, d.value_used_eur) == (MARKET, Decimal("95000.00"))
    assert (d.other_source, d.other_value_eur) == (AUTOUNCLE, Decimal("97000.00"))


def test_modern_autouncle_primary_with_comps_fallback(session: Session, tmp_path: Path) -> None:
    ok = car(session, "Land Rover", "Defender", 2014)
    refused = car(session, "Aston Martin", "DB11", 2018)
    comps(session, tmp_path, "Aston Martin", "DB11", 2018, 150_000)
    api = FakeApi((200, valued(80000)), (200, REFUSED))
    run(session, api)
    assert len(api.requests) == 2
    by = {d.holding_id: d for d in session.scalars(select(ValuationDecision))}
    assert (by[ok.id].primary_source, by[ok.id].value_used_eur) == (AUTOUNCLE, Decimal("80000"))
    fb = by[refused.id]
    assert (fb.primary_source, fb.value_used_eur) == (MARKET, Decimal("150000.00"))
    assert fb.result_reason == (
        "fallback to market_comps: AutoUncle no_valuation (market_comps also short: 1 comps (< 3))"
    )


def test_low_precision_is_a_placeholder_that_falls_back(session: Session, tmp_path: Path) -> None:
    h = car(session, "Land Rover", "Defender", 2014)
    comps(session, tmp_path, "Land Rover", "Defender", 2014, 70_000)
    au(session, h, DEC, "ok", 80_000, precision_grade="E")
    r = route(session, h, DEC, CFG)
    assert combine(session, r, CFG).primary_source == AUTOUNCLE  # no grades configured
    strict = RoutingConfig(low_precision_grades=frozenset({"E"}))
    c = combine(session, r, strict)
    assert (c.primary_source, c.value_used_eur) == (MARKET, Decimal("70000.00"))
    assert "low precision (E)" in c.reason


def test_no_valuation_cooldown_and_fingerprint(session: Session) -> None:
    h = car(session, "Land Rover", "Defender", 2014)
    au(session, h, dt.date(2026, 10, 1), "no_valuation")
    r = route(session, h, DEC, CFG)  # 2 months later: within the 3-month cooldown
    assert not r.call_autouncle and "cooldown until 2027-01" in r.reason
    assert route(session, h, dt.date(2027, 1, 1), CFG).call_autouncle  # cooldown over
    h.mileage_value = 61000  # new input: the cooldown is lifted at once
    session.commit()
    r = route(session, h, DEC, CFG)
    assert r.call_autouncle and "cooldown lifted" in r.reason


def test_no_age_means_no_call(session: Session) -> None:
    h = car(session, "Lancia", "Delta", 1992)
    h.model_year = None
    session.commit()
    r = route(session, h, DEC, CFG)
    assert (r.segment, r.call_autouncle) == (None, False) and "no age" in r.reason


def test_explain_makes_no_calls_and_writes_nothing(
    session: Session, test_database_url: str, capsys, monkeypatch
) -> None:
    car(session, "Land Rover", "Defender", 2014)
    car(session, "Jaguar", "E-Type", 1965)

    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("explain must not send requests")

    monkeypatch.setattr("apex_market_reader.sources.http.urllib_transport", refuse)
    url = ["--database-url", test_database_url]
    assert main([*url, "valuations", "--explain", "--month", "2026-12"]) == 0
    out = capsys.readouterr().out
    assert "modern_exclusive" in out and "oldtimer" in out and "API calls: 0" in out
    assert "Testklant" not in out
    assert session.scalars(select(ValuationDecision)).all() == []
    assert session.scalars(select(VehicleValuation)).all() == []


def test_classify_vehicles_cli(session: Session, test_database_url: str, capsys) -> None:
    h = car(session, "Porsche", "911", 2002)
    url = ["--database-url", test_database_url]
    assert main([*url, "classify-vehicles", "--year", "2026"]) == 0
    session.refresh(h)
    assert h.segment_effective == YOUNG
    assert (
        main([*url, "classify-vehicles", "--vehicle-id", str(h.id), "--override", "oldtimer"]) == 2
    )  # no reason
    assert (
        main(
            [
                *url,
                "classify-vehicles",
                "--vehicle-id",
                str(h.id),
                "--override",
                "oldtimer",
                "--reason",
                "Le Mans history",
                "--year",
                "2026",
            ]
        )
        == 0
    )
    session.refresh(h)
    assert (h.segment_effective, h.segment_computed) == (OLD, YOUNG)
    assert "oldtimer:" in capsys.readouterr().out


def test_client_page_shows_segment_and_source_line(session: Session, tmp_path: Path) -> None:
    from apex_market_reader.client_pages import _segment_label, _source_line
    from apex_market_reader.portfolio import holding_view

    h = car(session, "Citroën", "DS 21", 1972)
    view = holding_view(h, FxTable())
    assert "nog geen maandelijkse waardering" in _source_line(view)
    comps(session, tmp_path, "Citroën", "DS 21", 1972, 40_000)
    run(session, FakeApi((200, valued(45000))))
    session.refresh(h)
    classify_holding(h, 2026, T)
    view = holding_view(h, FxTable())
    line = _source_line(view)
    assert _segment_label(view) == "Oldtimer"
    assert line.startswith("AutoUncle: ") and "45.000" in line
    assert "Marktvergelijking ter vergelijking" in line and "40.000" in line
