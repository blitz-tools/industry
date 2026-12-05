"""build plans: the lifecycle variant's notifications and market readings (M9)

The M6-deferred active-plan lifecycle variant, picked up 2026-12-04 as
M9's tail rider: the boundary events the refresh tick derives when a
wave's deliveries land (computed-on-render waves, so the trigger is
delivered-vs-scheduled, never a persisted snapshot) write two rows —
the in-app notification (the nudge that the next installs go in) and
the sell-side re-check reading (the drift trail the Market panel's
profit readout deltas against). The at-calculation pin writes at
export.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "build_plan_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("build_plans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("wave_index", sa.Integer(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("read_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("plan_id", "kind", "wave_index", name="uq_plan_notification"),
    )
    op.create_index(
        "ix_build_plan_notifications_plan",
        "build_plan_notifications",
        ["plan_id"],
    )
    op.create_table(
        "build_plan_market_readings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("build_plans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("wave_index", sa.Integer(), nullable=True),
        sa.Column("sell_value", sa.Float(), nullable=True),
        sa.Column("sell_per", sa.Float(), nullable=True),
        sa.Column("profit", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_build_plan_market_readings_plan",
        "build_plan_market_readings",
        ["plan_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_build_plan_market_readings_plan", table_name="build_plan_market_readings"
    )
    op.drop_table("build_plan_market_readings")
    op.drop_index(
        "ix_build_plan_notifications_plan", table_name="build_plan_notifications"
    )
    op.drop_table("build_plan_notifications")
