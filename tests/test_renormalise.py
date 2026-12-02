from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.enums import NormalisationStatus, ResultStatus
from apex_market_reader.importer import import_csv, renormalise
from apex_market_reader.models import RawRecord, VehicleRecord
from apex_market_reader.normalise import aliases, parsing
from tests.conftest import SAMPLE_CSV

SOURCE = "Sample (fictitious)"


def _count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def _snapshot(session: Session) -> dict[int, dict[str, object]]:
    rows = session.scalars(select(VehicleRecord)).all()
    skip = {"id", "created_at", "updated_at"}
    names = [col.name for col in VehicleRecord.__table__.columns if col.name not in skip]
    return {r.raw_record_id: {name: getattr(r, name) for name in names} for r in rows}


def test_renormalise_rebuilds_same_records(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)
    before = _snapshot(session)
    raw_before = {r.id: r.payload for r in session.scalars(select(RawRecord))}

    summary = renormalise(session, SOURCE)

    assert summary.processed == 33
    assert summary.created == 0
    assert summary.updated == 31
    assert summary.failed == 2
    session.expire_all()
    assert _snapshot(session) == before
    assert {r.id: r.payload for r in session.scalars(select(RawRecord))} == raw_before


def test_renormalise_recreates_deleted_records(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)
    before = _snapshot(session)
    session.execute(VehicleRecord.__table__.delete())
    session.commit()

    summary = renormalise(session, SOURCE)

    assert summary.created == 31
    session.expire_all()
    assert _snapshot(session) == before


def test_renormalise_applies_improved_parsing(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)
    # Simulate an improved alias map shipped after the import.
    monkeypatch.setitem(aliases._CANONICAL_BY_KEY, "porsche", "Porsche AG (test alias)")

    renormalise(session, SOURCE)

    makes = set(session.scalars(select(VehicleRecord.make)))
    assert "Porsche AG (test alias)" in makes
    assert "Porsche" not in makes


def test_renormalise_fixes_previously_failed_rows(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "hammered.csv"
    path.write_text(
        "auction_house,make,model,result_status\nHouse (fictitious),Ferrari,Dino,hammered\n",
        encoding="utf-8",
    )
    first = import_csv(session, path, SOURCE)
    assert first.failed == 1
    assert _count(session, VehicleRecord) == 0

    # A later parser release learns the word; the stored raw row is re-used as is.
    monkeypatch.setitem(parsing._STATUS_WORDS, "hammered", ResultStatus.SOLD)
    summary = renormalise(session, SOURCE)

    assert (summary.created, summary.failed) == (1, 0)
    rec = session.scalar(select(VehicleRecord))
    assert rec is not None
    assert rec.result_status is ResultStatus.SOLD
    raw = session.scalar(select(RawRecord))
    assert raw is not None
    assert raw.normalisation_status is NormalisationStatus.OK
    assert raw.normalisation_error is None


def test_failed_renormalise_keeps_previous_record(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)
    before = _snapshot(session)
    # A stricter parser now rejects every EUR row.
    monkeypatch.delitem(parsing.CURRENCY_EXPONENTS, "EUR")

    summary = renormalise(session, SOURCE)

    assert summary.failed == 2 + 13  # the two bad rows + thirteen EUR lots
    assert any(f.row == 4 for f in summary.failures)
    session.expire_all()
    assert _snapshot(session) == before  # previous normalised versions kept
    eur_raw = session.scalars(
        select(RawRecord).where(RawRecord.normalisation_status == NormalisationStatus.FAILED)
    ).all()
    assert len(eur_raw) == 15


def test_renormalise_unknown_source(session: Session) -> None:
    with pytest.raises(LookupError):
        renormalise(session, "No such source")
