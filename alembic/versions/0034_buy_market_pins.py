"""buy-side market pins beside the sell-side pins (issue #189)

Split market selections: `build_plans.buy_market_json` pins the buy-side
hub at export (the same identity-only shape as `market_json`; null = the
buy side follows the sell pin — every pre-split plan reads unchanged),
and `capability_snapshots.buy_market_id` records the margins' buy-side
identity (null = buy followed the sell hub). Expand-only: no constraint
changes, no data rewrite.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-07

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("buy_market_json", sa.Text(), nullable=True),
    )
    op.add_column(
        "capability_snapshots",
        sa.Column("buy_market_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("capability_snapshots", "buy_market_id")
    op.drop_column("build_plans", "buy_market_json")
