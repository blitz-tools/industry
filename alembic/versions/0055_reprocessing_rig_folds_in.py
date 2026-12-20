"""the reprocessing rig folds into the fitted set (#436 review)

The owner's review call (2026-12-19): the reprocessing rig is a real
slot item in-game — same three rig slots, same 400-calibration budget,
its own dogma (attribute 717 refiningYieldMultiplier = 0.51/0.53, the
additive +1%/+3% over the 50% base the Ore tab's yield math pins) and
its own security modifiers (×1.0/×1.06/×1.12). Keeping it a separate
curated tier made the panel's fitting read under-count a refinery's
real fit.

So the curated ``structures.refinery_rig`` column goes, the reprocessing
items join the rig picker's "Reprocessing" group, and the Ore surfaces
derive their tier from the fitted item (``RefineryRow.refinery_rig`` —
same field name, now derived; ``app/refinery.py``'s formula is
unchanged).

The seed: the owner's reported fit (2026-12-19, the fitting window
read) — the L-Set Reactor Efficiency II (46497) and the L-Set
Reprocessing Monitor II (46640), 300 of 400 calibration across two of
three slots. The curated ``refinery_rig`` column read t1; the real
fit is the Monitor II — the stale-tier find the fold-in exists to
fix. The Hydra Reprocessing's curated None seeds nothing.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-19

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The real fit, slot-ordered; each row lands only when absent (the
    # seed is idempotent against a hand-fitted registry).
    for position, rig_type_id in enumerate((46497, 46640)):
        op.execute(
            f"INSERT INTO structure_rigs (structure_id, rig_type_id, position,"
            f" created_at, updated_at)"
            f" SELECT s.id, {rig_type_id}, {position},"
            f"        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
            f" FROM structures s"
            f" WHERE s.name = 'Amamake - Police Refinery'"
            f"   AND NOT EXISTS (SELECT 1 FROM structure_rigs r"
            f"                   WHERE r.structure_id = s.id"
            f"                     AND r.rig_type_id = {rig_type_id})"
        )
    op.drop_column("structures", "refinery_rig")


def downgrade() -> None:
    # The curated column returns empty: the tier it carried is
    # re-derivable from the fitted item (the Monitor's tech level),
    # so a mid-flight downgrade re-curates from the fit rather than
    # guessing.
    op.add_column(
        "structures",
        sa.Column("refinery_rig", sa.String(length=8), nullable=True),
    )
    # Every reprocessing rig item the decode knows (Monitor L/XL,
    # the M-Set grading processors) — t2 ids then t1 ids.
    _T2_IDS = "(46640, 46634, 46636, 46638, 46642)"
    _ALL_IDS = "(46639, 46640, 46633, 46634, 46635, 46636, 46637, 46638, 46641, 46642)"
    op.execute(
        "UPDATE structures SET refinery_rig ="
        "  CASE WHEN id IN (SELECT structure_id FROM structure_rigs"
        f"                   WHERE rig_type_id IN {_T2_IDS})"
        "  THEN 't2'"
        "  ELSE 't1' END"
        " WHERE structure_type IN ('athanor', 'tatara')"
        "   AND id IN (SELECT structure_id FROM structure_rigs"
        f"              WHERE rig_type_id IN {_ALL_IDS})"
    )
