"""sync_hubs: the market manager's user-state registry (M15)

M15 completion-plan item 2: the synced market sources — the five NPC
trade-hub regions (code-seeded via ensure_seed_hubs in app/markets.py,
The Forge enabled alone per the staged-rollout decision) plus custom
region hubs and player-structure markets. Partial-unique indexes keep
one row per region / per structure; "exactly one target column set per
kind" is route validation, like the supercap flag. No data inserts —
seeding is code-side so create_all-based tests see it too.

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-30

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sync_hubs",
        sa.Column("id", sa.Integer(), primary_key=True),
        # "region" | "structure" (keys into app.markets kinds).
        sa.Column("kind", sa.String(length=16), nullable=False),
        # Display copy, denormalized at add time (region/structure name).
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("region_id", sa.BigInteger(), nullable=True),
        # The asset-sync structure sighting (structures only); no FK —
        # universe_locations is a sync mirror.
        sa.Column("location_id", sa.BigInteger(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        # Seed rows: the five trade hubs, toggle-only (never deleted).
        sa.Column("is_seed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    # One row per region / per structure, customs and seeds alike —
    # partial uniques so the nullable "other kind" column never collides.
    op.create_index(
        "uq_sync_hubs_region",
        "sync_hubs",
        ["region_id"],
        unique=True,
        sqlite_where=sa.text("region_id IS NOT NULL"),
    )
    op.create_index(
        "uq_sync_hubs_location",
        "sync_hubs",
        ["location_id"],
        unique=True,
        sqlite_where=sa.text("location_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_sync_hubs_location", table_name="sync_hubs")
    op.drop_index("uq_sync_hubs_region", table_name="sync_hubs")
    op.drop_table("sync_hubs")
