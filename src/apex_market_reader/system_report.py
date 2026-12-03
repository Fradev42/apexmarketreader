"""Everything the system page (/systeem/) shows, gathered from the database and the build
in one pass: :func:`build_system_report` returns one typed :class:`SystemReport`.

Nothing here is hard-coded: every count, date and rate is queried at build time. Where the
schema has no place for a fact yet (a source's rate limit, a run log), the report says so
(:data:`NOT_RECORDED_SOURCE_FIELDS`) instead of inventing a value. No portfolio values:
the client section only counts data health and names the affected holdings.
"""

import argparse
import datetime as dt
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import ColumnElement, and_, func, inspect, or_, select, text
from sqlalchemy.orm import Session

from apex_market_reader.dashboard import RowIssue, row_issues
from apex_market_reader.enums import (
    TAXONOMY_ORDER,
    HoldingStatus,
    NormalisationStatus,
    RestorationStatus,
    ResultStatus,
    TriState,
)
from apex_market_reader.models import (
    Base,
    Client,
    CpiIndex,
    FxRate,
    Holding,
    HoldingAdvice,
    HoldingImage,
    HoldingValuation,
    Observation,
    ObservationAttribute,
    PriceChange,
    RawDocument,
    Source,
    TaxonomyNode,
    Vehicle,
)
from apex_market_reader.portfolio import months_before

SOLD_STATUSES = (ResultStatus.SOLD, ResultStatus.SOLD_AFTER_SALE)

# Facts about a source that the brief asks for but the schema does not hold yet. Shown as
# "niet vastgelegd"; candidates for a later schema increment.
NOT_RECORDED_SOURCE_FIELDS = ("rate_limit", "user_agent")


# --------------------------------------------------------------------------- the report


@dataclass(frozen=True)
class DataDate:
    """The footer's "Gegevens tot": the later of the latest sale and the latest valuation."""

    date: dt.date | None
    latest_sale: dt.date | None
    latest_valuation: dt.date | None

    @property
    def basis(self) -> str | None:
        """ "verkoop" or "waardering": which of the two dates it is."""
        if self.date is None:
            return None
        return "waardering" if self.date == self.latest_valuation else "verkoop"


@dataclass(frozen=True)
class SourceStats:
    id: int
    name: str
    type: str
    access_method: str
    base_url: str | None
    raw_documents: int
    observations: int
    failed_rows: int
    first_fetch: dt.datetime | None
    last_fetch: dt.datetime | None
    terms_checked_at: dt.datetime | None
    robots_checked_at: dt.datetime | None


@dataclass(frozen=True)
class Stage:
    """One step of the pipeline, with the command that produces it (None: no command)."""

    key: str
    label: str
    count: int
    of: int | None  # for a link stage: out of how many observations
    command: str | None
    latest: dt.datetime | None
    detail: str


@dataclass(frozen=True)
class FieldCompleteness:
    key: str
    label: str
    known: int
    of: int
    denominator: str  # what "of" counts, in Dutch

    @property
    def share(self) -> float | None:
        return self.known / self.of if self.of else None


@dataclass(frozen=True)
class LotRef:
    id: int
    title: str
    slug: str | None  # lot page, when the site has one


@dataclass(frozen=True)
class DuplicateGroup:
    reason: str  # "chassis" / "wagen en datum"
    key: str
    lots: tuple[LotRef, ...]


@dataclass(frozen=True)
class FailedRow:
    raw_document_id: int
    source: str
    origin: str | None
    row: int | None
    issues: tuple[RowIssue, ...]


@dataclass(frozen=True)
class TaxonomyTreeNode:
    key: str
    name: str
    level: str
    observations: int  # mapped to this node or a node below it
    children: tuple["TaxonomyTreeNode", ...] = ()


@dataclass(frozen=True)
class UnmappedName:
    make: str
    model: str
    variant: str | None
    observations: int


@dataclass(frozen=True)
class HoldingRef:
    client_slug: str
    client_name: str
    holding_slug: str
    title: str
    detail: str = ""


