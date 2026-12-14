"""the wallet transactions table — the market record the journal lacks

(#318's join, owner direction 2026-12-14)

The journal's market entries carry no item or count, so linking
wallet entries to plans meant guessing from amounts. The
/corporations/{id}/wallets/{division}/transactions/ endpoint carries
the exact pair — type, quantity, unit price — plus journal_ref_id,
the exact join back to the journal entry carrying the same transfer.
This table is that mirror: append-only on the game-global
transaction id, per-division like the journal's walk, with the
journal-ref index the render join and #318's recommended-tag
matching both read.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-14

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "wallet_transactions",
        sa.Column("owner_type", sa.String(length=16), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), primary_key=True),
        sa.Column("division", sa.Integer(), primary_key=True),
        sa.Column("transaction_id", sa.BigInteger(), primary_key=True),
        sa.Column("journal_ref_id", sa.BigInteger(), nullable=True),
        sa.Column("type_id", sa.BigInteger(), nullable=False),
        sa.Column("is_buy", sa.Boolean(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Float(), nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=True),
        sa.Column("date", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_wallet_transactions_journal",
        "wallet_transactions",
        ["owner_type", "owner_id", "journal_ref_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_wallet_transactions_journal", table_name="wallet_transactions")
    op.drop_table("wallet_transactions")
