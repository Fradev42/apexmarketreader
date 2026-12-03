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
    assert "<code>observations</code>" in html
    assert "feature/x" in html
    assert (tmp_path / "site" / "_headers").exists()
    # The header is only the APEX logo; the build line lives in Technical details.
    header = html[html.index("<header") : html.index("</header>")]
    assert '<img class="logo" src="apex-logo.svg" alt="APEX Collection Care"' in header
    assert "Sample data" not in header and "Build" not in header
    assert (tmp_path / "site" / "apex-logo.svg").read_text(encoding="utf-8").startswith("<svg")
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
    assert len(pages) == 31  # 33 rows, 2 failed validation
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

    linked = re.findall(r'<a class="lot-link" href="lots/([a-z0-9-]+)/">', index)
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
    # Other 911s: three EUR sales are plotted with this lot; the USD one is only listed.
    assert "Carrera 4 (964) backdate" in html
    assert "Sale prices in EUR, this lot highlighted. Not plotted: 1 sale in USD" in html
    assert html.count('<circle class="punt punt--dit"') == 1
    assert html.count('<circle class="punt"') == 3
    assert "<title>1972 Porsche 911 2.4 S: EUR 236,900</title>" in html
    assert "<title>This lot. 1973 Porsche 911 Carrera RS 2.7 Touring: EUR 621,000</title>" in html
    assert "Lot number</dt><dd>101" in html
    assert "6 of 6 key facts known" in html


def test_withdrawn_and_unknown_lot_pages(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    (ferrari,) = (site / "lots").glob("1977-ferrari-308-gtb-*/index.html")
    html = ferrari.read_text(encoding="utf-8")
    assert "No sale price to compare: the lot was withdrawn." in html
    assert '<circle class="prijs-punt"' not in html
    # One other 308 GTB sold, but this one has no price: two prices are needed for a chart.
    assert "No price chart: this lot has no sale price and only one other lot sold in CHF." in html
    assert '<svg class="stippen"' not in html
    assert "Not applicable" in html

    (toyota,) = (site / "lots").glob("1968-toyota-2000gt-*/index.html")
    assert "No comparable lots in the data yet" in toyota.read_text(encoding="utf-8")

    (citroen,) = (site / "lots").glob("1971-citroen-ds-21-pallas-*/index.html")
    html = citroen.read_text(encoding="utf-8")
    assert "No sale price to compare: the result is not known." in html
    assert "<summary>Source data</summary>" in html
    assert "<code>make</code></th><td>citroen</td>" in html  # raw value, before normalising


def test_dashboard_dot_plot_and_table(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    html = (site / "index.html").read_text(encoding="utf-8")
    assert "Sale price per lot" not in html  # the old per-currency bar chart is gone
    assert html.count('<li class="stiprij') == 25
    # The axis fits the data (-50 % to +100 %): every sale is a real dot, no arrows.
    assert html.count('<span class="stip-punt"') == 25
    assert "stip-pijl" not in html
    assert [t for t in re.findall(r'class="stip-tick"[^>]*>([^<]+)<', html)] == [
        "\u221250\u00a0%",
        "0\u00a0%",
        "+50\u00a0%",
        "+100\u00a0%",
    ]
    for category in ("below", "within", "above", "onbekend"):
        assert f'<li class="stiprij stiprij--{category}"' in html
    # Grouped, so the category is said in words: above, within, below, then no high estimate.
    groups = re.findall(r'<h4 class="stipgroep-kop">.*?</span>([^<]+?) <span', html)
    assert groups == [
        "Above the high estimate",
        "Within the estimate",
        "Below the low estimate",
        "No high estimate stated",
    ]
    assert "Estimate range" in html  # legend
    assert "Not shown: 5 lots without a sale price and 1 without a low estimate." in html
    # Highest first within each group: the Defender (+97 %) leads, the M1 (-33 %) closes
    # the below group; the Toyota (no high estimate) is last.
    names = re.findall(r'<span class="stip-naam">([^<]+)</span>', html)
    assert names[0] == "Land Rover Defender \u00b7 2015"
    assert names[-2:] == ["BMW M1 \u00b7 1980", "Toyota 2000GT \u00b7 1968"]
    # +23 % within and +22 % above sit in different, labelled groups.
    within = html.index("Within the estimate")
    assert html.index("Volkswagen Beetle \u00b7 1967") > within
    assert html.index("Mercedes-Benz 280 SL \u00b7 1970") < within
    assert (
        "1973 Porsche 911 Carrera RS 2.7 Touring: sold for EUR 621,000; estimate EUR 550,000"
        in html
    )

    head = re.search(r"<thead>(.*?)</thead>", html, re.S)
    assert head is not None
    labels = re.findall(r'<button type="button" class="sorteer"[^>]*>([^<]+)<', head.group(1))
    assert labels == ["Lot", "Price", "EUR", "Estimate", "vs est.", "Result", "Sale"]
    assert 'data-label="vs est." data-sort="12.909091"' in html  # the RS, sortable
    assert "EUR 550,000\u2013<wbr>650,000" in html
    assert "No price: the lot was withdrawn" in html  # dash tooltip in vs est.
    assert "Fully restored" not in html  # restoration now lives on the lot pages


def test_chart_axis_fits_the_data(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_text(
        "auction_house,make,model,model_year,currency,estimate_low,estimate_high,"
        "result_status,result_price\n"
        "H (fictitious),Alpha,One,1970,EUR,100,120,sold,250\n"
        "H (fictitious),Beta,Two,1971,EUR,100,120,sold,30\n"
        "H (fictitious),Gamma,Three,1972,EUR,,120,sold,100\n",
        encoding="utf-8",
    )
    import_csv(session, path, "Edge cases (fictitious)")
    index, _ = build_site(session, tmp_path / "site", BuildInfo(), tmp_path / "none")
    html = index.read_text(encoding="utf-8")
    # +150 % and -70 % widen the axis to -100 % ... +200 %, in steps of 100.
    ticks = re.findall(r'class="stip-tick"[^>]*>([^<]+)<', html)
    assert ticks == ["\u2212100\u00a0%", "0\u00a0%", "+100\u00a0%", "+200\u00a0%"]
    assert 'class="stip-punt" style="left:83.33%"' in html  # +150 %
    assert 'class="stip-punt" style="left:10.00%"' in html  # -70 %
    assert '<span class="stip-waarde">+150\u00a0%</span>' in html
    assert "stiprij--above" in html and "stiprij--below" in html
    assert "Not shown: 1 without a low estimate." in html  # the high-only estimate
    assert "No low estimate stated, so the price cannot be compared" in html