@dataclass(frozen=True)
class ClientHealth:
    clients: int
    holdings: int
    held: int
    sold: int
    stale_months: int
    stale_before: dt.date
    without_valuation: tuple[HoldingRef, ...]
    stale_valuation: tuple[HoldingRef, ...]
    without_images: tuple[HoldingRef, ...]
    without_purchase_price: tuple[HoldingRef, ...]
    advice: int
    open_advice: int
    latest_advice: dt.date | None


@dataclass(frozen=True)
class CpiSeries:
    country: str
    base: str
    first: dt.date
    last: dt.date
    last_value: str
    months: int


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    type: str
    required: bool
    references: str | None  # "table.column"


@dataclass(frozen=True)
class TableInfo:
    name: str
    domain: str
    description: str | None
    rows: int
    columns: tuple[ColumnInfo, ...]


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    usage: str


@dataclass(frozen=True)
class BuildStatus:
    """Is the data correct? The one status behind the header chip, the problem badge on
    the Systeem link and the Samenvatting on /systeem/, so the three never disagree.

    Problems are counted per unreadable row (not per error in it), plus one for failing
    tests and one for failing lint. State: ``fout`` when tests or lint fail, ``aandacht``
    when rows could not be read, else ``ok``. (The browser can only raise the state when
    the build is old, see ``static/status.js``.)"""

    failed_rows: int
    tests_failed: bool = False
    lint_failed: bool = False

    @property
    def issues(self) -> int:
        return self.failed_rows + int(self.tests_failed) + int(self.lint_failed)

    @property
    def state(self) -> str:
        if self.tests_failed or self.lint_failed:
            return "fout"
        return "aandacht" if self.failed_rows else "ok"

    @property
    def reasons(self) -> tuple[str, ...]:
        """The problems in plain Dutch, worst first; empty when all is well."""
        out = []
        if self.tests_failed:
            out.append("tests mislukt")
        if self.lint_failed:
            out.append("lint vond problemen")
        if self.failed_rows:
            n = self.failed_rows
            out.append(f"{n} {'rij kon' if n == 1 else 'rijen konden'} niet gelezen worden")
        return tuple(out)


def build_status(session: Session, *, tests_failed: bool, lint_failed: bool) -> BuildStatus:
    failed = _count(
        session, RawDocument, RawDocument.normalisation_status == NormalisationStatus.FAILED
    )
    return BuildStatus(failed, tests_failed, lint_failed)


@dataclass(frozen=True)
class SystemReport:
    built_at: dt.datetime
    data_date: DataDate
    observations: int
    raw_documents: int
    failed_documents: int
    sources: tuple[SourceStats, ...]
    stages: tuple[Stage, ...]
    other_inputs: tuple[Stage, ...]
    completeness: tuple[FieldCompleteness, ...]
    completeness_by_source: dict[str, tuple[FieldCompleteness, ...]]
    duplicates: tuple[DuplicateGroup, ...]
    without_vehicle: tuple[LotRef, ...]
    without_taxonomy: tuple[LotRef, ...]
    failed_rows: tuple[FailedRow, ...]
    taxonomy_levels: tuple[tuple[str, int], ...]
    taxonomy_tree: tuple[TaxonomyTreeNode, ...]
    unmapped: tuple[UnmappedName, ...]
    clients: ClientHealth
    cpi: tuple[CpiSeries, ...]
    tables: tuple[TableInfo, ...]
    commands: tuple[Command, ...]
    status: BuildStatus = field(default_factory=lambda: BuildStatus(0))
    # Other data-health points worth a look (duplicates, missing or stale valuations,
    # unchecked terms); they do not count as problems in the status.
    attention: tuple[str, ...] = field(default=())

    @property
    def sources_with_data(self) -> int:
        return sum(1 for s in self.sources if s.raw_documents)


# --------------------------------------------------------------------------- dates


def data_date(session: Session) -> DataDate:
    sale = session.scalar(select(func.max(Observation.event_date)))
    valuation = session.scalar(select(func.max(HoldingValuation.valuation_date)))
    known = [d for d in (sale, valuation) if d is not None]
    return DataDate(max(known) if known else None, sale, valuation)


# --------------------------------------------------------------------------- sources


