"""ECB reference rates from Frankfurter, cached in ``fx_rates``, and the EUR backfill.

Frankfurter API, verified on 2026-12-04 against https://frankfurter.dev/llms.txt and the
OpenAPI contract https://api.frankfurter.dev/v2/openapi.json (version 2.1.1):

* Base URL ``https://api.frankfurter.dev/v2`` (``APEX_FX_BASE_URL``). No key, no quotas.
  Requests are rate-limited against abuse, and caching in your own database is
  explicitly allowed (FAQ on frankfurter.dev).
* ``GET /providers/{provider}/rates?from=YYYY-MM-DD&to=YYYY-MM-DD&base=EUR&quotes=USD,GBP``
  returns the rates of one provider only (here ``ECB``), never a blend. The blend cap on
  long ranges does not apply to a single provider. ``date=`` asks for one day instead
  of a range. The response is a JSON list of records
  ``{"date": "2025-01-03", "base": "EUR", "quote": "USD", "rate": 1.0299}``: ``rate``
  units of ``quote`` per one ``base``. Only ECB business days appear (a range over a
  weekend skips it). A single weekend ``date`` answers with the previous business day.
* ``GET /currencies?providers=ECB`` lists the ECB currencies, each with ``iso_code``,
  ``start_date`` and ``end_date`` (e.g. BGN ends 2025-12-31).
* Errors: an unknown currency in ``quotes`` makes the whole request fail with
  ``422 {"status": 422, "message": "invalid currency: XYZ"}``. ``404`` and ``503`` are
  also documented. Currencies are checked against ``/currencies`` before a request.

Request volume stays low. A price needs the rate of its date or, for a weekend or
holiday, of the last ECB day before it (at most 7 days back). Only windows not already
covered by stored rates, or by an earlier request, are asked for. Windows are merged
into a few range requests (one per gap, with all currencies of that gap), never one
per record. Every response is kept in ``fx_fetches.raw_response``, and stored rates
are never overwritten.
"""

import datetime as dt
import json
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from apex_market_reader.config import get_settings
from apex_market_reader.fx import (
    MAX_RATE_AGE_DAYS,
    PROVIDER,
    RATE_PLACES,
    FxError,
    convert_to_eur,
)
from apex_market_reader.models import FxFetch, FxRate, Observation
from apex_market_reader.sources.http import (
    TransportError,
    TransportResponse,
    urllib_transport,
)

DEFAULT_USER_AGENT = "APEXMarketReader/0.1 (APEX Collection Care; ECB rates)"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
WINDOW = dt.timedelta(days=MAX_RATE_AGE_DAYS)
MERGE_GAP = dt.timedelta(days=31)  # windows closer than this go into one request
Transport = Callable[[str, Mapping[str, str], float], TransportResponse]


