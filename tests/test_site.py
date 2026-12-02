from pathlib import Path

from sqlalchemy.orm import Session

from apex_market_reader.importer import import_csv
from apex_market_reader.site import BuildInfo, TestResults, build_site, format_money, read_junit
from tests.conftest import SAMPLE_CSV


def test_format_money() -> None:
    assert format_money(62_100_000, "EUR") == "EUR 621\u202f000"
    assert format_money(9_850_050, "GBP") == "GBP 98\u202f500.50"
    assert format_money(1_500_000, "JPY") == "JPY 1\u202f500\u202f000"
    assert format_money(None, "EUR") == "\u2014"


def test_read_junit(tmp_path: Path) -> None:
    report = tmp_path / "junit.xml"
    report.write_text(
        '<testsuites><testsuite tests="10" failures="1" errors="0" skipped="2"/></testsuites>',
        encoding="utf-8",
    )
    results = read_junit(report)
    assert (results.passed, results.ok) == (7, False)


def test_build_site(session: Session, tmp_path: Path) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    info = BuildInfo(
        branch="feature/x",
        commit="abcdef1234567",
        repository="example/repo",
        lint="success",
        tests=TestResults(tests=5, failures=0, errors=0, skipped=0),
    )
    index = build_site(session, tmp_path / "site", info)
    html = index.read_text(encoding="utf-8")

    assert "Carrera RS 2.7 Touring" in html
    assert "EUR 621\u202f000" in html
    assert "cannot read an amount from" in html  # failed row is shown with reason
    assert "sample_auction_results.csv:row 19" in html
    assert "https://github.com/example/repo/commit/abcdef1234567" in html
    assert "fictitious" in html
    assert "<code>vehicle_records</code>" in html
    assert "fully restored" in html  # enum values shown without underscores
    assert "feature/x" in html
    assert (tmp_path / "site" / "_headers").exists()


def test_build_site_escapes_html(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_text(
        "auction_house,make,model\nHouse,<script>alert(1)</script>,Dino\n", encoding="utf-8"
    )
    import_csv(session, path, "Sample (fictitious)")
    html = build_site(session, tmp_path / "site", BuildInfo()).read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html.lower()
    assert "&lt;script&gt;" in html.lower()