def source_stats(session: Session) -> tuple[SourceStats, ...]:
    raw = dict(
        session.execute(
            select(RawDocument.source_id, func.count()).group_by(RawDocument.source_id)
        ).all()
    )
    failed = dict(
        session.execute(
            select(RawDocument.source_id, func.count())
            .where(RawDocument.normalisation_status == NormalisationStatus.FAILED)
            .group_by(RawDocument.source_id)
        ).all()
    )
    fetched = {
        sid: (first, last)
        for sid, first, last in session.execute(
            select(
                RawDocument.source_id,
                func.min(RawDocument.fetched_at),
                func.max(RawDocument.fetched_at),
            ).group_by(RawDocument.source_id)
        ).all()
    }
    obs = dict(
        session.execute(
            select(Observation.source_id, func.count()).group_by(Observation.source_id)
        ).all()
    )
    out = []
    for s in session.scalars(select(Source).order_by(Source.name)):
        first, last = fetched.get(s.id, (None, None))
        out.append(
            SourceStats(
                id=s.id,
                name=s.name,
                type=s.type.value,
                access_method=s.access_method.value,
                base_url=s.base_url,
                raw_documents=raw.get(s.id, 0),
                observations=obs.get(s.id, 0),
                failed_rows=failed.get(s.id, 0),
                first_fetch=first,
                last_fetch=last,
                terms_checked_at=s.terms_checked_at,
                robots_checked_at=s.robots_checked_at,
            )
        )
    # Sources with data first, then the rest, each alphabetically.
    return tuple(sorted(out, key=lambda s: (s.raw_documents == 0, s.name.lower())))


# --------------------------------------------------------------------------- pipeline


def _count(session: Session, model: type[Base], *where: ColumnElement[bool]) -> int:
    return session.scalar(select(func.count()).select_from(model).where(*where)) or 0


def _taxonomy_mapped(session: Session) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(Observation)
            .join(Vehicle, Observation.vehicle_id == Vehicle.id)
            .where(Vehicle.taxonomy_node_id.is_not(None))
        )
        or 0
    )


def pipeline(session: Session) -> tuple[tuple[Stage, ...], tuple[Stage, ...]]:
    observations = _count(session, Observation)
    by_status = dict(
        session.execute(
            select(RawDocument.normalisation_status, func.count()).group_by(
                RawDocument.normalisation_status
            )
        ).all()
    )
    status_text = ", ".join(
        f"{by_status.get(s, 0)} {label}"
        for s, label in (
            (NormalisationStatus.OK, "gelezen"),
            (NormalisationStatus.FAILED, "mislukt"),
            (NormalisationStatus.PENDING, "wachtend"),
        )
    )
    attributes = _count(session, ObservationAttribute)
    linked = _count(session, Observation, Observation.vehicle_id.is_not(None))
    vehicles = _count(session, Vehicle)
    nodes = _count(session, TaxonomyNode)
    stages = (
        Stage(
            "raw",
            "Ruwe documenten",
            sum(by_status.values()),
            None,
            "import-csv",
            session.scalar(select(func.max(RawDocument.fetched_at))),
            f"{status_text}; bewaard zoals de bron ze leverde (raw_documents)",
        ),
        Stage(
            "observations",
            "Waarnemingen",
            observations,
            None,
            "renormalise",
            session.scalar(select(func.max(Observation.updated_at))),
            f"genormaliseerde lots (observations), met {attributes} "
            f"{'kenmerk' if attributes == 1 else 'kenmerken'} (observation_attributes); "
            "ook bij import-csv",
        ),
        Stage(
            "vehicles",
            "Gekoppeld aan een wagen",
            linked,
            observations,
            None,
            session.scalar(select(func.max(Vehicle.updated_at))),
            f"{vehicles} {'wagen' if vehicles == 1 else 'wagens'} (vehicles); er is nog "
            "geen opdracht die waarnemingen aan wagens koppelt",
        ),
        Stage(
            "taxonomy",
            "Ingedeeld in de taxonomie",
            _taxonomy_mapped(session),
            observations,
            "seed",
            session.scalar(select(func.max(TaxonomyNode.created_at))),
            f"via de wagen; {nodes} {'knoop' if nodes == 1 else 'knopen'} (taxonomy_nodes), "
            "seed laadt een voorbeeldtak",
        ),
        Stage(
            "price_changes",
            "Prijswijzigingen",
            _count(session, PriceChange),
            None,
            None,
            session.scalar(select(func.max(PriceChange.changed_at))),
            "vraagprijswijzigingen tussen twee ophalingen (price_changes); nog geen opdracht "
            "die ze vastlegt",
        ),
    )
    fx_latest = session.scalar(select(func.max(FxRate.date)))
    others = (
        Stage(
            "fx",
            "Wisselkoersen",
            _count(session, FxRate),
            None,
            "load-fx",
            dt.datetime.combine(fx_latest, dt.time(), dt.UTC) if fx_latest else None,
            "ECB-referentiekoersen (fx_rates); tijdstip = laatste koersdatum",
        ),
        Stage(
            "clients",
            "Klantcollecties",
            _count(session, Holding),
            None,
            "import-clients",
            session.scalar(select(func.max(Holding.created_at))),
            f"wagens van {_count(session, Client)} klanten (holdings, met waarderingen, "
            "foto's en adviezen)",
        ),
    )
    return stages, others


