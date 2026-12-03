"""Restoration status: add ``concours`` and ``project``.

Swaps the check constraint on ``observations.restoration_status`` and
``holdings.restoration_status``. Downgrading maps the two new values to ``unknown``
first (lossy: the stored value is gone after a downgrade).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("original", "partially_restored", "fully_restored", "restomod", "unknown")
NEW = (
    "concours",
    "original",
    "partially_restored",
    "fully_restored",
    "restomod",
    "project",
    "unknown",
)
TABLES = ("observations", "holdings")


def _swap(values: Sequence[str]) -> None:
    check = f"restoration_status IN ({', '.join(repr(v) for v in values)})"
    for table in TABLES:
        name = op.f(f"ck_{table}_restoration_status")
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, check)


def upgrade() -> None:
    _swap(NEW)


def downgrade() -> None:
    for table in TABLES:
        op.execute(
            f"UPDATE {table} SET restoration_status = 'unknown' "
            "WHERE restoration_status IN ('concours', 'project')"
        )
    _swap(OLD)
