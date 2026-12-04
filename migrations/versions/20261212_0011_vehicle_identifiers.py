"""Vehicle identifiers and decodes.

* ``holdings`` gains ``identifier``, ``identifier_type`` (vin17 / chassis / unknown) and
  ``identifier_normalised``. Existing rows are filled from ``chassis_number``, which is
  left as it is.
* ``vehicle_decodes``: one row per decode of an identifier by one provider (offline,
  vpic, eu), with the decoded suggestions, the raw response and any error. History.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IDENTIFIER_TYPES = ("vin17", "chassis", "unknown")
STATUSES = ("ok", "partial", "not_decodable", "error")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.add_column("holdings", sa.Column("identifier", sa.String(100), nullable=True))
    op.add_column(
        "holdings",
        sa.Column("identifier_type", sa.String(32), nullable=False, server_default="unknown"),
    )
    op.add_column("holdings", sa.Column("identifier_normalised", sa.String(100), nullable=True))
    op.create_check_constraint(
        op.f("ck_holdings_identifier_type"),
        "holdings",
        _in("identifier_type", IDENTIFIER_TYPES),
    )
    op.create_index("ix_holdings_identifier_normalised", "holdings", ["identifier_normalised"])
    # Same rules as identifiers.classify: strip spaces, dashes, dots and slashes, upper
    # case; 17 characters without I, O or Q is a VIN, anything else a chassis number.
    op.execute(
        r"""
        UPDATE holdings SET
            identifier = NULLIF(btrim(chassis_number), ''),
            identifier_normalised =
                NULLIF(upper(regexp_replace(chassis_number, '[\s./-]+', '', 'g')), '')
        WHERE chassis_number IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE holdings SET identifier_type = CASE
            WHEN identifier_normalised ~ '^[A-HJ-NPR-Z0-9]{17}$' THEN 'vin17'
            ELSE 'chassis' END
        WHERE identifier_normalised IS NOT NULL
        """
    )

    op.create_table(
        "vehicle_decodes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("holding_id", sa.Integer(), nullable=False),
        sa.Column("identifier", sa.String(100), nullable=False),
        sa.Column("identifier_type", sa.String(32), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("decoded", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("request_url", sa.Text(), nullable=True),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("raw_response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicle_decodes")),
        sa.ForeignKeyConstraint(
            ["holding_id"],
            ["holdings.id"],
            name=op.f("fk_vehicle_decodes_holding_id_holdings"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            _in("identifier_type", IDENTIFIER_TYPES),
            name=op.f("ck_vehicle_decodes_identifier_type"),
        ),
        sa.CheckConstraint(_in("status", STATUSES), name=op.f("ck_vehicle_decodes_status")),
    )
    op.create_index(
        "ix_vehicle_decodes_identifier_provider", "vehicle_decodes", ["identifier", "provider"]
    )
    op.create_index(
        "ix_vehicle_decodes_holding_requested", "vehicle_decodes", ["holding_id", "requested_at"]
    )


def downgrade() -> None:
    op.drop_table("vehicle_decodes")
    op.drop_index("ix_holdings_identifier_normalised", table_name="holdings")
    op.drop_constraint(op.f("ck_holdings_identifier_type"), "holdings", type_="check")
    op.drop_column("holdings", "identifier_normalised")
    op.drop_column("holdings", "identifier_type")
    op.drop_column("holdings", "identifier")
