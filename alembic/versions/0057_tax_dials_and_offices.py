"""the tax dials, the offices rate, and the full service catalog

(#436's tax-granularity rounds, 2026-12-20)

The owner's fitting-window reads (2026-12-19/20): the game sets some
taxes per family or per lab activity, beside the standard
per-activity rates the registrations already carry — the Huola
reaction facility's three separately-settable reaction taxes
(Composite/Biochemical/Hybrid Reactions, 0.75% each), and the
Sotiyo's Manufacturing (Standard) 0.75 / Manufacturing (Capitals)
0.75 / TE Research 1.00 / ME Research 1.00 / Blueprint Copying 1.00
/ Invention 1.00.

``structure_taxes`` keys those dials per structure
(facilities.TAX_DIALS owns the vocabulary). The standard dials stay
where they are — the Sotiyo's reported values match its
registrations exactly (mfg 0.75%, copying 1%, invention 1%) — and an
unset dial falls back to its activity's registration rate; the
research dials have no registration and are record-only (the
planner does not model ME/TE research jobs). The planner resolves a
node's install tax as dial ?? registration rate: capital-ship
manufacturing reads Manufacturing (Capitals), reaction classes read
their own dial.

``structures.office_rate`` stores the Corporation Offices rate —
the owner's 2026-12-20 ask: a record-only field for future
monthly-expense tracking against the hangars. ISK per month.

The service catalog widens to the full fitting-window set (the
Sotiyo's Capital Shipyard, Cloning Center, Hyasyoda Research Lab,
Invention Lab, Manufacturing Plant, and the rest of the SDE's
service groups), hull-filtered; the seeds plant the reported fits —
the Weapons Facility's five services and its three extra dials, and
the Huola facility's three reaction dials.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-20

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

# The reported fits (the owner's fitting-window reads):
# - The Weapons Facility's five services (the Sotiyo) and its extra
#   dials: Manufacturing (Capitals) 0.75%, ME/TE Research 1.00%.
# - The Huola facility's three reaction dials at 0.75%.
_WEAPONS_SERVICES = (35881, 35894, 45550, 35886, 35878)
_WEAPONS_DIALS = (("mfg_capitals", 0.0075), ("me_research", 0.01),
                  ("te_research", 0.01))
_HUOLA_DIALS = (("rxn_composite", 0.0075), ("rxn_hybrid", 0.0075),
                ("rxn_biochemical", 0.0075))


def _seed_services(structure_name: str, type_ids: tuple[int, ...]) -> None:
    for position, service_type_id in enumerate(type_ids):
        op.execute(
            f"INSERT INTO structure_services (structure_id, service_type_id,"
            f" position, created_at, updated_at)"
            f" SELECT s.id, {service_type_id}, {position},"
            f"        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
            f" FROM structures s"
            f" WHERE s.name = '{structure_name}'"
            f"   AND NOT EXISTS (SELECT 1 FROM structure_services v"
            f"                   WHERE v.structure_id = s.id"
            f"                     AND v.service_type_id = {service_type_id})"
        )


def _seed_dial(structure_name: str, tax_key: str, rate: float) -> None:
    op.execute(
        f"INSERT INTO structure_taxes (structure_id, tax_key, tax_rate,"
        f" created_at, updated_at)"
        f" SELECT s.id, '{tax_key}', {rate},"
        f"        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
        f" FROM structures s"
        f" WHERE s.name = '{structure_name}'"
        f"   AND NOT EXISTS (SELECT 1 FROM structure_taxes x"
        f"                   WHERE x.structure_id = s.id"
        f"                     AND x.tax_key = '{tax_key}')"
    )


def upgrade() -> None:
    op.create_table(
        "structure_taxes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "structure_id",
            sa.Integer(),
            sa.ForeignKey("structures.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tax_key", sa.String(length=16), nullable=False),
        sa.Column("tax_rate", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("structure_id", "tax_key", name="uq_structure_tax"),
    )
    op.create_index(
        "ix_structure_taxes_structure",
        "structure_taxes",
        ["structure_id"],
    )
    op.add_column("structures", sa.Column("office_rate", sa.Float(), nullable=True))
    _seed_services("Amamake - Police Weapons Facility", _WEAPONS_SERVICES)
    for tax_key, rate in _WEAPONS_DIALS:
        _seed_dial("Amamake - Police Weapons Facility", tax_key, rate)
    for tax_key, rate in _HUOLA_DIALS:
        _seed_dial("Huola - Hydra Reactor and Refinery", tax_key, rate)


def downgrade() -> None:
    op.drop_column("structures", "office_rate")
    op.drop_index("ix_structure_taxes_structure", table_name="structure_taxes")
    op.drop_table("structure_taxes")
