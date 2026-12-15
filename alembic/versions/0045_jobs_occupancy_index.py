"""the industry jobs occupancy index — slot reads stop full-scanning the sync table

(#329, from the 2026-12-13 performance sweep)

slot_occupancy filters installer_id IN + status IN against industry_jobs —
the table the tick just fully loaded for the claim rewrite — and the PK is
(owner_type, owner_id, job_id): every slot read (every schedule_plan, every
wave-surface render, every tick's character_slots) full-scanned it. The
composite carries both filter columns; the wave scheduler's render cost and
the tick's overhead both drop.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-15

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_industry_jobs_installer_status",
        "industry_jobs",
        ["installer_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_industry_jobs_installer_status", table_name="industry_jobs"
    )
