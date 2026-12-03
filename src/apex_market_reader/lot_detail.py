"""Data preparation for the per-lot detail pages (no HTML here).

Like :mod:`apex_market_reader.dashboard`, everything is derived from what is stored:
no exchange rates, comparables, history or dates are invented. Where something is
missing, the functions say so (a state, ``None`` or an empty list) and the page shows a
muted empty state.
"""

import datetime as dt
import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from apex_market_reader import nl
from apex_market_reader.dashboard import LotRow
from apex_market_reader.enums import RestorationStatus, ResultStatus, TriState
from apex_market_reader.models import Observation, RawDocument

# --------------------------------------------------------------------------- slugs

SLUG_BASE_MAX = 80
# Hash prefix lengths tried in turn when two slugs collide.
_HASH_LENGTHS = (8, 12, 16, 64)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    """ASCII, lower case, words joined by ``-``: ``Citroën DS 21`` -> ``citroen-ds-21``."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return _NON_ALNUM.sub("-", ascii_text.lower()).strip("-")


def lot_slug_base(year: int | None, make: str, model: str, variant: str | None) -> str:
    """The readable part of a lot's slug, e.g. ``1973-porsche-911-carrera-rs-2-7-touring``."""
    parts = [str(year) if year else "", make, model, variant or ""]
    base = slugify(" ".join(p for p in parts if p)) or "lot"
    if len(base) > SLUG_BASE_MAX:
        base = base[:SLUG_BASE_MAX].rsplit("-", 1)[0] or base[:SLUG_BASE_MAX]
    return base


def assign_slugs(items: Sequence[tuple[int, str, str]]) -> dict[int, str]:
    """Map each lot id to a unique, URL-safe slug.

    ``items`` are ``(lot id, slug base, raw content hash)``. The slug is
    ``<base>-<first 8 hex chars of the raw row's SHA-256>``. The hash identifies the source
    row itself, so the slug survives a fresh database (where ids can differ). If two slugs
    would still collide, a longer part of the hash is used; identical hashes (the same row
    from two sources) finally get ``-2``, ``-3`` in id order.
    """
    pending = sorted(items)
    slugs: dict[int, str] = {}
    for length in _HASH_LENGTHS:
        groups: dict[str, list[int]] = defaultdict(list)
        for lot_id, base, digest in pending:
            groups[f"{base}-{digest[:length].lower()}"].append(lot_id)
        unresolved = []
        for slug, ids in groups.items():
            if len(ids) == 1:
                slugs[ids[0]] = slug
        for item in pending:
            if item[0] not in slugs:
                unresolved.append(item)
        pending = unresolved
        if not pending:
            break
    groups = defaultdict(list)
    for lot_id, base, digest in pending:
        groups[f"{base}-{digest.lower()}"].append(lot_id)
    for slug, ids in groups.items():
        for n, lot_id in enumerate(ids, start=1):
            candidate = slug if n == 1 else f"{slug}-{n}"
            while candidate in slugs.values():  # pragma: no cover - only on absurd input
                candidate += "-x"
            slugs[lot_id] = candidate
    return slugs


# --------------------------------------------------------------------------- price vs estimate


def percent_text(share: float) -> str:
    """``0.129`` -> ``13%``; tiny non-zero differences read ``minder dan 1%``."""
    pct = math.floor(share * 100 + 0.5)  # half up: 12.5% reads 13%, as people expect
    if pct == 0 and share > 0:
        return "minder dan 1%"
    return f"{pct}%"


@dataclass(frozen=True)
class PriceVsEstimate:
    """How a sale price relates to its pre-sale estimate (same currency, no FX)."""

    state: str  # "compared" | "no_price" | "no_estimate" | "nothing"
    currency: str | None
    price_minor: int | None
    low_minor: int | None
    high_minor: int | None
    position: str | None  # "below" | "within" | "above" (only when compared)
    above_low: float | None  # (price - low) / low
    above_high: float | None  # (price - high) / high
    summary: str


