"""Client portfolios.

New tables: ``clients``, ``holdings``, ``holding_valuations``, ``holding_images`` and
``holding_advice``. Vocabularies are check-constrained text, as in 0002.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "clients",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("region", sa.String(length=120), nullable=True),
        sa.Column("advisor_note", sa.Text(), nullable=True),
        sa.Column("fictitious", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name=op.f("ck_clients_slug_format")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_clients")),
        sa.UniqueConstraint("slug", name=op.f("uq_clients_slug")),
    )
    op.create_table(
        "holdings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=150), nullable=False),
        sa.Column("make", sa.String(length=100), nullable=False),
        sa.Column("model", sa.String(length=150), nullable=False),
        sa.Column("variant", sa.String(length=200), nullable=True),
        sa.Column("model_year", sa.Integer(), nullable=True),
        sa.Column("chassis_number", sa.String(length=100), nullable=True),
        sa.Column("mileage_value", sa.Integer(), nullable=True),
        sa.Column("mileage_unit", sa.String(32), nullable=True),
        sa.CheckConstraint(
            _in("mileage_unit", ("km", "mi")), name=op.f("ck_holdings_mileage_unit")
        ),
        sa.Column("matching_numbers", sa.String(32), server_default="unknown", nullable=False),
        sa.CheckConstraint(
            _in("matching_numbers", ("yes", "no", "unknown")),
            name=op.f("ck_holdings_matching_numbers"),
        ),
        sa.Column("restoration_status", sa.String(32), server_default="unknown", nullable=False),
        sa.CheckConstraint(
            _in(
                "restoration_status",
                ("original", "partially_restored", "fully_restored", "restomod", "unknown"),
            ),
            name=op.f("ck_holdings_restoration_status"),
        ),
        sa.Column("condition_notes", sa.Text(), nullable=True),
        sa.Column("acquisition_date", sa.Date(), nullable=True),
        sa.Column("acquisition_price_minor", sa.BigInteger(), nullable=True),
        sa.Column("acquisition_currency", sa.String(length=3), nullable=True),
        sa.Column("status", sa.String(32), server_default="in_collection", nullable=False),
        sa.CheckConstraint(
            _in("status", ("in_collection", "for_sale", "sold")), name=op.f("ck_holdings_status")
        ),
        sa.Column("sold_date", sa.Date(), nullable=True),
        sa.Column("sold_price_minor", sa.BigInteger(), nullable=True),
        sa.Column("sold_currency", sa.String(length=3), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "acquisition_currency IS NULL OR acquisition_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_holdings_acquisition_currency_iso"),
        ),
        sa.CheckConstraint(
            "slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name=op.f("ck_holdings_slug_format")
        ),
        sa.CheckConstraint(
            "sold_currency IS NULL OR sold_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_holdings_sold_currency_iso"),
        ),
        sa.CheckConstraint(
            "status = 'sold' OR (sold_price_minor IS NULL AND sold_date IS NULL)",
            name=op.f("ck_holdings_sold_fields_only_when_sold"),
        ),
        sa.CheckConstraint(
            "(acquisition_price_minor IS NULL OR acquisition_price_minor >= 0) AND (sold_price_minor IS NULL OR sold_price_minor >= 0)",
            name=op.f("ck_holdings_amounts_non_negative"),
        ),
        sa.CheckConstraint(
            "acquisition_price_minor IS NULL OR acquisition_currency IS NOT NULL",
            name=op.f("ck_holdings_acquisition_price_has_currency"),
        ),
        sa.CheckConstraint(
            "mileage_value IS NULL OR mileage_unit IS NOT NULL",
            name=op.f("ck_holdings_mileage_has_unit"),
        ),
        sa.CheckConstraint(
            "mileage_value IS NULL OR mileage_value >= 0",
            name=op.f("ck_holdings_mileage_non_negative"),
        ),
        sa.CheckConstraint(
            "sold_price_minor IS NULL OR sold_currency IS NOT NULL",
            name=op.f("ck_holdings_sold_price_has_currency"),
        ),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["clients.id"],
            name=op.f("fk_holdings_client_id_clients"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_holdings")),
        sa.UniqueConstraint("client_id", "slug", name=op.f("uq_holdings_client_id_slug")),
    )
    op.create_index("ix_holdings_make_model", "holdings", ["make", "model"], unique=False)
    op.create_table(
        "holding_advice",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("holding_id", sa.Integer(), nullable=False),
        sa.Column("advice_date", sa.Date(), nullable=False),
        sa.Column("advice_type", sa.String(32), nullable=False),
        sa.CheckConstraint(
            _in(
                "advice_type",
                ("keep", "plan_maintenance", "consider_selling", "acquisition_opportunity"),
            ),
            name=op.f("ck_holding_advice_advice_type"),
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("closed_on", sa.Date(), nullable=True),
        sa.CheckConstraint(
            "closed_on IS NULL OR closed_on >= advice_date",
            name=op.f("ck_holding_advice_closed_after"),
        ),
        sa.ForeignKeyConstraint(
            ["holding_id"],
            ["holdings.id"],
            name=op.f("fk_holding_advice_holding_id_holdings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_holding_advice")),
    )
    op.create_index("ix_holding_advice_holding_id", "holding_advice", ["holding_id"], unique=False)
    op.create_table(
        "holding_images",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("holding_id", sa.Integer(), nullable=False),
        sa.Column("file_path", sa.String(length=300), nullable=False),
        sa.Column("caption", sa.String(length=300), nullable=True),
        sa.Column("sort_order", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint(
            "left(file_path, 1) <> '/' AND strpos(file_path, '..') = 0",
            name=op.f("ck_holding_images_file_path_relative"),
        ),
        sa.ForeignKeyConstraint(
            ["holding_id"],
            ["holdings.id"],
            name=op.f("fk_holding_images_holding_id_holdings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_holding_images")),
    )
    op.create_index("ix_holding_images_holding_id", "holding_images", ["holding_id"], unique=False)
    op.create_index(
        "uq_holding_images_one_primary",
        "holding_images",
        ["holding_id"],
        unique=True,
        postgresql_where=sa.text("is_primary"),
    )
    op.create_table(
        "holding_valuations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("holding_id", sa.Integer(), nullable=False),
        sa.Column("valuation_date", sa.Date(), nullable=False),
        sa.Column("value_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("method", sa.String(32), server_default="advisor", nullable=False),
        sa.CheckConstraint(_in("method", ("advisor",)), name=op.f("ck_holding_valuations_method")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "currency ~ '^[A-Z]{3}$'", name=op.f("ck_holding_valuations_currency_iso")
        ),
        sa.CheckConstraint(
            "value_minor >= 0", name=op.f("ck_holding_valuations_value_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["holding_id"],
            ["holdings.id"],
            name=op.f("fk_holding_valuations_holding_id_holdings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_holding_valuations")),
        sa.UniqueConstraint(
            "holding_id",
            "valuation_date",
            name=op.f("uq_holding_valuations_holding_id_valuation_date"),
        ),
    )


def downgrade() -> None:
    op.drop_table("holding_valuations")
    op.drop_index(
        "uq_holding_images_one_primary",
        table_name="holding_images",
        postgresql_where=sa.text("is_primary"),
    )
    op.drop_index("ix_holding_images_holding_id", table_name="holding_images")
    op.drop_table("holding_images")
    op.drop_index("ix_holding_advice_holding_id", table_name="holding_advice")
    op.drop_table("holding_advice")
    op.drop_index("ix_holdings_make_model", table_name="holdings")
    op.drop_table("holdings")
    op.drop_table("clients")
