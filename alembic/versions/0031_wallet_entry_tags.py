"""wallets: the per-entry review state — tag or dismiss (M16 slice 3)

One row max per journal entry (the unique constraint on the entry key
is the one-entry-one-plan rule, v1): `tagged` associates the entry to
a plan (optionally a node within it) as an expense or revenue of the
realized ledger; `dismissed` marks it not-for-reconciliation. Both are
reversible by deleting the row. The note carries the player's reason
comment where one existed (the tag form prefills it). Keyed on the
entry's identity — never on build_plan_jobs rows, which are
wholesale-rewritten every refresh.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-06

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "wallet_entry_tags",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_type", sa.String(16), nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("division", sa.Integer(), nullable=False),
        sa.Column("entry_id", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("build_plans.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "node_id",
            sa.Integer(),
            sa.ForeignKey("build_plan_nodes.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(16), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "owner_type",
            "owner_id",
            "division",
            "entry_id",
            name="uq_wallet_entry_tag",
        ),
    )
    op.create_index(
        "ix_wallet_entry_tags_plan",
        "wallet_entry_tags",
        ["plan_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_wallet_entry_tags_plan", table_name="wallet_entry_tags")
    op.drop_table("wallet_entry_tags")
