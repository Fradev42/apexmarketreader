"""Segments and valuation routing.

* ``holdings``: ``first_registration_year``, ``segment_computed``, ``segment_override``
  (+ ``segment_override_reason``, required with an override) and ``segment_effective``.
  Filled by ``apex-mr classify-vehicles``.
* ``vehicle_valuations.input_fingerprint``: hash of the car's input, which lifts the
  no_valuation cooldown when it changes.
* ``valuation_decisions``: per (holding, month) the routing decision, its reason and the
  combined result (primary source, value used, the other source's value).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEGMENTS = ("oldtimer", "youngtimer", "modern_exclusive")
SEGMENT_COLUMNS = ("segment_computed", "segment_override", "segment_effective")


def _in(column: str) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in SEGMENTS)})"


def upgrade() -> None:
    op.add_column("holdings", sa.Column("first_registration_year", sa.Integer(), nullable=True))
    for column in SEGMENT_COLUMNS:
        op.add_column("holdings", sa.Column(column, sa.String(32), nullable=True))
        op.create_check_constraint(op.f(f"ck_holdings_{column}"), "holdings", _in(column))
    op.add_column("holdings", sa.Column("segment_override_reason", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_holdings_segment_override_has_reason"),
        "holdings",
        "segment_override IS NULL OR segment_override_reason IS NOT NULL",
    )
    op.add_column(
        "vehicle_valuations", sa.Column("input_fingerprint", sa.String(64), nullable=True)
    )
    op.create_table(
        "valuation_decisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("holding_id", sa.Integer(), nullable=False),
        sa.Column("valuation_month", sa.Date(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("segment", sa.String(32), nullable=True),
        sa.Column("autouncle_action", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("comps_count", sa.Integer(), nullable=False),
        sa.Column("comps_value_eur", sa.Numeric(14, 2), nullable=True),
        sa.Column("autouncle_status", sa.String(32), nullable=True),
        sa.Column("autouncle_value_eur", sa.Numeric(14, 2), nullable=True),
        sa.Column("primary_source", sa.String(40), nullable=True),
        sa.Column("value_used_eur", sa.Numeric(14, 2), nullable=True),
        sa.Column("other_source", sa.String(40), nullable=True),
        sa.Column("other_value_eur", sa.Numeric(14, 2), nullable=True),
        sa.Column("result_reason", sa.Text(), nullable=True),
        sa.Column("input_fingerprint", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_valuation_decisions")),
        sa.ForeignKeyConstraint(
            ["holding_id"],
            ["holdings.id"],
            name=op.f("fk_valuation_decisions_holding_id_holdings"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "holding_id",
            "valuation_month",
            name=op.f("uq_valuation_decisions_holding_id_valuation_month"),
        ),
        sa.CheckConstraint(_in("segment"), name=op.f("ck_valuation_decisions_segment")),
        sa.CheckConstraint(
            "extract(day from valuation_month) = 1",
            name=op.f("ck_valuation_decisions_month_first_day"),
        ),
    )


def downgrade() -> None:
    op.drop_table("valuation_decisions")
    op.drop_column("vehicle_valuations", "input_fingerprint")
    op.drop_constraint(op.f("ck_holdings_segment_override_has_reason"), "holdings", type_="check")
    op.drop_column("holdings", "segment_override_reason")
    for column in reversed(SEGMENT_COLUMNS):
        op.drop_constraint(op.f(f"ck_holdings_{column}"), "holdings", type_="check")
        op.drop_column("holdings", column)
    op.drop_column("holdings", "first_registration_year")
