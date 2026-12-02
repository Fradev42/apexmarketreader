"""Static status report for preview deploys (Cloudflare Pages).

Renders one self-contained ``index.html`` from the database plus CI results: build info,
test and lint outcome, the imported lots, rows that failed validation, and the schema.
Read-only: it never writes to the database.
"""

import datetime as dt
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from enum import StrEnum
from html import escape
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader import __version__
from apex_market_reader.enums import NormalisationStatus
from apex_market_reader.models import Base, RawRecord, Source, VehicleRecord
from apex_market_reader.normalise.parsing import CURRENCY_EXPONENTS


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
        return '<span class="muted">—</span>'
    if isinstance(value, StrEnum):
        return escape(value.value.replace("_", " "))
    return escape(str(value))


def _badge(label: str, state: str) -> str:
    return f'<span class="badge {state}">{escape(label)}</span>'


def _status_cards(info: BuildInfo, counts: dict[str, int]) -> str:
    if info.tests is None:
        tests = _badge("not run", "neutral")
        tests_detail = ""
    else:
        t = info.tests
        tests = _badge("passing" if t.ok else "failing", "good" if t.ok else "bad")
        tests_detail = f"{t.passed} passed · {t.failures + t.errors} failed · {t.skipped} skipped"
    lint = {
        "success": _badge("clean", "good"),
        "failure": _badge("issues", "bad"),
    }.get(info.lint or "", _badge("not run", "neutral"))
    return f"""
<section class="cards">
  <div class="card"><h3>Tests</h3><p>{tests}</p><p class="small">{tests_detail}</p></div>
  <div class="card"><h3>Lint &amp; format</h3><p>{lint}</p></div>
  <div class="card"><h3>Normalised lots</h3><p class="big">{counts["lots"]}</p></div>
  <div class="card"><h3>Raw rows</h3><p class="big">{counts["raw"]}</p>
    <p class="small">{counts["failed"]} failed validation</p></div>
</section>"""


def _lots_table(session: Session) -> str:
    lots = session.scalars(
        select(VehicleRecord).order_by(
            VehicleRecord.make, VehicleRecord.model, VehicleRecord.model_year
        )
    ).all()
    if not lots:
        return '<p class="muted">No lots imported.</p>'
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
            f"<td><strong>{_e(lot.make)} {_e(lot.model)}</strong>"
            f'<div class="small">{_e(lot.variant)}</div></td>'
            f"<td>{_e(lot.model_year)}</td>"
            f"<td>{_e(lot.auction_house)}<div class='small'>{_e(lot.sale_date)} · "
            f"{_e(lot.sale_city)} {_e(lot.sale_country)} · lot {_e(lot.lot_number)}</div></td>"
            f"<td>{_badge(lot.result_status.value.replace('_', ' '), 'status')}</td>"
            f'<td class="num">{escape(price)}'
            f'<div class="small">premium incl.: {_e(lot.price_includes_premium)}</div></td>'
            f'<td class="num small">{escape(estimate)}</td>'
            f"<td class='nowrap'>{_e(mileage)}"
            f"<div class='small'>{_e(lot.mileage_qualifier)}</div></td>"
            f"<td class='small'>matching: {_e(lot.matching_numbers)}<br>"
            f"{_e(lot.restoration_status)}</td>"
            "</tr>"
        )
    return f"""
<div class="table-wrap"><table>
<thead><tr><th>Vehicle</th><th>Year</th><th>Sale</th><th>Result</th><th>Price</th>
<th>Estimate</th><th>Mileage</th><th>Originality</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>"""


def _failures_table(session: Session) -> str:
    failed = session.scalars(
        select(RawRecord)
        .where(RawRecord.normalisation_status == NormalisationStatus.FAILED)
        .order_by(RawRecord.id)
    ).all()
    if not failed:
        return '<p class="muted">No failed rows.</p>'
    rows = "".join(
        f"<tr><td>{_e(r.origin)}</td><td>{_e(r.normalisation_error)}</td></tr>" for r in failed
    )
    return f"""
<div class="table-wrap"><table>
<thead><tr><th>Origin</th><th>Reason</th></tr></thead><tbody>{rows}</tbody></table></div>"""


