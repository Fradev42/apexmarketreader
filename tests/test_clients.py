"""Importing client collections and building their pages (database tests)."""

import datetime as dt
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.clients import ClientFileError, import_clients, read_client_file
from apex_market_reader.fx import load_rates
from apex_market_reader.importer import import_csv
from apex_market_reader.models import Client, Holding, HoldingValuation
from apex_market_reader.portfolio import PrivateClientDataError
from apex_market_reader.site import BuildInfo, build_site
from tests.conftest import FIXTURES, ROOT, SAMPLE_CSV
from tests.money_scan import stray_amounts

SAMPLE_CLIENTS = FIXTURES / "sample_clients.json"
ECB_2025 = ROOT / "data" / "fx" / "ecb-eurofxref-2025.csv"


def _count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def test_sample_file_is_fictitious_and_valid() -> None:
    data = read_client_file(SAMPLE_CLIENTS)
    assert [len(c.holdings) for c in data.clients] == [8, 4]
    assert all(c.fictitious for c in data.clients)
    for client in data.clients:
        for h in client.holdings:
            assert 4 <= len(h.valuations) <= 8
            assert h.chassis_number is None or h.chassis_number.startswith("VOORBEELD")


def test_import_is_idempotent(session: Session) -> None:
    first = import_clients(session, SAMPLE_CLIENTS)
    assert (first.clients_created, first.clients_updated, first.holdings) == (2, 0, 12)
    counts = (_count(session, Client), _count(session, Holding), _count(session, HoldingValuation))
    second = import_clients(session, SAMPLE_CLIENTS)
    assert (second.clients_created, second.clients_updated) == (0, 2)
    assert (
        _count(session, Client),
        _count(session, Holding),
        _count(session, HoldingValuation),
    ) == counts


SALE = {"date": "2025-01-01", "price": 1, "currency": "EUR"}


def _write(tmp_path: Path, client: dict) -> Path:
    path = tmp_path / "clients.json"
    path.write_text(json.dumps({"clients": [client]}), encoding="utf-8")
    return path


def _client(**kw: object) -> dict:
    return {"slug": "klant-x", "display_name": "Klant X", "fictitious": True, **kw}


@pytest.mark.parametrize(
    ("client", "message"),
    [
        ({"slug": "klant-x", "display_name": "X"}, "fictitious"),  # the flag is required
        (_client(slug="Klant X"), "slug"),
        (_client(holdings=[{"make": "A", "model": "B", "images": [{"file": "../x.jpg"}]}]), "file"),
        (_client(holdings=[{"make": "A", "model": "B", "sold": SALE}]), "status is 'sold'"),
    ],
)
def test_invalid_files_are_refused(tmp_path: Path, client: dict, message: str) -> None:
    with pytest.raises(ClientFileError, match=message):
        read_client_file(_write(tmp_path, client))


# --------------------------------------------------------------------------- pages


def _build(session: Session, tmp_path: Path, **kw: object) -> Path:
    site = tmp_path / "site"
    build_site(session, site, BuildInfo(), tmp_path / "no_node_modules", **kw)  # type: ignore[arg-type]
    return site


def test_every_page_builds_with_the_logo_link(session: Session, tmp_path: Path) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    load_rates(session, ECB_2025)
    import_clients(session, SAMPLE_CLIENTS)
    site = _build(session, tmp_path, media_dir=tmp_path / "no_media")

    pages = sorted(p.relative_to(site).as_posix() for p in site.rglob("index.html"))
    expected_top = ["index.html", "klanten/index.html", "markt/index.html", "systeem/index.html"]
    assert set(expected_top) <= set(pages)
    portfolios = [p for p in pages if re.fullmatch(r"klanten/[^/]+/index.html", p)]
    holdings = [p for p in pages if re.fullmatch(r"klanten/[^/]+/[^/]+/index.html", p)]
    assert len(portfolios) == 2 and len(holdings) == 12
    assert len([p for p in pages if p.startswith("lots/")]) == 31

    active = {"index.html": "Overzicht", "klanten": "Klanten", "markt": "Markt"}
    active |= {"systeem": "Systeem", "lots": "Markt"}
    for rel in pages:
        html = (site / rel).read_text(encoding="utf-8")
        depth = rel.count("/")
        root = "../" * depth or "./"
        assert f'<a class="merk" href="{root}">' in html, rel
        assert '<meta name="robots" content="noindex,nofollow">' in html, rel
        # The footer: brand, data date (latest sale or valuation), a link to Systeem.
        foot = html[html.index('<footer class="voet">') : html.index("</footer>")]
        assert 'Gegevens tot <time datetime="2026-11-15">15 nov. 2026</time>' in foot, rel
        assert f'<a href="{"../" * depth}systeem/">Systeem</a>' in foot, rel
        assert 'class="voet-merk"' in foot, rel
        nav = html[html.index('<nav class="hoofdmenu"') : html.index("</nav>")]
        labels = re.findall(r'<li><a href="[^"]*"(?: aria-current="page")?>([^<]+)', nav)
        assert labels == ["Overzicht", "Klanten", "Markt", "Systeem"], rel
        current = re.search(r'<a href="[^"]*" aria-current="page">([^<]+)', nav)
        key = rel.split("/")[0]
        assert (current.group(1) if current else None) == active[key], rel
        # Systeem carries the problem badge: 2 unreadable rows in the fixture.
        assert (
            'Systeem<span class="probleembadge" data-status="aandacht" aria-hidden="true">'
            '\u25cf2</span><span class="visueel-verborgen"> (2 problemen)</span></a>'
        ) in nav, rel
        # The right side: only the status chip (no gear, no info icon, no currency
        # setting, no sample-data pill), linking to Systeem.
        right = html[html.index('<div class="topbalk-rechts">') : html.index("</header>")]
        chip = re.search(r'<a class="statuschip" href="([^"]+)" ([^>]*)>', right)
        assert chip is not None and chip.group(1) == f"{'../' * depth}systeem/", rel
        assert 'data-status="aandacht"' in chip.group(2), rel
        assert "Status: Aandacht nodig. Gegevens opgebouwd op " in chip.group(2), rel
        assert "2 rijen konden niet gelezen worden" in chip.group(2), rel
        assert '<span class="statuschip-icoon" aria-hidden="true">!</span>' in right, rel
        assert "systeemknop" not in html and "tandwiel" not in html, rel
        assert 'id="valuta-keuze"' not in html or key == "systeem", rel
        assert "Voorbeelddata" not in html and "pill" not in right, rel
        assert "valuta-uitleg" not in html and "topbalk-koers" not in html, rel


