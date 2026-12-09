"""per-facility staging homes (issue #244)

`build_plans.owned_container_item_id` (issue #212's single exclusive
claim) becomes `owned_containers_json`: {activity key → container item
id} over the claim kinds (manufacturing, reactions). One home per
facility — a plan running manufacturing at one structure and reactions
at another claims a container for each. The same container under both
kinds of one plan is legal; exclusivity stays cross-plan.

The backfill preserves behavior exactly: each single claim becomes the
plan-wide map — the id under every claim kind (inert where the plan
pins no facility for the kind, since no surface reads a home for an
unpinned facility) — so every reader sees the same container it did
yesterday. The old column drops (SQLite batch; the 0012 precedent).

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-08

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The claim kinds, frozen here (migrations never import app code): the
# facility kinds whose pins stage materials. Copying/invention ride
# manufacturing's home until the dedicated invention pin (issue #236)
# brings its own key.
_KINDS = ("manufacturing", "reactions")


def upgrade() -> None:
    op.add_column(
        "build_plans", sa.Column("owned_containers_json", sa.Text(), nullable=True)
    )
    # The plan-wide backfill: one JSON object per claiming plan, the id
    # under every claim kind.
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE build_plans SET owned_containers_json ="
            " json_object(:k1, owned_container_item_id, :k2,"
            " owned_container_item_id)"
            " WHERE owned_container_item_id IS NOT NULL"
        ),
        {"k1": _KINDS[0], "k2": _KINDS[1]},
    )
    with op.batch_alter_table("build_plans") as batch:
        batch.drop_column("owned_container_item_id")


def downgrade() -> None:
    with op.batch_alter_table("build_plans") as batch:
        batch.add_column(
            sa.Column("owned_container_item_id", sa.BigInteger(), nullable=True)
        )
    # Best-effort reverse: the plan-wide claim (every kind agreeing on
    # one id) returns to the single column; a per-facility split map
    # keeps its manufacturing id, the primary kind.
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE build_plans SET owned_container_item_id ="
            " json_extract(owned_containers_json, '$.manufacturing')"
            " WHERE owned_containers_json IS NOT NULL"
        )
    )
    op.drop_column("build_plans", "owned_containers_json")
