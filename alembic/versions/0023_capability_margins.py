"""capability margins: snapshot pricing identity + match-row columns

The M12 margin slice's compute-site decision: margins land as columns
on the snapshot's match rows, and the snapshot key extends from pool
composition to pool + market + cost basis (market and basis are view
state that SELECTS the key — each combination keeps its own snapshot).

- capability_snapshots gains the pricing identity the margins were
  computed at: market_id (the hub row; None = no market, margins all
  None) and basis_json.
- capability_matches gains margin_percent (the percent return on one
  run of the target's blueprint — nullable, the degrade convention),
  margin_unpriced (the count behind a None), margin_output (the run's
  output count, the target's products per run), and margin_stub (a
  sell-side-only margin — the mirror publishes no real bill for the
  blueprint, an empty or ≤2-unit placeholder list: CCP's 1× Tritanium
  stub on special-edition/event hulls; rendered distinctly, never as
  a buildable return).

The key extension orphans every existing snapshot (their pool_keys
lack the pricing suffix and are never matched again), so the migration
also clears the cache — the snapshot is recomputable on demand and the
first visit per pool re-runs the ~2s match (now with margins).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-03

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "capability_snapshots",
        sa.Column("market_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "capability_snapshots",
        sa.Column("basis_json", sa.Text(), nullable=True),
    )
    op.add_column(
        "capability_matches",
        sa.Column("margin_percent", sa.Float(), nullable=True),
    )
    op.add_column(
        "capability_matches",
        sa.Column(
            "margin_unpriced",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "capability_matches",
        sa.Column("margin_output", sa.Integer(), nullable=True),
    )
    op.add_column(
        "capability_matches",
        sa.Column(
            "margin_stub",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    # The re-keyed cache: old snapshots are unreachable under the new
    # pool_key format — clear them (and their rows) rather than leak
    # orphans. A cache clear, not a data migration: the next visit per
    # pool recomputes.
    op.execute("DELETE FROM capability_matches")
    op.execute("DELETE FROM capability_snapshots")


def downgrade() -> None:
    op.drop_column("capability_matches", "margin_stub")
    op.drop_column("capability_matches", "margin_output")
    op.drop_column("capability_matches", "margin_unpriced")
    op.drop_column("capability_matches", "margin_percent")
    op.drop_column("capability_snapshots", "basis_json")
    op.drop_column("capability_snapshots", "market_id")
