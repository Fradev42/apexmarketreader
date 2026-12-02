"""Dashboard figures. Expected values are counted by hand from the fixture CSV."""

import datetime as dt
from collections import Counter
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.dashboard import (
    ABOVE,
    BELOW,
    WITHIN,
    LotRow,
    VsEstimate,
    completeness,
    format_date,
    format_money,
    format_signed_pct,
    lot_row,
    lot_vs_estimate,
    price_extremes,
    result_breakdown,
    row_issues,
    sell_through,
    vs_estimate,
)
from apex_market_reader.enums import (
    MileageQualifier,
    MileageUnit,
    NormalisationStatus,
    RecordType,
    RestorationStatus,
    ResultStatus,
    Steering,
    Transmission,
    TriState,
)
from apex_market_reader.importer import import_csv
from apex_market_reader.models import RawRecord, VehicleRecord
from tests.conftest import SAMPLE_CSV

# --------------------------------------------------------------------------- pure helpers


def _lot(**overrides: object) -> VehicleRecord:
    """An unsaved VehicleRecord with every field the dashboard reads."""
    values: dict[str, object] = {
        "id": 1,
        "record_type": RecordType.AUCTION_LOT,
        "make": "Ferrari",
        "model": "Dino",
        "variant": None,
        "model_year": 1972,
        "auction_house": "House (fictitious)",
        "sale_city": None,
        "sale_country": None,
        "sale_date": None,
        "result_status": ResultStatus.SOLD,
        "currency": "EUR",
        "result_price_minor": 10_000_00,
        "result_price_eur_minor": None,
        "price_includes_premium": TriState.UNKNOWN,
        "buyers_premium_rate": None,
        "estimate_low_minor": None,
        "estimate_high_minor": None,
        "mileage_value": None,
        "mileage_unit": None,
        "mileage_qualifier": MileageQualifier.UNKNOWN,
        "matching_numbers": TriState.UNKNOWN,
        "restoration_status": RestorationStatus.UNKNOWN,
        "steering": Steering.UNKNOWN,
        "transmission": Transmission.UNKNOWN,
        "chassis_number": None,
    }
    values.update(overrides)
    return VehicleRecord(**values)


def _rows(*lots: VehicleRecord) -> list[LotRow]:
    return [lot_row(lot) for lot in lots]


def test_format_money_and_date() -> None:
    assert format_money(62_100_000, "EUR") == "EUR 621,000"
    assert format_money(9_850_050, "GBP") == "GBP 98,500.50"
    assert format_money(1_500_000, "JPY") == "JPY 1,500,000"
    assert format_money(None, "EUR") == ""
    assert format_date(dt.date(2025, 3, 12)) == "12 Mar 2025"
    assert format_date(None) == ""


def test_sell_through_excludes_withdrawn_only() -> None:
    rows = _rows(
        _lot(result_status=ResultStatus.SOLD),
        _lot(result_status=ResultStatus.SOLD_AFTER_SALE),
        _lot(result_status=ResultStatus.NOT_SOLD, result_price_minor=None),
        _lot(result_status=ResultStatus.WITHDRAWN, result_price_minor=None),
        _lot(result_status=ResultStatus.UNKNOWN, result_price_minor=None),
    )
    st = sell_through(rows)
    assert (st.sold, st.offered) == (2, 4)  # unknown counts as offered, not sold
    assert st.rate == pytest.approx(0.5)
    assert sell_through([]).rate is None


def test_price_basis_labels() -> None:
    assert lot_row(_lot(price_includes_premium=TriState.NO)).price_basis == "hammer price"
    with_rate = _lot(price_includes_premium=TriState.YES, buyers_premium_rate=Decimal("12.50"))
    assert lot_row(with_rate).price_basis == "incl. 12.5% premium"
    assert lot_row(_lot()).price_basis == "premium basis unknown"
    assert lot_row(_lot(result_price_minor=None)).price_basis is None


def test_no_fx_is_invented() -> None:
    gbp = lot_row(_lot(currency="GBP", result_price_minor=50_000_00))
    assert gbp.price_eur_minor is None
    assert not gbp.price_is_converted

    stored = lot_row(
        _lot(currency="GBP", result_price_minor=50_000_00, result_price_eur_minor=58_000_00)
    )
    assert (stored.price_eur_minor, stored.price_is_converted) == (58_000_00, True)


