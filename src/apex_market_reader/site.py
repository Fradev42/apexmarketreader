"""Static status report for preview deploys (Cloudflare Pages).

Renders a small static site from the database plus CI results: build info, test and lint
outcome, the imported lots, rows that failed validation, and the schema. Read-only: it
never writes to the database.

Styling follows the APEX theme (``DESIGN.md``): ``static/apex-thema.css`` (one fix, noted
in its header), plus a few report-specific rules in ``SITE_CSS`` built only from the
theme's variables. Fonts
come from the Fontsource npm packages (``npm ci``) and are copied next to the page, so
nothing loads from third-party servers.
"""

import datetime as dt
import os
import re
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from enum import StrEnum
from html import escape
from importlib.resources import files
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader import __version__
from apex_market_reader.enums import NormalisationStatus
from apex_market_reader.models import Base, RawRecord, Source, VehicleRecord
from apex_market_reader.normalise.parsing import CURRENCY_EXPONENTS

# (npm package, stylesheet inside it): the same files the theme README imports.
FONT_STYLESHEETS: tuple[tuple[str, str], ...] = (
    ("@fontsource/libre-caslon-text", "400.css"),
    ("@fontsource-variable/source-sans-3", "wght.css"),
)
_FONT_URL = re.compile(r"url\(\./files/([A-Za-z0-9._-]+)\)")


@dataclass(frozen=True)
class TestResults:
    tests: int
    failures: int
    errors: int
    skipped: int

    @property
    def passed(self) -> int:
        return self.tests - self.failures - self.errors - self.skipped

    @property
    def ok(self) -> bool:
        return self.failures == 0 and self.errors == 0


@dataclass(frozen=True)
class BuildInfo:
    branch: str | None = None
    commit: str | None = None
    repository: str | None = None
    lint: str | None = None  # "success" / "failure" / None (not run)
    tests: TestResults | None = None

    @classmethod
    def from_env(cls, lint: str | None, junit: Path | None) -> "BuildInfo":
        return cls(
            branch=os.environ.get("GITHUB_REF_NAME"),
            commit=os.environ.get("GITHUB_SHA"),
            repository=os.environ.get("GITHUB_REPOSITORY"),
            lint=lint,
            tests=read_junit(junit) if junit and junit.exists() else None,
        )


def read_junit(path: Path) -> TestResults:
    """Sum the counters of every <testsuite> in a pytest JUnit XML report."""
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        for key in totals:
            totals[key] += int(suite.get(key, "0"))
    return TestResults(**totals)


def format_money(minor: int | None, currency: str | None) -> str:
    if minor is None or currency is None:
        return "—"
    exponent = CURRENCY_EXPONENTS.get(currency, 2)
    whole, cents = divmod(minor, 10**exponent) if exponent else (minor, 0)
    text = f"{whole:,}".replace(",", "\u202f")
    if cents:
        text += f".{cents:0{exponent}d}"
    return f"{currency} {text}"


def _e(value: object) -> str:
    if value is None or value == "":
        return '<span class="zacht" aria-label="not stated">—</span>'
    if isinstance(value, StrEnum):
        return escape(value.value.replace("_", " "))
    return escape(str(value))


def _label(text: str, kind: str) -> str:
    """A status label. Colour is never the only signal: the word itself says it."""
    return f'<span class="label label--{kind}">{escape(text)}</span>'


def _status_cards(info: BuildInfo, counts: dict[str, int]) -> str:
    if info.tests is None:
        tests = _label("not run", "neutraal")
        tests_detail = ""
    else:
        t = info.tests
        tests = _label("passing" if t.ok else "failing", "ok" if t.ok else "fout")
        tests_detail = f"{t.passed} passed · {t.failures + t.errors} failed · {t.skipped} skipped"
    lint = {
        "success": _label("clean", "ok"),
        "failure": _label("issues found", "fout"),
    }.get(info.lint or "", _label("not run", "neutraal"))
    return f"""
<div class="kerncijfers">
  <div class="kaart"><h3>Tests</h3><p>{tests}</p><p class="zacht">{tests_detail}</p></div>
  <div class="kaart"><h3>Lint &amp; format</h3><p>{lint}</p></div>
  <div class="kaart"><h3>Normalised lots</h3><p class="getal">{counts["lots"]}</p></div>
  <div class="kaart"><h3>Raw rows</h3><p class="getal">{counts["raw"]}</p>
    <p class="zacht">{counts["failed"]} failed validation</p></div>
</div>"""


def _table(caption: str, head: list[str], rows: list[str], wide: bool = False) -> str:
    ths = "".join(f'<th scope="col">{escape(h)}</th>' for h in head)
    cls = "tabel tabel--breed" if wide else "tabel"
    return f"""
<div class="tabel-wrap" role="region" aria-label="{escape(caption)}" tabindex="0">
<table class="{cls}"><caption class="visueel-verborgen">{escape(caption)}</caption>
<thead><tr>{ths}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>"""


