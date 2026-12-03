"""The reference seed is idempotent and carries no prices or checked terms."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.enums import AccessMethod, SourceType, TaxonomyLevel
from apex_market_reader.models import Observation, Source, TaxonomyNode
from apex_market_reader.seed import PLACEHOLDER_SOURCES, TAXONOMY, seed


def _counts(session: Session) -> tuple[int, int, int]:
    return tuple(  # type: ignore[return-value]
        session.scalar(select(func.count()).select_from(m)) or 0
        for m in (Source, TaxonomyNode, Observation)
    )


def test_seed_twice_changes_nothing(session: Session) -> None:
    first = seed(session)
    assert (first.sources_created, first.taxonomy_created) == (7, 5)
    after_first = _counts(session)
    assert after_first == (len(PLACEHOLDER_SOURCES), len(TAXONOMY), 0)  # no prices

    second = seed(session)
    assert (second.sources_created, second.taxonomy_created) == (0, 0)
    assert (second.sources_existing, second.taxonomy_existing) == (7, 5)
    assert _counts(session) == after_first


def test_seed_sources_are_marked_and_unchecked(session: Session) -> None:
    seed(session)
    sources = session.scalars(select(Source)).all()
    assert {s.type for s in sources} == set(SourceType)  # one placeholder per type
    assert all(s.terms_checked_at is None and s.robots_checked_at is None for s in sources)
    assert all(isinstance(s.access_method, AccessMethod) for s in sources)
    assert all("fictitious" in (s.notes or "") for s in sources if s.name != "APEX internal")


def test_seed_taxonomy_chain(session: Session) -> None:
    seed(session)
    trim = session.scalar(
        select(TaxonomyNode).where(TaxonomyNode.key == "porsche/911/g-series/carrera-3-2/coupe")
    )
    assert trim is not None
    chain = []
    node: TaxonomyNode | None = trim
    while node is not None:
        chain.append((node.level, node.name))
        node = node.parent
    assert chain[::-1] == [
        (TaxonomyLevel.MAKE, "Porsche"),
        (TaxonomyLevel.MODEL, "911"),
        (TaxonomyLevel.GENERATION, "G-series"),
        (TaxonomyLevel.VARIANT, "Carrera 3.2"),
        (TaxonomyLevel.TRIM, "Coupé"),
    ]


def test_seed_keeps_existing_edits(session: Session) -> None:
    seed(session)
    make = session.scalar(select(TaxonomyNode).where(TaxonomyNode.key == "porsche"))
    assert make is not None
    make.aliases = ["Porsche AG"]
    session.commit()
    seed(session)
    session.refresh(make)
    assert make.aliases == ["Porsche AG"]


def test_seed_cli(session: Session, test_database_url: str, capsys) -> None:
    assert main(["--database-url", test_database_url, "seed"]) == 0
    assert main(["--database-url", test_database_url, "seed"]) == 0
    out = capsys.readouterr().out
    assert "7 created, 0 existing" in out
    assert "0 created, 7 existing" in out
    assert _counts(session)[:2] == (7, 5)