def test_portfolio_page(session: Session, tmp_path: Path) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    load_rates(session, ECB_2025)
    import_clients(session, SAMPLE_CLIENTS)
    site = _build(session, tmp_path, media_dir=tmp_path / "no_media")
    html = (site / "klanten/klant-a-collectie-leie/index.html").read_text(encoding="utf-8")
    assert "Fictieve voorbeeldklant" in html
    assert "€\u00a0617.500" in html  # total indicative value
    # The Jaguar was bought in GBP: the page's currency note names the rate date.
    assert "indicatieve koers per munt (31 december 2025)" in html
    assert '<svg class="lijngrafiek' in html and "<title" in html and "<desc" in html
    assert "<details" in html  # the chart's data table
    assert "Verdeling per merk" in html and "Verdeling per periode" in html
    assert 'id="bezit-tabel"' in html and 'id="bezit-kaarten"' in html
    assert "Adviezen" in html

    jaguar = next((site / "klanten/klant-a-collectie-leie").glob("1965-jaguar-e-type*/index.html"))
    detail = jaguar.read_text(encoding="utf-8")
    assert '<span class="money-orig">(£\u00a082.500)</span>' in detail
    assert 'data-currency="GBP" data-kind="original"' in detail
    assert "Vergelijkbare verkopen" in detail
    assert "← Terug naar Klant A" in detail
    assert "foto--leeg" in detail  # no photo in the repository: the placeholder


def test_photos_are_copied_and_missing_ones_fall_back(session: Session, tmp_path: Path) -> None:
    holding = {
        "slug": "porsche",
        "make": "Porsche",
        "model": "911",
        "model_year": 1987,
        "valuations": [{"date": "2025-11-15", "value": 80000}],
        "images": [
            {"file": "voorkant.jpg", "caption": "Voorkant", "primary": True},
            {"file": "ontbreekt.jpg"},
        ],
    }
    import_clients(session, _write(tmp_path, _client(holdings=[holding])))
    media = tmp_path / "media"
    photo_dir = media / "holdings" / "klant-x" / "porsche"
    photo_dir.mkdir(parents=True)
    (photo_dir / "voorkant.jpg").write_bytes(b"jpeg")
    site = _build(session, tmp_path, media_dir=media)

    assert (site / "media/holdings/klant-x/porsche/voorkant.jpg").read_bytes() == b"jpeg"
    assert not (site / "media/holdings/klant-x/porsche/ontbreekt.jpg").exists()
    html = (site / "klanten/klant-x/porsche/index.html").read_text(encoding="utf-8")
    assert '<img src="../../../media/holdings/klant-x/porsche/voorkant.jpg"' in html
    assert "ontbreekt.jpg" not in html
    card = (site / "klanten/klant-x/index.html").read_text(encoding="utf-8")
    assert 'src="../../media/holdings/klant-x/porsche/voorkant.jpg"' in card
    assert 'loading="lazy"' in card


def test_build_refuses_real_client_data(session: Session, tmp_path: Path) -> None:
    import_clients(session, _write(tmp_path, _client(fictitious=False)))
    with pytest.raises(PrivateClientDataError):
        _build(session, tmp_path, environ={})
    assert not (tmp_path / "site" / "klanten").exists()  # nothing written

    site = _build(session, tmp_path, environ={"APEX_ALLOW_PRIVATE_CLIENT_PAGES": "1"})
    html = (site / "klanten/klant-x/index.html").read_text(encoding="utf-8")
    assert "Fictieve voorbeeldklant" not in html