def _lots_table(session: Session) -> str:
    lots = session.scalars(
        select(VehicleRecord).order_by(
            VehicleRecord.make, VehicleRecord.model, VehicleRecord.model_year
        )
    ).all()
    if not lots:
        return '<p class="zacht">No lots imported.</p>'
    rows = []
    for lot in lots:
        mileage = (
            f"{lot.mileage_value:,} {lot.mileage_unit.value}".replace(",", "\u202f")
            if lot.mileage_value is not None and lot.mileage_unit is not None
            else None
        )
        price = format_money(lot.result_price_minor, lot.currency)
        estimate = (
            f"{format_money(lot.estimate_low_minor, lot.currency)} \u2013 "
            f"{format_money(lot.estimate_high_minor, lot.currency)}"
            if lot.estimate_low_minor is not None
            else "—"
        )
        rows.append(
            "<tr>"
            f'<th scope="row">{_e(lot.make)} {_e(lot.model)}'
            f'<span class="zacht blok">{_e(lot.variant)}</span></th>'
            f"<td>{_e(lot.model_year)}</td>"
            f"<td>{_e(lot.auction_house)}<span class='zacht blok'>{_e(lot.sale_date)} · "
            f"{_e(lot.sale_city)} {_e(lot.sale_country)} · lot {_e(lot.lot_number)}</span></td>"
            f"<td>{_label(lot.result_status.value.replace('_', ' '), 'neutraal')}</td>"
            f'<td class="bedrag">{escape(price)}'
            f'<span class="zacht blok">premium incl.: {_e(lot.price_includes_premium)}</span></td>'
            f'<td class="bedrag zacht">{escape(estimate)}</td>'
            f"<td class='nowrap'>{_e(mileage)}"
            f"<span class='zacht blok'>{_e(lot.mileage_qualifier)}</span></td>"
            f"<td>matching: {_e(lot.matching_numbers)}"
            f"<span class='zacht blok'>{_e(lot.restoration_status)}</span></td>"
            "</tr>"
        )
    head = ["Vehicle", "Year", "Sale", "Result", "Price", "Estimate", "Mileage", "Originality"]
    return _table("Imported lots", head, rows, wide=True)


def _failures_table(session: Session) -> str:
    failed = session.scalars(
        select(RawRecord)
        .where(RawRecord.normalisation_status == NormalisationStatus.FAILED)
        .order_by(RawRecord.id)
    ).all()
    if not failed:
        return '<p class="zacht">No failed rows.</p>'
    rows = [
        f'<tr><th scope="row" class="nowrap">{_e(r.origin)}</th>'
        f"<td>{_e(r.normalisation_error)}</td></tr>"
        for r in failed
    ]
    return _table("Rows that failed validation", ["Origin", "Reason"], rows)


def _schema() -> str:
    parts = []
    for table in Base.metadata.sorted_tables:
        cols = "".join(
            f"<li><code>{escape(c.name)}</code> <span class='zacht'>"
            f"{escape(str(c.type).lower())}{'' if c.nullable else ', required'}</span></li>"
            for c in table.columns
        )
        parts.append(
            f"<details class='kaart schema'><summary><code>{escape(table.name)}</code>"
            f"</summary><ul class='kolommen'>{cols}</ul></details>"
        )
    return "".join(parts)


# Report-specific additions. Only theme variables; no new colours (see DESIGN.md).
SITE_CSS = """
.kerncijfers{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(13rem,1fr))}
.kerncijfers h3{font-size:1.25rem;margin-bottom:.5rem}
.kerncijfers p{margin:0 0 .4rem}
.getal{font-family:var(--font-titel);font-size:2.5rem;line-height:1.1;color:var(--kleur-accent)}
.zacht{color:var(--kleur-tekst-zacht);font-size:.9rem}
.blok{display:block}
.nowrap{white-space:nowrap}
.label{display:inline-block;padding:.1rem .65rem;border:1.5px solid currentColor;
  border-radius:var(--radius);font-size:.9rem;font-weight:600;white-space:nowrap}
.label--ok{color:var(--kleur-accent)}
.label--fout{color:var(--kleur-accent-2)}
.label--neutraal{color:var(--kleur-tekst-zacht)}
.tabel-wrap{overflow-x:auto;background:var(--kleur-wit);border:1px solid var(--kleur-lijn);
  border-radius:var(--radius)}
.tabel{border-collapse:collapse;width:100%}
.tabel--breed{min-width:52rem}
.tabel th,.tabel td{padding:.85rem .8rem;border-bottom:1px solid var(--kleur-lijn);
  text-align:left;vertical-align:top}
.tabel thead th{font-size:.9rem;font-weight:600;color:var(--kleur-tekst-zacht)}
.tabel tbody th{font-weight:650}
.tabel tbody th .zacht{font-weight:400}
.tabel tbody tr:last-child>*{border-bottom:0}
.tabel .bedrag{text-align:right;white-space:nowrap}
.schema{margin-bottom:.75rem;padding-block:1rem}
.schema summary{cursor:pointer;font-weight:600}
.kolommen{columns:2;margin:1rem 0 0;max-width:none}
@media (max-width:40em){.kolommen{columns:1}}
code{font-size:.9em;overflow-wrap:anywhere}
.sectie--kop{padding-bottom:0}
"""


