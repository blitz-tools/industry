"""the service slots join the registry (#436's review rounds, 2026-12-19)

The owner's fitting-window read of the Police Refinery: beside the
RIG slots (Reactor Efficiency II + Reprocessing Monitor II), the
SERVICE slots carry four modules the registry had no concept of —
the three reactor services (Composite / Hybrid / Biochemical Reactor
I) and the Reprocessing Facility I. They are not rigs (no
calibration) — they ENABLE activity classes:

- a reactor service module gates which reaction classes can install
  at the refinery at all (the rig discounts them, the service
  permits them);
- the Reprocessing Facility service carries dogma 717 = 0.5 — the
  50% reprocessing BASE itself (the rig's 0.53 rides on top; without
  the service there is nothing to ride on).

``structure_services`` stores the fitted set (one row per module,
unique per structure). The conservative reads: a refinery without
the Reprocessing Facility service is not a reprocessing facility
(``refinery_rows`` drops it and the Ore surfaces fall back to the
NPC-station context), and the panel's reaction coverage strip names
a class with no service "no service" — distinct from "no rig". The
walk-side feasibility gate (a reaction class with no service at the
plan's reactions facility forcing the purchase path, the skill-gate
pattern) is the named follow-up; the owner's refinery fits all
three reactor services, so nothing live changes.

The seed: the owner's reported four, matched by structure name like
0053/0055's seeds.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-19

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

# The owner's reported service fit: Composite/Hybrid/Biochemical
# Reactor I + the Reprocessing Facility I.
_SEED_SERVICES = (45537, 45538, 45539, 35899)


def upgrade() -> None:
    op.create_table(
        "structure_services",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "structure_id",
            sa.Integer(),
            sa.ForeignKey("structures.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("service_type_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "structure_id",
            "service_type_id",
            name="uq_structure_service",
        ),
    )
    op.create_index(
        "ix_structure_services_structure",
        "structure_services",
        ["structure_id"],
    )
    for position, service_type_id in enumerate(_SEED_SERVICES):
        op.execute(
            f"INSERT INTO structure_services (structure_id, service_type_id,"
            f" position, created_at, updated_at)"
            f" SELECT s.id, {service_type_id}, {position},"
            f"        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
            f" FROM structures s"
            f" WHERE s.name = 'Amamake - Police Refinery'"
            f"   AND NOT EXISTS (SELECT 1 FROM structure_services v"
            f"                   WHERE v.structure_id = s.id"
            f"                     AND v.service_type_id = {service_type_id})"
        )


def downgrade() -> None:
    op.drop_index(
        "ix_structure_services_structure", table_name="structure_services"
    )
    op.drop_table("structure_services")