# --------------------------------------------------------------------------- completeness

_SOLD = Observation.status.in_(SOLD_STATUSES)
_PRICED = and_(_SOLD, Observation.price_amount_minor.is_not(None))
_HAS_AMOUNT = or_(
    Observation.price_amount_minor.is_not(None),
    Observation.estimate_low_minor.is_not(None),
    Observation.estimate_high_minor.is_not(None),
)


def _filled(column: ColumnElement[str | None]) -> ColumnElement[bool]:
    return and_(column.is_not(None), func.trim(column) != "")


# (key, label, "known" condition, denominator condition or None for all, denominator text)
COMPLETENESS_FIELDS: tuple[
    tuple[str, str, ColumnElement[bool], ColumnElement[bool] | None, str], ...
] = (
    ("make", "Merk", _filled(Observation.make), None, "alle lots"),
    ("model", "Model", _filled(Observation.model), None, "alle lots"),
    ("variant", "Variant", _filled(Observation.variant), None, "alle lots"),
    ("year", "Bouwjaar", Observation.model_year.is_not(None), None, "alle lots"),
    (
        "mileage",
        "Kilometerstand met eenheid",
        and_(Observation.mileage_value.is_not(None), Observation.mileage_unit.is_not(None)),
        None,
        "alle lots",
    ),
    (
        "price",
        "Verkoopprijs",
        Observation.price_amount_minor.is_not(None),
        _SOLD,
        "verkochte lots (ook na de veiling)",
    ),
    (
        "price_basis",
        "Prijsbasis (hamerprijs of incl. opgeld)",
        Observation.buyer_premium_included.is_not(None),
        _PRICED,
        "verkochte lots met een prijs",
    ),
    (
        "currency",
        "Munt",
        Observation.currency.is_not(None),
        _HAS_AMOUNT,
        "lots met een prijs of schatting",
    ),
    (
        "estimate_low",
        "Lage schatting",
        Observation.estimate_low_minor.is_not(None),
        None,
        "alle lots",
    ),
    (
        "estimate_high",
        "Hoge schatting",
        Observation.estimate_high_minor.is_not(None),
        None,
        "alle lots",
    ),
    ("result", "Resultaat", Observation.status != ResultStatus.UNKNOWN, None, "alle lots"),
    ("country", "Land", _filled(Observation.country), None, "alle lots"),
    ("chassis", "Chassisnummer", _filled(Observation.chassis_number), None, "alle lots"),
    (
        "matching",
        "Matching numbers",
        Observation.matching_numbers != TriState.UNKNOWN,
        None,
        "alle lots",
    ),
    (
        "restoration",
        "Restauratiestatus",
        Observation.restoration_status != RestorationStatus.UNKNOWN,
        None,
        "alle lots",
    ),
)


def completeness(session: Session, source_id: int | None = None) -> tuple[FieldCompleteness, ...]:
    scope = [Observation.source_id == source_id] if source_id is not None else []
    out = []
    for key, label, known, denominator, note in COMPLETENESS_FIELDS:
        base = [*scope, *([denominator] if denominator is not None else [])]
        of = _count(session, Observation, *base)
        hit = _count(session, Observation, *base, known)
        out.append(FieldCompleteness(key, label, hit, of, note))
    return tuple(out)


# --------------------------------------------------------------------------- lot lists


