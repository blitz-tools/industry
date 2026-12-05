"""build plans: the invention retry loop's batch ledger and halt state (M9)

The lifecycle variant's slice 2: invention runs as a replenishment loop
counted from synced jobs, so the loop needs its own ledger — one row per
batch (the export purchase is sequence 1; re-arms and owner-installed
batches follow), materialized by the refresh tick as the synced
industry_jobs settle, plus the owner's halt state per invented blueprint
(a cancelled re-arm, a descope, or a buy-BPCs decision stops the loop
auto-arming; extension needs no column — the armed row beyond the
ceiling IS the record).

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "build_plan_invention_batches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("build_plans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # The INVENTED blueprint type — the invention_json overlay's key,
        # never the source BPC/relic the attempts run against.
        sa.Column("blueprint_type_id", sa.BigInteger(), nullable=False),
        # 1 = the export purchase (created lazily at the loop's first
        # pass); 2+ = re-arms and owner-installed batches, in order.
        sa.Column("sequence", sa.Integer(), nullable=False),
        # The proposal's attempt count (batch 1: the overlay's bought
        # attempts; an owner-installed batch: what actually installed).
        sa.Column("attempts", sa.Integer(), nullable=False),
        # BPC runs one success of THIS batch banks — the overlay's value,
        # or the escalated decryptor's for an escalated re-arm.
        sa.Column("runs_per_success", sa.Integer(), nullable=False),
        # The successes the proposal was sized to cover (the confidence
        # display's target; batch 1: the overlay's successes_needed).
        sa.Column("successes_target", sa.Integer(), nullable=False),
        # An escalation override (decryptor name); NULL = the plan's pin.
        sa.Column("decryptor", sa.String(length=32), nullable=True),
        # The arm-time cause scaffold; NULL for the export purchase and
        # owner-installed batches (no cause to name).
        sa.Column("cause", sa.Text(), nullable=True),
        # "pending" | "installed" | "settled" | "cancelled"
        sa.Column("status", sa.String(length=16), nullable=False),
        # Sum of runs over the batch's joined jobs — the proposal is
        # advisory, the jobs are reality.
        sa.Column("attempts_installed", sa.Integer(), nullable=True),
        # Materialized at settle: successful runs over delivered jobs.
        sa.Column("successes", sa.Integer(), nullable=True),
        # The batch's job keys, frozen at settle — a settled batch is
        # history; later installs form their own batch.
        sa.Column("job_keys_json", sa.Text(), nullable=True),
        # The batch's boundary: jobs starting at or after this belong to
        # it (batch 1: the plan's export; a re-arm: the arm time; an
        # owner-installed batch: its earliest job's start).
        sa.Column("armed_at", sa.DateTime(), nullable=True),
        sa.Column("settled_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "plan_id", "blueprint_type_id", "sequence", name="uq_plan_invention_batch"
        ),
    )
    op.create_index(
        "ix_build_plan_invention_batches_plan",
        "build_plan_invention_batches",
        ["plan_id"],
    )
    op.create_table(
        "build_plan_invention_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Integer(),
            sa.ForeignKey("build_plans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("blueprint_type_id", sa.BigInteger(), nullable=False),
        # NULL = the loop runs; "cancelled" (a declined re-arm —
        # resumable), "descoped", or "bought" (decisions of record).
        sa.Column("halted", sa.String(length=16), nullable=True),
        sa.Column("halted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "plan_id", "blueprint_type_id", name="uq_plan_invention_state"
        ),
    )
    op.create_index(
        "ix_build_plan_invention_state_plan",
        "build_plan_invention_state",
        ["plan_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_build_plan_invention_state_plan", table_name="build_plan_invention_state"
    )
    op.drop_table("build_plan_invention_state")
    op.drop_index(
        "ix_build_plan_invention_batches_plan",
        table_name="build_plan_invention_batches",
    )
    op.drop_table("build_plan_invention_batches")
