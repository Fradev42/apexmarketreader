"""Align the schema with the data concept.

Extends the first schema instead of duplicating it:

* ``sources``: new type vocabulary, access_method, terms/robots check dates, licence notes.
* ``raw_records`` -> ``raw_documents``: payload -> content (JSONB), imported_at ->
  fetched_at; adds url, http_status, content_type, content_text and
  parser_version_applied. content_hash becomes unique across sources.
* ``vehicle_records`` -> ``observations``: auction_house -> venue, source_record_id ->
  lot_or_listing_id (unique per source), sale_date -> event_date, sale_country ->
  country, result_status -> status (+ for_sale), result_price_minor ->
  price_amount_minor, price_includes_premium (yes/no/unknown) -> buyer_premium_included
  (true/false/NULL), result_price_eur_minor -> price_all_in_eur_minor, fx_converted_at ->
  price_normalised_at; adds channel, vehicle_id, first/last_seen_at, price_type,
  reserve_status, counts, mileage_tmu and price_real_eur_minor.
* New: taxonomy_nodes, vehicles, observation_attributes, price_changes, fx_rates,
  cpi_index.

Data is carried over in both directions. Downgrading maps values that the old
vocabularies cannot hold to their nearest old value (listed in ``downgrade``).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _enum_check(table: str, name: str, column: str, values: Sequence[str]) -> None:
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, _in(column, values))


def _rename_constraint(table: str, old: str, new: str) -> None:
    op.execute(f"ALTER TABLE {table} RENAME CONSTRAINT {old} TO {new}")


def _rename_index(old: str, new: str) -> None:
    op.execute(f"ALTER INDEX {old} RENAME TO {new}")


SOURCE_TYPES = (
    "auction_house",
    "online_auction",
    "marketplace",
    "dealer",
    "register",
    "index",
    "apex_internal",
)
OLD_SOURCE_TYPES = ("auction_house", "classifieds", "dealer", "manual")
ACCESS_METHODS = ("licensed_api", "public_page", "open_data", "manual")
RECORD_TYPES = ("auction_lot", "listing", "private_sale")
OLD_RECORD_TYPES = ("auction_lot", "listing")
CHANNELS = ("auction", "dealer", "private")
STATUSES = ("sold", "not_sold", "for_sale", "withdrawn", "sold_after_sale", "unknown")
OLD_STATUSES = ("sold", "not_sold", "withdrawn", "sold_after_sale", "unknown")
PRICE_TYPES = ("hammer", "hammer_incl_premium", "asking", "high_bid", "private_reported")
RESERVE_STATUSES = ("no_reserve", "reserve_met", "reserve_not_met")
TAXONOMY_LEVELS = ("make", "model", "generation", "variant", "trim")
ATTRIBUTE_KEYS = (
    "matching_numbers",
    "original_paint",
    "restored",
    "restoration_year",
    "restoration_by",
    "restoration_level",
    "modified",
    "engine_swap",
    "documented_history",
    "owners_count",
    "certificate",
    "race_history",
    "condition_class",
)
ATTRIBUTE_METHODS = ("structured_field", "text_extraction_llm", "manual_inspection")
ASSESSORS = ("source", "apex", "third_party")
STEERING = ("lhd", "rhd", "unknown")
TRANSMISSION = ("manual", "automatic", "semi_automatic", "unknown")


def upgrade() -> None:
    # ------------------------------------------------------------------ sources
    op.drop_constraint(op.f("ck_sources_source_type"), "sources", type_="check")
    op.execute("UPDATE sources SET type = 'marketplace' WHERE type = 'classifieds'")
    op.execute("UPDATE sources SET type = 'apex_internal' WHERE type = 'manual'")
    _enum_check("sources", "source_type", "type", SOURCE_TYPES)
    op.add_column(
        "sources",
        sa.Column("access_method", sa.String(32), nullable=False, server_default="manual"),
    )
    _enum_check("sources", "access_method", "access_method", ACCESS_METHODS)
    op.add_column("sources", sa.Column("terms_checked_at", sa.DateTime(timezone=True)))
    op.add_column("sources", sa.Column("robots_checked_at", sa.DateTime(timezone=True)))
    op.add_column("sources", sa.Column("licence_notes", sa.Text()))

    # ------------------------------------------------------------------ raw_documents
    dupes = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT content_hash FROM raw_records "
            "GROUP BY content_hash HAVING count(*) > 1) d"
        )
    )
    if dupes:
        raise RuntimeError(
            f"{dupes} raw record(s) share a content hash across sources; content_hash is "
            "unique from this revision on. Remove the duplicate copies first."
        )
    op.rename_table("raw_records", "raw_documents")
    op.execute("ALTER SEQUENCE raw_records_id_seq RENAME TO raw_documents_id_seq")
    _rename_constraint("raw_documents", "pk_raw_records", "pk_raw_documents")
    _rename_constraint(
        "raw_documents", "fk_raw_records_source_id_sources", "fk_raw_documents_source_id_sources"
    )
    _rename_constraint(
        "raw_documents",
        op.f("ck_raw_records_normalisation_status"),
        op.f("ck_raw_documents_normalisation_status"),
    )
    op.drop_constraint(op.f("ck_raw_records_record_type"), "raw_documents", type_="check")
    _enum_check("raw_documents", "record_type", "record_type", RECORD_TYPES)
    op.drop_constraint("uq_raw_records_source_id_content_hash", "raw_documents", type_="unique")
    op.create_unique_constraint("uq_raw_documents_content_hash", "raw_documents", ["content_hash"])
    op.create_index("ix_raw_documents_source_id", "raw_documents", ["source_id"])
    op.alter_column("raw_documents", "payload", new_column_name="content", nullable=True)
    op.alter_column("raw_documents", "imported_at", new_column_name="fetched_at")
    op.add_column("raw_documents", sa.Column("url", sa.Text()))
    op.add_column("raw_documents", sa.Column("http_status", sa.SmallInteger()))
    op.add_column("raw_documents", sa.Column("content_type", sa.String(100)))
    op.add_column("raw_documents", sa.Column("content_text", sa.Text()))
    op.add_column("raw_documents", sa.Column("parser_version_applied", sa.String(40)))
    op.create_check_constraint(
        op.f("ck_raw_documents_has_content"),
        "raw_documents",
        "content IS NOT NULL OR content_text IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_raw_documents_content_hash_sha256"),
        "raw_documents",
        "content_hash ~ '^[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        op.f("ck_raw_documents_http_status_range"),
        "raw_documents",
        "http_status IS NULL OR http_status BETWEEN 100 AND 599",
    )

    # ------------------------------------------------------------------ taxonomy & vehicles
    op.create_table(
        "taxonomy_nodes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Integer()),
        sa.Column("level", sa.String(32), nullable=False),
        sa.Column("key", sa.String(300), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column(
            "aliases",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("production_start", sa.SmallInteger()),
        sa.Column("production_end", sa.SmallInteger()),
        sa.Column("units_produced", sa.Integer()),
        sa.Column("engine", sa.String(150)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(_in("level", TAXONOMY_LEVELS), name=op.f("ck_taxonomy_nodes_level")),
        sa.CheckConstraint(
            "(level = 'make') = (parent_id IS NULL)", name=op.f("ck_taxonomy_nodes_make_is_root")
        ),
        sa.CheckConstraint(
            "key ~ '^[a-z0-9-]+(/[a-z0-9-]+)*$'", name=op.f("ck_taxonomy_nodes_key_format")
        ),
        sa.CheckConstraint(
            "production_start IS NULL OR production_end IS NULL "
            "OR production_start <= production_end",
            name=op.f("ck_taxonomy_nodes_production_order"),
        ),
        sa.CheckConstraint(
            "units_produced IS NULL OR units_produced >= 0",
            name=op.f("ck_taxonomy_nodes_units_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["taxonomy_nodes.id"],
            name="fk_taxonomy_nodes_parent_id_taxonomy_nodes",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_taxonomy_nodes"),
        sa.UniqueConstraint("key", name="uq_taxonomy_nodes_key"),
        sa.UniqueConstraint(
            "parent_id",
            "name",
            name="uq_taxonomy_nodes_parent_id_name",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index("ix_taxonomy_nodes_parent_id", "taxonomy_nodes", ["parent_id"])

    op.create_table(
        "vehicles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("chassis_no", sa.String(100)),
        sa.Column("engine_no", sa.String(100)),
        sa.Column("taxonomy_node_id", sa.Integer()),
        sa.Column("build_year", sa.SmallInteger()),
        sa.Column("first_registration_date", sa.Date()),
        sa.Column("body", sa.String(100)),
        sa.Column("steering", sa.String(32), nullable=False, server_default="unknown"),
        sa.Column("transmission", sa.String(32), nullable=False, server_default="unknown"),
        sa.Column("exterior_colour", sa.String(100)),
        sa.Column("interior_colour", sa.String(100)),
        sa.Column("original_exterior_colour", sa.String(100)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "build_year IS NULL OR build_year BETWEEN 1880 AND 2100",
            name=op.f("ck_vehicles_build_year_range"),
        ),
        sa.CheckConstraint(_in("steering", STEERING), name=op.f("ck_vehicles_steering")),
        sa.CheckConstraint(
            _in("transmission", TRANSMISSION), name=op.f("ck_vehicles_transmission")
        ),
        sa.ForeignKeyConstraint(
            ["taxonomy_node_id"],
            ["taxonomy_nodes.id"],
            name="fk_vehicles_taxonomy_node_id_taxonomy_nodes",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vehicles"),
    )
    op.create_index("ix_vehicles_chassis_no", "vehicles", ["chassis_no"])
    op.create_index("ix_vehicles_taxonomy_node_id", "vehicles", ["taxonomy_node_id"])

    # ------------------------------------------------------------------ observations
    t = "observations"
    op.rename_table("vehicle_records", t)
    op.execute("ALTER SEQUENCE vehicle_records_id_seq RENAME TO observations_id_seq")
    for name in (
        "estimate_range",
        "matching_numbers",
        "mileage_has_unit",
        "mileage_non_negative",
        "mileage_qualifier",
        "mileage_unit",
        "money_has_currency",
        "owners_non_negative",
        "premium_rate_range",
        "restoration_status",
        "steering",
        "transmission",
    ):
        _rename_constraint(t, op.f(f"ck_vehicle_records_{name}"), op.f(f"ck_observations_{name}"))
    _rename_constraint(t, "pk_vehicle_records", "pk_observations")
    _rename_constraint(
        t, "fk_vehicle_records_source_id_sources", "fk_observations_source_id_sources"
    )
    _rename_constraint(
        t,
        "fk_vehicle_records_raw_record_id_raw_records",
        "fk_observations_raw_document_id_raw_documents",
    )
    _rename_constraint(t, "uq_vehicle_records_raw_record_id", "uq_observations_raw_document_id")
    _rename_index("ix_vehicle_records_make_model_variant", "ix_observations_make_model_variant")
    _rename_index("ix_vehicle_records_model_year", "ix_observations_model_year")
    _rename_index("ix_vehicle_records_sale_date", "ix_observations_event_date")
    _rename_index("ix_vehicle_records_source_id", "ix_observations_source_id")

    for old, new in (
        ("raw_record_id", "raw_document_id"),
        ("source_record_id", "lot_or_listing_id"),
        ("auction_house", "venue"),
        ("sale_date", "event_date"),
        ("sale_country", "country"),
        ("result_status", "status"),
        ("result_price_minor", "price_amount_minor"),
        ("result_price_eur_minor", "price_all_in_eur_minor"),
        ("fx_converted_at", "price_normalised_at"),
    ):
        op.alter_column(t, old, new_column_name=new)

    op.drop_constraint(op.f("ck_vehicle_records_record_type"), t, type_="check")
    _enum_check(t, "record_type", "record_type", RECORD_TYPES)
    op.drop_constraint(op.f("ck_vehicle_records_result_status"), t, type_="check")
    _enum_check(t, "status", "status", STATUSES)

    op.add_column(t, sa.Column("channel", sa.String(32)))
    op.execute("UPDATE observations SET channel = 'auction' WHERE record_type = 'auction_lot'")
    _enum_check(t, "channel", "channel", CHANNELS)

    op.add_column(t, sa.Column("buyer_premium_included", sa.Boolean()))
    op.add_column(t, sa.Column("price_type", sa.String(32)))
    op.execute(
        "UPDATE observations SET buyer_premium_included = CASE price_includes_premium "
        "WHEN 'yes' THEN true WHEN 'no' THEN false END"
    )
    op.execute(
        "UPDATE observations SET price_type = CASE "
        "WHEN price_amount_minor IS NULL THEN NULL "
        "WHEN record_type = 'auction_lot' AND buyer_premium_included THEN 'hammer_incl_premium' "
        "WHEN record_type = 'auction_lot' AND NOT buyer_premium_included THEN 'hammer' "
        "WHEN record_type = 'listing' THEN 'asking' END"
    )
    op.drop_column(t, "price_includes_premium")  # drops its CHECK constraint with it
    _enum_check(t, "price_type", "price_type", PRICE_TYPES)

    op.add_column(t, sa.Column("vehicle_id", sa.Integer()))
    op.create_foreign_key(
        "fk_observations_vehicle_id_vehicles",
        t,
        "vehicles",
        ["vehicle_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_observations_vehicle_id", t, ["vehicle_id"])
    op.add_column(
        t,
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.add_column(
        t,
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    # Existing records were seen when their raw row was imported.
    op.execute(
        "UPDATE observations o SET first_seen_at = r.fetched_at, last_seen_at = r.fetched_at "
        "FROM raw_documents r WHERE r.id = o.raw_document_id"
    )
    op.add_column(t, sa.Column("mileage_tmu", sa.Boolean()))
    op.add_column(t, sa.Column("reserve_status", sa.String(32)))
    _enum_check(t, "reserve_status", "reserve_status", RESERVE_STATUSES)
    for column in ("bid_count", "watcher_count", "view_count", "comment_count"):
        op.add_column(t, sa.Column(column, sa.Integer()))
    op.add_column(t, sa.Column("price_real_eur_minor", sa.BigInteger()))

    op.create_unique_constraint(
        "uq_observations_source_id_lot_or_listing_id", t, ["source_id", "lot_or_listing_id"]
    )
    op.create_check_constraint(
        op.f("ck_observations_amounts_non_negative"),
        t,
        "(price_amount_minor IS NULL OR price_amount_minor >= 0) "
        "AND (estimate_low_minor IS NULL OR estimate_low_minor >= 0) "
        "AND (estimate_high_minor IS NULL OR estimate_high_minor >= 0)",
    )
    op.create_check_constraint(
        op.f("ck_observations_currency_iso"), t, "currency IS NULL OR currency ~ '^[A-Z]{3}$'"
    )
    op.create_check_constraint(
        op.f("ck_observations_country_iso"), t, "country IS NULL OR country ~ '^[A-Z]{2}$'"
    )
    op.create_check_constraint(
        op.f("ck_observations_counts_non_negative"),
        t,
        "(bid_count IS NULL OR bid_count >= 0)"
        " AND (watcher_count IS NULL OR watcher_count >= 0)"
        " AND (view_count IS NULL OR view_count >= 0)"
        " AND (comment_count IS NULL OR comment_count >= 0)",
    )
    op.create_check_constraint(
        op.f("ck_observations_seen_order"), t, "first_seen_at <= last_seen_at"
    )

    # ------------------------------------------------------------------ attributes & prices
    op.create_table(
        "observation_attributes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("observation_id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(32), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("method", sa.String(32), nullable=False),
        sa.Column("confidence", sa.Numeric(4, 3), nullable=False),
        sa.Column("assessor", sa.String(32)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name=op.f("ck_observation_attributes_confidence_range"),
        ),
        sa.CheckConstraint(_in("key", ATTRIBUTE_KEYS), name=op.f("ck_observation_attributes_key")),
        sa.CheckConstraint(
            _in("method", ATTRIBUTE_METHODS), name=op.f("ck_observation_attributes_method")
        ),
        sa.CheckConstraint(
            _in("assessor", ASSESSORS), name=op.f("ck_observation_attributes_assessor")
        ),
        sa.ForeignKeyConstraint(
            ["observation_id"],
            ["observations.id"],
            name="fk_observation_attributes_observation_id_observations",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_observation_attributes"),
        sa.UniqueConstraint(
            "observation_id",
            "key",
            "method",
            name="uq_observation_attributes_observation_id_key_method",
        ),
    )
    op.create_index("ix_observation_attributes_key", "observation_attributes", ["key"])

    op.create_table(
        "price_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("observation_id", sa.Integer(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("old_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("new_amount_minor", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "old_amount_minor >= 0 AND new_amount_minor >= 0",
            name=op.f("ck_price_changes_amounts_non_negative"),
        ),
        sa.CheckConstraint(
            "old_amount_minor <> new_amount_minor", name=op.f("ck_price_changes_is_a_change")
        ),
        sa.ForeignKeyConstraint(
            ["observation_id"],
            ["observations.id"],
            name="fk_price_changes_observation_id_observations",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_price_changes"),
        sa.UniqueConstraint(
            "observation_id", "changed_at", name="uq_price_changes_observation_id_changed_at"
        ),
    )

    # ------------------------------------------------------------------ reference data
    op.create_table(
        "fx_rates",
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("eur_rate", sa.Numeric(18, 8), nullable=False),
        sa.CheckConstraint("eur_rate > 0", name=op.f("ck_fx_rates_rate_positive")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_fx_rates_currency_iso")),
        sa.PrimaryKeyConstraint("date", "currency", name="pk_fx_rates"),
    )
    op.create_table(
        "cpi_index",
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("period", sa.Date(), nullable=False),
        sa.Column("base", sa.String(40), nullable=False),
        sa.Column("value", sa.Numeric(10, 4), nullable=False),
        sa.CheckConstraint("value > 0", name=op.f("ck_cpi_index_value_positive")),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name=op.f("ck_cpi_index_country_iso")),
        sa.CheckConstraint(
            "EXTRACT(DAY FROM period) = 1", name=op.f("ck_cpi_index_period_is_month")
        ),
        sa.PrimaryKeyConstraint("country", "period", "base", name="pk_cpi_index"),
    )


def downgrade() -> None:
    """Back to revision 0001. Values the old vocabularies cannot hold are mapped:

    * source types online_auction -> auction_house, marketplace -> classifieds,
      register/index/apex_internal -> manual;
    * status for_sale -> unknown; record type private_sale -> listing;
    * attributes, price changes, vehicles, taxonomy, FX and CPI rows are dropped.

    Raw documents that share a content hash across sources cannot exist (0002 makes the
    hash unique), so the old per-source unique constraint always holds.
    """
    op.drop_table("cpi_index")
    op.drop_table("fx_rates")
    op.drop_table("price_changes")
    op.drop_index("ix_observation_attributes_key", "observation_attributes")
    op.drop_table("observation_attributes")

    # ------------------------------------------------------------------ observations
    t = "observations"
    for name in (
        "seen_order",
        "counts_non_negative",
        "country_iso",
        "currency_iso",
        "amounts_non_negative",
        "reserve_status",
        "channel",
        "status",
        "record_type",
        "price_type",
    ):
        op.drop_constraint(op.f(f"ck_observations_{name}"), t, type_="check")
    op.drop_constraint("uq_observations_source_id_lot_or_listing_id", t, type_="unique")
    op.drop_index("ix_observations_vehicle_id", t)
    op.drop_constraint("fk_observations_vehicle_id_vehicles", t, type_="foreignkey")
    for column in (
        "price_real_eur_minor",
        "comment_count",
        "view_count",
        "watcher_count",
        "bid_count",
        "reserve_status",
        "mileage_tmu",
        "last_seen_at",
        "first_seen_at",
        "vehicle_id",
        "channel",
    ):
        op.drop_column(t, column)

    op.add_column(
        t,
        sa.Column(
            "price_includes_premium", sa.String(32), nullable=False, server_default="unknown"
        ),
    )
    op.execute(
        "UPDATE observations SET price_includes_premium = CASE buyer_premium_included "
        "WHEN true THEN 'yes' WHEN false THEN 'no' ELSE 'unknown' END"
    )
    op.drop_column(t, "price_type")
    op.drop_column(t, "buyer_premium_included")
    op.execute("UPDATE observations SET status = 'unknown' WHERE status = 'for_sale'")
    op.execute("UPDATE observations SET record_type = 'listing' WHERE record_type = 'private_sale'")

    for old, new in (
        ("raw_record_id", "raw_document_id"),
        ("source_record_id", "lot_or_listing_id"),
        ("auction_house", "venue"),
        ("sale_date", "event_date"),
        ("sale_country", "country"),
        ("result_status", "status"),
        ("result_price_minor", "price_amount_minor"),
        ("result_price_eur_minor", "price_all_in_eur_minor"),
        ("fx_converted_at", "price_normalised_at"),
    ):
        op.alter_column(t, new, new_column_name=old)

    op.rename_table(t, "vehicle_records")
    v = "vehicle_records"
    op.execute("ALTER SEQUENCE observations_id_seq RENAME TO vehicle_records_id_seq")
    for name in (
        "estimate_range",
        "matching_numbers",
        "mileage_has_unit",
        "mileage_non_negative",
        "mileage_qualifier",
        "mileage_unit",
        "money_has_currency",
        "owners_non_negative",
        "premium_rate_range",
        "restoration_status",
        "steering",
        "transmission",
    ):
        _rename_constraint(v, op.f(f"ck_observations_{name}"), op.f(f"ck_vehicle_records_{name}"))
    _rename_constraint(v, "pk_observations", "pk_vehicle_records")
    _rename_constraint(
        v, "fk_observations_source_id_sources", "fk_vehicle_records_source_id_sources"
    )
    _rename_constraint(
        v,
        "fk_observations_raw_document_id_raw_documents",
        "fk_vehicle_records_raw_record_id_raw_records",
    )
    _rename_constraint(v, "uq_observations_raw_document_id", "uq_vehicle_records_raw_record_id")
    _rename_index("ix_observations_make_model_variant", "ix_vehicle_records_make_model_variant")
    _rename_index("ix_observations_model_year", "ix_vehicle_records_model_year")
    _rename_index("ix_observations_event_date", "ix_vehicle_records_sale_date")
    _rename_index("ix_observations_source_id", "ix_vehicle_records_source_id")
    _enum_check(v, "record_type", "record_type", OLD_RECORD_TYPES)
    _enum_check(v, "result_status", "result_status", OLD_STATUSES)
    _enum_check(v, "price_includes_premium", "price_includes_premium", ("yes", "no", "unknown"))

    # ------------------------------------------------------------------ vehicles & taxonomy
    op.drop_index("ix_vehicles_taxonomy_node_id", "vehicles")
    op.drop_index("ix_vehicles_chassis_no", "vehicles")
    op.drop_table("vehicles")
    op.drop_index("ix_taxonomy_nodes_parent_id", "taxonomy_nodes")
    op.drop_table("taxonomy_nodes")

    # ------------------------------------------------------------------ raw_documents
    r = "raw_documents"
    for name in ("http_status_range", "content_hash_sha256", "has_content", "record_type"):
        op.drop_constraint(op.f(f"ck_raw_documents_{name}"), r, type_="check")
    # Text-only documents have no place in the old schema (payload was required).
    op.execute("DELETE FROM raw_documents WHERE content IS NULL")
    op.execute(
        "UPDATE raw_documents SET record_type = 'listing' WHERE record_type = 'private_sale'"
    )
    for column in ("parser_version_applied", "content_text", "content_type", "http_status", "url"):
        op.drop_column(r, column)
    op.alter_column(r, "fetched_at", new_column_name="imported_at")
    op.alter_column(r, "content", new_column_name="payload", nullable=False)
    op.drop_index("ix_raw_documents_source_id", r)
    op.drop_constraint("uq_raw_documents_content_hash", r, type_="unique")
    op.create_unique_constraint(
        "uq_raw_records_source_id_content_hash", r, ["source_id", "content_hash"]
    )
    op.rename_table(r, "raw_records")
    op.execute("ALTER SEQUENCE raw_documents_id_seq RENAME TO raw_records_id_seq")
    _rename_constraint("raw_records", "pk_raw_documents", "pk_raw_records")
    _rename_constraint(
        "raw_records", "fk_raw_documents_source_id_sources", "fk_raw_records_source_id_sources"
    )
    _rename_constraint(
        "raw_records",
        op.f("ck_raw_documents_normalisation_status"),
        op.f("ck_raw_records_normalisation_status"),
    )
    _enum_check("raw_records", "record_type", "record_type", OLD_RECORD_TYPES)

    # ------------------------------------------------------------------ sources
    for name in ("access_method", "source_type"):
        op.drop_constraint(op.f(f"ck_sources_{name}"), "sources", type_="check")
    for column in ("licence_notes", "robots_checked_at", "terms_checked_at", "access_method"):
        op.drop_column("sources", column)
    op.execute(
        "UPDATE sources SET type = CASE type "
        "WHEN 'online_auction' THEN 'auction_house' WHEN 'marketplace' THEN 'classifieds' "
        "WHEN 'register' THEN 'manual' WHEN 'index' THEN 'manual' "
        "WHEN 'apex_internal' THEN 'manual' ELSE type END"
    )
    _enum_check("sources", "source_type", "type", OLD_SOURCE_TYPES)
