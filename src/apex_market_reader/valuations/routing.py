"""Valuation routing: which source values a client car, per segment, and the combined
monthly result.

Two sources:

* ``market_comps``: recent sales of the same make and model in ``observations``
  (whatever source loaded them: CSV imports, adapters). This is where ALT/FNDATA
  results land. There is no direct ALT/FNDATA integration in this repo
  (docs/valuation-routing.md). Value = the median EUR price of the comparables.
* ``autouncle``: the monthly AutoUncle valuation (``vehicle_valuations``).

The policy is data (``POLICY``):

| segment          | primary      | AutoUncle is asked                                  |
|------------------|--------------|-----------------------------------------------------|
| oldtimer         | market_comps | only with < MIN_COMPS comps in the window, and at   |
|                  |              | most once per calendar quarter                      |
| youngtimer       | market_comps | every month; both values kept side by side          |
|                  | (if enough)  |                                                     |
| modern_exclusive | autouncle    | every month; market_comps is the fallback on        |
|                  |              | no_valuation / error / low precision                |

For every segment, a ``no_valuation`` from AutoUncle starts a cooldown
(NO_VALUATION_COOLDOWN_MONTHS) in which the car is not sent again, unless its input
fingerprint (make, model, variant, years, mileage) changed.

Values are never blended. The combined result names the primary source and its value,
plus the other source's value next to it.
"""

import datetime as dt
import hashlib
import json
import statistics
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.config import get_settings
from apex_market_reader.enums import ResultStatus, VehicleSegment, VehicleValuationStatus
from apex_market_reader.models import Holding, Observation, ValuationDecision, VehicleValuation
from apex_market_reader.valuations.segments import Thresholds, effective_segment

MARKET = "market_comps"
AUTOUNCLE = "autouncle"
SOLD = (ResultStatus.SOLD, ResultStatus.SOLD_AFTER_SALE)
COMP_YEAR_SPAN = 3  # model years either side, as on the client pages (portfolio.py)
CENT = Decimal("0.01")
DONE = (VehicleValuationStatus.OK, VehicleValuationStatus.NO_VALUATION)


@dataclass(frozen=True)
class SegmentPolicy:
    primary: str  # source whose value is used when it does not fall short
    autouncle: str  # "if_few_comps" or "monthly"
    autouncle_every_months: int  # 1 = monthly, 3 = at most once per calendar quarter
    fallback: str | None  # source used when the primary falls short


POLICY: dict[VehicleSegment, SegmentPolicy] = {
    VehicleSegment.OLDTIMER: SegmentPolicy(MARKET, "if_few_comps", 3, AUTOUNCLE),
    VehicleSegment.YOUNGTIMER: SegmentPolicy(MARKET, "monthly", 1, AUTOUNCLE),
    VehicleSegment.MODERN_EXCLUSIVE: SegmentPolicy(AUTOUNCLE, "monthly", 1, MARKET),
}


@dataclass(frozen=True)
class RoutingConfig:
    thresholds: Thresholds = field(default_factory=Thresholds)
    min_comps: int = 3
    comps_window_months: int = 36
    cooldown_months: int = 3
    # PLACEHOLDER: AutoUncle's precision scale is not verified; empty = never "low".
    low_precision_grades: frozenset[str] = frozenset()

    @classmethod
    def from_settings(cls) -> "RoutingConfig":
        s = get_settings()
        grades = {g.strip() for g in s.autouncle_low_precision_grades.split(",") if g.strip()}
        return cls(
            thresholds=Thresholds.from_settings(),
            min_comps=s.apex_valuation_min_comps,
            comps_window_months=s.apex_valuation_comps_window_months,
            cooldown_months=s.apex_no_valuation_cooldown_months,
            low_precision_grades=frozenset(grades),
        )


# --------------------------------------------------------------------------- helpers