def copy_fonts(node_modules: Path, out_dir: Path) -> list[str]:
    """Copy the Fontsource stylesheets and the font files they reference.

    Returns the hrefs to link, or an empty list if the packages are not installed
    (the theme then falls back to its metric-matched system fonts).
    """
    hrefs: list[str] = []
    for package, stylesheet in FONT_STYLESHEETS:
        source = node_modules / package
        css_path = source / stylesheet
        if not css_path.is_file():
            return []
        target = out_dir / "fonts" / package.split("/")[-1]
        (target / "files").mkdir(parents=True, exist_ok=True)
        css = css_path.read_text(encoding="utf-8")
        for name in sorted(set(_FONT_URL.findall(css))):
            shutil.copy2(source / "files" / name, target / "files" / name)
        (target / stylesheet).write_text(css, encoding="utf-8")
        shutil.copy2(source / "LICENSE", target / "LICENSE")
        hrefs.append(f"fonts/{package.split('/')[-1]}/{stylesheet}")
    return hrefs


def render_site(
    session: Session,
    info: BuildInfo,
    font_stylesheets: list[str] | None = None,
    now: dt.datetime | None = None,
) -> str:
    now = now or dt.datetime.now(dt.UTC)
    counts = {
        "lots": session.scalar(select(func.count()).select_from(VehicleRecord)) or 0,
        "raw": session.scalar(select(func.count()).select_from(RawRecord)) or 0,
        "failed": session.scalar(
            select(func.count())
            .select_from(RawRecord)
            .where(RawRecord.normalisation_status == NormalisationStatus.FAILED)
        )
        or 0,
    }
    sources = ", ".join(escape(s) for s in session.scalars(select(Source.name))) or "none"
    commit = info.commit[:7] if info.commit else None
    commit_html = _e(commit)
    if info.commit and info.repository:
        url = f"https://github.com/{info.repository}/commit/{info.commit}"
        commit_html = f'<a href="{escape(url)}">{escape(commit or "")}</a>'
    links = "".join(
        f'<link rel="stylesheet" href="{escape(href)}">\n' for href in font_stylesheets or []
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>APEX Market Reader preview</title>
{links}<link rel="stylesheet" href="apex-thema.css">
<link rel="stylesheet" href="site.css">
</head>
<body><main>
<section class="sectie sectie--kop"><div class="wrap">
<span class="bovenschrift">Preview build</span>
<h1>APEX Market Reader</h1>
<p class="intro">Branch {_e(info.branch)} · commit {commit_html} · v{escape(__version__)} ·
built {escape(now.strftime("%Y-%m-%d %H:%M UTC"))}</p>
<p class="nota">The data below comes from the <strong>fictitious</strong> sample file
<code>tests/fixtures/sample_auction_results.csv</code>. It is not real auction data.
Sources: {sources}.</p>
</div></section>
<section class="sectie"><div class="wrap">
<h2>Status</h2>{_status_cards(info, counts)}
</div></section>
<section class="sectie sectie--vlak"><div class="wrap">
<h2>Imported lots</h2>{_lots_table(session)}
</div></section>
<section class="sectie"><div class="wrap">
<h2>Rows that failed validation</h2>
<p>Kept in <code>raw_records</code>; processed again by <code>apex-mr renormalise</code>
once the parser learns more.</p>
{_failures_table(session)}
</div></section>
<section class="sectie sectie--vlak"><div class="wrap">
<h2>Schema</h2>{_schema()}
</div></section>
</main></body></html>
"""


def build_site(
    session: Session, out_dir: Path, info: BuildInfo, node_modules: Path | None = None
) -> tuple[Path, bool]:
    """Write the site. Returns (index path, whether the web fonts were included)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    fonts = copy_fonts(node_modules or Path("node_modules"), out_dir)
    theme = files("apex_market_reader").joinpath("static/apex-thema.css")
    (out_dir / "apex-thema.css").write_text(theme.read_text(encoding="utf-8"), encoding="utf-8")
    (out_dir / "site.css").write_text(SITE_CSS.lstrip(), encoding="utf-8")
    index = out_dir / "index.html"
    index.write_text(render_site(session, info, fonts), encoding="utf-8")
    # Cloudflare Pages: keep previews out of search engines.
    (out_dir / "_headers").write_text("/*\n  X-Robots-Tag: noindex\n", encoding="utf-8")
    return index, bool(fonts)