def test_client_cards_show_the_value_trend(session: Session, tmp_path: Path) -> None:
    import_clients(session, SAMPLE_CLIENTS)
    html = (_build(session, tmp_path) / "klanten" / "index.html").read_text(encoding="utf-8")
    cards = re.findall(r'<li class="kaart klantkaart">.*?</li>', html, re.S)
    assert len(cards) == 2
    for card in cards:  # every sample collection has a valuation history
        assert "<dt>Waardeverloop</dt>" in card and '<span class="sparklijn">' in card
    assert "+64,0\u202f% sinds" in html  # Klant B: three cars, valued together since 2021
    assert 'class="voetnoot klanten-voetnoot"' in html


def test_home_opens_with_risers_and_fallers(session: Session, tmp_path: Path) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    load_rates(session, ECB_2025)
    import_clients(session, SAMPLE_CLIENTS)
    site = tmp_path / "site"
    build_site(
        session,
        site,
        BuildInfo(),
        tmp_path / "no_node_modules",
        media_dir=tmp_path / "no_media",
        now=dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.UTC),
    )
    html = (site / "index.html").read_text(encoding="utf-8")
    assert "De markt en uw collectie" not in html and "uw collectie" not in html
    # Recent results: text-only cards, the model name once, no placeholder image.
    recent = html[html.index('id="recent-titel"') : html.index("</main>")]
    assert recent.count('class="kaart autokaart autokaart--tekst"') == 6
    assert "foto" not in recent
    assert "Naar de klanten" not in html
    # No separate Klanten card: the menu leads there.
    assert 'id="klanten-titel"' not in html and "Bekijk de collecties" not in html
    main = html[html.index("<main") :]
    assert main.index('<section class="bewegers"') < main.index('id="kern-titel"')
    assert '<h1 id="bewegers-titel">Stijgers &amp; dalers</h1>' in html
    # Three periods rendered; 12 months is the default panel and the current tab.
    for key in ("3m", "12m", "aankoop"):
        assert f'id="periode-{key}"' in html
    assert 'class="periode-paneel periode-paneel--standaard" id="periode-12m"' in html
    assert 'data-periode-link="12m" aria-current="true"' in html

    panel = html[html.index('id="periode-12m"') : html.index('id="periode-aankoop"')]
    risers = panel[panel.index("bewegers-kolom--stijgers") : panel.index("bewegers-kolom--dalers")]
    fallers = panel[panel.index("bewegers-kolom--dalers") : panel.index("bewegers-samenvatting")]
    rise_links = re.findall(r'<a class="beweger-naam" href="(klanten/[^"]+/)"', risers)
    fall_links = re.findall(r'<a class="beweger-naam" href="(klanten/[^"]+/)"', fallers)
    assert len(rise_links) == 5 and len(fall_links) >= 3
    assert set(rise_links).isdisjoint(fall_links)
    for link in rise_links + fall_links:
        assert (site / link / "index.html").exists()  # each row opens the car's page
    assert rise_links[0] == (
        "klanten/klant-b-collectie-zwin/1990-mercedes-benz-190-e-2-5-16-evolution-ii/"
    )
    assert "pil--stijging" in risers and "pil--daling" not in risers
    assert "\u25b2</span> +15,3\u202f%" in risers
    assert "\u25bc</span> \u221210,0\u202f%" in fallers
    assert "+€\u00a029.000" in risers and "\u2212€\u00a06.000" in fallers
    assert "austin-healey" not in panel  # sold
    # Equal columns: the shorter list is padded with a quiet empty row.
    rows_up = risers.count('<li class="beweger')
    assert rows_up == fallers.count('<li class="beweger') == 5
    assert fallers.count("beweger--leeg") == 5 - len(fall_links)
    # Compact rows: a monogram (no big placeholder), the name unbreakable at its hyphen,
    # the start date only in the tooltip, in the long form.
    assert "foto" not in panel
    assert '<span class="monogram" aria-hidden="true">M</span>' in risers
    assert '<span class="nobr">Mercedes-Benz</span>' in risers
    assert "(waardering" not in panel
    assert 'role="tooltip" id="van-12m-klant-b-collectie-zwin-' in risers
    assert ">Waardering van 15 november 2025</span>" in risers
    assert "Gewaardeerd in deze periode" in panel and "€\u00a01.104.500" in panel


def test_every_amount_goes_through_the_money_helper(session: Session, tmp_path: Path) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    load_rates(session, ECB_2025)
    import_clients(session, SAMPLE_CLIENTS)
    site = _build(session, tmp_path, media_dir=tmp_path / "no_media")
    for path in site.rglob("index.html"):
        html = path.read_text(encoding="utf-8")
        assert stray_amounts(html) == [], path
        assert html.count('id="fx-rates"') == 1, path
        # The currency is chosen once, under Instellingen on the system page.
        assert ('id="valuta-keuze"' in html) == (path.parent.name == "systeem"), path
        assert "valuta.js" in html, path
