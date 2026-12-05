"""build plans: the wave scheduler's login window (M9 9c slice 2)

The 6h login window becomes a persisted plan parameter (the pickup
note's decision of record, settled at slice start 2026-12-04): planner
state riding the export like assignment_mode did, so the plan of
record's wave grid is a fact of the plan, not of the viewer. The
server default backfills every pre-existing plan to the proof-outs' 6h.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("window_hours", sa.Integer(), nullable=False, server_default="6"),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "window_hours")
