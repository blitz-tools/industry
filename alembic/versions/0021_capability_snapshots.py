"""capability snapshots: the M12 catalog-scale match cache

The ranked Capability page's on-demand snapshot: one
capability_snapshots header per pool (the canonical pool composition,
so each pool keeps its own result) with the per-target
capability_matches rows hanging off it — buildability class, the
per-type gap counts, and the typed gap lists as JSON (the gap report
slice's input). Replaced wholesale on every refresh, never updated
incrementally.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-02

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "capability_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("pool_key", sa.String(200), nullable=False, unique=True),
        sa.Column("corporation_id", sa.BigInteger(), nullable=True),
        sa.Column("participants_json", sa.Text(), nullable=False),
        sa.Column("product_count", sa.Integer(), nullable=False),
        sa.Column("class_counts_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "capability_matches",
        sa.Column(
            "snapshot_id",
            sa.Integer(),
            sa.ForeignKey("capability_snapshots.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("target_type_id", sa.BigInteger(), primary_key=True),
        sa.Column("target_name", sa.String(200), nullable=False),
        sa.Column("group_name", sa.String(100), nullable=True),
        sa.Column("buildability", sa.String(16), nullable=False),
        sa.Column("skill_gaps", sa.Integer(), nullable=False),
        sa.Column("blueprint_gaps", sa.Integer(), nullable=False),
        sa.Column("lp_gaps", sa.Integer(), nullable=False),
        sa.Column("facility_gaps", sa.Integer(), nullable=False),
        sa.Column("total_gaps", sa.Integer(), nullable=False),
        sa.Column("gap_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_capability_matches_sort",
        "capability_matches",
        ["snapshot_id", "buildability", "total_gaps", "target_name"],
    )


def downgrade() -> None:
    op.drop_index("ix_capability_matches_sort", table_name="capability_matches")
    op.drop_table("capability_matches")
    op.drop_table("capability_snapshots")
