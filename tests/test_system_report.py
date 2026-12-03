"""The system report (/systeem/): every number comes from the database at build time."""

import datetime as dt
import re
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from apex_market_reader.cli import build_parser
from apex_market_reader.clients import import_clients
from apex_market_reader.fx import load_rates
from apex_market_reader.importer import import_csv
from apex_market_reader.seed import seed
from apex_market_reader.site import BuildInfo, build_site
from apex_market_reader.system_page import GROUPS, SECTIONS
from apex_market_reader.system_report import (
    REASON_FALLBACK,
    BuildStatus,
    build_system_report,
    cli_commands,
    data_date,
    reason_nl,
    schema_tables,
)
from tests.conftest import FIXTURES, ROOT, SAMPLE_CSV

NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.UTC)
SAMPLE_CLIENTS = FIXTURES / "sample_clients.json"
ECB_2025 = ROOT / "data" / "fx" / "ecb-eurofxref-2025.csv"

# The completeness denominators, written out as plain SQL so the report is checked against
# an independent query rather than against itself.
SOLD = "status IN ('sold', 'sold_after_sale')"
DIRECT_SQL = {
    "make": ("make IS NOT NULL AND make <> ''", "TRUE"),
    "variant": ("variant IS NOT NULL AND variant <> ''", "TRUE"),
    "year": ("model_year IS NOT NULL", "TRUE"),
    "mileage": ("mileage_value IS NOT NULL AND mileage_unit IS NOT NULL", "TRUE"),
    "price": ("price_amount_minor IS NOT NULL", SOLD),
    "price_basis": (
        "buyer_premium_included IS NOT NULL",
        f"{SOLD} AND price_amount_minor IS NOT NULL",
    ),
    "currency": (
        "currency IS NOT NULL",
        "price_amount_minor IS NOT NULL OR estimate_low_minor IS NOT NULL"
        " OR estimate_high_minor IS NOT NULL",
    ),
    "estimate_low": ("estimate_low_minor IS NOT NULL", "TRUE"),
    "result": ("status <> 'unknown'", "TRUE"),
    "chassis": ("chassis_number IS NOT NULL AND chassis_number <> ''", "TRUE"),
    "matching": ("matching_numbers <> 'unknown'", "TRUE"),
    "restoration": ("restoration_status <> 'unknown'", "TRUE"),
}


@pytest.fixture
def full(session: Session) -> Session:
    seed(session)
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    import_clients(session, SAMPLE_CLIENTS)
    load_rates(session, ECB_2025)
    return session


def test_completeness_matches_direct_sql(full: Session) -> None:
    report = build_system_report(full, now=NOW)
    by_key = {f.key: f for f in report.completeness}
    for key, (known, base) in DIRECT_SQL.items():
        of = full.scalar(text(f"SELECT count(*) FROM observations WHERE {base}"))
        hit = full.scalar(text(f"SELECT count(*) FROM observations WHERE ({base}) AND {known}"))
        assert (by_key[key].known, by_key[key].of) == (hit, of), key
    # The price denominator is sold lots only, not every lot.
    assert by_key["price"].of == 26 and by_key["make"].of == 31


def test_failed_rows_are_counted_per_row(full: Session) -> None:
    report = build_system_report(full, now=NOW)
    assert report.failed_documents == 2
    rows = {r.row: r for r in report.failed_rows}
    assert sorted(rows) == [19, 20]
    assert [i.field for i in rows[19].issues] == ["result_price"]
    assert [i.field for i in rows[20].issues] == ["mileage", "currency"]
    assert {r.source for r in report.failed_rows} == {"Sample (fictitious)"}
    assert report.status.reasons == ("2 rijen konden niet gelezen worden",)
    assert (report.status.issues, report.status.state) == (2, "aandacht")


def test_sources_pipeline_and_clients(full: Session) -> None:
    report = build_system_report(full, now=NOW)
    sample = next(s for s in report.sources if s.name == "Sample (fictitious)")
    assert (sample.raw_documents, sample.observations, sample.failed_rows) == (33, 31, 2)
    assert sample.first_fetch is not None and sample.last_fetch is not None
    stages = {s.key: s for s in report.stages}
    assert stages["raw"].count == 33 and stages["observations"].count == 31
    assert stages["observations"].command == "renormalise"
    assert report.observations == 31 and report.raw_documents == 33
    assert len(report.without_vehicle) == 31  # nothing links vehicles yet
    health = report.clients
    assert (health.clients, health.holdings, health.held, health.sold) == (2, 12, 11, 1)
    assert health.advice == 12 and health.latest_advice is not None


def test_stale_valuation_threshold_is_configurable(full: Session) -> None:
    near = build_system_report(full, now=NOW, stale_months=1200)
    assert near.clients.stale_valuation == ()
    far = build_system_report(full, now=NOW + dt.timedelta(days=3 * 365), stale_months=12)
    assert len(far.clients.stale_valuation) == far.clients.held
    assert any("ouder dan 12 maanden" in a for a in far.attention)


