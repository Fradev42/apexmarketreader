"""Watchlist: matches on observations, request budget and watchlist counts on runs.

* ``observations.watchlist_id`` / ``watchlist_version`` / ``watchlist_variant``: the
  ``config/watchlist.yaml`` entry an observation matched (NULL = none), indexed.
* ``ingest_runs``: ``watchlist_version``, ``request_budget``, ``requests_planned``,
  ``queries`` (JSONB) and ``records_matched`` / ``_unmatched`` / ``_skipped``.
* ``raw_documents.normalisation_status`` gains ``skipped`` (kept, but not on the
  watchlist while only watchlist models are kept). A downgrade turns it into ``pending``.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATUSES = ("pending", "ok", "failed")
NEW_STATUSES = ("pending", "ok", "failed", "skipped")
STATUS_CK = "ck_raw_documents_normalisation_status"


def _statuses(values: Sequence[str]) -> None:
    op.drop_constraint(op.f(STATUS_CK), "raw_documents", type_="check")
    op.create_check_constraint(
        op.f(STATUS_CK),
        "raw_documents",
        f"normalisation_status IN ({', '.join(repr(v) for v in values)})",
    )


def upgrade() -> None:
    op.add_column("observations", sa.Column("watchlist_id", sa.String(80), nullable=True))
    op.add_column("observations", sa.Column("watchlist_version", sa.Integer(), nullable=True))
    op.add_column("observations", sa.Column("watchlist_variant", sa.String(80), nullable=True))
    op.create_index("ix_observations_watchlist_id", "observations", ["watchlist_id"])

    op.add_column("ingest_runs", sa.Column("watchlist_version", sa.Integer(), nullable=True))
    op.add_column("ingest_runs", sa.Column("request_budget", sa.Integer(), nullable=True))
    op.add_column("ingest_runs", sa.Column("requests_planned", sa.Integer(), nullable=True))
    op.add_column(
        "ingest_runs",
        sa.Column(
            "queries",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    for name in ("records_matched", "records_unmatched", "records_skipped"):
        op.add_column(
            "ingest_runs",
            sa.Column(name, sa.Integer(), server_default=sa.text("0"), nullable=False),
        )
    op.create_check_constraint(
        op.f("ck_ingest_runs_watchlist_counts_non_negative"),
        "ingest_runs",
        "records_matched >= 0 AND records_unmatched >= 0 AND records_skipped >= 0"
        " AND (request_budget IS NULL OR request_budget > 0)"
        " AND (requests_planned IS NULL OR requests_planned >= 0)",
    )
    _statuses(NEW_STATUSES)


def downgrade() -> None:
    op.execute(
        "UPDATE raw_documents SET normalisation_status = 'pending' "
        "WHERE normalisation_status = 'skipped'"
    )
    _statuses(OLD_STATUSES)
    op.drop_constraint(
        op.f("ck_ingest_runs_watchlist_counts_non_negative"), "ingest_runs", type_="check"
    )
    for name in (
        "records_skipped",
        "records_unmatched",
        "records_matched",
        "queries",
        "requests_planned",
        "request_budget",
        "watchlist_version",
    ):
        op.drop_column("ingest_runs", name)
    op.drop_index("ix_observations_watchlist_id", table_name="observations")
    for name in ("watchlist_variant", "watchlist_version", "watchlist_id"):
        op.drop_column("observations", name)
