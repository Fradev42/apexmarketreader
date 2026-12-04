"""The monthly valuation job: one AutoUncle valuation per client car per month.

* Selects the cars still in a collection (``holdings.status`` not ``sold``) that have
  no ``ok`` or ``no_valuation`` row for the month. ``error`` and
  ``skipped_unsupported`` rows are retried on the next run and replaced.
* Sends one request per car, sequentially, and stores the payload, the raw response and
  the parsed fields. A failure of one car is recorded on its row and the run goes on.
* Never overwrites an ``ok`` / ``no_valuation`` row, except with ``force`` for that
  month (``--force``). Earlier months are never touched.
* Routing (``valuations/routing.py``): per car the segment policy decides whether
  AutoUncle is asked at all (``routed`` in the summary), and after the run the month's
  decision and combined result are written to ``valuation_decisions``.
* ``latest_valuation`` returns the most recent ``ok`` row, so a month without a value
  never hides the last good one.
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.config import get_settings
from apex_market_reader.enums import HoldingStatus, VehicleValuationStatus
from apex_market_reader.fx import FxTable
from apex_market_reader.models import Client, Holding, VehicleValuation
from apex_market_reader.valuations.autouncle import (
    IDEMPOTENCY_HEADER,
    UNVERIFIED_CONTRACT,
    AutoUncleClient,
    AutoUncleConfigError,
    Contract,
    ContractNotVerified,
    ParsedValuation,
    RequestFailed,
    VehicleInput,
    decode_json,
    idempotency_key,
)
from apex_market_reader.valuations.routing import (
    Route,
    RoutingConfig,
    input_fingerprint,
    record_decision,
)
from apex_market_reader.valuations.routing import route as route_car

SOURCE = "autouncle"
DONE = (VehicleValuationStatus.OK, VehicleValuationStatus.NO_VALUATION)
CENT = Decimal("0.01")
MAX_ERROR_BODY = 500


def month_start(day: dt.date) -> dt.date:
    return day.replace(day=1)


def parse_month(value: str) -> dt.date:
    """``YYYY-MM`` -> the first day of that month."""
    try:
        return dt.datetime.strptime(value, "%Y-%m").date()
    except ValueError as exc:
        raise ValueError(f"month must be YYYY-MM, got {value!r}") from exc


def vehicle_input(holding: Holding) -> VehicleInput:
    return VehicleInput(
        holding_id=holding.id,
        make=holding.make,
        model=holding.model,
        variant=holding.variant,
        model_year=holding.model_year,
        mileage=holding.mileage_value,
        mileage_unit=holding.mileage_unit,
    )


@dataclass
class PlannedValuation:
    """One car in a run: what would be (or was) sent, and what happened."""

    holding_id: int
    client_slug: str
    label: str
    payload: dict[str, Any]
    missing: list[str]
    existing: VehicleValuationStatus | None
    action: str  # "call", "skip: missing input", "already done", ...
    outcome: VehicleValuationStatus | None = None
    detail: str | None = None
    route: Route | None = None


@dataclass
class ValuationRunSummary:
    month: dt.date
    dry_run: bool
    market: str | None
    contract: str
    processed: int = 0
    ok: int = 0
    no_valuation: int = 0
    errors: int = 0
    skipped: int = 0
    already_done: int = 0
    routed: int = 0  # not sent: the segment policy did not ask for AutoUncle
    api_calls: int = 0
    items: list[PlannedValuation] = field(default_factory=list)


def select_holdings(session: Session, holding_id: int | None = None) -> Sequence[Holding]:
    """Cars in a collection (not sold), or the one asked for."""
    query = select(Holding).join(Client).order_by(Client.slug, Holding.id)
    if holding_id is not None:
        found = session.scalars(query.where(Holding.id == holding_id)).all()
        if not found:
            raise LookupError(f"no holding with id {holding_id}")
        return found
    return session.scalars(query.where(Holding.status != HoldingStatus.SOLD)).all()


def _existing(session: Session, holding_id: int, month: dt.date) -> VehicleValuation | None:
    return session.scalar(
        select(VehicleValuation).where(
            VehicleValuation.holding_id == holding_id,
            VehicleValuation.source == SOURCE,
            VehicleValuation.valuation_month == month,
        )
    )


def _value_eur(
    value: Decimal | None, currency: str | None, on: dt.date, fx: FxTable | None
) -> Decimal | None:
    if value is None or currency is None:
        return None
    if currency == "EUR":
        return value
    quote = fx.quote(currency, on) if fx else None
    if quote is None:
        return None  # no rate: the original currency is kept, value_eur stays empty
    return (value * quote.eur_rate).quantize(CENT, ROUND_HALF_UP)


def _money(value: Decimal | None) -> Decimal | None:
    return None if value is None else Decimal(value).quantize(CENT, ROUND_HALF_UP)


def _save(
    session: Session,
    row: VehicleValuation | None,
    *,
    holding: Holding,
    month: dt.date,
    requested_at: dt.datetime,
    status: VehicleValuationStatus,
    market: str | None,
    vehicle: VehicleInput,
    payload: dict[str, Any] | None,
    parsed: ParsedValuation | None = None,
    raw_response: Any = None,
    http_status: int | None = None,
    api_calls: int = 0,
    error: str | None = None,
    fx: FxTable | None = None,
) -> VehicleValuation:
    """Write the month's row: a new one, or a replacement of a retried/forced one."""
    if row is None:
        row = VehicleValuation(holding_id=holding.id, source=SOURCE, valuation_month=month)
        session.add(row)
    ranges = dict(parsed.ranges) if parsed else {}
    value = _money(parsed.estimated_value) if parsed else None
    currency = parsed.currency if parsed else None
    row.requested_at = requested_at
    row.status = status
    row.market = market
    row.estimated_value = value
    row.currency = currency
    row.value_eur = _value_eur(value, currency, requested_at.date(), fx)
    for level in (80, 95, 99):
        low, high = ranges.get(level, (None, None))
        setattr(row, f"range_{level}_low", _money(low))
        setattr(row, f"range_{level}_high", _money(high))
    row.precision_grade = parsed.precision_grade if parsed else None
    row.price_rating = parsed.price_rating if parsed else None
    row.mileage_used = vehicle.mileage
    row.mileage_unit_used = vehicle.mileage_unit
    row.input_payload = payload
    row.raw_response = (
        raw_response
        if isinstance(raw_response, (dict, list))
        else (None if raw_response is None else {"_text": str(raw_response)})
    )
    row.http_status = http_status
    row.api_calls = api_calls
    row.error_message = error if error else (parsed.reason if parsed else None)
    row.input_fingerprint = input_fingerprint(holding)
    session.flush()
    return row