class FrankfurterError(Exception):
    """A request failed for good (after retries) or returned an error status."""

    def __init__(self, message: str, status: int | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass
class FrankfurterClient:
    base_url: str = "https://api.frankfurter.dev/v2"
    user_agent: str = DEFAULT_USER_AGENT
    timeout: float = 30.0
    max_retries: int = 3
    backoff_base: float = 2.0
    transport: Transport = urllib_transport
    sleep: Callable[[float], None] = time.sleep
    requests: int = 0  # requests sent, retries included

    @classmethod
    def from_settings(cls, **kw: Any) -> "FrankfurterClient":
        s = get_settings()
        return cls(
            base_url=s.apex_fx_base_url,
            user_agent=s.apex_user_agent or DEFAULT_USER_AGENT,
            timeout=s.apex_http_timeout_seconds,
            max_retries=s.apex_http_max_retries,
            **kw,
        )

    def get(self, path: str, params: Mapping[str, str]) -> tuple[str, int, Any]:
        """(url, status, decoded JSON); :class:`FrankfurterError` on a final failure."""
        url = f"{self.base_url.rstrip('/')}{path}?{urlencode(params)}"
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        attempt = 0
        while True:
            self.requests += 1
            try:
                resp: TransportResponse | None = self.transport(url, headers, self.timeout)
            except TransportError as exc:
                if attempt >= self.max_retries:
                    raise FrankfurterError(f"{url}: network error: {exc}") from exc
                resp = None
            if resp is not None and resp.status not in RETRY_STATUSES:
                body = _json(resp.body)
                if not 200 <= resp.status < 300:
                    message = body.get("message") if isinstance(body, dict) else None
                    raise FrankfurterError(
                        f"{url}: HTTP {resp.status}" + (f": {message}" if message else ""),
                        resp.status,
                        body,
                    )
                return url, resp.status, body
            if resp is not None and attempt >= self.max_retries:
                raise FrankfurterError(
                    f"{url}: HTTP {resp.status} after {attempt + 1} tries",
                    resp.status,
                    _json(resp.body),
                )
            delay = self.backoff_base * (2**attempt)
            retry_after = resp.headers.get("Retry-After") if resp is not None else None
            if retry_after and retry_after.isdigit():
                delay = max(delay, min(float(retry_after), 300.0))
            self.sleep(delay)
            attempt += 1

    def ecb_currencies(self) -> dict[str, tuple[dt.date | None, dt.date | None]]:
        """ECB currency -> (first date, last date) it was published."""
        _, _, body = self.get("/currencies", {"providers": PROVIDER})
        out = {}
        for item in body or []:
            start, end = item.get("start_date"), item.get("end_date")
            out[item["iso_code"]] = (
                dt.date.fromisoformat(start) if start else None,
                dt.date.fromisoformat(end) if end else None,
            )
        return out

    def ecb_rates(self, start: dt.date, end: dt.date, quotes: Iterable[str]) -> tuple[str, Any]:
        url, _, body = self.get(
            f"/providers/{PROVIDER}/rates",
            {
                "from": start.isoformat(),
                "to": end.isoformat(),
                "base": "EUR",
                "quotes": ",".join(sorted(quotes)),
            },
        )
        return url, body


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return None


# --------------------------------------------------------------------------- cache


def _covered(session: Session, currency: str, day: dt.date) -> bool:
    """A stored ECB rate in [day - 7, day], or an earlier request that asked for it."""
    has_rate = session.scalar(
        select(FxRate.date)
        .where(
            FxRate.currency == currency,
            FxRate.provider == PROVIDER,
            FxRate.date <= day,
            FxRate.date >= day - WINDOW,
        )
        .limit(1)
    )
    if has_rate is not None:
        return True
    # A finished request for this currency over the whole window, made after the window
    # had passed (so a rate published later was not missed), counts as "asked".
    asked = session.scalar(
        select(FxFetch.id)
        .where(
            FxFetch.provider == PROVIDER,
            FxFetch.error.is_(None),
            FxFetch.quotes.contains([currency]),
            FxFetch.from_date <= day - WINDOW,
            FxFetch.to_date >= day,
            FxFetch.requested_at
            >= dt.datetime.combine(day + dt.timedelta(days=2), dt.time(), dt.UTC),
        )
        .limit(1)
    )
    return asked is not None


def plan_ranges(needs: Mapping[str, Iterable[dt.date]]) -> list[tuple[dt.date, dt.date, set[str]]]:
    """Merge the 8-day windows of every (currency, date) into a few range requests."""
    windows = sorted((d - WINDOW, d, c) for c, days in needs.items() for d in set(days))
    ranges: list[tuple[dt.date, dt.date, set[str]]] = []
    for start, end, currency in windows:
        if ranges and start <= ranges[-1][1] + MERGE_GAP:
            last_start, last_end, currencies = ranges[-1]
            ranges[-1] = (last_start, max(last_end, end), currencies | {currency})
        else:
            ranges.append((start, end, {currency}))
    return ranges


def store_rates(session: Session, fetch: FxFetch, body: Any) -> set[dt.date]:
    """Insert the ECB records of a response; existing rates are left as they are."""
    rows = []
    for rec in body if isinstance(body, list) else []:
        if rec.get("base") != "EUR" or rec.get("quote") == "EUR":
            continue
        rate = Decimal(str(rec["rate"]))
        if rate <= 0:
            continue
        rows.append(
            {
                "date": dt.date.fromisoformat(rec["date"]),
                "currency": rec["quote"],
                "eur_rate": (1 / rate).quantize(RATE_PLACES, ROUND_HALF_UP),
                "rate": rate,
                "base": "EUR",
                "provider": PROVIDER,
                "source": "ECB reference rates via Frankfurter",
                "fetched_at": fetch.requested_at,
                "fetch_id": fetch.id,
            }
        )
    if rows:
        session.execute(insert(FxRate).values(rows).on_conflict_do_nothing())
    fetch.rate_count = len(rows)
    return {r["date"] for r in rows}


# --------------------------------------------------------------------------- backfill


@dataclass
class BackfillSummary:
    pending: int = 0
    converted: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    http_requests: int = 0
    range_requests: int = 0
    rates_stored: int = 0
    rate_dates_fetched: set[dt.date] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)


