"""structure refinery rigs (issue #188's Ore panel, owner direction 2026-12-09)

`structures` grows `refinery_rig` — the curated reprocessing rig
facility tier (none/t1/t2, frozen in-file like every migration's
constants), a structure-level fact beside `supercapital_assembly`.
The #188 Ore panel's registry refinery pick carries its own rig from
the row (registered refineries know their rigs; NPC stations have
none), replacing the panel's manual Rig selector. Additive column,
additive only — existing rows read None (no rig), which is the honest
pre-curation state the panel treats as "no rig".

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-09

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

# The rig tier values (frozen in-file — migrations never import app
# code; app.facilities.RIG_TIERS is the live registry's shape).
RIG_TIERS = ("none", "t1", "t2")


def upgrade() -> None:
    with op.batch_alter_table("structures") as batch:
        batch.add_column(
            sa.Column("refinery_rig", sa.String(length=8), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("structures") as batch:
        batch.drop_column("refinery_rig")