def _schema() -> str:
    parts = []
    for table in Base.metadata.sorted_tables:
        cols = "".join(
            f"<li><code>{escape(c.name)}</code> <span class='small muted'>"
            f"{escape(str(c.type).lower())}{'' if c.nullable else ', required'}</span></li>"
            for c in table.columns
        )
        parts.append(
            f"<details><summary><code>{escape(table.name)}</code></summary>"
            f"<ul class='cols'>{cols}</ul></details>"
        )
    return "".join(parts)


CSS = """
:root{--bg:#f7f5f0;--fg:#1f1d1a;--muted:#77716a;--card:#fffdf8;--line:#e4ded3;
--accent:#6b4f2a;--good:#2f6b3f;--bad:#9b2c2c;--neutral:#77716a}
@media (prefers-color-scheme:dark){:root{--bg:#141311;--fg:#ece7de;--muted:#9b948a;
--card:#1d1b18;--line:#34302a;--accent:#c9a46a;--good:#7cc08f;--bad:#e08a8a;--neutral:#9b948a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1200px;margin:0 auto;padding:32px 16px 64px}
h1,h2{font-family:Georgia,"Times New Roman",serif;font-weight:normal;letter-spacing:.01em}
h1{font-size:2rem;margin:0}h2{font-size:1.4rem;margin:48px 0 12px;color:var(--accent)}
h3{font-size:.8rem;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:0 0 8px}
.meta{color:var(--muted);font-size:.9rem;margin-top:6px}.muted{color:var(--muted)}
.small{font-size:.82rem;color:var(--muted)}.big{font-size:2rem;margin:0}
.notice{border-left:3px solid var(--accent);padding:8px 14px;background:var(--card);margin:20px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-top:24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px}
.card p{margin:4px 0}.badge{display:inline-block;padding:2px 10px;border-radius:99px;
font-size:.82rem;border:1px solid currentColor}.good{color:var(--good)}.bad{color:var(--bad)}
.neutral,.status{color:var(--muted)}
.table-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:10px;background:var(--card)}
table{border-collapse:collapse;width:100%;min-width:900px}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:.75rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
tr:last-child td{border-bottom:0}.num{text-align:right;white-space:nowrap}
details{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:10px 14px;margin:8px 0}summary{cursor:pointer}.cols{columns:2;margin:8px 0 0}
@media (max-width:640px){.cols{columns:1}}code{font-size:.9em;overflow-wrap:anywhere}
a{color:var(--accent)}.nowrap{white-space:nowrap}
"""


def render_site(session: Session, info: BuildInfo, now: dt.datetime | None = None) -> str:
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
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>APEX Market Reader preview</title><style>{CSS}</style></head>
<body><main>
<h1>APEX Market Reader</h1>
<div class="meta">Preview build · branch {_e(info.branch)} · commit {commit_html} ·
v{escape(__version__)} · built {escape(now.strftime("%Y-%m-%d %H:%M UTC"))}</div>
<p class="notice">The data below comes from the <strong>fictitious</strong> sample file
<code>tests/fixtures/sample_auction_results.csv</code>. It is not real auction data.
Sources: {sources}.</p>
{_status_cards(info, counts)}
<h2>Imported lots</h2>{_lots_table(session)}
<h2>Rows that failed validation</h2>
<p class="small">Kept in <code>raw_records</code>; fixed later by
<code>apex-mr renormalise</code> once the parser learns more.</p>
{_failures_table(session)}
<h2>Schema</h2>{_schema()}
</main></body></html>
"""


def build_site(session: Session, out_dir: Path, info: BuildInfo) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    index = out_dir / "index.html"
    index.write_text(render_site(session, info), encoding="utf-8")
    # Cloudflare Pages: keep previews out of search engines.
    (out_dir / "_headers").write_text("/*\n  X-Robots-Tag: noindex\n", encoding="utf-8")
    return index
