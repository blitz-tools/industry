"""the archived plan state's timestamp

(owner direction 2026-12-15 — the plan lifecycle's record-keeping tail)

Archived retires a COMPLETED plan's record: every wallet entry tagged,
the ledger realized — the plan leaves the list and the tag picker but
keeps every row (the P&L record the analytics read). One nullable
column beside its lifecycle siblings: when the plan entered the
archived state, cleared on unarchive (it stamps the CURRENT state,
never history).

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-15

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("archived_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "archived_at")
