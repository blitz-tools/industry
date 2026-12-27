"""the plan approval stamp

(issue #542, the tagging window's floor)

The Market tab's tagging offers scoped to the plan's own buy window:
purchases before the plan settled (the draft era) are never offered,
and the window's floor is the moment it did — `approved_at`, stamped
by the Approve actions, coalescing to `created_at` for plans that
skipped approval (direct activation keeps working; existing rows
coalesce the same way). Clearing on Unapprove: the stamp has no
second job (unlike `activated_at`, the auto-activation's never-
activated marker), so an unapproved plan reads honestly unstamped.

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-27

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("approved_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "approved_at")