def test_data_date_takes_the_later_of_sale_and_valuation(full: Session) -> None:
    d = data_date(full)
    assert d.latest_sale == dt.date(2025, 10, 4)
    assert d.date == max(d.latest_sale, d.latest_valuation)
    assert d.basis == ("waardering" if d.latest_valuation > d.latest_sale else "verkoop")


def test_schema_lists_every_table_including_new_ones(session: Session) -> None:
    session.execute(text("CREATE TABLE zz_probe (id integer PRIMARY KEY, note text NOT NULL)"))
    try:
        tables = {t.name: t for t in schema_tables(session)}
        listed = set(
            session.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        )
        assert set(tables) == listed
        probe = tables["zz_probe"]
        assert probe.description is None and probe.domain == "Overig"
        assert [(c.name, c.required) for c in probe.columns] == [("id", True), ("note", True)]
        assert tables["observations"].columns and tables["observations"].description
        fk = {c.name: c.references for c in tables["observations"].columns}
        assert fk["source_id"] == "sources.id"
    finally:
        session.rollback()


def test_commands_come_from_the_cli_parser() -> None:
    commands = cli_commands()
    parser = build_parser()
    subs = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    assert [c.name for c in commands] == list(subs.choices)
    assert all(c.help and c.usage.startswith("apex-mr ") for c in commands)


def test_reason_nl() -> None:
    assert reason_nl("cannot read an amount from 'x'")[0] == "amount_unreadable"
    assert reason_nl("mileage '61,000' has no unit (km or mi)")[0] == "mileage_no_unit"
    assert reason_nl("unknown currency 'XYZ' (expected ...)")[0] == "currency_unknown"
    assert reason_nl("something entirely new") == REASON_FALLBACK


def test_empty_database_report(session: Session) -> None:
    report = build_system_report(session, now=NOW)
    assert report.observations == 0 and report.failed_rows == () and report.sources == ()
    assert report.data_date.date is None
    assert all(f.of == 0 and f.share is None for f in report.completeness)
    assert report.clients.holdings == 0 and report.attention == ()
    assert report.status == BuildStatus(0) and report.status.state == "ok"


def _site(session: Session, tmp_path: Path) -> Path:
    build_site(session, tmp_path / "site", BuildInfo(), tmp_path / "none", now=NOW)
    return tmp_path / "site"


def test_system_page_sections_and_drawer(full: Session, tmp_path: Path) -> None:
    html = (_site(full, tmp_path) / "systeem" / "index.html").read_text(encoding="utf-8")
    assert '<meta name="robots" content="noindex,nofollow">' in html
    assert "inhoudstafel" not in html  # the old table of contents is gone
    # The drawer: every section once, in page order, in the four groups.
    drawer = html[html.index('<nav id="lade"') : html.index("</nav>", html.index('id="lade"'))]
    assert re.findall(r'href="#([a-z]+)"', drawer) == [a for a, _ in SECTIONS]
    assert re.findall(r'<h3 class="lade-groep"[^>]*>([^<]+)</h3>', drawer) == [
        "Overzicht",
        "Data",
        "Klanten",
        "Referentie",
    ]
    assert [a for _, anchors in GROUPS for a in anchors] == [a for a, _ in SECTIONS]
    # Validatiefouten carries the header's badge (2 unreadable rows), Build none.
    badge = (
        '<span class="probleembadge" data-status="aandacht" aria-hidden="true">\u25cf2</span>'
        '<span class="visueel-verborgen"> (2 problemen)</span>'
    )
    fouten = drawer[drawer.index('href="#fouten"') : drawer.index("</li>", drawer.index("#fouten"))]
    assert badge in fouten and drawer.count("probleembadge") == 1
    nav = html[html.index('<nav class="hoofdmenu"') : html.index("</nav>")]
    assert badge in nav
    # The toggle needs JS: hidden in the HTML, the script shows it.
    assert 'class="lade-knop" aria-controls="lade"' in html
    assert re.search(r'class="lade-knop"[^>]*\shidden>', html)
    # Each section is a card with its heading and a one-line description.
    assert '<section id="samenvatting" class="kaart lade-sectie"' in html
    assert '<p class="sectie-uitleg">Zijn de gegevens in orde, en hoe recent zijn ze?</p>' in html
    assert 'data-alles="#schema details.schema" hidden' in html
    positions = [html.index(f'<section id="{a}"') for a, _ in SECTIONS]
    assert positions == sorted(positions) and len(SECTIONS) == 13
    for anchor, title in SECTIONS:
        assert f'<h2 id="{anchor}-titel">{title}</h2>' in html
    # No portfolio values on Systeem: no amount in euro inside the client-data section.
    clients = html[html.index('<section id="klantdata"') : html.index('<section id="koersen"')]
    assert "€" not in clients and "data-bedrag" not in clients
    assert 'href="../klanten/' in clients


