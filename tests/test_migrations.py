"""Migrations: empty database up and down, data carried across 0002, and the migrated
schema matches the ORM models constraint for constraint."""

import re
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, text

from apex_market_reader.models import Base
from tests.conftest import ROOT

NEW_TABLES = {
    "sources",
    "raw_documents",
    "taxonomy_nodes",
    "vehicles",
    "observations",
    "observation_attributes",
    "price_changes",
    "fx_rates",
    "cpi_index",
    "clients",
    "holdings",
    "holding_valuations",
    "holding_images",
    "holding_advice",
    "ingest_runs",
    "vehicle_valuations",
    "fx_fetches",
    "price_index",
    "vehicle_decodes",
    "valuation_decisions",
    "price_index_fetches",
}
HASH_A, HASH_B = "a" * 64, "b" * 64


@pytest.fixture
def cfg(engine: Engine, test_database_url: str) -> Iterator[Config]:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = test_database_url
    yield config
    command.upgrade(config, "head")  # leave the shared test database at head


def _tables(conn: Connection) -> set[str]:
    rows = conn.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
    return set(rows) - {"alembic_version"}


def test_upgrade_and_downgrade_an_empty_database(cfg: Config, engine: Engine) -> None:
    command.downgrade(cfg, "base")
    with engine.connect() as conn:
        assert _tables(conn) == set()
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        assert _tables(conn) == NEW_TABLES
    command.downgrade(cfg, "0001")
    with engine.connect() as conn:
        assert _tables(conn) == {"sources", "raw_records", "vehicle_records"}
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


def test_data_is_carried_across_0002(cfg: Config, engine: Engine) -> None:
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "0001")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO sources (id, name, type) VALUES (1, 'Old (fictitious)', 'manual'),"
                " (2, 'Classifieds (fictitious)', 'classifieds')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO raw_records (id, source_id, record_type, payload, content_hash) "
                "VALUES (1, 1, 'auction_lot', '{\"make\": \"Ferrari\"}', :a),"
                " (2, 2, 'listing', '{\"make\": \"Lancia\"}', :b)"
            ),
            {"a": HASH_A, "b": HASH_B},
        )
        conn.execute(
            text(
                "INSERT INTO vehicle_records (raw_record_id, source_id, record_type, "
                "source_record_id, auction_house, make, model, result_status, currency, "
                "result_price_minor, price_includes_premium, sale_country) VALUES "
                "(1, 1, 'auction_lot', 'L-1', 'House (fictitious)', 'Ferrari', 'Dino', 'sold',"
                " 'EUR', 100, 'yes', 'BE'),"
                "(2, 2, 'listing', 'A-1', NULL, 'Lancia', 'Fulvia', 'unknown', 'EUR', 50,"
                " 'unknown', NULL)"
            )
        )

    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        sources = dict(conn.execute(text("SELECT name, type FROM sources")).all())
        assert sources == {
            "Old (fictitious)": "apex_internal",
            "Classifieds (fictitious)": "marketplace",
        }
        rows = conn.execute(
            text(
                "SELECT lot_or_listing_id, venue, status, price_amount_minor, "
                "buyer_premium_included, price_type, channel, country, "
                "first_seen_at = (SELECT fetched_at FROM raw_documents r "
                "WHERE r.id = o.raw_document_id) FROM observations o ORDER BY id"
            )
        ).all()
        assert [tuple(r) for r in rows] == [
            ("L-1", "House (fictitious)", "sold", 100, True, "hammer_incl_premium", "auction",
             "BE", True),
            ("A-1", None, "unknown", 50, None, "asking", None, None, True),
        ]  # fmt: skip
        assert conn.scalar(text("SELECT content ->> 'make' FROM raw_documents WHERE id = 1")) == (
            "Ferrari"
        )

    with engine.begin() as conn:  # values the old schema cannot hold are mapped back
        conn.execute(text("UPDATE observations SET status = 'for_sale' WHERE id = 2"))
        conn.execute(text("UPDATE sources SET type = 'register' WHERE id = 2"))
    command.downgrade(cfg, "0001")
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT source_record_id, result_status, price_includes_premium "
                "FROM vehicle_records ORDER BY id"
            )
        ).all()
        assert [tuple(r) for r in rows] == [("L-1", "sold", "yes"), ("A-1", "unknown", "unknown")]
        types = set(conn.scalars(text("SELECT type FROM sources")))
        assert types == {"manual"}
        assert conn.scalar(text("SELECT payload ->> 'make' FROM raw_records WHERE id = 2")) == (
            "Lancia"
        )


def test_upgrade_refuses_hashes_shared_across_sources(cfg: Config, engine: Engine) -> None:
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "0001")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO sources (id, name, type) VALUES (1, 'a', 'manual')"))
        conn.execute(text("INSERT INTO sources (id, name, type) VALUES (2, 'b', 'manual')"))
        conn.execute(
            text(
                "INSERT INTO raw_records (source_id, record_type, payload, content_hash) "
                "VALUES (1, 'auction_lot', '{}', :a), (2, 'auction_lot', '{}', :a)"
            ),
            {"a": HASH_A},
        )
    with pytest.raises(RuntimeError, match="share a content hash"):
        command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")


def _schema_shape(
    conn: Connection, schema: str
) -> tuple[set[tuple[str, ...]], set[str], set[tuple[str, ...]]]:
    constraints = conn.execute(
        text(
            "SELECT c.relname, k.conname, pg_get_constraintdef(k.oid) FROM pg_constraint k "
            "JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND c.relname <> 'alembic_version'"
        ),
        {"s": schema},
    ).all()
    indexes = conn.scalars(
        text(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = :s "
            "AND tablename <> 'alembic_version'"
        ),
        {"s": schema},
    ).all()
    columns = conn.execute(
        text(
            "SELECT table_name, column_name, data_type, is_nullable, "
            "coalesce(character_maximum_length, numeric_precision, 0)::text "
            "FROM information_schema.columns WHERE table_schema = :s "
            "AND table_name <> 'alembic_version'"
        ),
        {"s": schema},
    ).all()
    strip = re.compile(rf"\b{schema}\.")
    return (
        {tuple(strip.sub("", str(v)) for v in row) for row in constraints},
        {strip.sub("", i) for i in indexes},
        {tuple(row) for row in columns},
    )


def test_migrated_schema_matches_the_models(engine: Engine, cfg: Config) -> None:
    """Every constraint and index the models declare exists after ``upgrade head``,
    with the same name and definition (alembic check does not compare CHECKs)."""
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS model_check CASCADE"))
        conn.execute(text("CREATE SCHEMA model_check"))
        Base.metadata.create_all(conn.execution_options(schema_translate_map={None: "model_check"}))
    try:
        with engine.connect() as conn:
            migrated = _schema_shape(conn, "public")
            modelled = _schema_shape(conn, "model_check")
        assert len(modelled[0]) > 50 and len(modelled[1]) > 10  # the check is not vacuous
        assert migrated[0] == modelled[0]
        assert migrated[1] == modelled[1]
        assert migrated[2] == modelled[2]
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS model_check CASCADE"))
