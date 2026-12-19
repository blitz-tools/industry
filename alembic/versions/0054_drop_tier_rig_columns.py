"""the single-tier rig columns drop (#436 slice 2)

The rebuilt registry (the panel grid, the fitting editor, the
whole-structure save) replaces the per-registration rig tiers
entirely: rigs are a structure-level physical fact
(structure_rigs — migration 0053), and nothing has read me_rig /
te_rig since the per-family walk landed. The columns drop with the
old form that wrote them.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-19

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("structure_registrations", "me_rig")
    op.drop_column("structure_registrations", "te_rig")


def downgrade() -> None:
    # The pre-#436 single-tier model's columns, restored empty — the
    # tier strings they carried are not reconstructible from the
    # fitted set (one rig covers both effects), and every plan pin
    # froze its own copy at export.
    op.add_column(
        "structure_registrations",
        sa.Column("me_rig", sa.String(length=4), nullable=False, server_default="none"),
    )
    op.add_column(
        "structure_registrations",
        sa.Column("te_rig", sa.String(length=4), nullable=False, server_default="none"),
    )
