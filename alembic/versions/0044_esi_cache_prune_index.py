"""the esi_cache prune index — every cache store stops full-scanning the table

(#327, from the 2026-12-13 performance sweep)

The opportunistic prune (DELETE FROM esi_cache WHERE updated_at < cutoff)
runs inside every ETag cache store, and esi_cache carries multi-MB response
bodies — a large share of the dev DB's 2.3 GB. The column had no index, so
every store full-scanned the table; the 15-minute orders sweep alone
contributes ~40k stores/day. The index turns the prune's row-location into
a seek.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-15

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_esi_cache_updated_at",
        "esi_cache",
        ["updated_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_esi_cache_updated_at", table_name="esi_cache")