def test_price_extremes_use_eur_values_only() -> None:
    rows = _rows(
        _lot(id=1, currency="GBP", result_price_minor=900_000_00),  # not comparable
        _lot(id=2, currency="EUR", result_price_minor=100_000_00),
        _lot(id=3, currency="CHF", result_price_minor=1_00, result_price_eur_minor=2_00),
        _lot(id=4, result_status=ResultStatus.NOT_SOLD, result_price_minor=None),
    )
    ex = price_extremes(rows)
    assert ex.highest is not None and ex.highest.id == 2
    assert ex.lowest is not None and ex.lowest.id == 3  # stored conversion is used
    assert (ex.compared, ex.sold_with_price) == (2, 3)

    only_gbp = price_extremes(_rows(_lot(currency="GBP")))
    assert (only_gbp.highest, only_gbp.compared, only_gbp.sold_with_price) == (None, 0, 1)


def test_vs_estimate_categories() -> None:
    within = vs_estimate(621_000_00, 550_000_00, 650_000_00)
    assert within.vs_low_pct == pytest.approx(12.909, abs=1e-3)
    assert within.band_high_pct == pytest.approx(18.182, abs=1e-3)
    assert within.category == WITHIN

    below = vs_estimate(80_00, 100_00, 120_00)
    assert (below.vs_low_pct, below.category) == (pytest.approx(-20.0), BELOW)
    above = vs_estimate(150_00, 100_00, 120_00)
    assert (above.vs_low_pct, above.category) == (pytest.approx(50.0), ABOVE)


def test_vs_estimate_is_exact_at_the_axis_edge() -> None:
    assert vs_estimate(182_000_00, 140_000_00, 170_000_00).vs_low_pct == 30.0
    assert vs_estimate(70_00, 100_00, 120_00).vs_low_pct == -30.0


def test_vs_estimate_exact_bounds_are_within() -> None:
    assert vs_estimate(100_00, 100_00, 120_00) == VsEstimate(0.0, pytest.approx(20.0), WITHIN)
    at_high = vs_estimate(120_00, 100_00, 120_00)
    assert (at_high.vs_low_pct, at_high.category) == (pytest.approx(20.0), WITHIN)
    # A single-point estimate: low == high.
    assert vs_estimate(100_00, 100_00, 100_00).category == WITHIN


def test_vs_estimate_missing_values() -> None:
    assert vs_estimate(None, 100_00, 120_00) == VsEstimate(None, None, None, "no_price")
    assert vs_estimate(90_00, None, None) == VsEstimate(None, None, None, "no_low_estimate")
    # Only a high estimate: no low to compare with, so no metric.
    assert vs_estimate(90_00, None, 120_00) == VsEstimate(None, None, None, "no_low_estimate")
    assert vs_estimate(90_00, 0, 120_00).reason == "no_low_estimate"  # cannot divide by 0
    # Only a low estimate: the percentage is known; the category only when below.
    low_only = vs_estimate(110_00, 100_00, None)
    assert (low_only.vs_low_pct, low_only.band_high_pct, low_only.category) == (
        pytest.approx(10.0),
        None,
        None,
    )
    assert vs_estimate(90_00, 100_00, None).category == BELOW


def test_lot_vs_estimate_uses_sale_prices_only() -> None:
    sold = lot_row(_lot(estimate_low_minor=9_000_00, estimate_high_minor=12_000_00))
    assert lot_vs_estimate(sold).category == WITHIN
    for status in (ResultStatus.NOT_SOLD, ResultStatus.WITHDRAWN, ResultStatus.UNKNOWN):
        row = lot_row(_lot(result_status=status, estimate_low_minor=100_00))
        assert lot_vs_estimate(row).reason == "no_price"


def test_format_signed_pct() -> None:
    nbsp = "\u00a0"
    assert format_signed_pct(10.2) == f"+10{nbsp}%"
    assert format_signed_pct(12.5) == f"+13{nbsp}%"  # half away from zero
    assert format_signed_pct(-12.5) == f"\u221213{nbsp}%"
    assert format_signed_pct(0.2) == f"0{nbsp}%"
    assert format_signed_pct(-0.2) == f"0{nbsp}%"


def test_fixture_vs_estimate(fixture_rows: tuple[list[LotRow], list[VehicleRecord]]) -> None:
    rows, _ = fixture_rows
    values = {f"{r.title} {r.year}": lot_vs_estimate(r) for r in rows}
    plotted = {t: v for t, v in values.items() if v.vs_low_pct is not None}
    assert len(plotted) == 25  # 26 sales; the Countach has no low estimate
    by_category = Counter(v.category for v in plotted.values())
    assert by_category == {WITHIN: 14, BELOW: 5, ABOVE: 5, None: 1}  # None: low only

    def pct(title: str) -> float | None:
        return values[title].vs_low_pct

    assert pct("Volkswagen Beetle 1300 1967") == pytest.approx(23.333, abs=1e-3)
    assert values["Volkswagen Beetle 1300 1967"].band_high_pct == pytest.approx(33.333, abs=1e-3)
    assert pct("Ferrari 308 GTB Vetroresina 1976") == 30.0  # exactly on the axis edge
    assert pct("Porsche 911 2.4 S 1972") == pytest.approx(31.611, abs=1e-3)  # beyond +30
    assert pct("BMW M1 1980") == pytest.approx(-33.333, abs=1e-3)  # beyond -30
    assert pct("Land Rover Defender 110 Heritage 2015") == pytest.approx(96.667, abs=1e-3)
    assert values["Toyota 2000GT 1968"].category is None  # low estimate only
    assert values["Lamborghini Countach LP400 1975"].reason == "no_low_estimate"  # high only
    assert values["Ferrari 308 GTB 1977"].reason == "no_price"  # withdrawn


