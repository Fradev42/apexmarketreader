"""Record where each exchange rate comes from.

Adds ``fx_rates.source`` (required). The table had no rows before this revision.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A temporary default fills any rows added by hand before this revision.
    op.add_column(
        "fx_rates",
        sa.Column("source", sa.String(200), nullable=False, server_default="unknown"),
    )
    op.alter_column("fx_rates", "source", server_default=None)


def downgrade() -> None:
    op.drop_column("fx_rates", "source")
