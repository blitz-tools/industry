"""the plan's owned container (issue #212)

`build_plans.owned_container_item_id` pins the exclusive container
claim at export: the item id of the corp container this plan owns (its
staging home), never its name — names are display-only (AssetName
re-syncs each pass; an in-game rename never breaks the association).
Null = the plan owns no container. A claim holds while the plan is
draft or active and releases on complete/abandoned; other plans see
the container greyed out in their Material sources list and it drops
from their default measurement. Expand-only: no constraint changes,
no data rewrite.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-07

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column("owned_container_item_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("build_plans", "owned_container_item_id")
