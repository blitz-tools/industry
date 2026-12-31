"""the fit plan group

(issue #277, the fit plan: one EFT fit, N member plans, one merged
bill and wave system)

The campaign entity this issue originally proposed, now thin and
load-bearing: one row per pasted fit pinning the origin (the EFT
text, the fit count, skip-ship) and the decomposition of record at
export — targets, market-only rows, unknown names — so the fit
surfaces never re-decompose against a moved SDE. Members are ordinary
single-target build plans (build_plans.fit_plan_id), keeping their own
lifecycle, waves, and tracking; the group's surfaces (the merged bill,
the group waves, the member rollup) compose across the membership.
The membership pin carries no FK (the 0039/0060 house pattern): a
member outlives its group, and a dangling id reads as "no group" at
every join.

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-30

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fit_plans",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("fit_name", sa.String(200), nullable=False),
        sa.Column("ship_type_id", sa.BigInteger(), nullable=True),
        sa.Column("ship_name", sa.String(200), nullable=False),
        sa.Column("fit_count", sa.Integer(), nullable=False),
        sa.Column("skip_ship", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("fit_text", sa.Text(), nullable=False),
        sa.Column("corporation_id", sa.BigInteger(), nullable=True),
        sa.Column("decomposition_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    # The membership column rides the 0039/0060 house pattern: NO FK
    # (a pin, not an edge — SQLite's batch mode, and members outlive
    # groups; a dangling id reads as "no group" at every join).
    with op.batch_alter_table("build_plans") as batch:
        batch.add_column(sa.Column("fit_plan_id", sa.BigInteger(), nullable=True))
        batch.create_index("ix_build_plans_fit_plan_id", ["fit_plan_id"])


def downgrade() -> None:
    with op.batch_alter_table("build_plans") as batch:
        batch.drop_index("ix_build_plans_fit_plan_id")
        batch.drop_column("fit_plan_id")
    op.drop_table("fit_plans")
