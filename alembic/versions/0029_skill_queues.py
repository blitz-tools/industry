"""characters: the synced skill queue (M13)

M13 slice 1: training recommendations are queue-aware — a queued step
that reaches a chain requirement reads "training" with a finish date,
not "gap". The queue is character-scoped (corporations have no queue),
so the table keys on character_id like character_loyalty. One row per
queued level step (a skill training 1→4 spans three rows); paused
entries (an Omega-lapsed queue) carry no dates. Snapshot-replaced per
character by the background sync, riding the same pass as the skills
sheet.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "skill_queues",
        sa.Column("character_id", sa.BigInteger(), primary_key=True),
        sa.Column("skill_id", sa.BigInteger(), primary_key=True),
        sa.Column("finished_level", sa.Integer(), primary_key=True),
        sa.Column("queue_position", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.DateTime(), nullable=True),
        sa.Column("finish_date", sa.DateTime(), nullable=True),
        sa.Column("level_start_sp", sa.BigInteger(), nullable=True),
        sa.Column("level_end_sp", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_skill_queues_character",
        "skill_queues",
        ["character_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_skill_queues_character", table_name="skill_queues")
    op.drop_table("skill_queues")