def _lot_title(o: Observation) -> str:
    name = " ".join(p for p in (o.make, o.model, o.variant or "") if p)
    return f"{o.model_year} {name}" if o.model_year else name


def _refs(lots: Sequence[Observation], slugs: Mapping[int, str]) -> tuple[LotRef, ...]:
    return tuple(LotRef(o.id, _lot_title(o), slugs.get(o.id)) for o in lots)


def duplicates(session: Session, slugs: Mapping[int, str]) -> tuple[DuplicateGroup, ...]:
    """Possible duplicates: the same chassis number, or the same make, model, year and
    sale date. Possible, not certain: matching is a human decision."""
    groups: list[DuplicateGroup] = []
    chassis = session.scalars(
        select(Observation.chassis_number)
        .where(_filled(Observation.chassis_number))
        .group_by(Observation.chassis_number)
        .having(func.count() > 1)
        .order_by(Observation.chassis_number)
    ).all()
    for number in chassis:
        lots = session.scalars(
            select(Observation).where(Observation.chassis_number == number).order_by(Observation.id)
        ).all()
        groups.append(DuplicateGroup("chassis", str(number), _refs(lots, slugs)))
    same = session.execute(
        select(Observation.make, Observation.model, Observation.model_year, Observation.event_date)
        .where(Observation.model_year.is_not(None), Observation.event_date.is_not(None))
        .group_by(
            Observation.make, Observation.model, Observation.model_year, Observation.event_date
        )
        .having(func.count() > 1)
        .order_by(Observation.make, Observation.model, Observation.model_year)
    ).all()
    for make, model, year, day in same:
        lots = session.scalars(
            select(Observation)
            .where(
                Observation.make == make,
                Observation.model == model,
                Observation.model_year == year,
                Observation.event_date == day,
            )
            .order_by(Observation.id)
        ).all()
        key = f"{year} {make} {model}, {day.isoformat()}"
        groups.append(DuplicateGroup("wagen en datum", key, _refs(lots, slugs)))
    return tuple(groups)


def unlinked(
    session: Session, slugs: Mapping[int, str]
) -> tuple[tuple[LotRef, ...], tuple[LotRef, ...]]:
    """Observations without a vehicle, and without a taxonomy node (via the vehicle)."""
    no_vehicle = session.scalars(
        select(Observation).where(Observation.vehicle_id.is_(None)).order_by(Observation.id)
    ).all()
    no_node = session.scalars(
        select(Observation)
        .outerjoin(Vehicle, Observation.vehicle_id == Vehicle.id)
        .where(Vehicle.taxonomy_node_id.is_(None))
        .order_by(Observation.id)
    ).all()
    return _refs(no_vehicle, slugs), _refs(no_node, slugs)


# --------------------------------------------------------------------------- failed rows


def failed_rows(session: Session) -> tuple[FailedRow, ...]:
    """One entry per raw document that could not be read, with all of its problems."""
    rows = session.execute(
        select(RawDocument, Source.name)
        .join(Source, RawDocument.source_id == Source.id)
        .where(RawDocument.normalisation_status == NormalisationStatus.FAILED)
        .order_by(RawDocument.id)
    ).all()
    out = []
    for raw, source in rows:
        issues = tuple(row_issues(raw))
        out.append(FailedRow(raw.id, source, raw.origin, issues[0].row if issues else None, issues))
    return tuple(out)


# --------------------------------------------------------------------------- taxonomy


