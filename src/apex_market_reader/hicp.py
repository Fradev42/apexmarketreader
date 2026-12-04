"""Belgian HICP from Eurostat: monthly index, real values and real returns.

Eurostat Statistics API, verified on 2026-12-04 (API introduction and "Getting started
with statistics API" pages, and live responses):

* Endpoint: ``GET https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/
  {DATASET}?lang=EN&{dimension}={code}...`` (``APEX_EUROSTAT_BASE_URL``). Public, no key.
  The answer is JSON-stat 2.0: ``id`` (dimension order), ``size``, ``dimension.*.category``
  (``index`` code -> position, ``label``), ``value`` and ``status`` keyed by flat
  position, and ``updated``. Any dimension filters as ``&dim=code``. Time filters are
  ``sinceTimePeriod=``, ``untilTimePeriod=``, ``lastTimePeriod=N`` and ``time=``.
* **Dataset.** ``prc_hicp_midx`` (named in the brief) is **discontinued**. Its label
  reads "(1996-2025)", its last update was 2026-02-06, and its description says it is
  replaced by ``prc_hicp_minr`` (HICP, ECOICOP ver. 2, monthly). That is the dataset
  used here (``APEX_HICP_DATASET``).
* **Dimensions of prc_hicp_minr:** ``freq`` (``M``), ``unit``, ``coicop18``, ``geo``,
  ``time`` (``YYYY-MM``). All-items is ``coicop18=TOTAL`` (the old ``coicop=CP00`` does
  not exist in this dataset). Index units seen: ``I25`` "Index, 2025=100" and ``I15``
  "Index, 2015=100". Rate units: ``RCH_M``, ``RCH_A``, ``RCH_MV12MAVR``.
* **Base year.** Never hardcoded. The request asks for every unit, and the index unit
  with the most recent base year ("Index, YYYY=100") is used. Its year is stored as
  ``base_year``. When Eurostat rebases, the next refresh replaces the whole series.
* **Flags.** ``status`` holds per-value flags, and their meaning is in
  ``extension.status.label`` (seen: ``e`` = "estimated", for the latest month).
* **Release timing** (observed, not from a documented calendar): the response stamped
  ``updated`` 2026-12-01 already had November 2026 as an estimate (``e``). Recent
  months are revised, so each refresh re-reads the last 13 months.

Belgium all-items: 1996-01 to 2026-11, 371 months, I25 2025 average = 100.00.

Deflating: ``real = nominal_eur * HICP(target month) / HICP(price month)``. The target
month defaults to the latest available month. A price or target month after the latest
index month uses the latest index and is marked provisional, as is any estimated (``e``)
index value.
"""

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from apex_market_reader.apiclient import DEFAULT_USER_AGENT, ApiError, JsonApiClient
from apex_market_reader.config import get_settings
from apex_market_reader.models import PriceIndex, PriceIndexFetch

GEO = "BE"
COICOP_DIMENSION = "coicop18"
COICOP = "TOTAL"  # all-items HICP
SERIES_ID = f"eurostat_hicp_{GEO}_{COICOP}"
REVISION_MONTHS = 13  # always re-read and update this many recent months
ESTIMATED_FLAGS = frozenset({"e", "p"})  # estimated / provisional
_INDEX_UNIT = re.compile(r"^Index,\s*(\d{4})\s*=\s*100$")
CENT = Decimal("0.01")


class HicpError(ValueError):
    """The index cannot answer (no data, month before the series starts, bad response)."""


@dataclass(frozen=True)
class IndexPoint:
    period: dt.date
    value: Decimal
    flag: str | None


@dataclass(frozen=True)
class ParsedSeries:
    unit: str
    base_year: int
    points: list[IndexPoint]
    updated: str | None
    flag_labels: dict[str, str]


def month(day: dt.date) -> dt.date:
    return day.replace(day=1)


def _months_back(day: dt.date, n: int) -> dt.date:
    y, m = divmod(day.year * 12 + day.month - 1 - n, 12)
    return dt.date(y, m + 1, 1)


# --------------------------------------------------------------------------- JSON-stat


