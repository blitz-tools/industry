"""the buy composition is a fact of the plan

(#503, owner direction 2026-12-24 — the Overview soak)

The minerals arrive as raw minerals or as compressed ore: a plan
fact, not a view state. The Ore tab's ``orem`` default (compressed
ore, the 2026-12-10 direction) becomes the column's default, so
existing plans backfill at ore with a NULL context — reading as the
default refining context (most-trained refiner, registry default
refinery, min-cost, no exclusions), exactly what the tab shows on a
first visit.

``ore_context_json`` pins the refining context (the OreView fields)
while a plan is flagged for ore — the write-through pinning call:
the plan-of-plans Overview composes the same bill the tab shows,
never a divergent default.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-24

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column(
            "ore_minerals",
            sa.String(length=8),
            nullable=False,
            server_default="ore",
        ),
    )
    op.add_column(
        "build_plans",
        sa.Column("ore_context_json", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "ore_context_json")
    op.drop_column("build_plans", "ore_minerals")
