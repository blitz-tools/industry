"""the wallet transactions' location

(the break-even readout, owner direction 2026-12-23)

ESI's wallet-transaction rows carry ``location_id`` — where the trade
executed. The sync kept the market record (type, quantity, price) but
dropped the location, so no surface could ask "what did selling at
THIS market cost?". The break-even readout observes the market's own
drag per location — the per-sale sales tax over located proceeds, the
listing fees over located order values — and the observed rates need
located sales.

Nullable: history predating the column reads NULL and the observation
degrades honestly (never a guessed rate). New syncs populate it.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-23

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "wallet_transactions",
        sa.Column("location_id", sa.BigInteger(), nullable=True),
    )
    op.create_index(
        "ix_wallet_transactions_location",
        "wallet_transactions",
        ["location_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_wallet_transactions_location", table_name="wallet_transactions"
    )
    op.drop_column("wallet_transactions", "location_id")
