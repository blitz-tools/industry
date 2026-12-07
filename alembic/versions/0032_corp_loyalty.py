"""loyalty: the curated corporation LP balance + distribution trail (M16 slice 4)

Corporation loyalty points have no ESI route (upstream tracker
esi/esi-issues#1350 — confirmed un-fetchable today), so the balance is
a curated user-state entry: one row per LP-issuing corporation,
overwritten on each entry. Withdrawing corp LP to characters is
in-game gameplay; `corp_loyalty_distributions` records the trail (who
received how many points when). If #1350 resolves, a sync kind upserts
the balance and the entry form retires — distributions stay either
way.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-06

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "corp_loyalty",
        sa.Column("corporation_id", sa.BigInteger(), primary_key=True),
        sa.Column("balance", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "corp_loyalty_distributions",
        sa.Column("id", sa.Integer(), primary_key=True),
        # No FK — the mirror-philosophy column: the issuer is an NPC
        # corporation the universe cache names, not an app entity.
        sa.Column("corporation_id", sa.BigInteger(), nullable=False),
        sa.Column("character_id", sa.BigInteger(), nullable=False),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("distributed_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_corp_loyalty_distributions_corp",
        "corp_loyalty_distributions",
        ["corporation_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_corp_loyalty_distributions_corp",
        table_name="corp_loyalty_distributions",
    )
    op.drop_table("corp_loyalty_distributions")
    op.drop_table("corp_loyalty")
