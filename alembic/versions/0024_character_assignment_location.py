"""characters: assignment flag + synced current system (M9 slice 2)

The eligibility layer's two character-level inputs:

- available_for_assignment (default TRUE, the opt-out): the roster
  flag recording who the M9 assignment engine may suggest jobs to —
  today every rostered character is offered (the owner's own
  accounts), so the default preserves behavior and the flag is the
  exclusion for alts.
- current_system_id (nullable): the character's current solar system
  from ESI's location endpoint, persisted by the new scope-gated
  char-location sync kind. The remote-install range check compares it
  against a plan's pinned facility systems over the mirrored map
  tables; null reads location-unknown (flagged, never assumed).

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-03

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "characters",
        sa.Column(
            "available_for_assignment",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "characters",
        sa.Column("current_system_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("characters", "current_system_id")
    op.drop_column("characters", "available_for_assignment")
