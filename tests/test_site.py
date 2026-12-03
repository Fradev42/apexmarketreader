import re
from pathlib import Path

from sqlalchemy.orm import Session

from apex_market_reader import __version__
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
    site = tmp_path / "site"
    home = index.read_text(encoding="utf-8")
    market = (site / "markt" / "index.html").read_text(encoding="utf-8")
    system = (site / "systeem" / "index.html").read_text(encoding="utf-8")

    assert "Carrera RS 2.7 Touring" in market
    assert "\u20ac\u00a0621.000" in market
    # The currency setting: first section of /systeem/, before Build en status.
    settings = system[system.index('id="instellingen"') : system.index('id="build"')]
    assert '<h2 id="instellingen-titel">Instellingen</h2>' in settings
    assert '<label for="valuta-keuze">Valuta</label>' in settings
    assert '<option value="EUR" selected>EUR €</option>' in settings
    assert "Prijzen worden in deze valuta getoond." in settings
    # The developer content moved to /systeem/.
    assert "cannot read an amount from" in system  # failed row is shown with reason
    assert ">Rij 19 <" in system and ">Rij 20 <" in system
    assert "<td>result_price</td><td><code>about thirty thousand</code></td>" in system
    assert "https://github.com/example/repo/commit/abcdef1234567" in system
    assert "<code>observations</code>" in system
    assert "feature/x" in system
    assert '<span class="badge badge--status badge--success">geslaagd</span>' in system
    assert '<span class="badge badge--status badge--success">in orde</span>' in system
    # Version, commit and build time lead the system page.
    build = system[system.index('id="build"') : system.index("<dt>Tests</dt>")]
    assert "<code>abcdef1</code></a>" in build and f"v{__version__}" in build and "UTC" in build
    assert (site / "_headers").exists()
    assert "noindex" in (site / "_headers").read_text(encoding="utf-8")
    # One stylesheet and the logo linking home; no sample-data badge, no currency select.
    header = home[home.index("<header") : home.index("</header>")]
    assert '<a class="merk" href="./">' in header
    assert 'src="assets/apex-logo.svg"' in header
    assert "Voorbeelddata" not in header and "valuta-keuze" not in header
    assert '<meta name="robots" content="noindex,nofollow">' in home
    assert '<link rel="stylesheet" href="assets/apex.css">' in home
    css = (site / "assets" / "apex.css").read_text(encoding="utf-8")
    assert "--kleur-accent: #1f3a2e" in css
    assert (site / "assets" / "apex-logo.svg").read_text(encoding="utf-8").startswith("<svg")
    assert '<footer class="voet">' in home and "Frades" not in home  # no trade-name line


