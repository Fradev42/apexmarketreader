import re
from pathlib import Path

from sqlalchemy.orm import Session

from apex_market_reader.importer import import_csv
from apex_market_reader.site import (
    FONT_STYLESHEETS,
    BuildInfo,
    TestResults,
    build_site,
    copy_fonts,
    read_junit,
)
from tests.conftest import SAMPLE_CSV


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
    assert "EUR 621,000" in html
    assert "cannot read an amount from" in html  # failed row is shown with reason
    assert "<td>19</td><td>result_price</td><td>about thirty thousand</td>" in html
    assert "https://github.com/example/repo/commit/abcdef1234567" in html
    assert "fictitious" in html
    assert "<code>vehicle_records</code>" in html
    assert "Fully restored" in html  # enum values shown as words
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


def _built_site(session: Session, tmp_path: Path) -> Path:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    build_site(session, tmp_path / "site", BuildInfo(), tmp_path / "no_node_modules")
    return tmp_path / "site"


def test_one_page_per_lot_and_none_for_failed_rows(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    pages = sorted(p.parent.name for p in (site / "lots").glob("*/index.html"))
    assert len(pages) == 15  # 17 rows, 2 failed validation
    assert not any("triumph" in p or "lotus" in p for p in pages)  # the two failed rows
    for page in (site / "lots").glob("*/index.html"):
        html = page.read_text(encoding="utf-8")
        assert "fictitious" in html
        assert "NaN" not in html
        assert '<link rel="stylesheet" href="../../site.css">' in html
        assert "http://" not in html and "https://" not in html.replace(
            "https://example.invalid", ""
        )  # nothing loads from elsewhere; the fixture's own fake lot URL is data


def test_dashboard_links_and_prev_next(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    index = (site / "index.html").read_text(encoding="utf-8")
    pages = {p.parent.name for p in (site / "lots").glob("*/index.html")}

    linked = re.findall(r'<a href="lots/([a-z0-9-]+)/">', index)
    assert sorted(linked) == sorted(pages)  # every row links to an existing page, once each

    # Prev/next follow the dashboard's default order, i.e. the order of the links.
    for i, slug in enumerate(linked):
        html = (site / "lots" / slug / "index.html").read_text(encoding="utf-8")
        prev = re.search(r'rel="prev" href="\.\./\.\./lots/([a-z0-9-]+)/"', html)
        nxt = re.search(r'rel="next" href="\.\./\.\./lots/([a-z0-9-]+)/"', html)
        assert (prev.group(1) if prev else None) == (linked[i - 1] if i else None)
        assert (nxt.group(1) if nxt else None) == (linked[i + 1] if i + 1 < len(linked) else None)
        assert 'href="../../#lots-titel"' in html


def test_porsche_rs_page(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    (page,) = (site / "lots").glob("1973-porsche-911-carrera-rs-2-7-touring-*/index.html")
    html = page.read_text(encoding="utf-8")
    assert "EUR 621,000" in html
    assert "EUR 550,000 to EUR 650,000" in html
    assert "Within the estimate: 13% above the low and 4% below the high estimate" in html
    assert '<circle class="prijs-punt"' in html  # the price marker in the range bar
    assert '<rect class="schatting"' in html
    # The only other 911 sold in USD: listed, but not plotted on the same scale.
    assert "Carrera 4 (964) backdate" in html
    assert "No price chart: The other prices are in USD, not EUR" in html
    assert "Lot number</dt><dd>101" in html
    assert "6 of 6 key facts known" in html


def test_withdrawn_and_unknown_lot_pages(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    (ferrari,) = (site / "lots").glob("1977-ferrari-308-gtb-*/index.html")
    html = ferrari.read_text(encoding="utf-8")
    assert "No sale price to compare: the lot was withdrawn." in html
    assert '<circle class="prijs-punt"' not in html
    assert "No comparable lots in the data yet" in html  # the 812 is another model
    assert "Not applicable" in html

    (citroen,) = (site / "lots").glob("1971-citroen-ds-21-pallas-*/index.html")
    html = citroen.read_text(encoding="utf-8")
    assert "No sale price to compare: the result is not known." in html
    assert "<summary>Source data</summary>" in html
    assert "<code>make</code></th><td>citroen</td>" in html  # raw value, before normalising


def test_comparables_dot_plot(session: Session, tmp_path: Path) -> None:
    extra = tmp_path / "extra.csv"
    extra.write_text(
        "auction_house,make,model,variant,model_year,currency,result_status,result_price\n"
        "House (fictitious),Porsche,911,2.4 S,1972,EUR,sold,265000\n",
        encoding="utf-8",
    )
    import_csv(session, extra, "Extra (fictitious)")
    site = _built_site(session, tmp_path)
    (page,) = (site / "lots").glob("1973-porsche-911-carrera-rs-2-7-touring-*/index.html")
    html = page.read_text(encoding="utf-8")
    assert html.count('<circle class="punt punt--dit"') == 1  # this lot, highlighted
    assert html.count('<circle class="punt"') == 1  # the other EUR sale
    assert "Sale prices in EUR, this lot highlighted. Not plotted: 1 sale in USD" in html
    assert "<title>1972 Porsche 911 2.4 S: EUR 265,000</title>" in html
