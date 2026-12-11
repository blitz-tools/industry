"""the fw_systems sync table (the 2026-12-10 job-cost pin)

The public /v2/fw/systems/ list lands as `fw_systems`, snapshot-
replaced by the world-sync tick — structures in an FW system drop
every industry job's gross cost 30%, and membership is DERIVED at
read time (facilities.fw_system_ids) against the synced set, never
a curated flag: a war-front flip re-reads on the next sync. Pinned
from a live response 2026-12-10: 160 systems, keyed
solar_system_id, contested the "uncontested"/"contested" enum,
owner/occupier the warring faction ids.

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
    op.create_table(
        "fw_systems",
        sa.Column("system_id", sa.BigInteger(), primary_key=True),
        sa.Column("owner_faction_id", sa.Integer(), nullable=True),
        sa.Column("occupier_faction_id", sa.Integer(), nullable=True),
        sa.Column("contested", sa.String(length=16), nullable=True),
        sa.Column("victory_points", sa.Integer(), nullable=True),
        sa.Column("victory_points_threshold", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("fw_systems")