def run_valuations(
    session: Session,
    *,
    contract: Contract = UNVERIFIED_CONTRACT,
    client: AutoUncleClient | None = None,
    month: dt.date | None = None,
    holding_id: int | None = None,
    market: str | None = None,
    dry_run: bool = False,
    force: bool = False,
    fx: FxTable | None = None,
    now: dt.datetime | None = None,
    routing: RoutingConfig | None = None,
    route: bool = True,
) -> ValuationRunSummary:
    """Value every car that needs it for ``month`` (default: this month). Commits per car.

    ``dry_run`` builds the payloads and reports what would happen: no request, no write,
    no API key needed. With ``route`` (the default) the segment policy decides per car
    whether AutoUncle is asked; ``route=False`` asks for every car. A real run needs a
    verified contract, a client (or the ``AUTOUNCLE_*`` settings) and a market;
    otherwise it raises before any request.
    """
    now = now or dt.datetime.now(dt.UTC)
    month = month_start(month or now.date())
    market = market or get_settings().autouncle_market
    summary = ValuationRunSummary(month, dry_run, market, contract.name)
    routing = routing or RoutingConfig.from_settings()

    plans: list[tuple[Holding, VehicleInput, VehicleValuation | None, PlannedValuation]] = []
    for holding in select_holdings(session, holding_id):
        vehicle = vehicle_input(holding)
        existing = _existing(session, holding.id, month)
        missing = vehicle.missing(contract.required)
        decision = route_car(session, holding, month, routing) if route else None
        if existing is not None and existing.status in DONE and not force:
            action = "already done"
        elif decision is not None and not decision.call_autouncle:
            action = f"routed ({decision.action}): {decision.reason}"
        elif missing:
            action = "skip: missing input"
        else:
            action = "replace (--force)" if existing is not None and force else "call"
        plan = PlannedValuation(
            holding_id=holding.id,
            client_slug=holding.client.slug,
            label=" ".join(p for p in (holding.make, holding.model, holding.variant) if p)
            + (f" ({holding.model_year})" if holding.model_year else ""),
            payload=contract.build_payload(vehicle, market),
            missing=missing,
            existing=existing.status if existing else None,
            action=action,
            route=decision,
        )
        summary.items.append(plan)
        plans.append((holding, vehicle, existing, plan))

    if dry_run:
        for *_, plan in plans:
            if plan.action == "already done":
                summary.already_done += 1
            elif plan.action.startswith("routed"):
                summary.routed += 1
            elif plan.missing:
                summary.skipped += 1
            else:
                summary.processed += 1
        return summary

    if any(
        plan.action not in ("already done", "skip: missing input")
        and not plan.action.startswith("routed")
        for *_, plan in plans
    ):
        if not contract.verified:
            raise ContractNotVerified(
                f"contract {contract.name!r} is not verified against the AutoUncle docs; "
                "run with --dry-run, or verify the mapping first (docs/autouncle.md)"
            )
        if not market:
            raise AutoUncleConfigError("AUTOUNCLE_MARKET is not set")
        client = client or AutoUncleClient.from_settings()
    fx = fx if fx is not None else FxTable.load(session)
    calls_at_start = client.calls if client is not None else 0

    for holding, vehicle, existing, plan in plans:
        if plan.action == "already done":
            summary.already_done += 1
            continue
        if plan.action.startswith("routed"):
            summary.routed += 1
            continue
        summary.processed += 1
        requested_at = now
        common: dict[str, Any] = {
            "holding": holding,
            "month": month,
            "requested_at": requested_at,
            "market": market,
            "vehicle": vehicle,
            "payload": plan.payload,
            "fx": fx,
        }
        if plan.missing:
            _save(
                session,
                existing,
                status=VehicleValuationStatus.SKIPPED_UNSUPPORTED,
                error=f"missing input: {', '.join(plan.missing)}",
                **common,
            )
            session.commit()
            summary.skipped += 1
            plan.outcome = VehicleValuationStatus.SKIPPED_UNSUPPORTED
            plan.detail = f"missing input: {', '.join(plan.missing)}"
            continue

        assert client is not None
        calls_before = client.calls
        try:
            headers = {
                **contract.auth_headers(client.api_key),
                IDEMPOTENCY_HEADER: idempotency_key(holding.id, month, requested_at),
            }
            try:
                resp = client.post_json(contract.path, plan.payload, headers)
            except RequestFailed as exc:
                outcome, detail = VehicleValuationStatus.ERROR, str(exc)
                _save(
                    session,
                    existing,
                    status=outcome,
                    raw_response=exc.body,
                    http_status=exc.status,
                    api_calls=client.calls - calls_before,
                    error=detail,
                    **common,
                )
            else:
                body = decode_json(resp.body)
                parsed = contract.parse(resp.status, body)
                if parsed is None:
                    text = resp.body.decode("utf-8", errors="replace")[:MAX_ERROR_BODY]
                    outcome, detail = VehicleValuationStatus.ERROR, f"HTTP {resp.status}: {text}"
                else:
                    outcome, detail = parsed.status, parsed.reason
                _save(
                    session,
                    existing,
                    status=outcome,
                    parsed=parsed,
                    raw_response=body if body is not None else resp.body.decode("utf-8", "replace"),
                    http_status=resp.status,
                    api_calls=client.calls - calls_before,
                    error=detail if outcome is VehicleValuationStatus.ERROR else None,
                    **common,
                )
            session.commit()
        except Exception as exc:  # one car must never stop the run
            session.rollback()
            existing = _existing(session, holding.id, month)
            outcome, detail = VehicleValuationStatus.ERROR, f"{type(exc).__name__}: {exc}"
            _save(
                session,
                existing,
                status=outcome,
                api_calls=client.calls - calls_before,
                error=detail,
                **common,
            )
            session.commit()
        plan.outcome, plan.detail = outcome, detail
        if outcome is VehicleValuationStatus.OK:
            summary.ok += 1
        elif outcome is VehicleValuationStatus.NO_VALUATION:
            summary.no_valuation += 1
        else:
            summary.errors += 1
    summary.api_calls = client.calls - calls_at_start if client is not None else 0
    for _holding, _vehicle, _existing_row, plan in plans:
        if plan.route is not None:
            record_decision(session, plan.route, routing, now)
    session.commit()
    return summary


def latest_valuation(
    session: Session, holding_id: int, source: str = SOURCE
) -> VehicleValuation | None:
    """The most recent ``ok`` valuation of a car (months without a value are skipped)."""
    return session.scalar(
        select(VehicleValuation)
        .where(
            VehicleValuation.holding_id == holding_id,
            VehicleValuation.source == source,
            VehicleValuation.status == VehicleValuationStatus.OK,
        )
        .order_by(VehicleValuation.valuation_month.desc(), VehicleValuation.requested_at.desc())
        .limit(1)
    )
