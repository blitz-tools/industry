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

The seed: the Police Refinery's curated tier read t1 — the L-Set
Reprocessing Monitor I (46639) it stands for joins its (empty) fitted
set at the first open slot, matched by name like 0053's seed. The
Hydra Reprocessing's curated None seeds nothing.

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
    op.execute(
        "INSERT INTO structure_rigs (structure_id, rig_type_id, position,"
        " created_at, updated_at)"
        " SELECT s.id, 46639,"
        "        COALESCE((SELECT MAX(r.position) + 1 FROM structure_rigs r"
        "                 WHERE r.structure_id = s.id), 0),"
        "        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
        " FROM structures s"
        " WHERE s.name = 'Amamake - Police Refinery'"
        "   AND NOT EXISTS (SELECT 1 FROM structure_rigs r"
        "                   WHERE r.structure_id = s.id"
        "                     AND r.rig_type_id = 46639)"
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
