"""Idempotent reference seed: placeholder sources and an example taxonomy branch.

Run with ``apex-mr seed``. Rows are matched on their natural keys (source name, taxonomy
key) and only inserted when missing, so running it again changes nothing and never
overwrites edits made since.

The sources are placeholders, not real companies: each states how it would be accessed,
and ``terms_checked_at`` / ``robots_checked_at`` stay NULL until someone has actually
read that source's terms and robots.txt. No prices are seeded.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.enums import AccessMethod, SourceType, TaxonomyLevel
from apex_market_reader.models import Source, TaxonomyNode

PLACEHOLDER_NOTE = (
    "Placeholder (fictitious). Replace with a real source once its terms are checked."
)

PLACEHOLDER_SOURCES: tuple[tuple[str, SourceType, AccessMethod], ...] = (
    ("Placeholder auction house", SourceType.AUCTION_HOUSE, AccessMethod.PUBLIC_PAGE),
    ("Placeholder online auction", SourceType.ONLINE_AUCTION, AccessMethod.PUBLIC_PAGE),
    ("Placeholder marketplace", SourceType.MARKETPLACE, AccessMethod.LICENSED_API),
    ("Placeholder dealer", SourceType.DEALER, AccessMethod.PUBLIC_PAGE),
    ("Placeholder register", SourceType.REGISTER, AccessMethod.OPEN_DATA),
    ("Placeholder price index", SourceType.INDEX, AccessMethod.LICENSED_API),
    ("APEX internal", SourceType.APEX_INTERNAL, AccessMethod.MANUAL),
)


@dataclass(frozen=True)
class SeedNode:
    key: str  # stable slug path; the last part is this node's own slug
    level: TaxonomyLevel
    name: str
    aliases: tuple[str, ...] = ()


# Porsche > 911 > G-series > Carrera 3.2 > Coupé. Production years, units and engine are
# left empty here rather than filled from memory; they belong to a sourced import.
TAXONOMY: tuple[SeedNode, ...] = (
    SeedNode("porsche", TaxonomyLevel.MAKE, "Porsche"),
    SeedNode("porsche/911", TaxonomyLevel.MODEL, "911"),
    SeedNode("porsche/911/g-series", TaxonomyLevel.GENERATION, "G-series", ("G-model",)),
    SeedNode(
        "porsche/911/g-series/carrera-3-2", TaxonomyLevel.VARIANT, "Carrera 3.2", ("3.2 Carrera",)
    ),
    SeedNode("porsche/911/g-series/carrera-3-2/coupe", TaxonomyLevel.TRIM, "Coupé", ("Coupe",)),
)


@dataclass
class SeedSummary:
    sources_created: int = 0
    sources_existing: int = 0
    taxonomy_created: int = 0
    taxonomy_existing: int = 0


def seed(session: Session) -> SeedSummary:
    """Insert missing seed rows and commit. Safe to run any number of times."""
    summary = SeedSummary()
    for name, source_type, access in PLACEHOLDER_SOURCES:
        if session.scalar(select(Source.id).where(Source.name == name)) is not None:
            summary.sources_existing += 1
            continue
        session.add(
            Source(name=name, type=source_type, access_method=access, notes=PLACEHOLDER_NOTE)
        )
        summary.sources_created += 1

    ids: dict[str, int] = {}
    for node in TAXONOMY:
        existing = session.scalar(select(TaxonomyNode).where(TaxonomyNode.key == node.key))
        if existing is not None:
            ids[node.key] = existing.id
            summary.taxonomy_existing += 1
            continue
        parent_key = node.key.rpartition("/")[0]
        row = TaxonomyNode(
            key=node.key,
            level=node.level,
            name=node.name,
            aliases=list(node.aliases),
            parent_id=ids[parent_key] if parent_key else None,
        )
        session.add(row)
        session.flush()
        ids[node.key] = row.id
        summary.taxonomy_created += 1
    session.commit()
    return summary
