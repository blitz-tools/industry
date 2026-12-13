"""the character's synced wallet and alliance name

(the roster's render-time ESI retirement, 2026-12-12)

The roster and dashboard rendered live ESI per view — wallet,
location, skill queue, infosheet, corporation, alliance — the app's
last render-time ESI (the page-purity rule's one carve-out, by age
rather than design). The per-char-sync pass now stores the two facts
that had no home (location already persisted as
characters.current_system_id, the skill queue as the skill_queue
snapshot): the wallet balance as a scalar on the character row
(the current_system_id precedent), and the infosheet's alliance name.
The renders read the database; freshness is the sync's cadence and
the save-time seed, never a page load.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-12

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "characters",
        sa.Column("wallet_balance", sa.Float(), nullable=True),
    )
    op.add_column(
        "characters",
        sa.Column("alliance_name", sa.String(length=100), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("characters", "alliance_name")
    op.drop_column("characters", "wallet_balance")