def price_vs_estimate(row: LotRow) -> PriceVsEstimate:
    lo, hi, price = row.estimate_low_minor, row.estimate_high_minor, row.price_minor
    if not row.is_sold:
        price = None  # a price on an unsold lot would not be a sale price
    has_estimate = lo is not None or hi is not None

    def make(state: str, position: str | None, summary: str) -> PriceVsEstimate:
        above_low = (price - lo) / lo if price is not None and lo else None
        above_high = (price - hi) / hi if price is not None and hi else None
        return PriceVsEstimate(
            state, row.currency, price, lo, hi, position, above_low, above_high, summary
        )

    if price is None and not has_estimate:
        return make("nothing", None, "Geen schatting of verkoopprijs in de gegevens.")
    if price is None:
        why = {
            ResultStatus.NOT_SOLD: "het lot werd niet verkocht",
            ResultStatus.WITHDRAWN: "het lot werd ingetrokken",
            ResultStatus.FOR_SALE: "het staat nog te koop",
            ResultStatus.UNKNOWN: "het resultaat is niet bekend",
        }.get(row.result, "er is geen prijs vermeld")
        return make("no_price", None, f"Geen verkoopprijs om te vergelijken: {why}.")
    if not has_estimate:
        return make(
            "no_estimate", None, "Geen schatting in de gegevens, dus niets om mee te vergelijken."
        )

    if hi is not None and price > hi:
        return make(
            "compared", "above", f"{percent_text((price - hi) / hi)} boven de hoge schatting"
        )
    if lo is not None and price < lo:
        return make(
            "compared", "below", f"{percent_text((lo - price) / lo)} onder de lage schatting"
        )
    if lo is not None and hi is not None:
        if price == lo:
            text = "Op de lage schatting"
        elif price == hi:
            text = "Op de hoge schatting"
        else:
            text = (
                f"Binnen de schatting: {percent_text((price - lo) / lo)} boven de lage en "
                f"{percent_text((hi - price) / hi)} onder de hoge schatting"
            )
        return make("compared", "within", text)
    # Only one bound is stated and the price does not fall outside it.
    if lo is not None:
        return make(
            "compared", "above", f"{percent_text((price - lo) / lo)} boven de lage schatting"
        )
    assert hi is not None
    return make("compared", "below", f"{percent_text((hi - price) / hi)} onder de hoge schatting")


# --------------------------------------------------------------------------- completeness

KNOWN, MISSING, NOT_APPLICABLE = "known", "missing", "not_applicable"


@dataclass(frozen=True)
class FieldCheck:
    label: str
    status: str  # KNOWN | MISSING | NOT_APPLICABLE
    note: str = ""


@dataclass(frozen=True)
class LotCompleteness:
    checks: list[FieldCheck]

    @property
    def known(self) -> int:
        return sum(1 for c in self.checks if c.status == KNOWN)

    @property
    def applicable(self) -> int:
        return sum(1 for c in self.checks if c.status != NOT_APPLICABLE)

    @property
    def score(self) -> float | None:
        return self.known / self.applicable if self.applicable else None


def lot_completeness(lot: Observation) -> LotCompleteness:
    """Which of the key facts the record has. A sale price only applies to sold lots."""

    def check(label: str, known: bool, note: str = "") -> FieldCheck:
        return FieldCheck(label, KNOWN if known else MISSING, note)

    sold = lot.status in (ResultStatus.SOLD, ResultStatus.SOLD_AFTER_SALE)
    if lot.status in (ResultStatus.NOT_SOLD, ResultStatus.WITHDRAWN):
        price = FieldCheck("Verkoopprijs", NOT_APPLICABLE, "het lot werd niet verkocht")
    elif lot.status is ResultStatus.FOR_SALE:
        price = FieldCheck("Verkoopprijs", NOT_APPLICABLE, "staat nog te koop")
    elif sold:
        price = check("Verkoopprijs", lot.price_amount_minor is not None)
    else:
        price = check("Verkoopprijs", False, "het resultaat is niet bekend")
    history = any(
        (
            lot.number_of_owners is not None,
            bool(lot.provenance_notes),
            bool(lot.documentation_notes),
        )
    )
    return LotCompleteness(
        [
            price,
            check(
                "Schatting",
                lot.estimate_low_minor is not None or lot.estimate_high_minor is not None,
            ),
            check("Kilometerstand", lot.mileage_value is not None),
            check("Matching numbers", lot.matching_numbers is not TriState.UNKNOWN),
            check("Restauratiestatus", lot.restoration_status is not RestorationStatus.UNKNOWN),
            check("Historiek", history, "eigenaars, herkomst of documentatie"),
        ]
    )


