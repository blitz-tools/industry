"""the plan's contract association

(issue #480, the plan-7 case's named follow-on)

A contract sale is invisible to the sold bar: the completion payment
lands as a wallet journal entry (``contract_price_payment_corp``,
``context_id`` naming the contract) with no market transaction, so
the tag-first attribution — built on transaction rows — never sees
it. The association lives on the plan: ``contract_id`` names the
corp contract the plan's output sells through, and the sold surfaces
(plan_sell_rate — the bar, the burn-down, the sold-out pass) join
its payment as the contract half beside market sales.

No FK by design: the synced contracts rows are pruned from the live
listing once completed, and the association outlives the row —
``contract_units`` snapshots the target type's quantity at
association time so the count never decays with the listing.
Nullable both: plans without an association read the market half
alone, exactly as before.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-26

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("contract_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "build_plans",
        sa.Column("contract_units", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "contract_units")
    op.drop_column("build_plans", "contract_id")
