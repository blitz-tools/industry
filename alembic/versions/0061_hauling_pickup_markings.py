"""the hauling pickup markings

(issue #540, the double-buy bridge)

The Hauling pickup bill is a living read of the plans' gaps, but the
shopping progress against it was tracked nowhere: items bought but
not yet delivered/measured still showed on the next visit — the
double-buy window. One row per type carries the picked-up count: the
remaining-to-buy reads gap − picked, clamped at zero, and the row
prunes when the type leaves the bill. Keyed by type alone (the bill
stacks every plan's gap into one line per type; single-corp by
construction). The marking is the bridge between the buy and the
sync's measurement, never the record — the wallet's purchase
tracking owns purchase history.

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-27

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "hauling_pickups",
        sa.Column("type_id", sa.Integer(), primary_key=True),
        sa.Column("picked_qty", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("hauling_pickups")
