"""the fitted rig set (#436)

The single-tier rig registration (me_rig/te_rig on
structure_registrations) models a generic rig the game does not have:
ME coverage is per family (Ship / Drone and Fighter / Equipment /
Ammunition / Advanced Component / Basic Capital Component / Structure
…), a structure fits at most 3 rigs, and one rig item carries BOTH the
ME and TE bases. The rebuild (#436) replaces the tier strings with the
fitted rig set: one row per fitted rig, the item's own dogma (decoded
from the SDE at read time) supplying family, tier, bases, calibration,
and per-rig security modifiers.

The columns stay through this migration (the old form still writes
them; nothing reads them once the walk switches to structure_rigs) and
drop with the rebuilt registry UI (0054).

The seed (issue #436's migration inventory): the owner's Sotiyo —
Amamake - Police Weapons Facility — carries the verified fit, three
rigs at 100 calibration each:

- 37180  Standup XL-Set Ship Manufacturing Efficiency I
- 45548  Standup XL-Set Thukker Structure and Component Manufacturing
        Efficiency (faction; bills the t1 value — gate 1, resolved
        2026-12-19)
- 37183  Standup XL-Set Laboratory Optimization I

The other three registered structures' t1/t1 pins were the wrong
model's guess and clear to nothing: their bills read full (the
conservative direction — err high, never short) until re-fitted in the
rebuilt registry.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-19

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "structure_rigs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "structure_id",
            sa.Integer(),
            sa.ForeignKey("structures.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rig_type_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "structure_id",
            "rig_type_id",
            name="uq_structure_rig",
        ),
    )
    op.create_index(
        "ix_structure_rigs_structure",
        "structure_rigs",
        ["structure_id"],
    )
    # The seed: matched by name (the structure ids are deployment
    # data, the name is the registry's own identity); a registry
    # without the structure simply seeds nothing.
    op.execute(
        "INSERT INTO structure_rigs (structure_id, rig_type_id, position,"
        " created_at, updated_at)"
        " SELECT s.id, r.rig_type_id, r.position,"
        "        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
        " FROM structures s"
        " JOIN (SELECT 37180 AS rig_type_id, 1 AS position"
        "       UNION ALL SELECT 45548, 2"
        "       UNION ALL SELECT 37183, 3) r"
        " WHERE s.name = 'Amamake - Police Weapons Facility'"
    )


def downgrade() -> None:
    op.drop_index("ix_structure_rigs_structure", table_name="structure_rigs")
    op.drop_table("structure_rigs")