def test_footer_dates_on_every_page(full: Session, tmp_path: Path) -> None:
    site = _site(full, tmp_path)
    until = data_date(full).date
    pages = list(site.rglob("*.html"))
    assert len(pages) > 30
    for page in pages:
        html = page.read_text(encoding="utf-8")
        footer = html[html.index('<footer class="voet">') :]
        assert f'Gegevens tot <time datetime="{until.isoformat()}">' in footer, page
        assert 'Opgebouwd op <time datetime="2026-12-03' in footer, page
        assert "bijgewerkt" not in html.lower(), page


def test_klanten_currency_note_has_one_link(full: Session, tmp_path: Path) -> None:
    html = (_site(full, tmp_path) / "klanten" / "index.html").read_text(encoding="utf-8")
    note = html[html.index("Bedragen in een andere munt") :]
    note = note[: note.index("</p>")]
    assert re.findall(r"<a [^>]*>", note) == ['<a href="../systeem/#koersen">']


def test_empty_database_site_builds(session: Session, tmp_path: Path) -> None:
    html = (_site(session, tmp_path) / "systeem" / "index.html").read_text(encoding="utf-8")
    for anchor, _ in SECTIONS:
        assert f'<section id="{anchor}"' in html


@pytest.mark.parametrize(
    ("status", "issues", "state", "reasons"),
    [
        (BuildStatus(0), 0, "ok", ()),
        (BuildStatus(2), 2, "aandacht", ("2 rijen konden niet gelezen worden",)),
        (BuildStatus(1), 1, "aandacht", ("1 rij kon niet gelezen worden",)),
        (BuildStatus(0, tests_failed=True), 1, "fout", ("tests mislukt",)),
        (
            BuildStatus(2, tests_failed=True, lint_failed=True),
            4,
            "fout",
            ("tests mislukt", "lint vond problemen", "2 rijen konden niet gelezen worden"),
        ),
    ],
)
def test_build_status(status: BuildStatus, issues: int, state: str, reasons: tuple) -> None:
    assert (status.issues, status.state, status.reasons) == (issues, state, reasons)


def test_one_status_for_badge_chip_and_summary(full: Session, tmp_path: Path) -> None:
    """With failing tests and lint on top of the 2 unreadable rows, all three say 4 / fout."""
    junit = tmp_path / "junit.xml"
    junit.write_text('<testsuite tests="3" failures="1" errors="0" skipped="0"/>')
    info = BuildInfo.from_env(lint="failure", junit=junit)
    build_site(full, tmp_path / "site", info, tmp_path / "none", now=NOW)
    for rel in ("index.html", "markt/index.html", "systeem/index.html"):
        html = (tmp_path / "site" / rel).read_text(encoding="utf-8")
        assert '<span class="probleembadge" data-status="fout" aria-hidden="true">' in html
        assert "\u25cf4</span>" in html and "(4 problemen)" in html
        assert '<a class="statuschip" href="' in html and 'data-status="fout"' in html
        assert '<span class="statuschip-icoon" aria-hidden="true">\u2715</span>' in html
    system = (tmp_path / "site" / "systeem" / "index.html").read_text(encoding="utf-8")
    summary = system[system.index('<section id="samenvatting"') : system.index('id="instellingen"')]
    assert '<span class="badge badge--status badge--error">Fout</span>' in summary
    assert "Tests mislukt; lint vond problemen; 2 rijen konden niet gelezen worden." in summary
    assert '<h3>Problemen</h3><p class="getal">4</p>' in summary


def test_no_badge_and_ok_chip_without_problems(session: Session, tmp_path: Path) -> None:
    html = (_site(session, tmp_path) / "index.html").read_text(encoding="utf-8")
    assert "probleembadge" not in html
    assert 'data-status="ok"' in html and "alles in orde" in html
    assert '<span class="statuschip-icoon" aria-hidden="true">\u2713</span>' in html
    # Built 3 Dec 2026 12:00 UTC = 13:00 in Brussels; thresholds from config.
    assert '<span class="statuschip-tekst">Data \u00b7 3 dec. 13:00</span>' in html
    assert 'data-built-at="2026-12-03T12:00:00Z"' in html
    assert 'data-warn-after-hours="48" data-error-after-hours="168"' in html


def test_drawer_badges_add_up_to_the_header_count(full: Session, tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text('<testsuite tests="3" failures="1" errors="0" skipped="0"/>')
    info = BuildInfo.from_env(lint="failure", junit=junit)
    build_site(full, tmp_path / "site", info, tmp_path / "none", now=NOW)
    html = (tmp_path / "site" / "systeem" / "index.html").read_text(encoding="utf-8")
    drawer = html[html.index('<nav id="lade"') : html.index("</nav>", html.index('id="lade"'))]
    counts = [int(n) for n in re.findall(r"\u25cf(\d+)</span>", drawer)]
    assert sorted(counts) == [2, 2] and sum(counts) == 4  # rows on Fouten, tests+lint on Build
    assert 'data-status="fout" aria-hidden="true">\u25cf2' in drawer
