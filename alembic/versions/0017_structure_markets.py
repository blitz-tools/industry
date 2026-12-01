"""structure markets: the band's one character-scoped source

M15 completion-plan item 3's last family: /markets/structures/{id}/
orders for enabled structure hubs, under a per-structure owner
(data_syncs owner_type "structure", owner_id = location_id). The rows
land in market_orders with region_id NULL and the structure's
location_id — ESI order ids are game-global, so one table holds both
the regional and structure sources. This migration makes
market_orders.region_id nullable (batch alter — SQLite recreates the
table; a one-time copy of the live order book) and adds the location
index the per-structure reads and replaces use.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("market_orders") as batch:
        batch.alter_column("region_id", existing_type=sa.BigInteger(), nullable=True)
        batch.create_index("ix_market_orders_location", ["location_id"])


def downgrade() -> None:
    op.drop_index("ix_market_orders_location", table_name="market_orders")
    with op.batch_alter_table("market_orders") as batch:
        batch.alter_column("region_id", existing_type=sa.BigInteger(), nullable=False)
