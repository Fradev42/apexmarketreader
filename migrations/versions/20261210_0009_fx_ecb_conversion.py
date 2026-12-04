"""FX: ECB rates fetched from Frankfurter, and EUR prices on observations.

* ``fx_fetches``: one row per rate request (provider, URL, date range, currencies,
  HTTP status, raw JSON response, error).
* ``fx_rates`` gains ``base`` ('EUR'), ``rate`` (as published: units per one EUR),
  ``provider`` ('ECB'; existing rows came from the ECB CSV), ``fetched_at`` and
  ``fetch_id``. ``eur_rate`` (EUR per unit) stays the value conversions use.
* ``observations`` gains ``price_eur``, ``fx_rate``, ``fx_rate_date`` and
  ``fx_provider``. The original amount and currency are untouched.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "fx_fetches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("from_date", sa.Date(), nullable=False),
        sa.Column("to_date", sa.Date(), nullable=False),
        sa.Column("quotes", postgresql.ARRAY(sa.String(3)), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("rate_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("raw_response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fx_fetches")),
        sa.CheckConstraint("to_date >= from_date", name=op.f("ck_fx_fetches_range_order")),
    )
    op.add_column(
        "fx_rates",
        sa.Column("base", sa.String(3), server_default=sa.text("'EUR'"), nullable=False),
    )
    op.add_column("fx_rates", sa.Column("rate", sa.Numeric(18, 8), nullable=True))
    op.add_column(
        "fx_rates",
        sa.Column("provider", sa.String(20), server_default=sa.text("'ECB'"), nullable=False),
    )
    op.add_column("fx_rates", sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("fx_rates", sa.Column("fetch_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_fx_rates_fetch_id_fx_fetches"),
        "fx_rates",
        "fx_fetches",
        ["fetch_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("observations", sa.Column("price_eur", sa.Numeric(16, 2), nullable=True))
    op.add_column("observations", sa.Column("fx_rate", sa.Numeric(18, 8), nullable=True))
    op.add_column("observations", sa.Column("fx_rate_date", sa.Date(), nullable=True))
    op.add_column("observations", sa.Column("fx_provider", sa.String(20), nullable=True))


def downgrade() -> None:
    for name in ("fx_provider", "fx_rate_date", "fx_rate", "price_eur"):
        op.drop_column("observations", name)
    op.drop_constraint(op.f("fk_fx_rates_fetch_id_fx_fetches"), "fx_rates", type_="foreignkey")
    for name in ("fetch_id", "fetched_at", "provider", "rate", "base"):
        op.drop_column("fx_rates", name)
    op.drop_table("fx_fetches")
