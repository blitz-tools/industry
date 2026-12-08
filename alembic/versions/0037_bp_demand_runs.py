"""aggregated blueprint demand (issue #219)

`build_plan_nodes.bp_demand_runs` carries the blueprint type's demanded
runs aggregated across the chain — a recurring commodity is several
nodes drawing one copy pool, and the runs-short gating compares the pool
against the aggregate, never one phase's share alone. Null: an original
is owned (unlimited runs). Expand-only: no constraint changes, no data
rewrite.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-08

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "build_plan_nodes",
        sa.Column("bp_demand_runs", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plan_nodes", "bp_demand_runs")