def taxonomy(
    session: Session,
) -> tuple[tuple[tuple[str, int], ...], tuple[TaxonomyTreeNode, ...], tuple[UnmappedName, ...]]:
    per_level = dict(
        session.execute(select(TaxonomyNode.level, func.count()).group_by(TaxonomyNode.level)).all()
    )
    levels = tuple((level.value, per_level.get(level, 0)) for level in TAXONOMY_ORDER)

    nodes = session.scalars(select(TaxonomyNode).order_by(TaxonomyNode.name)).all()
    direct = dict(
        session.execute(
            select(Vehicle.taxonomy_node_id, func.count())
            .select_from(Observation)
            .join(Vehicle, Observation.vehicle_id == Vehicle.id)
            .where(Vehicle.taxonomy_node_id.is_not(None))
            .group_by(Vehicle.taxonomy_node_id)
        ).all()
    )
    children: dict[int | None, list[TaxonomyNode]] = defaultdict(list)
    for n in nodes:
        children[n.parent_id].append(n)

    def build(n: TaxonomyNode) -> TaxonomyTreeNode:
        kids = tuple(build(c) for c in children.get(n.id, []))
        total = direct.get(n.id, 0) + sum(k.observations for k in kids)
        return TaxonomyTreeNode(n.key, n.name, n.level.value, total, kids)

    tree = tuple(build(n) for n in children.get(None, []))

    unmapped = session.execute(
        select(Observation.make, Observation.model, Observation.variant, func.count())
        .outerjoin(Vehicle, Observation.vehicle_id == Vehicle.id)
        .where(Vehicle.taxonomy_node_id.is_(None))
        .group_by(Observation.make, Observation.model, Observation.variant)
        .order_by(Observation.make, Observation.model, Observation.variant)
    ).all()
    names = tuple(UnmappedName(m, mo, v, c) for m, mo, v, c in unmapped)
    return levels, tree, names


# --------------------------------------------------------------------------- clients


def _holding_title(h: Holding) -> str:
    name = " ".join(p for p in (h.make, h.model, h.variant or "") if p)
    return f"{h.model_year} {name}" if h.model_year else name


def client_health(session: Session, today: dt.date, stale_months: int) -> ClientHealth:
    holdings = session.scalars(
        select(Holding).join(Client).order_by(Client.display_name, Holding.slug)
    ).all()
    latest = dict(
        session.execute(
            select(HoldingValuation.holding_id, func.max(HoldingValuation.valuation_date)).group_by(
                HoldingValuation.holding_id
            )
        ).all()
    )
    with_images = set(session.scalars(select(HoldingImage.holding_id).distinct()))
    stale_before = months_before(today, stale_months)

    def ref(h: Holding, detail: str = "") -> HoldingRef:
        return HoldingRef(h.client.slug, h.client.display_name, h.slug, _holding_title(h), detail)

    held = [h for h in holdings if h.status is not HoldingStatus.SOLD]
    advice_latest = session.scalar(select(func.max(HoldingAdvice.advice_date)))
    return ClientHealth(
        clients=_count(session, Client),
        holdings=len(holdings),
        held=len(held),
        sold=len(holdings) - len(held),
        stale_months=stale_months,
        stale_before=stale_before,
        without_valuation=tuple(ref(h) for h in held if h.id not in latest),
        stale_valuation=tuple(
            ref(h, latest[h.id].isoformat())
            for h in held
            if h.id in latest and latest[h.id] < stale_before
        ),
        without_images=tuple(ref(h) for h in held if h.id not in with_images),
        without_purchase_price=tuple(ref(h) for h in holdings if h.acquisition_price_minor is None),
        advice=_count(session, HoldingAdvice),
        open_advice=_count(session, HoldingAdvice, HoldingAdvice.closed_on.is_(None)),
        latest_advice=advice_latest,
    )


# --------------------------------------------------------------------------- reference data


def cpi_series(session: Session) -> tuple[CpiSeries, ...]:
    rows = session.execute(
        select(
            CpiIndex.country,
            CpiIndex.base,
            func.min(CpiIndex.period),
            func.max(CpiIndex.period),
            func.count(),
        )
        .group_by(CpiIndex.country, CpiIndex.base)
        .order_by(CpiIndex.country, CpiIndex.base)
    ).all()
    out = []
    for country, base, first, last, months in rows:
        value = session.scalar(
            select(CpiIndex.value).where(
                CpiIndex.country == country, CpiIndex.base == base, CpiIndex.period == last
            )
        )
        out.append(CpiSeries(country, base, first, last, str(value), months))
    return tuple(out)


# --------------------------------------------------------------------------- schema

