"""Vehicle valuations: monthly automated valuations of client cars, kept as history.

* ``vehicle_valuations``: one row per (holding, source, month) with the status, the
  value and its ranges (NUMERIC), the EUR value when convertible, the mileage used,
  the full request payload and raw response (JSONB) and any error message.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = ("ok", "no_valuation", "error", "skipped_unsupported")


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(14, 2), nullable=True)


def upgrade() -> None:
    op.create_table(
        "vehicle_valuations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "holding_id",
            sa.Integer(),
            sa.ForeignKey(
                "holdings.id",
                ondelete="CASCADE",
                name=op.f("fk_vehicle_valuations_holding_id_holdings"),
            ),
            nullable=False,
        ),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("valuation_month", sa.Date(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("market", sa.String(10), nullable=True),
        _money("estimated_value"),
        sa.Column("currency", sa.String(3), nullable=True),
        _money("value_eur"),
        _money("range_80_low"),
        _money("range_80_high"),
        _money("range_95_low"),
        _money("range_95_high"),
        _money("range_99_low"),
        _money("range_99_high"),
        sa.Column("precision_grade", sa.String(20), nullable=True),
        sa.Column("price_rating", sa.String(40), nullable=True),
        sa.Column("mileage_used", sa.Integer(), nullable=True),
        sa.Column("mileage_unit_used", sa.String(32), nullable=True),
        sa.Column("input_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("raw_response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("api_calls", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicle_valuations")),
        sa.UniqueConstraint(
            "holding_id",
            "source",
            "valuation_month",
            name=op.f("uq_vehicle_valuations_holding_id_source_valuation_month"),
        ),
        sa.CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in STATUSES)})",
            name=op.f("ck_vehicle_valuations_status"),
        ),
        sa.CheckConstraint(
            "mileage_unit_used IN ('km', 'mi')",
            name=op.f("ck_vehicle_valuations_mileage_unit_used"),
        ),
        sa.CheckConstraint(
            "extract(day from valuation_month) = 1",
            name=op.f("ck_vehicle_valuations_month_first_day"),
        ),
        sa.CheckConstraint(
            "currency IS NULL OR currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_vehicle_valuations_currency_iso"),
        ),
        sa.CheckConstraint(
            "status <> 'ok' OR (estimated_value IS NOT NULL AND currency IS NOT NULL)",
            name=op.f("ck_vehicle_valuations_ok_has_value"),
        ),
        sa.CheckConstraint(
            "(estimated_value IS NULL OR estimated_value >= 0)"
            " AND (value_eur IS NULL OR value_eur >= 0)",
            name=op.f("ck_vehicle_valuations_values_non_negative"),
        ),
        sa.CheckConstraint(
            "mileage_used IS NULL OR mileage_used >= 0",
            name=op.f("ck_vehicle_valuations_mileage_non_negative"),
        ),
    )
    op.create_index(
        "ix_vehicle_valuations_holding_month",
        "vehicle_valuations",
        ["holding_id", "valuation_month"],
    )


def downgrade() -> None:
    op.drop_index("ix_vehicle_valuations_holding_month", table_name="vehicle_valuations")
    op.drop_table("vehicle_valuations")
