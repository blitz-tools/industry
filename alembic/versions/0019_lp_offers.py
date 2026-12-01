"""lp offers: the fuzzwork lpstore dataset (M15's last family)

The band's one non-ESI source: fuzzwork's lpstore dataset (lpOffers +
lpOfferRequirements CSVs — 31,952 offers across 181 store corporations,
keyed by corporation_id, the same key character_loyalty carries).
Outside the ESI rate budget; ETag/Last-Modified revalidated through
the shared client; snapshot-replaced wholesale weekly. The plans-side
consumption swaps M6's curated LP_OFFERS pin for these tables, so a
store change stops being a code edit.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "lp_offers",
        sa.Column("offer_id", sa.BigInteger(), primary_key=True),
        sa.Column("corporation_id", sa.BigInteger(), nullable=False),
        sa.Column("type_id", sa.BigInteger(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("lp_cost", sa.BigInteger(), nullable=False),
        sa.Column("ak_cost", sa.BigInteger(), nullable=False),
        sa.Column("isk_cost", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_lp_offers_type", "lp_offers", ["type_id"])
    op.create_table(
        "lp_offer_requirements",
        sa.Column("offer_id", sa.BigInteger(), primary_key=True),
        sa.Column("type_id", sa.BigInteger(), primary_key=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("lp_offer_requirements")
    op.drop_index("ix_lp_offers_type", table_name="lp_offers")
    op.drop_table("lp_offers")