def test_mileage_km_is_for_sorting_only() -> None:
    row = lot_row(_lot(mileage_value=1000, mileage_unit=MileageUnit.MI))
    assert (row.mileage_value, row.mileage_unit) == (1000, MileageUnit.MI)  # shown as given
    assert row.mileage_km == 1609


def test_row_issues_link_reason_to_field() -> None:
    raw = RawRecord(
        origin="file.csv:row 7",
        payload={"currency": "XYZ", "mileage": "61,000", "make": ""},
        normalisation_error=(
            "make is required; mileage '61,000' has no unit (km or mi); "
            "unknown currency 'XYZ' (expected an ISO 4217 code such as EUR)"
        ),
    )
    issues = row_issues(raw)
    assert [(i.row, i.field, i.raw_value) for i in issues] == [
        (7, "make", None),
        (7, "mileage", "61,000"),
        (7, "currency", "XYZ"),
    ]


# --------------------------------------------------------------------------- the fixture


@pytest.fixture
def fixture_rows(session: Session) -> tuple[list[LotRow], list[VehicleRecord]]:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    lots = list(session.scalars(select(VehicleRecord).order_by(VehicleRecord.id)))
    return [lot_row(lot) for lot in lots], lots


def test_fixture_kpis(fixture_rows: tuple[list[LotRow], list[VehicleRecord]]) -> None:
    rows, lots = fixture_rows
    assert len(rows) == 31

    st = sell_through(rows)
    assert (st.sold, st.offered) == (26, 30)  # 25 sold + 1 after sale; 1 withdrawn

    ex = price_extremes(rows)
    assert ex.highest is not None and ex.lowest is not None
    assert ex.highest.title == "Lamborghini Countach LP400"
    assert ex.highest.price_eur_minor == 710_000_00
    assert ex.lowest.title == "Volkswagen Beetle 1300"
    assert ex.lowest.price_eur_minor == 18_500_00
    assert (ex.compared, ex.sold_with_price) == (11, 26)  # 11 sales in EUR, no FX stored

    comp = completeness(rows, lots)
    assert (comp.matching_known, comp.restoration_known) == (25, 28)
    assert comp.mileage_known == 28  # missing on rows 6, 17, 18 (unknown, empty, TMU)
    assert (comp.sold, comp.sold_with_price, comp.premium_basis_known) == (26, 26, 25)
    assert comp.chassis_known == 27


def test_fixture_breakdown(
    fixture_rows: tuple[list[LotRow], list[VehicleRecord]],
) -> None:
    rows, _ = fixture_rows
    assert result_breakdown(rows) == [
        (ResultStatus.SOLD, 25),
        (ResultStatus.SOLD_AFTER_SALE, 1),
        (ResultStatus.NOT_SOLD, 3),
        (ResultStatus.WITHDRAWN, 1),
        (ResultStatus.UNKNOWN, 1),
    ]


def test_fixture_flattening(fixture_rows: tuple[list[LotRow], list[VehicleRecord]]) -> None:
    rows, _ = fixture_rows
    rs = rows[0]
    assert (rs.make, rs.model, rs.variant) == ("Porsche", "911", "Carrera RS 2.7 Touring")
    assert (rs.year, rs.decade) == (1973, "1970s")
    assert rs.location == "Brussels, BE"
    assert rs.sale_date == dt.date(2025, 4, 12)
    assert rs.price_basis == "incl. 15% premium"
    assert (rs.mileage_value, rs.mileage_unit, rs.mileage_qualifier) == (
        89_500,
        MileageUnit.KM,
        "indicated",
    )

    pagoda = rows[1]
    assert pagoda.mileage_km == 98_491  # 61,200 mi, for sorting only
    assert pagoda.price_basis == "hammer price"


def test_fixture_failed_rows(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    failed = session.scalars(
        select(RawRecord)
        .where(RawRecord.normalisation_status == NormalisationStatus.FAILED)
        .order_by(RawRecord.id)
    ).all()
    issues = [i for raw in failed for i in row_issues(raw)]
    assert [(i.row, i.field, i.raw_value) for i in issues] == [
        (19, "result_price", "about thirty thousand"),
        (20, "mileage", "61,000"),
        (20, "currency", "XYZ"),
    ]
