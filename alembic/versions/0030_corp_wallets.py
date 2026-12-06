"""corporation wallets: balances, journal, sync markers, divisions (M16)

M16 slice 1: the M1 wallet stub grows up. `wallet_balances` snapshots
per-division balances (replace-wholesale per sync). `wallet_journal` is
append-only — insert-if-absent on (owner, division, entry id), never
rewritten or pruned: it IS the realized-cost record M16's P&L reads.
`wallet_journal_syncs` carries the per-division incremental marker
(backfill progress + last sync). `wallet_divisions` is owner config:
division names (esi-corporations.read_divisions.v1 when held — a
fallback label renders without it) and the reconciliation opt-in
(`reconcile` defaults off — association is never required) with the
per-division baseline cutoff for dismissing historical entries.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-06

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "wallet_balances",
        sa.Column("owner_type", sa.String(16), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), primary_key=True),
        sa.Column("division", sa.Integer(), primary_key=True),
        sa.Column("balance", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "wallet_journal",
        sa.Column("owner_type", sa.String(16), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), primary_key=True),
        sa.Column("division", sa.Integer(), primary_key=True),
        sa.Column("entry_id", sa.BigInteger(), primary_key=True),
        sa.Column("date", sa.DateTime(), nullable=False),
        sa.Column("ref_type", sa.String(64), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("balance", sa.Float(), nullable=False),
        sa.Column("context_id", sa.BigInteger(), nullable=True),
        sa.Column("first_party_id", sa.BigInteger(), nullable=True),
        sa.Column("second_party_id", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_wallet_journal_owner_date",
        "wallet_journal",
        ["owner_type", "owner_id", "date"],
    )
    op.create_index(
        "ix_wallet_journal_context",
        "wallet_journal",
        ["owner_type", "owner_id", "context_id"],
    )
    op.create_index(
        "ix_wallet_journal_division",
        "wallet_journal",
        ["owner_type", "owner_id", "division", "date"],
    )
    op.create_table(
        "wallet_journal_syncs",
        sa.Column("owner_type", sa.String(16), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), primary_key=True),
        sa.Column("division", sa.Integer(), primary_key=True),
        sa.Column("backfill_complete", sa.Boolean(), nullable=False),
        sa.Column("backfill_page", sa.Integer(), nullable=False),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "wallet_divisions",
        sa.Column("owner_type", sa.String(16), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), primary_key=True),
        sa.Column("division", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=True),
        sa.Column("reconcile", sa.Boolean(), nullable=False),
        sa.Column("baseline_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("wallet_divisions")
    op.drop_table("wallet_journal_syncs")
    op.drop_index("ix_wallet_journal_division", table_name="wallet_journal")
    op.drop_index("ix_wallet_journal_context", table_name="wallet_journal")
    op.drop_index("ix_wallet_journal_owner_date", table_name="wallet_journal")
    op.drop_table("wallet_journal")
    op.drop_table("wallet_balances")