# Domain and one-line Dutch description per table. A table that is not listed still
# appears (domain "Overig", no description), so a new table is never left out.
SCHEMA_DOMAINS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Bronnen en ruwe data", ("sources", "raw_documents")),
    ("Markt", ("observations", "observation_attributes", "vehicles", "price_changes")),
    ("Taxonomie", ("taxonomy_nodes",)),
    (
        "Klanten en collecties",
        ("clients", "holdings", "holding_valuations", "holding_advice", "holding_images"),
    ),
    ("Referentiedata", ("fx_rates", "cpi_index")),
)
OTHER_DOMAIN = "Overig"
TABLE_DESCRIPTIONS = {
    "sources": "Waar gegevens vandaan komen: veilinghuis, platform, register of APEX zelf.",
    "raw_documents": "Elk document zoals de bron het leverde, ongewijzigd, om opnieuw te lezen.",
    "observations": "Eén lot of advertentie zoals de bron het meldde, genormaliseerd.",
    "observation_attributes": "Extra kenmerken van een waarneming, met methode en zekerheid.",
    "vehicles": "Eén fysieke wagen; waarnemingen worden eraan gekoppeld na matching.",
    "price_changes": "Wijzigingen van een vraagprijs tussen twee ophalingen.",
    "taxonomy_nodes": "De indeling merk → model → generatie → variant → uitvoering.",
    "clients": "Een klant van APEX wiens collectie als portefeuille gevolgd wordt.",
    "holdings": "Eén wagen in de collectie van een klant.",
    "holding_valuations": "Indicatieve waarderingen van een wagen door de adviseur.",
    "holding_advice": "Adviezen bij een wagen; open tot ze afgesloten zijn.",
    "holding_images": "Foto's van een wagen in een collectie.",
    "fx_rates": "Wisselkoersen: de waarde in euro van één eenheid van een munt op een dag.",
    "cpi_index": "Consumentenprijsindex per land en maand, tegenover een basisjaar.",
    "alembic_version": "De versie van het databankschema (Alembic-migraties).",
}


def _domain(table: str) -> str:
    for domain, tables in SCHEMA_DOMAINS:
        if table in tables:
            return domain
    return OTHER_DOMAIN


def schema_tables(session: Session) -> tuple[TableInfo, ...]:
    """Every table in the database (not only the models), with its live row count."""
    insp = inspect(session.connection())
    out = []
    for name in insp.get_table_names():
        fks = {}
        for fk in insp.get_foreign_keys(name):
            for col, ref in zip(fk["constrained_columns"], fk["referred_columns"], strict=False):
                fks[col] = f"{fk['referred_table']}.{ref}"
        cols = tuple(
            ColumnInfo(
                c["name"], str(c["type"]).lower(), not c.get("nullable", True), fks.get(c["name"])
            )
            for c in insp.get_columns(name)
        )
        quoted = session.connection().dialect.identifier_preparer.quote(name)
        rows = session.scalar(text(f"SELECT count(*) FROM {quoted}")) or 0
        out.append(TableInfo(name, _domain(name), TABLE_DESCRIPTIONS.get(name), rows, cols))
    order = [t for _, tables in SCHEMA_DOMAINS for t in tables]
    return tuple(
        sorted(out, key=lambda t: (order.index(t.name) if t.name in order else len(order), t.name))
    )


# --------------------------------------------------------------------------- commands


def cli_commands(parser: argparse.ArgumentParser | None = None) -> tuple[Command, ...]:
    """Every ``apex-mr`` subcommand with its help text, read from the parser itself."""
    if parser is None:
        from apex_market_reader.cli import build_parser

        parser = build_parser()
    out = []
    for action in parser._actions:  # argparse has no public listing of subcommands
        if isinstance(action, argparse._SubParsersAction):
            helps = {a.dest: a.help or "" for a in action._choices_actions}
            for name, sub in action.choices.items():
                usage = " ".join(sub.format_usage().split())
                usage = usage.removeprefix("usage: ")
                out.append(Command(name, helps.get(name, ""), usage))
    return tuple(out)


# --------------------------------------------------------------------------- all together


