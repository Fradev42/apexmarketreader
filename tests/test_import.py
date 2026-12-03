from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_market_reader.cli import main
from apex_market_reader.enums import (
    AccessMethod,
    Channel,
    MileageQualifier,
    MileageUnit,
    NormalisationStatus,
    PriceType,
    RestorationStatus,
    ResultStatus,
    SourceType,
    TriState,
)
from apex_market_reader.importer import (
    PARSER_VERSION,
    ImportFileError,
    import_csv,
    read_csv_rows,
    renormalise,
)
from apex_market_reader.models import Observation, PriceChange, RawDocument, Source
from tests.conftest import SAMPLE_CSV

SOURCE = "Sample (fictitious)"
VALID_ROWS = 31
INVALID_ROWS = 2


def _count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def test_sample_fixture_import(session: Session) -> None:
    summary = import_csv(session, SAMPLE_CSV, SOURCE)

    assert summary.imported == VALID_ROWS
    assert summary.duplicates == 0
    assert summary.failed == INVALID_ROWS
    assert [f.row for f in summary.failures] == [19, 20]  # physical line numbers
    assert "cannot read an amount" in summary.failures[0].reason
    assert "unknown currency 'XYZ'" in summary.failures[1].reason

    # every row is kept raw, including the invalid ones
    assert _count(session, RawDocument) == VALID_ROWS + INVALID_ROWS
    assert _count(session, Observation) == VALID_ROWS
    failed = session.scalars(
        select(RawDocument).where(RawDocument.normalisation_status == NormalisationStatus.FAILED)
    ).all()
    assert len(failed) == INVALID_ROWS
    assert all(r.normalisation_error for r in failed)
    assert failed[0].origin == "sample_auction_results.csv:row 19"


def test_raw_payload_is_unchanged(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)
    _, rows = read_csv_rows(SAMPLE_CSV)
    first_row = next(rows)[1]
    raw = session.scalars(select(RawDocument).order_by(RawDocument.id)).first()
    assert raw is not None
    assert raw.content == first_row
    assert raw.content["result_price"] == "€ 621.000"


def test_normalised_values(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)

    def lot(source_record_id: str) -> Observation:
        rec = session.scalar(
            select(Observation).where(Observation.lot_or_listing_id == source_record_id)
        )
        assert rec is not None
        return rec

    rs = lot("FX-0001")
    assert (rs.make, rs.model, rs.variant) == ("Porsche", "911", "Carrera RS 2.7 Touring")
    assert (rs.currency, rs.price_amount_minor) == ("EUR", 62_100_000)
    assert rs.buyer_premium_included is True
    assert rs.price_all_in_eur_minor is None  # FX conversion comes later

    pagoda = lot("FX-0002")
    assert pagoda.make == "Mercedes-Benz"
    assert (pagoda.mileage_value, pagoda.mileage_unit) == (61_200, MileageUnit.MI)
    assert pagoda.mileage_qualifier is MileageQualifier.BELIEVED
    assert pagoda.buyer_premium_included is False
    assert pagoda.country == "GB"

    assert lot("FX-0003").status is ResultStatus.NOT_SOLD
    assert lot("FX-0003").price_amount_minor is None
    assert lot("FX-0004").status is ResultStatus.WITHDRAWN
    assert lot("FX-0005").status is ResultStatus.SOLD_AFTER_SALE
    assert lot("FX-0006").chassis_number is None
    assert lot("FX-0006").restoration_status is RestorationStatus.RESTOMOD
    assert lot("FX-0007").matching_numbers is TriState.NO
    assert lot("FX-0009").first_registration_year == 1967
    assert lot("FX-0014").status is ResultStatus.UNKNOWN

    currencies = set(session.scalars(select(Observation.currency)))
    assert {"EUR", "GBP", "USD", "CHF"} <= currencies


def test_import_is_idempotent(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)
    second = import_csv(session, SAMPLE_CSV, SOURCE)

    assert second.imported == 0
    assert second.failed == 0
    assert second.duplicates == VALID_ROWS + INVALID_ROWS
    assert _count(session, RawDocument) == VALID_ROWS + INVALID_ROWS
    assert _count(session, Observation) == VALID_ROWS
    assert _count(session, Source) == 1


