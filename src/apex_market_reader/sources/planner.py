"""Request planner: which watchlist entries a query-driven source asks about in one run.

Paid or rate-limited sources (APIs with search parameters) are asked only about
watchlist models, and only as often as each model's priority calls for:

* priority 1 - every run;
* priority 2 - when last queried a week ago or more;
* priority 3 - when last queried 30 days ago or more.

Due entries are taken in priority order, least recently queried first within a
priority (so a small budget still rotates through them), until the run's request
budget is used up. The rest wait for a later run. The client separately caps the real
number of requests at the budget, so an estimate that is too low cannot overspend.
"""

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from apex_market_reader.watchlist import WatchlistEntry

CADENCE: dict[int, dt.timedelta] = {
    1: dt.timedelta(0),
    2: dt.timedelta(days=7),
    3: dt.timedelta(days=30),
}
# A run scheduled at the "same" time each week can start a little early; allow for it.
SLACK = dt.timedelta(hours=1)
NEVER = dt.datetime.min.replace(tzinfo=dt.UTC)


@dataclass(frozen=True)
class PlannedQuery:
    entry: WatchlistEntry
    cost: int  # estimated requests


@dataclass
class Plan:
    budget: int
    queries: list[PlannedQuery] = field(default_factory=list)
    not_due: list[str] = field(default_factory=list)  # entry ids queried recently enough
    over_budget: list[str] = field(default_factory=list)  # due, but no budget left

    @property
    def planned(self) -> int:
        return sum(q.cost for q in self.queries)


def is_due(priority: int, last_queried: dt.datetime | None, now: dt.datetime) -> bool:
    if last_queried is None:
        return True
    wait = CADENCE[priority]
    return wait == dt.timedelta(0) or now - last_queried >= wait - SLACK


def plan_requests(
    entries: Iterable[WatchlistEntry],
    *,
    budget: int,
    now: dt.datetime,
    last_queried: Mapping[str, dt.datetime],
    cost_per_query: int = 1,
) -> Plan:
    """Plan one run: at most ``budget`` estimated requests, by priority and cadence."""
    if budget < 0 or cost_per_query < 1:
        raise ValueError("budget must be >= 0 and cost_per_query >= 1")
    plan = Plan(budget=budget)
    due = []
    for entry in entries:
        if is_due(entry.priority, last_queried.get(entry.id), now):
            due.append(entry)
        else:
            plan.not_due.append(entry.id)
    due.sort(key=lambda e: (e.priority, last_queried.get(e.id, NEVER), e.tier, e.id))
    remaining = budget
    for entry in due:
        if cost_per_query <= remaining:
            plan.queries.append(PlannedQuery(entry, cost_per_query))
            remaining -= cost_per_query
        else:
            plan.over_budget.append(entry.id)
    return plan
