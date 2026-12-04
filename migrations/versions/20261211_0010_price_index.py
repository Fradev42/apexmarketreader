"""Price index: monthly index series (Belgian HICP from Eurostat), with raw responses.

* ``price_index_fetches``: one row per request (URL, HTTP status, the dataset's
  ``updated`` stamp, raw JSON-stat response, error).
* ``price_index``: (series_id, period) unique; value NUMERIC, base_year and unit code
  as published, the source's status flag, fetched_at and the fetch it came from.

``cpi_index`` (migration 0001, never filled) is left as it is.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_index_fetches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("series_id", sa.String(60), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("dataset_updated", sa.String(40), nullable=True),
        sa.Column("raw_response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_index_fetches")),
    )
    op.create_table(
        "price_index",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("series_id", sa.String(60), nullable=False),
        sa.Column("period", sa.Date(), nullable=False),
        sa.Column("value", sa.Numeric(12, 4), nullable=False),
        sa.Column("base_year", sa.SmallInteger(), nullable=False),
        sa.Column("unit", sa.String(20), nullable=False),
        sa.Column("flag", sa.String(8), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetch_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_index")),
        sa.ForeignKeyConstraint(
            ["fetch_id"],
            ["price_index_fetches.id"],
            name=op.f("fk_price_index_fetch_id_price_index_fetches"),
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("series_id", "period", name=op.f("uq_price_index_series_id_period")),
        sa.CheckConstraint("value > 0", name=op.f("ck_price_index_value_positive")),
        sa.CheckConstraint(
            "extract(day from period) = 1", name=op.f("ck_price_index_period_is_month")
        ),
    )


def downgrade() -> None:
    op.drop_table("price_index")
    op.drop_table("price_index_fetches")
