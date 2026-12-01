"""market orders & history: the M15 heaviest family

M15 completion-plan item 3, second family: the regional order book
(/markets/{region_id}/orders/ → market_orders, snapshot-replaced per
region) and the append-only daily history
(/markets/{region_id}/history/ → market_history, insert-if-absent on
the region × type × date key, never pruned by sync). The companion
market_history_syncs rows carry the history batch scheduler's per-type
fetch markers. No `expires` column on orders — ESI sends duration +
issued and expiry is their sum (query-layer derivation).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "market_orders",
        sa.Column("order_id", sa.BigInteger(), primary_key=True),
        sa.Column("region_id", sa.BigInteger(), nullable=False),
        sa.Column("type_id", sa.BigInteger(), nullable=False),
        sa.Column("system_id", sa.BigInteger(), nullable=False),
        sa.Column("location_id", sa.BigInteger(), nullable=False),
        sa.Column("is_buy_order", sa.Boolean(), nullable=False),
        sa.Column("price", sa.Float(), nullable=False),
        sa.Column("volume_remain", sa.Integer(), nullable=False),
        sa.Column("volume_total", sa.Integer(), nullable=False),
        sa.Column("min_volume", sa.Integer(), nullable=False),
        # ESI's own range enum; quoted where RANGE is reserved.
        sa.Column("range", sa.String(length=16), nullable=False),
        sa.Column("issued", sa.DateTime(), nullable=False),
        sa.Column("duration", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_market_orders_region", "market_orders", ["region_id"])
    op.create_index("ix_market_orders_type", "market_orders", ["type_id"])
    op.create_table(
        "market_history",
        sa.Column("region_id", sa.BigInteger(), primary_key=True),
        sa.Column("type_id", sa.BigInteger(), primary_key=True),
        sa.Column("date", sa.Date(), primary_key=True),
        sa.Column("average", sa.Float(), nullable=False),
        sa.Column("highest", sa.Float(), nullable=False),
        sa.Column("lowest", sa.Float(), nullable=False),
        sa.Column("order_count", sa.Integer(), nullable=False),
        sa.Column("volume", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_market_history_region_type",
        "market_history",
        ["region_id", "type_id"],
    )
    op.create_table(
        "market_history_syncs",
        sa.Column("region_id", sa.BigInteger(), primary_key=True),
        sa.Column("type_id", sa.BigInteger(), primary_key=True),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("market_history_syncs")
    op.drop_index("ix_market_history_region_type", table_name="market_history")
    op.drop_table("market_history")
    op.drop_index("ix_market_orders_type", table_name="market_orders")
    op.drop_index("ix_market_orders_region", table_name="market_orders")
    op.drop_table("market_orders")