# --------------------------------------------------------------------------- comparables


def _model_key(row: LotRow) -> tuple[str, str]:
    return row.make.casefold(), row.model.casefold()


@dataclass(frozen=True)
class Comparables:
    this: LotRow
    lots: list[LotRow]  # same make and model, this lot excluded
    plotted: list[LotRow]  # sold with a price in this lot's currency (this lot included)
    other_currency: list[LotRow]  # sold with a price, but in another currency

    @property
    def can_plot(self) -> bool:
        """A dot plot needs two prices on the same scale, at least one of another lot."""
        return len(self.plotted) >= 2 and any(r.id != self.this.id for r in self.plotted)


def comparables(row: LotRow, rows: Sequence[LotRow]) -> Comparables:
    """Other lots of the same make and model (case-insensitive), oldest model year first.

    Only prices in this lot's own currency are plotted together; no FX is applied.
    """
    same = [r for r in rows if r.id != row.id and _model_key(r) == _model_key(row)]
    same.sort(key=lambda r: (r.variant != row.variant, r.year or 0, r.id))
    priced = [r for r in [row, *same] if r.is_sold and r.price_minor is not None]
    plotted = [r for r in priced if r.currency == row.currency]
    other = [r for r in priced if r.currency != row.currency]
    return Comparables(this=row, lots=same, plotted=plotted, other_currency=other)


# --------------------------------------------------------------------------- timeline


@dataclass(frozen=True)
class TimelineEvent:
    when: dt.date  # for ordering only
    label: str  # what the date shows, e.g. "1973" or "12 apr. 2025"
    title: str
    note: str = ""


def timeline_events(lot: Observation, raw: RawDocument | None) -> list[TimelineEvent]:
    """Only dates that are in the data: model year, first registration, sale, import."""
    events: list[TimelineEvent] = []
    if lot.model_year:
        events.append(TimelineEvent(dt.date(lot.model_year, 1, 1), str(lot.model_year), "Bouwjaar"))
    if lot.first_registration_year and lot.first_registration_year != lot.model_year:
        events.append(
            TimelineEvent(
                dt.date(lot.first_registration_year, 1, 2),
                str(lot.first_registration_year),
                "Eerste inschrijving",
            )
        )
    if lot.event_date:
        title = {
            ResultStatus.SOLD: "Verkocht op veiling",
            ResultStatus.NOT_SOLD: "Geveild, niet verkocht",
            ResultStatus.WITHDRAWN: "Veiling (ingetrokken voor de verkoop)",
            ResultStatus.SOLD_AFTER_SALE: "Veiling (nadien verkocht, datum niet vermeld)",
        }.get(lot.status, "Veiling")
        events.append(
            TimelineEvent(lot.event_date, nl.short_date(lot.event_date), title, lot.sale_name or "")
        )
    if raw is not None and raw.fetched_at is not None:
        day = raw.fetched_at.date()
        events.append(TimelineEvent(day, nl.short_date(day), "Opgenomen in APEX Market Reader"))
    return sorted(events, key=lambda e: e.when)


def money_range(low: int | None, high: int | None, currency: str | None) -> str:
    """``€ 550.000 tot € 650.000``; one bound alone is labelled; empty if neither."""
    if low is not None and high is not None:
        return f"{nl.money(low, currency)} tot {nl.money(high, currency)}"
    if low is not None:
        return f"vanaf {nl.money(low, currency)}"
    if high is not None:
        return f"tot {nl.money(high, currency)}"
    return ""