def add_months(month: dt.date, n: int) -> dt.date:
    index = month.year * 12 + month.month - 1 + n
    return dt.date(index // 12, index % 12 + 1, 1)


def months_between(earlier: dt.date, later: dt.date) -> int:
    return (later.year - earlier.year) * 12 + later.month - earlier.month


def quarter_start(month: dt.date) -> dt.date:
    return dt.date(month.year, (month.month - 1) // 3 * 3 + 1, 1)


def input_fingerprint(holding: Holding) -> str:
    """Hash of what a valuation depends on; a change lifts the no_valuation cooldown."""
    data = [
        " ".join((holding.make or "").casefold().split()),
        " ".join((holding.model or "").casefold().split()),
        " ".join((holding.variant or "").casefold().split()),
        holding.model_year,
        holding.first_registration_year,
        holding.mileage_value,
        holding.mileage_unit.value if holding.mileage_unit else None,
    ]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def _key(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


@dataclass(frozen=True)
class Comps:
    count: int
    median_eur: Decimal | None
    observation_ids: tuple[int, ...] = ()


def market_comps(session: Session, holding: Holding, month: dt.date, cfg: RoutingConfig) -> Comps:
    """Sales with a EUR price of the same make and model (model year within 3 when
    known) in the window of ``comps_window_months`` months up to the end of ``month``."""
    start = add_months(month, -cfg.comps_window_months + 1)
    end = add_months(month, 1)
    rows = session.execute(
        select(Observation.id, Observation.model, Observation.model_year, Observation.price_eur)
        .where(
            func.lower(func.btrim(Observation.make)) == _key(holding.make),
            Observation.status.in_(SOLD),
            Observation.price_eur.is_not(None),
            Observation.event_date >= start,
            Observation.event_date < end,
        )
        .order_by(Observation.id)
    ).all()
    year = holding.first_registration_year or holding.model_year
    found = [
        r
        for r in rows
        if _key(r.model) == _key(holding.model)
        and (year is None or r.model_year is None or abs(r.model_year - year) <= COMP_YEAR_SPAN)
    ]
    if not found:
        return Comps(0, None)
    median = Decimal(statistics.median(r.price_eur for r in found)).quantize(CENT, ROUND_HALF_UP)
    return Comps(len(found), median, tuple(r.id for r in found))


def _autouncle_rows(session: Session, holding_id: int) -> list[VehicleValuation]:
    return list(
        session.scalars(
            select(VehicleValuation)
            .where(VehicleValuation.holding_id == holding_id, VehicleValuation.source == AUTOUNCLE)
            .order_by(VehicleValuation.valuation_month.desc(), VehicleValuation.id.desc())
        )
    )


# --------------------------------------------------------------------------- routing


@dataclass
class Route:
    holding_id: int
    month: dt.date
    segment: VehicleSegment | None
    comps: Comps
    call_autouncle: bool
    action: str  # call / skip / reuse
    reason: str
    fingerprint: str


def route(session: Session, holding: Holding, month: dt.date, cfg: RoutingConfig) -> Route:
    """Decide whether AutoUncle is asked about ``holding`` for ``month``. No I/O, no writes."""
    segment = effective_segment(holding, month.year, cfg.thresholds)
    comps = market_comps(session, holding, month, cfg)
    fp = input_fingerprint(holding)

    def done(call: bool, action: str, reason: str) -> Route:
        return Route(holding.id, month, segment, comps, call, action, reason, fp)

    if segment is None:
        return done(False, "skip", "no age: model year or first registration year missing")
    policy = POLICY[segment]
    if policy.autouncle == "if_few_comps" and comps.count >= cfg.min_comps:
        return done(
            False,
            "skip",
            f"{segment.value}: {comps.count} comps in {cfg.comps_window_months} months"
            f" (>= {cfg.min_comps}), market comps are enough",
        )
    earlier = [r for r in _autouncle_rows(session, holding.id) if r.valuation_month < month]
    # Negative cache: a recent no_valuation for the same input is not asked again.
    last_done = next((r for r in earlier if r.status in DONE), None)
    if (
        last_done is not None
        and last_done.status == VehicleValuationStatus.NO_VALUATION
        and months_between(last_done.valuation_month, month) < cfg.cooldown_months
    ):
        if last_done.input_fingerprint in (None, fp):
            until = add_months(last_done.valuation_month, cfg.cooldown_months)
            return done(
                False,
                "skip",
                f"no_valuation in {last_done.valuation_month:%Y-%m}; cooldown until"
                f" {until:%Y-%m} (input unchanged)",
            )
        lifted = "input changed since the no_valuation: cooldown lifted"
    else:
        lifted = None
    if policy.autouncle_every_months > 1:
        q = quarter_start(month)
        in_quarter = [r for r in earlier if r.valuation_month >= q and r.status in DONE]
        if in_quarter:
            return done(
                False,
                "reuse",
                f"{segment.value}: AutoUncle at most once per quarter; reusing"
                f" {in_quarter[0].valuation_month:%Y-%m}",
            )
    if policy.autouncle == "if_few_comps":
        reason = (
            f"{segment.value}: only {comps.count} comps in {cfg.comps_window_months} months"
            f" (< {cfg.min_comps}), AutoUncle as a supplement"
        )
    elif policy.primary == AUTOUNCLE:
        reason = f"{segment.value}: AutoUncle is the primary source"
    else:
        reason = f"{segment.value}: AutoUncle every month, next to market comps"
    if lifted:
        reason = f"{reason}; {lifted}"
    return done(True, "call", reason)


# --------------------------------------------------------------------------- combining


@dataclass(frozen=True)
class Combined:
    autouncle_status: str | None
    autouncle_value_eur: Decimal | None
    primary_source: str | None
    value_used_eur: Decimal | None
    other_source: str | None
    other_value_eur: Decimal | None
    reason: str


def _autouncle_for(
    session: Session, r: Route, policy: SegmentPolicy | None
) -> VehicleValuation | None:
    """This month's AutoUncle row, or for a quarterly segment the latest one this quarter."""
    rows = [x for x in _autouncle_rows(session, r.holding_id) if x.valuation_month <= r.month]
    this_month = next((x for x in rows if x.valuation_month == r.month), None)
    if this_month is not None or policy is None or policy.autouncle_every_months == 1:
        return this_month
    q = quarter_start(r.month)
    return next((x for x in rows if x.valuation_month >= q and x.status in DONE), None)


def combine(session: Session, r: Route, cfg: RoutingConfig) -> Combined:
    """Pick the value used for the month. Never a blend: one source's value, the other
    source's value alongside."""
    policy = POLICY.get(r.segment) if r.segment else None
    au = _autouncle_for(session, r, policy)
    au_value = au.value_eur if au is not None and au.status == VehicleValuationStatus.OK else None
    au_short_reason = None
    if au is None:
        au_short_reason = "no AutoUncle valuation"
    elif au.status != VehicleValuationStatus.OK:
        au_short_reason = f"AutoUncle {au.status.value}"
    elif au.value_eur is None:
        au_short_reason = "AutoUncle value not in EUR"
    elif au.precision_grade and au.precision_grade in cfg.low_precision_grades:
        au_short_reason = f"AutoUncle low precision ({au.precision_grade})"
    comps_short_reason = (
        None if r.comps.count >= cfg.min_comps else f"{r.comps.count} comps (< {cfg.min_comps})"
    )
    values = {MARKET: r.comps.median_eur, AUTOUNCLE: au_value}
    short = {MARKET: comps_short_reason, AUTOUNCLE: au_short_reason}

    first = policy.primary if policy else MARKET
    second = AUTOUNCLE if first == MARKET else MARKET
    # The primary is used unless it falls short; then the fallback, whenever it has a
    # value (noting when it falls short too); the primary only as a last resort.
    if short[first] is None:
        primary, why = first, f"{first} (primary)"
    elif values[second] is not None:
        primary, why = second, f"fallback to {second}: {short[first]}"
        if short[second]:
            why += f" ({second} also short: {short[second]})"
    elif values[first] is not None:
        primary, why = first, f"{first} although short: {short[first]}; {short[second]}"
    else:
        primary, why = None, f"no value: {short[first]}; {short[second]}"
    other = None if primary is None else (AUTOUNCLE if primary == MARKET else MARKET)
    return Combined(
        autouncle_status=au.status.value if au is not None else None,
        autouncle_value_eur=au_value,
        primary_source=primary,
        value_used_eur=values[primary] if primary else None,
        other_source=other if other and values[other] is not None else None,
        other_value_eur=values[other] if other else None,
        reason=why,
    )


def record_decision(
    session: Session, r: Route, cfg: RoutingConfig, now: dt.datetime
) -> ValuationDecision:
    """Write (or rewrite) the month's decision and combined result. Does not commit."""
    c = combine(session, r, cfg)
    row = session.scalar(
        select(ValuationDecision).where(
            ValuationDecision.holding_id == r.holding_id,
            ValuationDecision.valuation_month == r.month,
        )
    )
    if row is None:
        row = ValuationDecision(holding_id=r.holding_id, valuation_month=r.month)
        session.add(row)
    row.decided_at = now
    row.segment = r.segment
    row.autouncle_action = r.action
    row.reason = r.reason
    row.comps_count = r.comps.count
    row.comps_value_eur = r.comps.median_eur
    row.autouncle_status = c.autouncle_status
    row.autouncle_value_eur = c.autouncle_value_eur
    row.primary_source = c.primary_source
    row.value_used_eur = c.value_used_eur
    row.other_source = c.other_source
    row.other_value_eur = c.other_value_eur
    row.result_reason = c.reason
    row.input_fingerprint = r.fingerprint
    session.flush()
    return row


def latest_decision(session: Session, holding_id: int) -> ValuationDecision | None:
    return session.scalar(
        select(ValuationDecision)
        .where(ValuationDecision.holding_id == holding_id)
        .order_by(ValuationDecision.valuation_month.desc())
        .limit(1)
    )
