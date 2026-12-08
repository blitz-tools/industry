"""hangar division names (issue #225)

`hangar_divisions` persists the hangar half of the
esi-corporations.read_divisions.v1 payload — the corp-renamed division
names the location-path vocabulary (structure · division · container)
reads. The endpoint is already fetched for the wallet half
(`wallet_divisions`); this lands the sibling table. Expand-only: no
constraint changes, no data rewrite.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-08

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "hangar_divisions",
        sa.Column("owner_type", sa.String(16), primary_key=True),
        sa.Column("owner_id", sa.BigInteger(), primary_key=True),
        sa.Column("division", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("hangar_divisions")
