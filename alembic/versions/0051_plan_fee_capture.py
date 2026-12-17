"""the durable fee capture (#394)

(owner direction of record 2026-12-17)

The realized ledger's install half read the LIVE claims join — fee
entries from reconciliation-enabled divisions, joined through
industry_jobs to the current build_plan_jobs claims. Two problems
surfed live on the dev deployment (plan 2, the Hammerhead II ×50
campaign):

- the claims leave at completion: the tick's claims pass correlates
  draft/active plans only and its diff-rewrite deletes everything
  else, so every plan past active read install_actual = 0 on all the
  money-forward surfaces — the ledger tile, the projection's cost
  basis, the analytics columns, the final net;
- the division baseline silently dismissed fee association: the
  cutoff built for curation noise ("everything on or before that day
  is dismissed") swallowed the fee rows of jobs the plan demonstrably
  claimed.

The fix: a durable ``build_plan_fees`` row per fee entry that joins a
claimed job, written once by the capture pass (riding the claims pass
on the tick) and never re-derived. The association is captured when
the job is executed — the owner's direction: "we have job association
and should be able to automatically link the job costs against the
plan, associating the jobs." The unique constraint is the wallet
entry: one capture per row, a claim that later moves re-associates
nothing. The baseline stays out of the fee gate (a claimed job's fee
is a mechanical expense, never curation noise) but the division
opt-in stands — a division is a pure wallet until reconciled.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-17

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "build_plan_fees",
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
        sa.Column("job_id", sa.BigInteger(), nullable=False),
        sa.Column("wallet_owner_type", sa.String(length=16), nullable=False),
        sa.Column("wallet_owner_id", sa.BigInteger(), nullable=False),
        sa.Column("division", sa.Integer(), nullable=False),
        sa.Column("entry_id", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.DateTime(), nullable=False),
        sa.Column("ref_type", sa.String(length=64), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "wallet_owner_type",
            "wallet_owner_id",
            "division",
            "entry_id",
            name="uq_plan_fee_entry",
        ),
    )
    op.create_index(
        "ix_build_plan_fees_plan",
        "build_plan_fees",
        ["plan_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_build_plan_fees_plan", table_name="build_plan_fees")
    op.drop_table("build_plan_fees")