def parse_jsonstat(body: Any, geo: str = GEO, coicop: str = COICOP) -> ParsedSeries:
    """The monthly index of ``geo``/``coicop`` in the most recent base, from JSON-stat 2.0."""
    try:
        ids: list[str] = body["id"]
        sizes: list[int] = body["size"]
        dims = body["dimension"]
    except (TypeError, KeyError) as exc:
        raise HicpError("not a JSON-stat 2.0 dataset") from exc
    codes = {}
    for dim in ids:
        index = dims[dim]["category"]["index"]
        if isinstance(index, list):
            index = {code: i for i, code in enumerate(index)}
        codes[dim] = {pos: code for code, pos in index.items()}

    units = dims["unit"]["category"].get("label", {})
    bases = {
        code: int(m.group(1))
        for code, label in units.items()
        if (m := _INDEX_UNIT.match(str(label).strip()))
    }
    if not bases:
        raise HicpError(f"no index unit ('Index, YYYY=100') in {sorted(units)}")
    unit = max(bases, key=lambda c: bases[c])

    wanted = {"unit": unit, "geo": geo, COICOP_DIMENSION: coicop, "freq": "M"}
    statuses = body.get("status") or {}
    points = []
    for flat, value in (body.get("value") or {}).items():
        rest, coords = int(flat), {}
        for dim, size in zip(reversed(ids), reversed(sizes), strict=True):
            rest, pos = divmod(rest, size)
            coords[dim] = codes[dim][pos]
        if any(dim in coords and coords[dim] != code for dim, code in wanted.items()):
            continue
        if value is None:
            continue
        period = dt.datetime.strptime(coords["time"], "%Y-%m").date()
        points.append(IndexPoint(period, Decimal(str(value)), statuses.get(flat) or None))
    if not points:
        raise HicpError(f"no {geo} {coicop} values in unit {unit}")
    labels = ((body.get("extension") or {}).get("status") or {}).get("label") or {}
    return ParsedSeries(
        unit, bases[unit], sorted(points, key=lambda p: p.period), body.get("updated"), labels
    )


# --------------------------------------------------------------------------- refresh


@dataclass
class EurostatClient(JsonApiClient):
    base_url: str = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0"
    user_agent: str = DEFAULT_USER_AGENT

    @classmethod
    def from_settings(cls, **kw: Any) -> "EurostatClient":
        s = get_settings()
        return cls(
            base_url=s.apex_eurostat_base_url,
            user_agent=s.apex_user_agent or DEFAULT_USER_AGENT,
            timeout=s.apex_http_timeout_seconds,
            max_retries=s.apex_http_max_retries,
            **kw,
        )

    def hicp(self, since: dt.date | None) -> tuple[str, Any]:
        params = {"lang": "EN", "freq": "M", "geo": GEO, COICOP_DIMENSION: COICOP}
        if since is not None:
            params["sinceTimePeriod"] = f"{since:%Y-%m}"
        url, _, body = self.get(f"/data/{get_settings().apex_hicp_dataset}", params)
        return url, body


@dataclass
class RefreshSummary:
    series_id: str
    unit: str | None = None
    base_year: int | None = None
    since: dt.date | None = None  # None = full series
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    rebased: bool = False
    first_period: dt.date | None = None
    latest_period: dt.date | None = None
    latest_flag: str | None = None
    http_requests: int = 0
    flag_labels: dict[str, str] = field(default_factory=dict)


def refresh_hicp(
    session: Session, client: EurostatClient | None = None, *, now: dt.datetime | None = None
) -> RefreshSummary:
    """Fetch the series (in full the first time, else the last 13 months) and upsert it.

    Re-read months are updated when Eurostat revised them. If the base year changed, the
    whole series is fetched again and replaced. Every response is kept. Commits.
    """
    now = now or dt.datetime.now(dt.UTC)
    client = client or EurostatClient.from_settings()
    before = client.requests
    summary = RefreshSummary(SERIES_ID)
    last = session.execute(
        select(PriceIndex.period, PriceIndex.base_year)
        .where(PriceIndex.series_id == SERIES_ID)
        .order_by(PriceIndex.period.desc())
        .limit(1)
    ).first()
    since = _months_back(last.period, REVISION_MONTHS - 1) if last else None

    parsed, fetch = _fetch(session, client, since, now)
    if last is not None and parsed.base_year != last.base_year:
        summary.rebased = True
        if since is not None:
            since = None
            parsed, fetch = _fetch(session, client, None, now)
        session.execute(delete(PriceIndex).where(PriceIndex.series_id == SERIES_ID))

    existing = {
        p.period: p
        for p in session.scalars(select(PriceIndex).where(PriceIndex.series_id == SERIES_ID))
    }
    for point in parsed.points:
        row = existing.get(point.period)
        if row is None:
            session.add(
                PriceIndex(
                    series_id=SERIES_ID,
                    period=point.period,
                    value=point.value,
                    base_year=parsed.base_year,
                    unit=parsed.unit,
                    flag=point.flag,
                    fetched_at=now,
                    fetch_id=fetch.id,
                )
            )
            summary.inserted += 1
        elif row.value != point.value or row.flag != point.flag:
            row.value, row.flag, row.fetched_at, row.fetch_id = (
                point.value,
                point.flag,
                now,
                fetch.id,
            )
            summary.updated += 1
        else:
            summary.unchanged += 1
    session.commit()

    summary.unit, summary.base_year, summary.since = parsed.unit, parsed.base_year, since
    summary.flag_labels = parsed.flag_labels
    summary.http_requests = client.requests - before
    first, latest = series_bounds(session)
    summary.first_period = first.period if first else None
    summary.latest_period = latest.period if latest else None
    summary.latest_flag = latest.flag if latest else None
    return summary


