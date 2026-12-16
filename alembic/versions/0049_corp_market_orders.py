"""the corp market orders table — #365's listed half

(issue #365, owner direction 2026-12-15)

The plan Market tab's burn-down needs our OWN live listings — the
public orders family snapshots the region book with no ownership
attribution. The corp-scoped route /corporations/{id}/orders/ carries
it (scope registered since the start, first synced now): the same
game-global order ids as market_orders, but owner-keyed like the
wallet family, with the corp-route-only issued_by and wallet_division
fields.

Live-verified 2026-12-15: SELL rows omit is_buy_order, escrow, and
min_volume entirely (the buy-only fields drop out server-side), so
min_volume/escrow read nullable and a missing is_buy_order key is the
sell answer. Expiry is never stored — issued + duration, the
market_orders rule.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-15

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "corp_market_orders",
        sa.Column("owner_type", sa.String(length=16), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), primary_key=True),
        sa.Column("order_id", sa.BigInteger(), primary_key=True),
        sa.Column("region_id", sa.BigInteger(), nullable=False),
        sa.Column("type_id", sa.BigInteger(), nullable=False),
        sa.Column("location_id", sa.BigInteger(), nullable=False),
        sa.Column("is_buy_order", sa.Boolean(), nullable=False),
        sa.Column("price", sa.Float(), nullable=False),
        sa.Column("volume_remain", sa.Integer(), nullable=False),
        sa.Column("volume_total", sa.Integer(), nullable=False),
        sa.Column("min_volume", sa.Integer(), nullable=True),
        sa.Column("escrow", sa.Float(), nullable=True),
        sa.Column("range", sa.String(length=16), nullable=False),
        sa.Column("issued", sa.DateTime(), nullable=False),
        sa.Column("duration", sa.Integer(), nullable=False),
        sa.Column("issued_by", sa.BigInteger(), nullable=True),
        sa.Column("wallet_division", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_corp_market_orders_owner_type",
        "corp_market_orders",
        ["owner_type", "owner_id", "type_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_corp_market_orders_owner_type", table_name="corp_market_orders"
    )
    op.drop_table("corp_market_orders")
