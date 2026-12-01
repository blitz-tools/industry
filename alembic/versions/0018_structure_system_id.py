"""structure orders: system_id absent on the structures route

The first live Keepstar sync (2026-12-01) caught what the respx mocks
could not: /markets/structures/{id}/ returns the regional order shape
WITHOUT system_id (verified from the ETag-cached pages), so the row
conversion raised KeyError. The column becomes nullable — structure
rows carry NULL and the structure's system is derivable via
universe_locations, exactly like the region. Batch alter (one-time
copy of the live order book).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("market_orders") as batch:
        batch.alter_column("system_id", existing_type=sa.BigInteger(), nullable=True)


def downgrade() -> None:
    with op.batch_alter_table("market_orders") as batch:
        batch.alter_column("system_id", existing_type=sa.BigInteger(), nullable=False)