def build_system_report(
    session: Session,
    *,
    now: dt.datetime,
    stale_months: int = 12,
    slugs: Mapping[int, str] | None = None,
    status: BuildStatus | None = None,
    commands: Callable[[], tuple[Command, ...]] = cli_commands,
) -> SystemReport:
    slugs = slugs or {}
    stages, others = pipeline(session)
    sources = source_stats(session)
    with_data = [s for s in sources if s.observations]
    by_source = (
        {s.name: completeness(session, s.id) for s in with_data} if len(with_data) > 1 else {}
    )
    no_vehicle, no_node = unlinked(session, slugs)
    levels, tree, unmapped = taxonomy(session)
    failed = failed_rows(session)
    dupes = duplicates(session, slugs)
    clients = client_health(session, now.date(), stale_months)

    if status is None:
        status = build_status(session, tests_failed=False, lint_failed=False)

    attention = []
    if dupes:
        attention.append(f"{len(dupes)} mogelijke {'dubbel' if len(dupes) == 1 else 'dubbels'}")
    if clients.without_valuation:
        attention.append(f"{len(clients.without_valuation)} wagens zonder waardering")
    if clients.stale_valuation:
        attention.append(
            f"{len(clients.stale_valuation)} waarderingen ouder dan {stale_months} maanden"
        )
    unchecked = [
        s
        for s in sources
        if s.raw_documents
        and s.access_method == "public_page"
        and (s.terms_checked_at is None or s.robots_checked_at is None)
    ]
    if unchecked:
        attention.append(
            f"{len(unchecked)} bronnen met openbare pagina's zonder gecontroleerde voorwaarden"
        )

    return SystemReport(
        built_at=now,
        data_date=data_date(session),
        observations=_count(session, Observation),
        raw_documents=_count(session, RawDocument),
        failed_documents=len(failed),
        status=status,
        sources=sources,
        stages=stages,
        other_inputs=others,
        completeness=completeness(session),
        completeness_by_source=by_source,
        duplicates=dupes,
        without_vehicle=no_vehicle,
        without_taxonomy=no_node,
        failed_rows=failed,
        taxonomy_levels=levels,
        taxonomy_tree=tree,
        unmapped=unmapped,
        clients=clients,
        cpi=cpi_series(session),
        tables=schema_tables(session),
        commands=commands(),
        attention=tuple(attention),
    )


# --------------------------------------------------------------------------- reasons in Dutch

# Validation reasons are stored in English as the parser wrote them (raw_documents keeps
# them unchanged). For display: a stable code and a Dutch sentence per pattern, first
# match wins; anything else falls back to a general Dutch sentence (the raw text is shown
# in a tooltip either way).
REASON_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("amount_unreadable", r"^cannot read an amount from", "Bedrag kon niet gelezen worden"),
    ("mileage_unreadable", r"^cannot read mileage", "Kilometerstand kon niet gelezen worden"),
    ("mileage_no_unit", r"has no unit \(km or mi\)", "Kilometerstand zonder eenheid (km of mi)"),
    ("mileage_unit_unknown", r"^unknown mileage unit", "Onbekende eenheid bij de kilometerstand"),
    (
        "mileage_qualifier_unknown",
        r"^unknown mileage qualifier",
        "Onbekende aanduiding bij de kilometerstand",
    ),
    ("not_whole", r"is not a whole number|expected a whole number", "Geen geheel getal"),
    ("currency_unknown", r"^unknown currency", "Onbekende munt (verwacht een code zoals EUR)"),
    ("result_unknown", r"^unknown result status", "Onbekend resultaat"),
    ("restoration_unknown", r"^unknown restoration status", "Onbekende restauratiestatus"),
    ("steering_unknown", r"^unknown steering", "Onbekende stuurpositie (verwacht LHD of RHD)"),
    ("transmission_unknown", r"^unknown transmission", "Onbekende versnellingsbak"),
    ("country_unknown", r"^unknown country", "Onbekend land (verwacht een landcode zoals BE)"),
    ("record_type_unknown", r"^unknown record_type", "Onbekende soort record"),
    ("date_invalid", r"is not an ISO date", "Geen geldige datum (verwacht JJJJ-MM-DD)"),
    ("tristate_invalid", r"expected yes/no/unknown", "Verwacht ja, nee of niet vermeld"),
    ("percentage_invalid", r"expected a percentage", "Geen geldig percentage"),
    ("out_of_range", r"is out of range", "Waarde buiten het toegelaten bereik"),
    ("required", r"is required", "Verplicht veld ontbreekt"),
)
REASON_FALLBACK = ("other", "Kon niet gelezen worden")


def reason_nl(reason: str) -> tuple[str, str]:
    """(code, Dutch sentence) for a stored English validation reason."""
    for code, pattern, text_nl in REASON_PATTERNS:
        if re.search(pattern, reason):
            return code, text_nl
    return REASON_FALLBACK