def backfill_eur(
    session: Session,
    client: FrankfurterClient | None = None,
    *,
    fetch: bool = True,
    all_records: bool = False,
    now: dt.datetime | None = None,
) -> BackfillSummary:
    """Give every observation with a price, currency and date its EUR fields. Commits.

    Fetches the missing ECB rates first (in ranges), unless ``fetch`` is False. With
    ``all_records``, rows that already have ``price_eur`` are recomputed too.
    """
    now = now or dt.datetime.now(dt.UTC)
    summary = BackfillSummary()
    query = select(Observation).where(Observation.price_amount_minor.is_not(None))
    if not all_records:
        query = query.where(Observation.price_eur.is_(None))
    pending = list(session.scalars(query.order_by(Observation.id)))
    summary.pending = len(pending)

    needs: dict[str, set[dt.date]] = defaultdict(set)
    for obs in pending:
        if (
            obs.currency
            and obs.currency != "EUR"
            and obs.event_date
            and not _covered(session, obs.currency, obs.event_date)
        ):
            needs[obs.currency].add(obs.event_date)

    published: dict[str, tuple[dt.date | None, dt.date | None]] | None = None
    if needs and fetch:
        client = client or FrankfurterClient.from_settings()
        before = client.requests
        try:
            published = client.ecb_currencies()
        except FrankfurterError as exc:
            summary.errors.append(str(exc))
        if published is not None:
            known = {
                c: {d for d in days if _published_on(published[c], d)}
                for c, days in needs.items()
                if c in published
            }
            for start, end, currencies in plan_ranges({c: d for c, d in known.items() if d}):
                end = min(end, now.date())
                record = FxFetch(
                    provider=PROVIDER,
                    url="",
                    from_date=start,
                    to_date=end,
                    quotes=sorted(currencies),
                    requested_at=now,
                )
                session.add(record)
                session.flush()
                summary.range_requests += 1
                try:
                    url, body = client.ecb_rates(start, end, currencies)
                except FrankfurterError as exc:
                    record.url, record.error = str(exc).split(": ", 1)[0], str(exc)
                    record.http_status, record.raw_response = exc.status, exc.body
                    summary.errors.append(str(exc))
                    continue
                record.url, record.http_status, record.raw_response = url, 200, body
                summary.rate_dates_fetched |= store_rates(session, record, body)
                summary.rates_stored += record.rate_count
            session.commit()
        summary.http_requests = client.requests - before

    for obs in pending:
        try:
            if (
                obs.currency
                and published is not None
                and obs.currency != "EUR"
                and obs.currency not in published
            ):
                raise FxError("currency_not_published_by_ecb", obs.currency)
            conv = convert_to_eur(
                session, obs.price_amount_minor or 0, obs.currency, obs.event_date
            )
        except FxError as exc:
            summary.skipped[exc.reason] += 1
            continue
        for key, value in conv.as_fields().items():
            setattr(obs, key, value)
        summary.converted += 1
    session.commit()
    return summary


def _published_on(span: tuple[dt.date | None, dt.date | None], day: dt.date) -> bool:
    start, end = span
    return (start is None or day >= start) and (end is None or day - WINDOW <= end)