def test_build_site_escapes_html(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_text(
        "auction_house,make,model\nHouse,<script>alert(1)</script>,Dino\n", encoding="utf-8"
    )
    import_csv(session, path, "Sample (fictitious)")
    build_site(session, tmp_path / "site", BuildInfo(), tmp_path / "none")
    html = (tmp_path / "site" / "markt" / "index.html").read_text(encoding="utf-8")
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
        assert "NaN" not in html
        assert '<link rel="stylesheet" href="../../assets/apex.css">' in html
        assert '<a class="merk" href="../../">' in html
        assert "http://" not in html and "https://" not in html.replace(
            "https://example.invalid", ""
        )  # nothing loads from elsewhere; the fixture's own fake lot URL is data


def test_market_links_and_prev_next(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    market = (site / "markt" / "index.html").read_text(encoding="utf-8")
    pages = {p.parent.name for p in (site / "lots").glob("*/index.html")}

    linked = re.findall(r'<a class="lot-link" href="\.\./lots/([a-z0-9-]+)/">', market)
    assert sorted(linked) == sorted(pages)  # every row links to an existing page, once each

    # Prev/next follow the table's default order, i.e. the order of the links.
    for i, slug in enumerate(linked):
        html = (site / "lots" / slug / "index.html").read_text(encoding="utf-8")
        prev = re.search(r'rel="prev" href="\.\./\.\./lots/([a-z0-9-]+)/"', html)
        nxt = re.search(r'rel="next" href="\.\./\.\./lots/([a-z0-9-]+)/"', html)
        assert (prev.group(1) if prev else None) == (linked[i - 1] if i else None)
        assert (nxt.group(1) if nxt else None) == (linked[i + 1] if i + 1 < len(linked) else None)
        assert 'href="../../markt/#alle-lots"' in html


def test_porsche_rs_page(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    (page,) = (site / "lots").glob("1973-porsche-911-carrera-rs-2-7-touring-*/index.html")
    html = page.read_text(encoding="utf-8")
    eur = "\u20ac\u00a0"
    assert f"{eur}621.000" in html
    assert f"{eur}550.000 \u2013 {eur}650.000" in html
    within = "Binnen de schatting: 13\u202f% boven de lage en 4\u202f% onder de hoge schatting"
    assert within in html
    assert '<circle class="prijs-punt"' in html  # the price marker in the range bar
    assert '<rect class="schatting"' in html
    # Other 911s: three EUR sales are plotted with this lot; the USD one is only listed.
    assert "Carrera 4 (964) backdate" in html
    assert "Verkoopprijzen in EUR, dit lot gemarkeerd. Niet getekend: 1 verkoop in USD" in html
    assert html.count('<circle class="punt punt--dit"') == 1
    assert html.count('<circle class="punt"') == 3
    assert f'data-money-target="text">1972 Porsche 911 2.4 S: {eur}236.900</title>' in html
    assert (
        f'data-money-target="text">Dit lot. 1973 Porsche 911 Carrera RS 2.7 Touring: '
        f"{eur}621.000</title>" in html
    )
    assert "Lotnummer</dt><dd>101" in html
    assert "6 van 6 kerngegevens" in html


def test_withdrawn_and_unknown_lot_pages(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    (ferrari,) = (site / "lots").glob("1977-ferrari-308-gtb-*/index.html")
    html = ferrari.read_text(encoding="utf-8")
    assert "Geen verkoopprijs om te vergelijken: het lot werd ingetrokken." in html
    assert "ingetrokken.." not in html
    assert '<circle class="prijs-punt"' not in html
    # One other 308 GTB sold, but this one has no price: two prices are needed for a chart.
    assert (
        "Geen prijsgrafiek: dit lot heeft geen verkoopprijs en maar \u00e9\u00e9n ander lot "
        "werd verkocht in CHF." in html
    )
    assert '<svg class="stippen"' not in html
    assert "Niet van toepassing" in html

    (toyota,) = (site / "lots").glob("1968-toyota-2000gt-*/index.html")
    assert "Nog geen vergelijkbare lots in de gegevens" in toyota.read_text(encoding="utf-8")

    (citroen,) = (site / "lots").glob("1971-citroen-ds-21-pallas-*/index.html")
    html = citroen.read_text(encoding="utf-8")
    assert "Geen verkoopprijs om te vergelijken: het resultaat is niet bekend." in html
    assert "<summary>Brongegevens</summary>" in html
    assert "<code>make</code></th><td>citroen</td>" in html  # raw value, before normalising


def test_market_dot_plot_and_table(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    html = (site / "markt" / "index.html").read_text(encoding="utf-8")
    assert html.count('<li class="stiprij') == 25
    # The axis fits the sales that are not outliers (-50 % to +50 %); the one far-out sale
    # (+96,7 %) is an arrow at the right edge with its value, not dropped.
    assert html.count('<span class="stip-punt"') == 24
    (edge,) = re.findall(
        r'<span class="stip-buiten stip-buiten--boven" title="([^"]+)">([^<]+)<', html
    )
    assert edge == (
        "+96,7\u202f% tegenover de lage schatting; buiten de schaal (+50,0\u202f%)",
        "+96,7\u202f% \u25b6",
    )
    assert "stip-buiten--onder" not in html
    assert re.findall(r'class="stip-tick"[^>]*>([^<]+)<', html) == [
        "\u221250,0\u202f%",
        "\u221225,0\u202f%",
        "0,0\u202f%",
        "+25,0\u202f%",
        "+50,0\u202f%",
    ]
    # Legend: one entry per marker shape, the same words as the groups.
    legend = html[html.index('<ul class="stip-legenda"') :]
    legend = legend[: legend.index("</ul>")]
    for key in ("above", "within", "below", "onbekend", "buiten", "band"):
        assert f"sleutel--{key}" in legend
    for category in ("below", "within", "above", "onbekend"):
        assert f'<li class="stiprij stiprij--{category}"' in html
    # Grouped, so the category is said in words: above, within, below, then no high estimate.
    groups = re.findall(r'<h4 class="stipgroep-kop">.*?</span>([^<]+?) <span', html)
    assert groups == [
        "Boven de hoge schatting",
        "Binnen de schatting",
        "Onder de lage schatting",
        "Geen hoge schatting vermeld",
    ]
    assert "Niet getoond: 5 lots zonder verkoopprijs en 1 zonder lage schatting." in html
    # Highest first within each group: the Defender (+97%) leads, the M1 (-33%) closes
    # the below group; the Toyota (no high estimate) is last.
    names = re.findall(r'<span class="stip-naam">([^<]+)</span>', html)
    assert names[0] == "Land Rover Defender \u00b7 2015"
    assert names[-2:] == ["BMW M1 \u00b7 1980", "Toyota 2000GT \u00b7 1968"]
    # +23% within and +22% above sit in different, labelled groups.
    within = html.index("Binnen de schatting <span")
    assert html.index("Volkswagen Beetle \u00b7 1967") > within
    assert html.index("Mercedes-Benz 280 SL \u00b7 1970") < within
    assert (
        "1973 Porsche 911 Carrera RS 2.7 Touring: verkocht voor \u20ac\u00a0621.000; "
        "schatting \u20ac\u00a0550.000" in html
    )

    head = re.search(r"<thead>(.*?)</thead>", html, re.S)
    assert head is not None
    labels = re.findall(r'<button type="button" class="sorteer"[^>]*>([^<]+)<', head.group(1))
    assert labels == ["Lot", "Prijs", "Schatting", "t.o.v. sch.", "Resultaat", "Veiling"]
    assert 'data-label="t.o.v. sch." data-sort="12.909091"' in html  # the RS, sortable
    assert "Geen prijs: het lot werd ingetrokken" in html  # dash tooltip in t.o.v. sch.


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
    build_site(session, tmp_path / "site", BuildInfo(), tmp_path / "none")
    html = (tmp_path / "site" / "markt" / "index.html").read_text(encoding="utf-8")
    # +150% and -70% widen the axis to -100% ... +200%, in steps of 100.
    ticks = re.findall(r'class="stip-tick"[^>]*>([^<]+)<', html)
    assert ticks == ["\u2212100,0\u202f%", "0,0\u202f%", "+100,0\u202f%", "+200,0\u202f%"]
    assert 'class="stip-punt" style="left:83.33%"' in html  # +150%
    assert 'class="stip-punt" style="left:10.00%"' in html  # -70%
    assert '<span class="stip-waarde">+150,0\u202f%</span>' in html
    assert "stiprij--above" in html and "stiprij--below" in html
    assert "Niet getoond: 1 zonder lage schatting." in html  # the high-only estimate
    assert "Geen lage schatting vermeld, dus de prijs kan niet vergeleken worden" in html


def test_market_kpis_share_one_structure(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    html = (site / "markt" / "index.html").read_text(encoding="utf-8")
    kpis = html[html.index('id="kerncijfers"') : html.index('<ol class="voetnoten">')]
    tiles = re.findall(r'<div class="kaart tegel">(.*?)</div>', kpis, re.S)
    assert len(tiles) == 4
    for tile in tiles:  # label, value, one sub-line
        assert tile.count("<h3>") == 1 and tile.count('class="getal"') == 1
        assert tile.count('<p class="tegel-sub') == 1 and "Laagste" not in tile.split("tip")[0]
    # The lowest sale (and the highest in its own currency) sit in the tile's tooltip.
    assert 'aria-label="Hoogste en laagste verkoop" aria-describedby="hoogste-laagste"' in kpis
    assert re.search(r'id="hoogste-laagste">Hoogste verkoop: <span class="money"', kpis)
    assert 'Laagste verkoop: <span class="money"' in kpis


def test_footnote_markers_link_both_ways(session: Session, tmp_path: Path) -> None:
    site = _built_site(session, tmp_path)
    html = (site / "markt" / "index.html").read_text(encoding="utf-8")
    for note in ("vn-ratio", "vn-prijs", "vn-boven"):
        # The first marker carries the id the note links back to.
        assert f'<sup class="vn-ref"><a id="ref-{note}" href="#{note}"' in html
        assert f'<a class="vn-terug" href="#ref-{note}" aria-label="Terug naar de tekst">' in html
    # The second marker to the same note has no duplicate id.
    assert html.count('id="ref-vn-prijs"') == 1
    assert html.count('href="#vn-prijs"') == 2