def _fetch(
    session: Session, client: EurostatClient, since: dt.date | None, now: dt.datetime
) -> tuple[ParsedSeries, PriceIndexFetch]:
    fetch = PriceIndexFetch(series_id=SERIES_ID, url="", requested_at=now)
    session.add(fetch)
    try:
        url, body = client.hicp(since)
        fetch.url, fetch.http_status, fetch.raw_response = url, 200, body
        fetch.dataset_updated = body.get("updated") if isinstance(body, dict) else None
        parsed = parse_jsonstat(body)
    except (ApiError, HicpError) as exc:
        fetch.error = str(exc)
        if isinstance(exc, ApiError):
            fetch.http_status, fetch.raw_response = exc.status, exc.body
        session.commit()  # keep the failed request on record
        raise HicpError(f"HICP refresh failed: {exc}") from exc
    session.flush()
    return parsed, fetch


# --------------------------------------------------------------------------- real values


def series_bounds(
    session: Session, series_id: str = SERIES_ID
) -> tuple[PriceIndex | None, PriceIndex | None]:
    def one(order: Any) -> PriceIndex | None:
        return session.scalar(
            select(PriceIndex).where(PriceIndex.series_id == series_id).order_by(order).limit(1)
        )

    return one(PriceIndex.period.asc()), one(PriceIndex.period.desc())


def _index_for(
    session: Session, day: dt.date, latest: PriceIndex, first: PriceIndex, what: str
) -> tuple[PriceIndex, list[str]]:
    wanted = month(day)
    notes: list[str] = []
    if wanted < first.period:
        raise HicpError(
            f"{what} month {wanted:%Y-%m} is before the HICP series starts ({first.period:%Y-%m})"
        )
    if wanted > latest.period:
        notes.append(f"{what} month {wanted:%Y-%m} has no index yet; used {latest.period:%Y-%m}")
        row = latest
    else:
        found = session.scalar(
            select(PriceIndex).where(
                PriceIndex.series_id == latest.series_id, PriceIndex.period == wanted
            )
        )
        if found is None:
            raise HicpError(f"no HICP value for {wanted:%Y-%m}")
        row = found
    if row.flag in ESTIMATED_FLAGS:
        notes.append(f"index of {row.period:%Y-%m} is flagged {row.flag!r} (estimate)")
    return row, notes


@dataclass(frozen=True)
class Deflated:
    nominal_eur: Decimal
    real_eur: Decimal  # in euros of the target month
    price_month: dt.date  # the index month used for the price
    target_month: dt.date  # the index month used as "today"
    index_price: Decimal
    index_target: Decimal
    base_year: int
    provisional: bool
    notes: tuple[str, ...]


def deflate(
    session: Session,
    amount_eur: Decimal | int | str,
    price_date: dt.date,
    target_month: dt.date | None = None,
    series_id: str = SERIES_ID,
) -> Deflated:
    """``amount_eur`` of ``price_date`` in euros of ``target_month`` (default: latest)."""
    first, latest = series_bounds(session, series_id)
    if first is None or latest is None:
        raise HicpError("the HICP series is empty: run `apex-mr refresh-hicp`")
    price_row, notes = _index_for(session, price_date, latest, first, "price")
    target_row, more = _index_for(session, target_month or latest.period, latest, first, "target")
    nominal = Decimal(amount_eur)
    real = (nominal * target_row.value / price_row.value).quantize(CENT, ROUND_HALF_UP)
    return Deflated(
        nominal,
        real,
        price_row.period,
        target_row.period,
        price_row.value,
        target_row.value,
        latest.base_year,
        bool(notes or more),
        tuple(notes + more),
    )


@dataclass(frozen=True)
class RealReturn:
    nominal_pct: Decimal
    real_pct: Decimal
    index_start: Decimal
    index_end: Decimal
    start_month: dt.date
    end_month: dt.date
    provisional: bool
    notes: tuple[str, ...]


def real_return(
    session: Session,
    value_start: Decimal | int | str,
    date_start: dt.date,
    value_end: Decimal | int | str,
    date_end: dt.date,
    series_id: str = SERIES_ID,
) -> RealReturn:
    """Nominal and real (inflation-adjusted) change in %, with the index values used."""
    start, end = Decimal(value_start), Decimal(value_end)
    if start <= 0:
        raise ValueError("value_start must be positive")
    first, latest = series_bounds(session, series_id)
    if first is None or latest is None:
        raise HicpError("the HICP series is empty: run `apex-mr refresh-hicp`")
    i_start, notes = _index_for(session, date_start, latest, first, "start")
    i_end, more = _index_for(session, date_end, latest, first, "end")
    nominal = (end / start - 1) * 100
    real = (end / (start * i_end.value / i_start.value) - 1) * 100
    places = Decimal("0.01")
    return RealReturn(
        nominal.quantize(places, ROUND_HALF_UP),
        real.quantize(places, ROUND_HALF_UP),
        i_start.value,
        i_end.value,
        i_start.period,
        i_end.period,
        bool(notes or more),
        tuple(notes + more),
    )


def stored_months(session: Session, series_id: str = SERIES_ID) -> int:
    return (
        session.scalar(
            select(func.count()).select_from(PriceIndex).where(PriceIndex.series_id == series_id)
        )
        or 0
    )
