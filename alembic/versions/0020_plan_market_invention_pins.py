"""plan market + invention pins (M10's detail-page panel)

The market panel reaches the rendered plan: build_plans pins the
sell-side market at export (the hub's identity — kind, region or
location, name — never its prices, which stay live reads; the
_facility_pin rule: registry edits never move an existing plan) and
the invention overlays (M8's run-pool arithmetic and expected inputs,
so a T2 plan's cost carries its datacores, decryptors, and relics).
Both nullable: plans exported before this revision render the panel
without them and a Re-run carries the pins.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-02

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("market_json", sa.Text(), nullable=True),
    )
    op.add_column(
        "build_plans",
        sa.Column("invention_json", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "invention_json")
    op.drop_column("build_plans", "market_json")
