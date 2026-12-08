"""job output locations (issue #216 slice 3)

`industry_jobs.output_location_id` carries ESI's output_location_id —
where a job's product lands (the station, structure, or container the
installer pointed the job at). The delivery-alignment read compares it
against the plan's pinned home container: a non-null value that
differs reads as a delivery that didn't arrive where expected. Null is
unknown (older jobs, edge installs), never a mismatch. Expand-only: no
constraint changes, no data rewrite.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-07

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "industry_jobs",
        sa.Column("output_location_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("industry_jobs", "output_location_id")
