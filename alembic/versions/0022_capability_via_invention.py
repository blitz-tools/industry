"""capability matches: the via-invention marker

One boolean on the snapshot's match rows: True when any chain node
builds from an invention-sourced blueprint (the settled M12 in-pool
path). A producible row may hold no blueprint at all — the ranked
table marks those rows so "producible" never reads as "we hold the
blueprints".

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-03

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "capability_matches",
        sa.Column(
            "via_invention",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("capability_matches", "via_invention")
