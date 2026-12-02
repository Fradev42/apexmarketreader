from pathlib import Path

from sqlalchemy.orm import Session

from apex_market_reader.importer import import_csv
from apex_market_reader.site import (
    FONT_STYLESHEETS,
    BuildInfo,
    TestResults,
    build_site,
    copy_fonts,
    format_money,
    read_junit,
)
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
    index, _ = build_site(session, tmp_path / "site", info, tmp_path / "no_node_modules")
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
    theme = (tmp_path / "site" / "apex-thema.css").read_text(encoding="utf-8")
    assert "--kleur-accent: #1f3a2e" in theme
    assert '<link rel="stylesheet" href="apex-thema.css">' in html


def test_build_site_escapes_html(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_text(
        "auction_house,make,model\nHouse,<script>alert(1)</script>,Dino\n", encoding="utf-8"
    )
    import_csv(session, path, "Sample (fictitious)")
    index, _ = build_site(session, tmp_path / "site", BuildInfo(), tmp_path / "none")
    html = index.read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html.lower()
    assert "&lt;script&gt;" in html.lower()


def test_copy_fonts(tmp_path: Path) -> None:
    node_modules = tmp_path / "node_modules"
    for package, stylesheet in FONT_STYLESHEETS:
        pkg = node_modules / package
        (pkg / "files").mkdir(parents=True)
        (pkg / "files" / "a-latin.woff2").write_bytes(b"font")
        (pkg / "files" / "unused.woff2").write_bytes(b"font")
        (pkg / "LICENSE").write_text("OFL", encoding="utf-8")
        (pkg / stylesheet).write_text(
            "@font-face{src:url(./files/a-latin.woff2) format('woff2')}", encoding="utf-8"
        )

    hrefs = copy_fonts(node_modules, tmp_path / "site")

    assert hrefs == ["fonts/libre-caslon-text/400.css", "fonts/source-sans-3/wght.css"]
    assert (tmp_path / "site/fonts/source-sans-3/files/a-latin.woff2").exists()
    assert not (tmp_path / "site/fonts/source-sans-3/files/unused.woff2").exists()
    assert copy_fonts(tmp_path / "missing", tmp_path / "site2") == []
