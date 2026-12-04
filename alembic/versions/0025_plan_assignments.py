"""build plans: the assignment snapshot (M9 9b)

The allocation engine's tuned suggestion, persisted at export so the
plan of record says who builds what:

- build_plans.assignment_mode: the distribution mode the suggestion
  was computed under ("throughput" | "efficiency"; the default keeps
  pre-existing plans reading as throughput).
- build_plan_assignments: one row per (plan node, character) — jobs,
  total runs, and the run-size mix (JSON, descending). Cascade-deleted
  with the plan and its nodes; never mutated after export.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "build_plans",
        sa.Column(
            "assignment_mode",
            sa.String(16),
            nullable=False,
            server_default="throughput",
        ),
    )
    op.create_table(
        "build_plan_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("build_plans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "node_id",
            sa.Integer(),
            sa.ForeignKey("build_plan_nodes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("character_id", sa.BigInteger(), nullable=False),
        sa.Column("jobs", sa.Integer(), nullable=False),
        sa.Column("runs", sa.Integer(), nullable=False),
        sa.Column("run_sizes_json", sa.Text(), nullable=False),
        # TimestampMixin's columns (the model writes them on insert;
        # the table is created empty, so plain NOT NULL holds).
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "node_id", "character_id", name="uq_plan_assignment_node_char"
        ),
    )
    op.create_index(
        "ix_build_plan_assignments_plan", "build_plan_assignments", ["plan_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_build_plan_assignments_plan", table_name="build_plan_assignments")
    op.drop_table("build_plan_assignments")
    op.drop_column("build_plans", "assignment_mode")
