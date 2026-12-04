"""Age segments of client cars: oldtimer, youngtimer, modern_exclusive.

Age = the valuation year minus the first registration year, else the model year.
Thresholds come from the settings (defaults: oldtimer from 25 years, youngtimer 15-24,
modern_exclusive under 15). An override with a reason wins over the computed segment;
``segment_effective`` is what valuation routing uses.
"""

from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.config import get_settings
from apex_market_reader.enums import VehicleSegment
from apex_market_reader.models import Holding

# UI labels (Dutch).
LABELS = {
    VehicleSegment.OLDTIMER: "Oldtimer",
    VehicleSegment.YOUNGTIMER: "Youngtimer",
    VehicleSegment.MODERN_EXCLUSIVE: "Recent",
}


@dataclass(frozen=True)
class Thresholds:
    oldtimer_min_age: int = 25
    youngtimer_min_age: int = 15

    def __post_init__(self) -> None:
        if not 0 <= self.youngtimer_min_age < self.oldtimer_min_age:
            raise ValueError("youngtimer age must be below the oldtimer age")

    @classmethod
    def from_settings(cls) -> "Thresholds":
        s = get_settings()
        return cls(s.apex_segment_oldtimer_min_age, s.apex_segment_youngtimer_min_age)


def vehicle_age(holding: Holding, year: int) -> int | None:
    base = holding.first_registration_year or holding.model_year
    return None if base is None else year - base


def segment_for_age(age: int | None, t: Thresholds) -> VehicleSegment | None:
    if age is None:
        return None
    if age >= t.oldtimer_min_age:
        return VehicleSegment.OLDTIMER
    if age >= t.youngtimer_min_age:
        return VehicleSegment.YOUNGTIMER
    return VehicleSegment.MODERN_EXCLUSIVE


def effective_segment(holding: Holding, year: int, t: Thresholds) -> VehicleSegment | None:
    """The segment routing uses for ``year`` (override first). Writes nothing."""
    return holding.segment_override or segment_for_age(vehicle_age(holding, year), t)


def classify_holding(holding: Holding, year: int, t: Thresholds) -> bool:
    """Set the computed and effective segment; True when something changed."""
    before = (holding.segment_computed, holding.segment_effective)
    holding.segment_computed = segment_for_age(vehicle_age(holding, year), t)
    holding.segment_effective = holding.segment_override or holding.segment_computed
    return before != (holding.segment_computed, holding.segment_effective)


def set_override(
    holding: Holding, segment: VehicleSegment | None, reason: str | None, year: int, t: Thresholds
) -> None:
    """Override the segment (a reason is required), or clear it with ``None``."""
    if segment is not None and not (reason and reason.strip()):
        raise ValueError("a segment override needs a reason")
    holding.segment_override = segment
    holding.segment_override_reason = reason.strip() if segment is not None and reason else None
    classify_holding(holding, year, t)


@dataclass(frozen=True)
class ClassifiedCar:
    holding_id: int
    age: int | None
    computed: VehicleSegment | None
    override: VehicleSegment | None
    effective: VehicleSegment | None


@dataclass
class ClassifySummary:
    counts: Counter[str]
    changed: int
    cars: list[ClassifiedCar]


def classify_all(
    session: Session, year: int, t: Thresholds | None = None, *, write: bool = True
) -> ClassifySummary:
    """Classify every client car. Commits unless ``write`` is False (then rolls back)."""
    t = t or Thresholds.from_settings()
    holdings = list(session.scalars(select(Holding).order_by(Holding.id)))
    changed = sum(classify_holding(h, year, t) for h in holdings)
    cars = [
        ClassifiedCar(
            h.id, vehicle_age(h, year), h.segment_computed, h.segment_override, h.segment_effective
        )
        for h in holdings
    ]
    counts: Counter[str] = Counter(c.effective.value if c.effective else "unknown" for c in cars)
    if write:
        session.commit()
    else:
        session.rollback()
    return ClassifySummary(counts, changed, cars)
