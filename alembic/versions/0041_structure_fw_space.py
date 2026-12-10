"""structures grow fw_space (the 2026-12-10 job-cost pin)

`structures` grows `fw_space` — the curated Faction Warfare flag, a
structure-level fact beside `supercapital_assembly`: structures in FW
systems drop every industry job's gross cost 30% (the owner's live
in-game panels at Amamake, 2026-12-10; the Algos hand-check pins the
cost composition in planner.install_cost). Additive column, additive
only — existing rows read false (not FW space), which is the honest
state until the owner flags a structure.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-10

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("structures") as batch:
        batch.add_column(
            sa.Column(
                "fw_space",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("structures") as batch:
        batch.drop_column("fw_space")