def test_same_file_into_another_source_is_a_duplicate(session: Session) -> None:
    # content_hash is unique across sources: the same evidence is stored once.
    import_csv(session, SAMPLE_CSV, SOURCE)
    other = import_csv(session, SAMPLE_CSV, "Another source (fictitious)")
    assert (other.imported, other.duplicates) == (0, VALID_ROWS + INVALID_ROWS)
    assert _count(session, RawDocument) == VALID_ROWS + INVALID_ROWS
    assert _count(session, Observation) == VALID_ROWS


def test_duplicate_rows_within_one_file(session: Session, tmp_path: Path) -> None:
    lines = SAMPLE_CSV.read_text(encoding="utf-8").splitlines()
    header, first = lines[2], lines[3]
    path = tmp_path / "dupes.csv"
    path.write_text("\n".join([header, first, first, ""]), encoding="utf-8")

    summary = import_csv(session, path, SOURCE)
    assert (summary.imported, summary.duplicates) == (1, 1)


def test_malformed_row_is_kept_raw_and_reported(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text(
        "auction_house,make,model\nHouse (fictitious),Ferrari,Dino\nonly,two\n",
        encoding="utf-8",
    )
    summary = import_csv(session, path, SOURCE)
    assert summary.imported == 1
    assert summary.failures[0].row == 3
    assert "wrong number of columns" in summary.failures[0].reason
    assert _count(session, RawDocument) == 2


def test_missing_required_column_aborts_file(session: Session, tmp_path: Path) -> None:
    path = tmp_path / "nomodel.csv"
    path.write_text("make\nFerrari\n", encoding="utf-8")
    with pytest.raises(ImportFileError, match="missing required column"):
        import_csv(session, path, SOURCE)


def test_cli_import(
    session: Session, test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["--database-url", test_database_url, "import-csv", str(SAMPLE_CSV), "--source", SOURCE]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "imported:              31" in out
    assert "failed validation:     2" in out
    assert "row 19:" in out

    assert main(args) == 0
    out = capsys.readouterr().out
    assert "skipped as duplicate:  33" in out

    assert main([*args, "--strict"]) == 0  # nothing new fails on a re-run


def _listing_csv(path: Path, price: str, mileage: str = "50000 km") -> Path:
    path.write_text(
        "record_type,source_record_id,make,model,currency,result_status,result_price,mileage\n"
        f"listing,AD-1,Lancia,Fulvia,EUR,unknown,{price},{mileage}\n",
        encoding="utf-8",
    )
    return path


def test_a_later_sighting_updates_the_observation(session: Session, tmp_path: Path) -> None:
    import_csv(session, _listing_csv(tmp_path / "day1.csv", "30000"), SOURCE)
    first = session.scalar(select(Observation))
    assert first is not None
    assert (first.price_type, first.channel) == (PriceType.ASKING, None)
    seen = first.first_seen_at

    import_csv(session, _listing_csv(tmp_path / "day2.csv", "27500"), SOURCE)
    assert _count(session, RawDocument) == 2  # both sightings are kept raw
    assert _count(session, Observation) == 1  # one observation per (source, listing id)
    obs = session.scalar(select(Observation))
    assert obs is not None
    session.refresh(obs)
    assert obs.price_amount_minor == 27_500_00
    assert obs.first_seen_at == seen <= obs.last_seen_at
    changes = session.scalars(select(PriceChange)).all()
    assert [(c.old_amount_minor, c.new_amount_minor) for c in changes] == [(30_000_00, 27_500_00)]

    # Re-normalising replays both documents in order and adds nothing new.
    summary = renormalise(session, SOURCE)
    assert (summary.processed, summary.failed) == (2, 0)
    assert _count(session, Observation) == 1
    assert _count(session, PriceChange) == 1
    session.refresh(obs)
    assert obs.price_amount_minor == 27_500_00


def test_import_records_provenance(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, SOURCE)
    source = session.scalar(select(Source))
    assert source is not None
    assert (source.type, source.access_method) == (SourceType.APEX_INTERNAL, AccessMethod.MANUAL)
    assert source.terms_checked_at is None
    raw = session.scalars(select(RawDocument)).first()
    assert raw is not None
    assert (raw.content_type, raw.parser_version_applied) == ("text/csv", PARSER_VERSION)
    rs = session.scalar(select(Observation).where(Observation.lot_or_listing_id == "FX-0001"))
    assert rs is not None
    assert (rs.channel, rs.price_type) == (Channel.AUCTION, PriceType.HAMMER_INCL_PREMIUM)
    assert rs.first_seen_at == rs.last_seen_at == raw.fetched_at
