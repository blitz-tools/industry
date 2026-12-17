"""the sales state machine (#387)

(owner direction of record 2026-12-16, settled over three design rounds)

The plan lifecycle grows the SALES and FINISHED resting states, and
"complete" becomes an ACTION, never a state:

    draft → active → (complete: the action) → sales → (sold out)
          → finished → (manual only) → archived

plus the abandon escape from draft/active/sales (never from
finished) — releasing the tagged ledger entries and dropping the job
claims. active → sales fires when the owner completes manually (the
✓ glyph) or the tick observes every job's timer expired (the
in-game delivery may still be pending); sales → finished is
automatic on sold-out (the wallet-transactions join against the
target counts); finished → archived is the manual retirement.

Two columns join the lifecycle's timestamp siblings:

- ``finished_at`` — when the sell-down sold out (sales → finished);
- ``abandoned_pnl_json`` — the P&L snapshot pinned at abandon time
  (the tags release, the totals stay readable on the record).

And the one-row backfill: existing ``complete`` plans move to
``sales`` — the build is done, the sell-down tracking is exactly
where they are (plan 2 is the owner's named working case). Existing
archived/abandoned plans stay put.

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-16

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "build_plans",
        sa.Column("abandoned_pnl_json", sa.Text(), nullable=True),
    )
    op.execute("UPDATE build_plans SET status = 'sales' WHERE status = 'complete'")


def downgrade() -> None:
    # The pre-#387 chain had no sales/finished states: every plan
    # past the build folds back to the complete state (finished
    # implies sold-out, which implies the build completed).
    op.execute(
        "UPDATE build_plans SET status = 'complete'"
        " WHERE status IN ('sales', 'finished')"
    )
    op.drop_column("build_plans", "abandoned_pnl_json")
    op.drop_column("build_plans", "finished_at")
