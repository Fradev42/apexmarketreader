"""Ingestion: a log of ingest runs, and fetched documents looked up by URL.

New table ``ingest_runs`` (one row per ``apex-mr ingest`` run, with counts and errors).
New index ``ix_raw_documents_source_id_url`` so a re-run finds already fetched pages
without fetching them again. Raw documents themselves are already stored in
``raw_documents`` (0002).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_STATUSES = ("running", "ok", "partial", "failed")


def upgrade() -> None:
    op.create_table(
        "ingest_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("adapter", sa.String(length=40), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(32), server_default="running", nullable=False),
        sa.Column("item_limit", sa.Integer(), nullable=True),
        sa.Column("items_discovered", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("http_requests", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cache_hits", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("documents_stored", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("duplicates", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "observations_created", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "observations_updated", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("items_failed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "errors",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            f"status IN ({', '.join(repr(s) for s in RUN_STATUSES)})",
            name=op.f("ck_ingest_runs_status"),
        ),
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name=op.f("ck_ingest_runs_finished_after_start"),
        ),
        sa.CheckConstraint(
            "items_discovered >= 0 AND http_requests >= 0 AND cache_hits >= 0"
            " AND documents_stored >= 0 AND duplicates >= 0 AND observations_created >= 0"
            " AND observations_updated >= 0 AND items_failed >= 0",
            name=op.f("ck_ingest_runs_counts_non_negative"),
        ),
        sa.CheckConstraint(
            "item_limit IS NULL OR item_limit > 0", name=op.f("ck_ingest_runs_item_limit_positive")
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_ingest_runs_source_id_sources"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ingest_runs")),
    )
    op.create_index("ix_ingest_runs_source_id", "ingest_runs", ["source_id"])
    op.create_index("ix_raw_documents_source_id_url", "raw_documents", ["source_id", "url"])


def downgrade() -> None:
    op.drop_index("ix_raw_documents_source_id_url", table_name="raw_documents")
    op.drop_index("ix_ingest_runs_source_id", table_name="ingest_runs")
    op.drop_table("ingest_runs")
