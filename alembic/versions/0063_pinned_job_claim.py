"""the pinned job claim

(issue #561, the ledger-style manual link)

A claim row the correlation pass's diff-rewrite preserves: the human
override of the matcher's gates (the plan-17 find — a job starting
6.6 seconds before the plan's export never clears the date gate, by
design). Pinned rows never delete in the rewrite and the matcher's
fresh claims drop any job a pin holds — the human outranks the
heuristic. Everything downstream reads claims, so a pin flows
everywhere at once: the consumed term, the wave crediting and the
landed gate, the node's delivered count and stage, the plan's
rollups, the fee attribution.

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-28

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "build_plan_jobs",
        sa.Column(
            "pinned",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("build_plan_jobs", "pinned")
