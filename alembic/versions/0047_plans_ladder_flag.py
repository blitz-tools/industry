"""the proactive ladder flag on the plans list

(#203, the owner's M12 slice-4 review idea)

The plans list flags a plan whose chain has a days-saved rung — an
efficiency gain identified, surfaced proactively instead of only at
the detail's capability-report link. The refresh maintains it at the
tick's cadence (the pool's drift — a BPO bought, skills trained —
keeps it honest), pricing-free per the settled groundwork: days-saved
needs no market. Two nullable columns on build_plans: the top rung's
days saved, and its blueprint type (the rung's name resolves at
render through the merged SDE read). NULL: no rung saves anything —
the flag renders nowhere.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-15

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("ladder_days_saved", sa.Float(), nullable=True),
    )
    op.add_column(
        "build_plans",
        sa.Column("ladder_blueprint_type_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "ladder_blueprint_type_id")
    op.drop_column("build_plans", "ladder_days_saved")
