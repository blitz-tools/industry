"""the completion declaration for existing records (#395)

(owner direction of record 2026-12-17)

"When a plan is marked as Completed and into the Sales state, then
all tracking bars for the job completion should be considered as
being completed at 100% even if we don't actually see the
commodities" — the product can move into and out of the containers
immediately on delivery, and the ESI lag means the pool observation
misses it; that is exactly why the manual Complete action exists.

The stamp now rides every active → sales transition (the tick's
timers-done basis, the manual ✓, and the bulk action). This migration
carries the declaration to the plans that completed BEFORE it
existed: every build node of a sales / finished / archived plan reads
delivered at its qty with a complete stage — the frozen record IS
complete. Purchased nodes keep their pool facts (acquisition
observations, not job completion).

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-17

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE build_plan_nodes SET delivered_qty = qty, running_qty = 0,"
        " state = 'complete', state_reason = NULL"
        " WHERE sourcing != 'purchase'"
        " AND plan_id IN (SELECT id FROM build_plans"
        " WHERE status IN ('sales', 'finished', 'archived'))"
    )


def downgrade() -> None:
    # The stamp is a declaration, not an observation — the pre-stamp
    # materialization is not reconstructible. The downgrade leaves the
    # record as declared (the same sticky-delivery rule the refresh
    # itself carries: delivery never lowers).
    pass
