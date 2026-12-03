"""Exchange rates: reading the ECB file, loading it twice, looking rates up, converting,
and the dashboard figures that use them."""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.dashboard import (
    lot_row,
    price_extremes,
    share_above_estimate,
)
from apex_market_reader.formatting import format_minor
from apex_market_reader.fx import (
    ECB_SOURCE,
    FxFileError,
    FxTable,
    load_rates,
    read_ecb_csv,
    to_eur_minor,
)
from apex_market_reader.importer import import_csv
from apex_market_reader.models import FxRate, Observation
from apex_market_reader.site import VsAxis, coverage_line, inlier_range
from tests.conftest import ROOT, SAMPLE_CSV

ECB_2025 = ROOT / "data" / "fx" / "ecb-eurofxref-2025.csv"


def _csv(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "rates.csv"
    path.write_text(body, encoding="utf-8")
    return path


def test_read_ecb_csv_inverts_and_skips(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "# comment\nDate,USD,JPY,\n2025-03-07,1.25,N/A,\n2025-03-10,,160,\n",
    )
    assert read_ecb_csv(path) == [
        (dt.date(2025, 3, 7), "USD", Decimal("0.80000000")),
        (dt.date(2025, 3, 10), "JPY", Decimal("0.00625000")),
    ]


def test_read_ecb_csv_rejects_other_files(tmp_path: Path) -> None:
    with pytest.raises(FxFileError, match="first column must be Date"):
        read_ecb_csv(_csv(tmp_path, "Day,USD\n2025-01-01,1.1\n"))
    with pytest.raises(FxFileError, match="non-positive"):
        read_ecb_csv(_csv(tmp_path, "Date,USD\n2025-01-01,0\n"))
    with pytest.raises(FxFileError, match="cannot read"):
        read_ecb_csv(tmp_path / "missing.csv")


def test_load_rates_twice_changes_nothing(session: Session) -> None:
    n = load_rates(session, ECB_2025)
    assert n == 1020  # 255 business days x 4 currencies
    assert load_rates(session, ECB_2025) == n
    assert session.scalar(select(func.count()).select_from(FxRate)) == n
    sources = set(session.scalars(select(FxRate.source)))
    assert sources == {ECB_SOURCE}


def test_load_fx_cli(session: Session, test_database_url: str, capsys) -> None:
    assert main(["--database-url", test_database_url, "load-fx", str(ECB_2025)]) == 0
    assert "Loaded 1020 exchange rates from ecb-eurofxref-2025.csv (ECB" in capsys.readouterr().out
    bad = main(["--database-url", test_database_url, "load-fx", "/nonexistent.csv"])
    assert bad != 0
    assert "cannot read" in capsys.readouterr().err


def _table() -> FxTable:
    def rate(day: int, value: str) -> FxRate:
        return FxRate(
            date=dt.date(2025, 3, day), currency="USD", eur_rate=Decimal(value), source="Test"
        )

    return FxTable([rate(7, "0.9"), rate(3, "0.8")])


def test_quote_uses_the_last_rate_within_a_week() -> None:
    table = _table()
    assert table
    on_saturday = table.quote("USD", dt.date(2025, 3, 8))
    assert on_saturday is not None
    assert (on_saturday.rate_date, on_saturday.eur_rate) == (dt.date(2025, 3, 7), Decimal("0.9"))
    assert table.quote("USD", dt.date(2025, 3, 5)).rate_date == dt.date(2025, 3, 3)  # type: ignore[union-attr]
    assert table.quote("USD", dt.date(2025, 3, 14)) is not None  # 7 days old
    assert table.quote("USD", dt.date(2025, 3, 15)) is None  # 8 days: too old
    assert table.quote("USD", dt.date(2025, 3, 2)) is None  # before the first rate
    assert table.quote("GBP", dt.date(2025, 3, 7)) is None
    assert table.quote("USD", None) is None
    assert not FxTable()


def test_to_eur_minor_rounds_half_up() -> None:
    assert to_eur_minor(100_00, "USD", Decimal("0.90000000")) == 90_00
    assert to_eur_minor(1, "USD", Decimal("0.5")) == 1  # 0.5 cent rounds up
    assert to_eur_minor(1_000_000, "JPY", Decimal("0.00625")) == 6_250_00  # no minor unit


def test_whole_euros_and_axis() -> None:
    assert format_minor(1_002_674_49, "EUR") == "\u20ac\u00a01.002.674"
    assert format_minor(1_002_674_50, "EUR") == "\u20ac\u00a01.002.675"
    axis = VsAxis.fit([-33.0, 97.0])
    assert (axis.low, axis.high, axis.ticks) == (-50, 100, [-50, 0, 50, 100])
    wide = VsAxis.fit([250.0])
    assert (wide.low, wide.high, wide.step) == (-100, 300, 100)


# The fixture's price-vs-estimate values: one far-out sale (+96,7 %) among ordinary ones.
FIXTURE_VS = [96.7, 31.6, 30.0, 25.5, 22.4, 23.3, 21.0, 21.0, 18.8, 14.5, 13.9, 12.9, 10.2]
FIXTURE_VS += [9.4, 9.2, 8.7, 7.8, 5.8, 3.3, -3.6, -13.1, -18.3, -23.8, -33.3, 16.7]


def test_outliers_do_not_set_the_axis() -> None:
    # Q1 5,8 / Q3 21,0 / IQR 15,2: fences at -39,8 and 66,6 (3 x IQR).
    assert inlier_range(FIXTURE_VS) == (-33.3, 31.6)
    axis = VsAxis.fit(FIXTURE_VS)
    assert (axis.low, axis.high, axis.ticks) == (-50, 50, [-50, -25, 0, 25, 50])
    assert axis.outside(96.7) == 1 and axis.outside(-33.3) == 0 and axis.outside(-60) == -1
    assert axis.x(96.7) == 100.0  # clamped to the edge, never dropped
    # Without the outlier the domain is the same: one extreme sale changes nothing.
    assert VsAxis.fit(FIXTURE_VS[1:]) == axis


def test_axis_domain_edge_cases() -> None:
    assert inlier_range([]) is None
    assert inlier_range([5.0, 400.0, 7.0]) == (5.0, 400.0)  # under four values: no outliers
    assert VsAxis.fit([]) == VsAxis(-25, 25, 25)  # always at least -25 % to +25 %
    assert VsAxis.fit([1.0, 2.0, 3.0, 4.0, 5.0, 900.0]).high == 25  # 900 is far out
    low = VsAxis.fit([-80.0, -5.0, 0.0, 5.0, 10.0])  # one far-out low sale
    assert low.low == -25 and low.outside(-80.0) == -1


@pytest.fixture
def converted(session: Session):
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    load_rates(session, ECB_2025)
    fx = FxTable.load(session)
    lots = list(session.scalars(select(Observation).order_by(Observation.id)))
    return [lot_row(lot, fx) for lot in lots]


def test_every_sale_is_converted_and_ranked(converted) -> None:
    rows = converted
    ex = price_extremes(rows)
    assert (ex.compared, ex.sold_with_price) == (26, 26)  # all currencies ranked in EUR
    assert ex.highest is not None and ex.highest.title == "Toyota 2000GT"
    assert ex.highest.currency == "USD" and ex.highest.fx is not None
    assert ex.highest.fx.source == ECB_SOURCE
    assert format_minor(ex.highest.price_eur_minor, "EUR") == "\u20ac\u00a01.002.674"
    assert ex.total_eur_minor // 100 == 6_630_407
    native = [r for r in rows if r.currency == "EUR" and r.price_eur_minor is not None]
    assert all(r.fx is None for r in native)  # EUR prices are never "converted"


def test_unconverted_without_rates(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    lots = session.scalars(select(Observation))
    rows = [lot_row(lot, FxTable()) for lot in lots]
    assert all(r.fx is None for r in rows)
    assert price_extremes(rows).compared == 11


def test_share_above_and_coverage(converted) -> None:
    share = share_above_estimate(converted)
    assert (share.above, share.compared) == (5, 24)
    assert round(share.share * 100) == 21
    line = coverage_line(converted, dt.datetime(2026, 12, 3, tzinfo=dt.UTC))
    assert line.startswith("5 veilingen \u00b7 31 lots \u00b7 25 jan. \u2013 4 okt. 2025")
    assert line.endswith("gegevens bijgewerkt 3 dec. 2026")
